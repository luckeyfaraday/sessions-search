"""Per-agent adapters that normalize sessions into a uniform record shape."""

from .base import Adapter
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .grok import GrokAdapter
from .hermes import HermesAdapter
from .opencode import OpencodeAdapter

# Registry of all adapters, keyed by their agent name.
ALL_ADAPTERS: list[type[Adapter]] = [
    ClaudeAdapter,
    CodexAdapter,
    OpencodeAdapter,
    HermesAdapter,
    GrokAdapter,
]


def build_adapters() -> list[Adapter]:
    """Instantiate every adapter with its default source location."""
    return [cls() for cls in ALL_ADAPTERS]
