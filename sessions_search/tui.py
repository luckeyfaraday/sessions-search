"""Live terminal UI: type and matching sessions stream in; Enter opens a transcript.

Search runs against the prebuilt FTS5 index on every keystroke (single-digit ms),
so results feel instant. Selecting a session re-parses just that one session via
its adapter to show the full transcript with the query terms highlighted.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, ListItem, ListView, Static

from . import db
from .adapters import build_adapters
from .models import Session
from .search import HL_CLOSE, HL_OPEN, search

ALL_AGENTS = ["claude", "codex", "opencode", "hermes", "grok"]
_WORD = re.compile(r"\w+", re.UNICODE)


def _iso(epoch: int | None) -> str:
    if not epoch:
        return "—"
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _styled_snippet(snip: str) -> Text:
    """Turn an FTS snippet (highlight sentinels around matches) into styled Text."""
    text = Text()
    idx = 0
    while idx < len(snip):
        start = snip.find(HL_OPEN, idx)
        if start == -1:
            text.append(snip[idx:])
            break
        text.append(snip[idx:start])
        end = snip.find(HL_CLOSE, start + 1)
        if end == -1:
            text.append(snip[start + 1:])
            break
        text.append(snip[start + 1:end], style="reverse")
        idx = end + 1
    return text


class SessionItem(ListItem):
    """One result row carrying its Hit so selection can open the transcript."""

    def __init__(self, hit) -> None:
        self.hit = hit
        when = _iso(hit.match_ts or hit.started_at)
        body = Text()
        body.append((hit.title or "(untitled)") + "\n", style="bold")
        body.append(hit.agent, style="cyan")
        body.append(f" · {hit.project or '—'} · {when} · {hit.match_count} match(es)\n", style="dim")
        body.append_text(_styled_snippet(hit.snippet))
        super().__init__(Static(body))


class TranscriptScreen(Screen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("q", "app.pop_screen", "Back"),
    ]

    def __init__(self, content: Text, title: str) -> None:
        super().__init__()
        self._content = content
        self._title = title

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll():
            yield Static(self._content)
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = self._title


class SearchApp(App):
    CSS = """
    Input { dock: top; }
    #status { height: 1; padding: 0 1; color: $text-muted; }
    ListView { height: 1fr; }
    SessionItem { height: auto; padding: 0 1; border-bottom: solid $panel; }
    """

    # Digit keys filter by agent. While the search Input is focused it consumes
    # printable keys (so "1" types into your query, e.g. "gpt-4"); the filters
    # fire once the results list is focused (press Enter or ↓ from the box).
    BINDINGS = [
        Binding("ctrl+c", "quit", "Quit"),
        Binding("1", "toggle_agent('claude')", "claude"),
        Binding("2", "toggle_agent('codex')", "codex"),
        Binding("3", "toggle_agent('opencode')", "opencode"),
        Binding("4", "toggle_agent('hermes')", "hermes"),
        Binding("5", "toggle_agent('grok')", "grok"),
    ]

    def __init__(self, agents: list[str] | None = None) -> None:
        super().__init__()
        # Selected agents to filter to. An EMPTY set means "all agents" (no
        # filter); 1-5 toggle membership, so the first press focuses one agent.
        self.selected: set[str] = set(agents) if agents else set()
        self.adapters = {a.agent: a for a in build_adapters()}
        self.last_query = ""
        self.conn = None

    def compose(self) -> ComposeResult:
        yield Header()
        yield Input(placeholder="Search all sessions…  (Enter/Tab → results, then 1-5 focus an agent)", id="q")
        yield Static("", id="status")
        yield ListView(id="results")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "sessions-search"
        self.conn = db.connect(read_only=True)
        self.query_one("#q", Input).focus()
        self._set_status(0, 0.0)

    # -- search --------------------------------------------------------------
    def _agents_filter(self) -> list[str] | None:
        return sorted(self.selected) or None  # empty selection == all agents

    async def on_input_changed(self, event: Input.Changed) -> None:
        self.last_query = event.value
        await self._run_search()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.query_one("#results", ListView).focus()

    async def _run_search(self) -> None:
        results = self.query_one("#results", ListView)
        await results.clear()
        q = self.last_query.strip()
        if not q:
            self._set_status(0, 0.0)
            return
        t0 = time.perf_counter()
        hits = search(self.conn, q, agents=self._agents_filter(), max_sessions=60)
        dt = (time.perf_counter() - t0) * 1000
        for hit in hits:
            await results.append(SessionItem(hit))
        self._set_status(len(hits), dt)

    def _set_status(self, n: int, ms: float) -> None:
        # When nothing is explicitly selected every agent is effectively shown.
        effective = self.selected or set(ALL_AGENTS)
        status = Text()
        status.append(f"{n} session(s) · {ms:.0f} ms   ", style="dim")
        for key, agent in zip(("1", "2", "3", "4", "5"), ALL_AGENTS):
            on = agent in effective
            status.append(f"{key}:", style="dim")
            status.append(f"{'●' if on else '○'}{agent}  ", style="bold cyan" if on else "dim")
        self.query_one("#status", Static).update(status)

    # -- actions -------------------------------------------------------------
    async def action_toggle_agent(self, agent: str) -> None:
        # Toggle membership; first press from "all" focuses a single agent.
        if agent in self.selected:
            self.selected.discard(agent)
        else:
            self.selected.add(agent)
        if self.selected == set(ALL_AGENTS):  # selecting all == no filter
            self.selected.clear()
        await self._run_search()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        hit = getattr(event.item, "hit", None)
        if hit is None:
            return
        adapter = self.adapters.get(hit.agent)
        session = adapter.load_one(hit.source_path, hit.source_id) if adapter else None
        if session is None:
            content = Text("Could not load this transcript.", style="red")
        else:
            content = self._render_transcript(session)
        title = f"{hit.agent} · {hit.title or hit.source_id}"
        self.push_screen(TranscriptScreen(content, title))

    def _render_transcript(self, session: Session) -> Text:
        content = Text()
        for m in session.messages:
            style = "bold green" if m.role == "user" else "bold magenta"
            content.append(f"{m.role.upper()} ", style=style)
            content.append(f"{_iso(m.ts)}\n", style="dim")
            content.append(m.text + "\n\n")
        if not content:
            return Text("(empty session)", style="dim")
        terms = _WORD.findall(self.last_query.lower())
        if terms:
            pattern = "(?i)(" + "|".join(re.escape(t) for t in terms) + ")"
            content.highlight_regex(pattern, "reverse")
        return content


def run_tui(agents: list[str] | None = None) -> None:
    SearchApp(agents=agents).run()
