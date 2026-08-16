"""Command-line entry point.

    sessions-search                 incremental reindex, then launch the live TUI
    sessions-search reindex [--full]
    sessions-search search "<q>" [--agent ...] [--json] [--limit N]
    sessions-search stats
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

from . import config, db
from .adapters import build_adapters
from .indexer import reindex
from .search import HL_CLOSE, HL_OPEN, index_stats, search

AGENTS = ["claude", "codex", "opencode", "hermes", "grok"]


# --------------------------------------------------------------------------- #
# small presentation helpers
# --------------------------------------------------------------------------- #
def _iso(epoch: int | None) -> str:
    if not epoch:
        return "—"
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _hl_for_terminal(text: str, use_color: bool) -> str:
    if use_color:
        return text.replace(HL_OPEN, "\033[1;33m").replace(HL_CLOSE, "\033[0m")
    return text.replace(HL_OPEN, "").replace(HL_CLOSE, "")


class _Progress:
    """Throttled one-line progress reporter for reindexing."""

    def __init__(self) -> None:
        self._last = 0.0
        self.enabled = sys.stderr.isatty()

    def __call__(self, agent: str, n: int) -> None:
        if not self.enabled:
            return
        now = time.time()
        if now - self._last < 0.1:
            return
        self._last = now
        sys.stderr.write(f"\r  indexing {agent}: {n} sessions…   ")
        sys.stderr.flush()

    def done(self) -> None:
        if self.enabled:
            sys.stderr.write("\r" + " " * 50 + "\r")
            sys.stderr.flush()


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
def cmd_reindex(args: argparse.Namespace) -> int:
    conn = db.connect()
    progress = _Progress()
    t0 = time.time()
    results = reindex(conn, full=args.full, progress=progress)
    progress.done()
    elapsed = time.time() - t0
    total_changed = sum(r.changed for r in results.values())
    for agent in AGENTS:
        r = results.get(agent)
        if r is None:
            continue
        print(
            f"  {agent:9} added {r.added:5}  updated {r.updated:5}  "
            f"skipped {r.skipped:5}  removed {r.removed:4}"
        )
    print(f"Indexed {total_changed} changed session(s) in {elapsed:.1f}s.")
    conn.close()
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    conn = db.connect(read_only=True)
    t0 = time.time()
    hits = search(conn, args.query, agents=args.agent or None, max_sessions=args.limit)
    elapsed_ms = (time.time() - t0) * 1000
    conn.close()

    if args.json:
        out = [
            {
                "agent": h.agent,
                "title": h.title,
                "project": h.project,
                "source_path": h.source_path,
                "source_id": h.source_id,
                "started_at": h.started_at,
                "ended_at": h.ended_at,
                "match_ts": h.match_ts,
                "match_count": h.match_count,
                "snippet": h.snippet.replace(HL_OPEN, "«").replace(HL_CLOSE, "»"),
            }
            for h in hits
        ]
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    use_color = sys.stdout.isatty()
    if not hits:
        print(f"No matches for {args.query!r}.")
        return 0
    for i, h in enumerate(hits, 1):
        title = h.title or "(untitled)"
        header = f"{i:>3}. [{h.agent}] {title}"
        if use_color:
            header = f"\033[1m{header}\033[0m"
        meta = f"     {h.project or '—'} · {_iso(h.match_ts or h.started_at)} · {h.match_count} match(es)"
        snippet = "     " + _hl_for_terminal(" ".join(h.snippet.split()), use_color)
        print(header)
        print(meta)
        print(snippet)
    print(f"\n{len(hits)} session(s) in {elapsed_ms:.0f} ms.")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    """Print a full session transcript, identified by agent + source id."""
    conn = db.connect(read_only=True)
    row = conn.execute(
        "SELECT source_path, title, project FROM sessions WHERE agent = ? AND source_id = ?",
        (args.agent, args.source_id),
    ).fetchone()
    conn.close()
    if row is None:
        print(f"No indexed {args.agent} session with id {args.source_id!r}.", file=sys.stderr)
        return 1

    adapter = {a.agent: a for a in build_adapters()}[args.agent]
    session = adapter.load_one(row["source_path"], args.source_id)
    if session is None:
        print(f"Could not load session from {row['source_path']}.", file=sys.stderr)
        return 1

    print(f"=== [{args.agent}] {row['title'] or args.source_id} ===")
    print(f"{row['project'] or '—'} · {row['source_path']}\n")
    for m in session.messages:
        print(f"[{(m.role or '?').upper()} {_iso(m.ts)}]")
        print(m.text)
        print()
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    conn = db.connect(read_only=True)
    stats = index_stats(conn)
    last = db.get_meta(conn, "last_indexed")
    conn.close()

    total_sessions = sum(v["sessions"] for v in stats.values())
    total_messages = sum(v["messages"] for v in stats.values())
    print("Indexed sessions by agent:")
    for agent in AGENTS:
        v = stats.get(agent, {"sessions": 0, "messages": 0})
        print(f"  {agent:9} {v['sessions']:6} sessions  {v['messages']:8} messages")
    print(f"  {'total':9} {total_sessions:6} sessions  {total_messages:8} messages")

    size = 0
    for suffix in ("", "-wal", "-shm"):
        p = config.INDEX_DB.with_name(config.INDEX_DB.name + suffix)
        if p.exists():
            size += p.stat().st_size
    print(f"\nIndex: {config.INDEX_DB}  ({size / 1e6:.1f} MB)")
    if last:
        print(f"Last indexed: {_iso(int(last))} UTC")
    return 0


def cmd_tui(args: argparse.Namespace) -> int:
    # Keep the index fresh on launch (only deltas — fast), then hand off to the TUI.
    conn = db.connect()
    progress = _Progress()
    reindex(conn, progress=progress)
    progress.done()
    conn.close()
    from .tui import run_tui

    run_tui(agents=args.agent or None)
    return 0


# --------------------------------------------------------------------------- #
# argument parsing
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sessions-search",
        description="Search keywords across all your agent sessions.",
    )
    parser.add_argument(
        "--agent", action="append", choices=AGENTS,
        help="limit to an agent (repeatable); applies to the default TUI too",
    )
    sub = parser.add_subparsers(dest="command")

    p_reindex = sub.add_parser("reindex", help="(re)build the search index")
    p_reindex.add_argument("--full", action="store_true", help="reparse everything, ignoring fingerprints")
    p_reindex.set_defaults(func=cmd_reindex)

    p_search = sub.add_parser("search", help="headless search (prints ranked sessions)")
    p_search.add_argument("query")
    p_search.add_argument("--agent", action="append", choices=AGENTS, help="limit to an agent (repeatable)")
    p_search.add_argument("--limit", type=int, default=50, help="max sessions to return")
    p_search.add_argument("--json", action="store_true", help="machine-readable output")
    p_search.set_defaults(func=cmd_search)

    p_show = sub.add_parser("show", help="print a full session transcript (agent + source id)")
    p_show.add_argument("agent", choices=AGENTS)
    p_show.add_argument("source_id", help="the source_id from a `search --json` result")
    p_show.set_defaults(func=cmd_show)

    p_stats = sub.add_parser("stats", help="show index statistics")
    p_stats.set_defaults(func=cmd_stats)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    try:
        if func is None:  # no subcommand → reindex + launch TUI
            return cmd_tui(args)
        return func(args)
    except BrokenPipeError:
        # A downstream reader closed the pipe (e.g. `… | head`). Exit cleanly,
        # redirecting stdout to devnull so the interpreter's final flush is quiet.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())
