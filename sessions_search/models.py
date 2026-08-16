"""Normalized records shared by every adapter, plus timestamp helpers.

The whole point of the project is that five very different on-disk formats all
collapse into these two dataclasses, so the indexer and search layer never need
to know which agent a record came from.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass(slots=True)
class Message:
    """One searchable conversation turn (user or assistant)."""

    role: str
    text: str
    ts: int | None = None  # epoch seconds
    seq: int = 0


@dataclass(slots=True)
class SessionMeta:
    """Everything we know about a session apart from its messages."""

    agent: str  # claude | codex | opencode | hermes | grok
    source_id: str  # the agent's own id for the session (unique within the agent)
    source_path: str  # file path, or "<db>#<id>" for db-backed sources
    fingerprint: str  # changes iff the source changed (mtime:size, or time_updated)
    project: str | None = None  # cwd / directory / platform
    title: str | None = None
    started_at: int | None = None
    ended_at: int | None = None


@dataclass(slots=True)
class Session:
    """A session and its messages, as produced by an adapter."""

    meta: SessionMeta
    messages: list[Message] = field(default_factory=list)


def parse_ts(value) -> int | None:
    """Best-effort conversion of an agent timestamp to epoch seconds.

    Handles ISO-8601 strings (with or without trailing ``Z`` / timezone) and
    numeric epochs in either seconds or milliseconds. Returns ``None`` when the
    value is missing or unparseable rather than raising.
    """
    if value is None:
        return None
    # Numeric epoch (opencode stores milliseconds, sometimes as a string).
    if isinstance(value, (int, float)):
        return _from_epoch(float(value))
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if s.isdigit():
            return _from_epoch(float(s))
        try:
            iso = s.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            return None
    return None


def _from_epoch(n: float) -> int:
    # Anything past ~year 2286 in seconds is really milliseconds.
    if n > 1e12:
        n /= 1000.0
    return int(n)
