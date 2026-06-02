"""Codex CLI adapter: ``~/.codex/sessions/Y/M/D/rollout-*.jsonl``.

Lines are ``{timestamp, type, payload}`` events. We canonicalize on
``response_item`` payloads of ``type == "message"`` (roles user/assistant) and
pull ``content[].text`` (``input_text``/``output_text``). ``event_msg`` mirrors
those messages, so we ignore it to avoid double-indexing; encrypted reasoning
items carry no plaintext and are skipped.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

from .. import config
from ..models import Message, Session, parse_ts
from .base import Adapter, SourceKey, file_fingerprint, iter_jsonl, make_session


def _read_source_id(path: Path) -> str:
    """Read just enough of the file to get the session id from ``session_meta``.

    Keeps ``iter_keys`` cheap while staying identical to the id ``load_one`` uses.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(5):  # session_meta is the first line in practice
                line = fh.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("type") == "session_meta":
                    pid = (obj.get("payload") or {}).get("id")
                    return pid or path.stem
    except OSError:
        pass
    return path.stem


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") in ("input_text", "output_text"):
            if block.get("text"):
                parts.append(block["text"])
    return "\n".join(parts)


def _parse_file(path: Path) -> Session | None:
    messages: list[Message] = []
    project: str | None = None
    source_id = path.stem
    seq = 0
    for obj in iter_jsonl(path):
        otype = obj.get("type")
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue
        if otype == "session_meta":
            source_id = payload.get("id") or source_id
            project = payload.get("cwd") or project
            continue
        if otype != "response_item" or payload.get("type") != "message":
            continue
        role = payload.get("role")
        if role not in ("user", "assistant"):
            continue
        text = _content_text(payload.get("content")).strip()
        if not text:
            continue
        messages.append(
            Message(role=role, text=text, ts=parse_ts(obj.get("timestamp")), seq=seq)
        )
        seq += 1
    if not messages:
        return None
    return make_session(
        agent=CodexAdapter.agent,
        source_id=source_id,
        source_path=str(path),
        fingerprint=file_fingerprint(path),
        messages=messages,
        project=project,
    )


class CodexAdapter(Adapter):
    agent = "codex"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or config.CODEX_SESSIONS

    def iter_keys(self) -> Iterator[SourceKey]:
        if not self.root.exists():
            return
        for path in self.root.rglob("rollout-*.jsonl"):
            yield SourceKey(_read_source_id(path), str(path), file_fingerprint(path))

    def load_one(self, source_path: str, source_id: str) -> Session | None:
        path = Path(source_path)
        return _parse_file(path) if path.exists() else None
