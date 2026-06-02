"""Hermes adapter: ``~/.hermes/sessions/*.json`` and ``*.jsonl``.

``.json`` files hold a session object with a ``messages[]`` array and metadata
(``platform``, ``session_id``); ``.jsonl`` files hold one message per line. Both
shapes use ``{role, content, timestamp, reasoning?}`` messages. We keep user and
assistant turns (assistant ``reasoning`` appended) and drop tool/system roles.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

from .. import config
from ..models import Message, Session, parse_ts
from .base import Adapter, SourceKey, file_fingerprint, iter_jsonl, make_session


def _text(content) -> str:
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


def _to_message(raw: dict, seq: int) -> Message | None:
    role = raw.get("role")
    if role not in ("user", "assistant"):
        return None
    text = _text(raw.get("content")).strip()
    if role == "assistant" and raw.get("reasoning"):
        reasoning = _text(raw["reasoning"]).strip()
        text = f"{reasoning}\n{text}".strip() if reasoning else text
    if not text:
        return None
    return Message(role=role, text=text, ts=parse_ts(raw.get("timestamp")), seq=seq)


def _parse_file(path: Path) -> Session | None:
    project: str | None = None
    raw_messages: list[dict] = []
    if path.suffix == ".jsonl":
        raw_messages = list(iter_jsonl(path))
    else:  # .json
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (json.JSONDecodeError, OSError):
            return None
        if isinstance(data, dict):
            project = data.get("platform")
            raw_messages = data.get("messages") or []
        elif isinstance(data, list):
            raw_messages = data
    if not isinstance(raw_messages, list):
        return None

    messages: list[Message] = []
    for raw in raw_messages:
        if not isinstance(raw, dict):
            continue
        msg = _to_message(raw, len(messages))
        if msg is not None:
            messages.append(msg)
    if not messages:
        return None
    return make_session(
        agent=HermesAdapter.agent,
        source_id=path.name,  # filename is unique within the sessions dir
        source_path=str(path),
        fingerprint=file_fingerprint(path),
        messages=messages,
        project=project,
    )


class HermesAdapter(Adapter):
    agent = "hermes"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or config.HERMES_SESSIONS

    def iter_keys(self) -> Iterator[SourceKey]:
        if not self.root.exists():
            return
        for path in self.root.iterdir():
            if path.suffix in (".json", ".jsonl") and path.is_file():
                yield SourceKey(path.name, str(path), file_fingerprint(path))

    def load_one(self, source_path: str, source_id: str) -> Session | None:
        path = Path(source_path)
        return _parse_file(path) if path.exists() else None
