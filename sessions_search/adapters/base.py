"""Adapter base class plus helpers shared across the file-based adapters."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ..models import Message, Session

# A user message starting with one of these is injected boilerplate (system
# instructions, permission preambles, local-command wrappers) rather than
# something the human actually typed, so it makes a poor session title.
_BOILERPLATE_PREFIXES = (
    "<local-command",
    "<command-",
    "<permissions",
    "<user_instructions",
    "<system-reminder",
    "<environment_context",
    "# AGENTS.md",
    "# Athena Task Workspace",
    "Caveat:",
)


@dataclass(slots=True)
class SourceKey:
    """Cheap identity + change-detector for a session, without parsing it."""

    source_id: str
    source_path: str
    fingerprint: str


class Adapter:
    """Base class: turn one agent's on-disk format into ``Session`` objects.

    ``iter_keys()`` must be cheap (a stat / one query) so the indexer can decide
    what changed before paying to parse it; ``load_one()`` does the full parse.
    """

    agent: str = ""

    def iter_keys(self) -> Iterator[SourceKey]:
        """Yield a lightweight key (id, path, fingerprint) for every session."""
        raise NotImplementedError

    def load_one(self, source_path: str, source_id: str) -> Session | None:
        """Fully parse a single session (transcript view + indexing changed ones)."""
        raise NotImplementedError

    def iter_sessions(self) -> Iterator[Session]:
        """Convenience: parse every session (full reindex / tests)."""
        for key in self.iter_keys():
            session = self.load_one(key.source_path, key.source_id)
            if session is not None:
                yield session


def file_fingerprint(path: Path) -> str:
    """Cheap change-detector for a file: mtime (ns) + size."""
    st = path.stat()
    return f"{st.st_mtime_ns}:{st.st_size}"


def first_user_title(messages: list[Message], limit: int = 90) -> str | None:
    """Derive a human-friendly title from the first real user message."""
    fallback: str | None = None
    for m in messages:
        if m.role != "user" or not m.text.strip():
            continue
        text = " ".join(m.text.split())
        if fallback is None:
            fallback = text[:limit]
        if not text.startswith(_BOILERPLATE_PREFIXES):
            return text[:limit]
    return fallback


def make_session(
    *,
    agent: str,
    source_id: str,
    source_path: str,
    fingerprint: str,
    messages: list[Message],
    project: str | None = None,
    title: str | None = None,
) -> Session:
    """Assemble a Session, filling in title/time range from the messages."""
    from ..models import SessionMeta  # local import keeps base import-light

    times = [m.ts for m in messages if m.ts is not None]
    meta = SessionMeta(
        agent=agent,
        source_id=source_id,
        source_path=source_path,
        fingerprint=fingerprint,
        project=project,
        title=title or first_user_title(messages),
        started_at=min(times) if times else None,
        ended_at=max(times) if times else None,
    )
    return Session(meta=meta, messages=messages)


def iter_jsonl(path: Path) -> Iterator[dict]:
    """Yield each JSON object from a JSONL file, skipping blank/garbled lines."""
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield obj


def iter_files(root: Path, suffixes: tuple[str, ...]) -> Iterator[Path]:
    """Recursively yield files under ``root`` with one of the given suffixes."""
    if not root.exists():
        return
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            if name.endswith(suffixes):
                yield Path(dirpath) / name
