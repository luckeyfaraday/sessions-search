"""Locations of agent session data and of our own index.

Every path can be overridden with an environment variable so tests (and unusual
setups) can point the adapters at fixtures instead of the real home directory.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HOME = Path.home()


def _path(env: str, default: Path) -> Path:
    value = os.environ.get(env)
    return Path(value).expanduser() if value else default


def _data_home() -> Path:
    if sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            return Path(local_appdata)
    return Path(os.environ.get("XDG_DATA_HOME", HOME / ".local" / "share"))


# Where we keep the derived search index (safe to delete; rebuilt by reindex).
DATA_DIR = _path("SESSIONS_SEARCH_DATA_DIR", _data_home() / "sessions-search")
INDEX_DB = DATA_DIR / "index.db"

# Source locations for each agent.
CLAUDE_PROJECTS = _path("SESSIONS_SEARCH_CLAUDE_DIR", HOME / ".claude" / "projects")
CODEX_SESSIONS = _path("SESSIONS_SEARCH_CODEX_DIR", HOME / ".codex" / "sessions")
OPENCODE_DB = _path("SESSIONS_SEARCH_OPENCODE_DB", HOME / ".local" / "share" / "opencode" / "opencode.db")
HERMES_SESSIONS = _path("SESSIONS_SEARCH_HERMES_DIR", HOME / ".hermes" / "sessions")
GROK_SESSIONS = _path("SESSIONS_SEARCH_GROK_DIR", HOME / ".grok" / "sessions")
