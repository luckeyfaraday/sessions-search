"""Grok adapter: ``~/.grok/sessions/<enc-cwd>/<uuid>/chat_history.jsonl``.

Each session is a directory named by its uuid, under a URL-encoded cwd
directory. ``chat_history.jsonl`` holds one event per line (``system``,
``user``, ``assistant``, ``reasoning``, ``tool_result``); we keep user and
assistant text and fold ``reasoning`` summaries into the following assistant
message. The sibling ``summary.json`` carries what the transcript lacks: the
cwd, a generated title, and created/updated timestamps.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote

from .. import config
from ..models import Message, Session, parse_ts
from .base import Adapter, SourceKey, file_fingerprint, iter_jsonl, make_session


def _text(content) -> str:
    """Extract text from a ``content`` / ``summary`` field (string or blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("text"):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return ""


def _fingerprint(session_dir: Path) -> str:
    """Cover both files we parse: the transcript and the metadata sidecar."""
    fp = file_fingerprint(session_dir / "chat_history.jsonl")
    summary = session_dir / "summary.json"
    if summary.exists():
        fp += "|" + file_fingerprint(summary)
    return fp


def _load_meta(session_dir: Path) -> tuple[str | None, str | None, int | None, int | None]:
    """Read ``summary.json`` for (project, title, started_at, ended_at)."""
    project: str | None = unquote(session_dir.parent.name)
    title: str | None = None
    started: int | None = None
    ended: int | None = None
    try:
        data = json.loads(
            (session_dir / "summary.json").read_text(encoding="utf-8", errors="replace")
        )
    except (json.JSONDecodeError, OSError):
        data = None
    if isinstance(data, dict):
        info = data.get("info")
        if isinstance(info, dict) and info.get("cwd"):
            project = info["cwd"]
        title = data.get("generated_title") or data.get("session_summary") or None
        started = parse_ts(data.get("created_at"))
        ended = parse_ts(data.get("updated_at") or data.get("last_active_at"))
    return project, title, started, ended


def _parse_file(path: Path) -> Session | None:
    session_dir = path.parent
    messages: list[Message] = []
    pending_reasoning: list[str] = []

    for obj in iter_jsonl(path):
        etype = obj.get("type")
        if etype == "reasoning":
            text = _text(obj.get("summary")).strip()
            if text:
                pending_reasoning.append(text)
            continue
        if etype not in ("user", "assistant"):
            continue  # system / tool_result noise
        text = _text(obj.get("content")).strip()
        if pending_reasoning:
            # Reasoning belongs to the next assistant turn; if a user message
            # arrives first, flush it as its own assistant entry so it is kept.
            reasoning = "\n".join(pending_reasoning).strip()
            pending_reasoning.clear()
            if etype == "assistant":
                text = f"{reasoning}\n{text}".strip()
            elif reasoning:
                messages.append(Message(role="assistant", text=reasoning, ts=None, seq=len(messages)))
        if not text:
            continue
        messages.append(Message(role=etype, text=text, ts=None, seq=len(messages)))

    if not messages:
        return None

    project, title, started, ended = _load_meta(session_dir)
    session = make_session(
        agent=GrokAdapter.agent,
        source_id=session_dir.name,  # the session uuid
        source_path=str(path),
        fingerprint=_fingerprint(session_dir),
        messages=messages,
        project=project,
        title=title,
    )
    # The transcript carries no per-message timestamps; use the sidecar's range.
    if started is not None:
        session.meta.started_at = started
    if ended is not None:
        session.meta.ended_at = ended
    return session


class GrokAdapter(Adapter):
    agent = "grok"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or config.GROK_SESSIONS

    def iter_keys(self) -> Iterator[SourceKey]:
        if not self.root.exists():
            return
        for path in self.root.glob("*/*/chat_history.jsonl"):
            yield SourceKey(path.parent.name, str(path), _fingerprint(path.parent))

    def load_one(self, source_path: str, source_id: str) -> Session | None:
        path = Path(source_path)
        return _parse_file(path) if path.exists() else None
