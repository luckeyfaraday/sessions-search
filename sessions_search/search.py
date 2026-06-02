"""Query the FTS5 index and group hits into ranked sessions.

``search()`` is a pure read over the index shared by both the CLI and the TUI.
It scans the best-ranked matching *messages*, then collapses them into
*sessions* (best BM25 wins, matches counted), each carrying a highlighted
snippet — so the user sees "which sessions mention this", newest-relevance first.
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

    where = ["messages_fts MATCH ?"]
    params: list = [match]
    if agents:
        where.append(f"s.agent IN ({','.join('?' * len(agents))})")
        params.extend(agents)
    if since is not None:
        where.append("m.ts >= ?")
        params.append(since)
    if until is not None:
        where.append("m.ts <= ?")
        params.append(until)

    sql = f"""
        SELECT m.session_id AS sid, s.agent, s.source_id, s.source_path, s.project,
               s.title, s.started_at, s.ended_at, m.ts AS mts,
               bm25(messages_fts) AS rank,
               snippet(messages_fts, 0, ?, ?, '…', 12) AS snip
        FROM messages_fts
        JOIN messages m ON m.id = messages_fts.rowid
        JOIN sessions s ON s.id = m.session_id
        WHERE {' AND '.join(where)}
        ORDER BY rank
        LIMIT ?
    """
    args = [hl_open, hl_close, *params, scan_limit]
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        # Malformed FTS expression (common mid-typing) — return nothing quietly.
        return []

    # Rows arrive best-first; the first time we see a session is its best hit.
    hits: dict[int, Hit] = {}
    for r in rows:
        sid = r["sid"]
        existing = hits.get(sid)
        if existing is None:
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
                snippet=r["snip"],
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
