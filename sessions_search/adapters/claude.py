"""Claude Code adapter: ``~/.claude/projects/<enc-cwd>/<uuid>.jsonl``.

Each line is one event. We keep ``user``/``assistant`` messages and, within them,
only ``text`` and ``thinking`` content blocks — tool calls and tool results are
deliberately excluded (conversation text only).
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from .. import config
from ..models import Message, Session, parse_ts
from .base import Adapter, SourceKey, file_fingerprint, iter_jsonl, make_session


def _block_text(content) -> str:
    """Extract conversational text from a message ``content`` field."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text" and block.get("text"):
            parts.append(block["text"])
        elif btype == "thinking" and block.get("thinking"):
            parts.append(block["thinking"])
        # tool_use / tool_result / image blocks are intentionally skipped.
    return "\n".join(parts)


def _parse_file(path: Path) -> Session | None:
    messages: list[Message] = []
    project: str | None = None
    seq = 0
    for obj in iter_jsonl(path):
        if obj.get("type") not in ("user", "assistant"):
            continue
        if project is None and obj.get("cwd"):
            project = obj["cwd"]
        msg = obj.get("message")
        if not isinstance(msg, dict):
            continue
        text = _block_text(msg.get("content")).strip()
        if not text:
            continue
        messages.append(
            Message(
                role=msg.get("role") or obj["type"],
                text=text,
                ts=parse_ts(obj.get("timestamp")),
                seq=seq,
            )
        )
        seq += 1
    if not messages:
        return None
    return make_session(
        agent=ClaudeAdapter.agent,
        source_id=path.stem,  # the session uuid
        source_path=str(path),
        fingerprint=file_fingerprint(path),
        messages=messages,
        project=project,
    )


class ClaudeAdapter(Adapter):
    agent = "claude"

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or config.CLAUDE_PROJECTS

    def iter_keys(self) -> Iterator[SourceKey]:
        if not self.root.exists():
            return
        for path in self.root.glob("*/*.jsonl"):
            yield SourceKey(path.stem, str(path), file_fingerprint(path))

    def load_one(self, source_path: str, source_id: str) -> Session | None:
        path = Path(source_path)
        return _parse_file(path) if path.exists() else None
