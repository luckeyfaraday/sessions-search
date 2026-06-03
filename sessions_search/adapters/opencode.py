"""opencode adapter: the ``opencode.db`` SQLite database (read-only).

Sessions live in ``session``; messages in ``message`` (``data`` JSON holds the
role); content in ``part`` (``data`` JSON, ``type`` text/reasoning hold ``text``).
We never write to opencode's database.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterator

from .. import config
from ..models import Message, Session, SessionMeta, parse_ts
from .base import Adapter, SourceKey


def _open_ro(path: Path) -> sqlite3.Connection:
    """Open the opencode DB without ever mutating it.

    Prefer a true read-only handle; if that fails (e.g. WAL shm quirks) fall back
    to a normal handle pinned to ``query_only`` so writes are impossible at the
    SQL level.
    """
    try:
        uri = f"{path.expanduser().resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA query_only=ON")
    conn.row_factory = sqlite3.Row
    return conn


def _message_text(conn: sqlite3.Connection, message_id: str) -> str:
    parts: list[str] = []
    for (raw,) in conn.execute(
        "SELECT data FROM part WHERE message_id = ? ORDER BY time_created", (message_id,)
    ):
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(data, dict) and data.get("type") in ("text", "reasoning") and data.get("text"):
            parts.append(data["text"])
    return "\n".join(parts)


def _build_session(conn: sqlite3.Connection, row: sqlite3.Row, db_path: Path) -> Session | None:
    sid = row["id"]
    messages: list[Message] = []
    for mrow in conn.execute(
        "SELECT id, data, time_created FROM message WHERE session_id = ? ORDER BY time_created",
        (sid,),
    ):
        try:
            mdata = json.loads(mrow["data"])
        except (json.JSONDecodeError, TypeError):
            mdata = {}
        role = mdata.get("role")
        if role not in ("user", "assistant"):
            continue
        text = _message_text(conn, mrow["id"]).strip()
        if not text:
            continue
        messages.append(
            Message(role=role, text=text, ts=parse_ts(mrow["time_created"]), seq=len(messages))
        )
    if not messages:
        return None
    times = [m.ts for m in messages if m.ts is not None]
    meta = SessionMeta(
        agent=OpencodeAdapter.agent,
        source_id=sid,
        source_path=f"{db_path}#{sid}",
        fingerprint=str(row["time_updated"]),
        project=row["directory"],
        title=(row["title"] or None),
        started_at=parse_ts(row["time_created"]) or (min(times) if times else None),
        ended_at=parse_ts(row["time_updated"]) or (max(times) if times else None),
    )
    return Session(meta=meta, messages=messages)


class OpencodeAdapter(Adapter):
    agent = "opencode"

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or config.OPENCODE_DB

    def iter_keys(self) -> Iterator[SourceKey]:
        if not self.db_path.exists():
            return
        conn = _open_ro(self.db_path)
        try:
            rows = conn.execute("SELECT id, time_updated FROM session").fetchall()
        finally:
            conn.close()
        for row in rows:
            yield SourceKey(row["id"], f"{self.db_path}#{row['id']}", str(row["time_updated"]))

    def load_one(self, source_path: str, source_id: str) -> Session | None:
        if not self.db_path.exists():
            return None
        conn = _open_ro(self.db_path)
        try:
            row = conn.execute(
                "SELECT id, title, directory, time_created, time_updated FROM session WHERE id = ?",
                (source_id,),
            ).fetchone()
            return _build_session(conn, row, self.db_path) if row else None
        finally:
            conn.close()
