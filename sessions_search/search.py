"""Query the FTS5 index and group hits into ranked sessions.

``search()`` is a pure read over the index shared by both the CLI and the TUI.
It scans matching *messages*, then collapses them into *sessions*, each carrying
a highlighted snippet. FTS queries use BM25; Chinese-only substring queries use
message recency because token-based ranking cannot rank those substring hits.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

# Default highlight delimiters around matched terms in snippets.
HL_OPEN = "\x02"
HL_CLOSE = "\x03"

_WORD = re.compile(r"\w+", re.UNICODE)
# If the user is clearly writing FTS5 syntax themselves, pass it through verbatim.
_HAS_OPERATOR = re.compile(r'["*()]|(?:\bAND\b|\bOR\b|\bNOT\b|\bNEAR\b)')


# Han ideographs, including compatibility and supplementary-plane forms.
_HAN = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    r"\U00020000-\U0002ffff\U00030000-\U000323af]"
)


@dataclass(slots=True)
class Hit:
    session_id: int
    agent: str
    source_id: str
    source_path: str
    project: str | None
    title: str | None
    started_at: int | None
    ended_at: int | None
    match_ts: int | None  # timestamp of the best-matching message
    rank: float  # BM25 (more negative = better)
    match_count: int  # matches seen within the scanned window
    snippet: str


def build_match(query: str) -> str | None:
    """Turn a raw user query into a safe FTS5 MATCH expression.

    Queries containing FTS operators/quotes are passed through unchanged. Plain
    queries are tokenized, each token quoted (to neutralize punctuation), ANDed
    together, with a prefix (``*``) on the final token for as-you-type feel.
    """
    query = query.strip()
    if not query:
        return None
    if _HAS_OPERATOR.search(query):
        return query
    tokens = _WORD.findall(query)
    if not tokens:
        return None
    parts = [f'"{t}"' for t in tokens[:-1]]
    parts.append(f'"{tokens[-1]}"*')  # prefix match on the trailing token
    return " ".join(parts)


def _substring_snippet(
    text: str, pattern: re.Pattern[str], hl_open: str, hl_close: str,
) -> str:
    """Keep a short excerpt around a Han substring and retain original casing."""
    match = pattern.search(text)
    start = max(0, match.start() - 60) if match else 0
    end = min(len(text), max(start + 160, match.end() if match else 0))
    snippet = pattern.sub(lambda m: hl_open + m.group() + hl_close, text[start:end])
    return ("…" if start else "") + snippet + ("…" if end < len(text) else "")


def search(
    conn: sqlite3.Connection,
    query: str,
    *,
    agents: list[str] | None = None,
    since: int | None = None,
    until: int | None = None,
    scan_limit: int = 4000,
    max_sessions: int = 200,
    hl_open: str = HL_OPEN,
    hl_close: str = HL_CLOSE,
) -> list[Hit]:
    match = build_match(query)
    if match is None:
        return []

    # unicode61 treats a continuous Chinese sentence as one token. For ordinary
    # input, require Han-containing terms as literal substrings of the message.
    # Keep other terms on FTS, including the original last-token prefix rule.
    # Explicit FTS syntax is deliberately passed through unchanged.
    tokens = _WORD.findall(query) if not _HAS_OPERATOR.search(query) else []
    substrings = [token for token in tokens if _HAN.search(token)]
    substring_pattern = None
    if substrings:
        match = " ".join(
            f'"{token}"' + ("*" if i == len(tokens) - 1 else "")
            for i, token in enumerate(tokens) if not _HAN.search(token)
        ) or None
        substring_pattern = re.compile(
            "|".join(re.escape(term) for term in sorted(set(substrings), key=len, reverse=True)),
            re.IGNORECASE,
        )

    where = ["messages_fts MATCH ?"] if match else []
    params: list = [match] if match else []
    for term in substrings:
        where.append("m.text LIKE ? ESCAPE '\\'")
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(f"%{escaped}%")
    if agents:
        where.append(f"s.agent IN ({','.join('?' * len(agents))})")
        params.extend(agents)
    if since is not None:
        where.append("m.ts >= ?")
        params.append(since)
    if until is not None:
        where.append("m.ts <= ?")
        params.append(until)

    # No schema change or reindex is needed: the source text is already stored.
    # Mixed queries still narrow candidates and rank them through the FTS index.
    from_sql = "messages m"
    if match:
        from_sql = "messages_fts JOIN messages m ON m.id = messages_fts.rowid"
    rank_sql = "bm25(messages_fts)" if match else "0.0"
    snippet_sql = "m.text" if substrings else "snippet(messages_fts, 0, ?, ?, '…', 12)"
    order_sql = "rank" if match else "m.ts DESC, m.id DESC"
    sql = f"""
        SELECT m.session_id AS sid, s.agent, s.source_id, s.source_path, s.project,
               s.title, s.started_at, s.ended_at, m.ts AS mts,
               {rank_sql} AS rank,
               {snippet_sql} AS snip
        FROM {from_sql}
        JOIN sessions s ON s.id = m.session_id
        WHERE {' AND '.join(where)}
        ORDER BY {order_sql}
        LIMIT ?
    """
    args = [*params, scan_limit] if substrings else [hl_open, hl_close, *params, scan_limit]
    try:
        # Stream rows so substring queries do not retain every full message.
        rows = conn.execute(sql, args)
    except sqlite3.OperationalError:
        # Malformed FTS expression (common mid-typing) — return nothing quietly.
        return []

    # Rows arrive best-first; the first time we see a session is its best hit.
    hits: dict[int, Hit] = {}
    for r in rows:
        sid = r["sid"]
        existing = hits.get(sid)
        if existing is None:
            snippet = r["snip"]
            if substring_pattern is not None:
                snippet = _substring_snippet(snippet, substring_pattern, hl_open, hl_close)
            hits[sid] = Hit(
                session_id=sid,
                agent=r["agent"],
                source_id=r["source_id"],
                source_path=r["source_path"],
                project=r["project"],
                title=r["title"],
                started_at=r["started_at"],
                ended_at=r["ended_at"],
                match_ts=r["mts"],
                rank=r["rank"],
                match_count=1,
                snippet=snippet,
            )
        else:
            existing.match_count += 1
    return list(hits.values())[:max_sessions]


def index_stats(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Per-agent session and message counts for the ``stats`` command."""
    out: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        """
        SELECT s.agent AS agent, COUNT(DISTINCT s.id) AS sessions, COUNT(m.id) AS messages
        FROM sessions s LEFT JOIN messages m ON m.session_id = s.id
        GROUP BY s.agent ORDER BY s.agent
        """
    ):
        out[row["agent"]] = {"sessions": row["sessions"], "messages": row["messages"]}
    return out
