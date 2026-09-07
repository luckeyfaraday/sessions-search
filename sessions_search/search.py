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
    fts_text: str | None = None,
) -> str:
    """Center on a Han match, merging any FTS highlights in the same excerpt."""
    match = pattern.search(text)
    start = max(0, match.start() - 60) if match else 0
    end = min(len(text), max(start + 160, match.end() if match else 0))
    spans = [(start + m.start(), start + m.end()) for m in pattern.finditer(text[start:end])]
    if fts_text is not None:
        # FTS knows which original words matched a stem or prefix. Translate its
        # marked text back to offsets before clipping, so delimiters stay paired.
        removed = 0
        for m in re.finditer(HL_OPEN + "(.*?)" + HL_CLOSE, fts_text, re.DOTALL):
            left = m.start() - removed
            right = left + len(m.group(1))
            removed += len(HL_OPEN) + len(HL_CLOSE)
            if left < end and right > start:
                spans.append((max(start, left), min(end, right)))
    merged: list[tuple[int, int]] = []
    for left, right in sorted(spans):
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    parts = ["…" if start else ""]
    position = start
    for left, right in merged:
        parts.extend((text[position:left], hl_open, text[left:right], hl_close))
        position = right
    parts.extend((text[position:end], "…" if end < len(text) else ""))
    return "".join(parts)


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
            re.IGNORECASE | re.ASCII,
        )

    where = ["messages_fts MATCH ?"] if match else []
    params: list = [match] if match else []
    for term in substrings:
        # instr handles literal underscores, NULs and long fragments. Only
        # ASCII letters need folding, matching SQLite's built-in lower().
        if re.search(r"[a-zA-Z]", term):
            where.append("instr(lower(m.text), lower(?)) > 0")
        else:
            where.append("instr(m.text, ?) > 0")
        params.append(term)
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
    snippet_sql = "NULL" if substrings else "snippet(messages_fts, 0, ?, ?, '…', 12)"
    order_sql = "rank" if match else "m.ts DESC, m.id DESC"
    sql = f"""
        SELECT m.id AS mid, m.session_id AS sid, s.agent, s.source_id, s.source_path, s.project,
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
        # Sort only metadata for substring queries, not thousands of full
        # messages. Fetch excerpt text only for the sessions we will return.
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        # Malformed FTS expression (common mid-typing) — return nothing quietly.
        return []

    # Rows arrive best-first; the first time we see a session is its best hit.
    hits: dict[int, Hit] = {}
    message_ids: dict[int, int] = {}
    for r in rows:
        sid = r["sid"]
        existing = hits.get(sid)
        if existing is None:
            message_ids[sid] = r["mid"]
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
                snippet=r["snip"] or "",
            )
        else:
            existing.match_count += 1
    result = list(hits.values())[:max_sessions]
    if substring_pattern is None:
        return result
    with_snippets = []
    for hit in result:
        message_id = message_ids[hit.session_id]
        if match:
            row = conn.execute(
                "SELECT text, highlight(messages_fts, 0, ?, ?) AS marked "
                "FROM messages_fts WHERE rowid = ? AND messages_fts MATCH ?",
                (HL_OPEN, HL_CLOSE, message_id, match),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT text, NULL AS marked FROM messages WHERE id = ?", (message_id,),
            ).fetchone()
        if row is None:  # A concurrent reindex may have removed the message.
            continue
        hit.snippet = _substring_snippet(
            row["text"], substring_pattern, hl_open, hl_close, row["marked"],
        )
        with_snippets.append(hit)
    return with_snippets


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
