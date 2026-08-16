---
name: sessions-search
description: >-
  Find past agent sessions by keyword, phrase, or topic across ALL local agents
  at once (Claude Code, Codex, opencode, Hermes, Grok). Use whenever the user wants to
  locate a previous conversation/session — possibly from a different agent than
  the one running — by what was discussed. Examples: "which session did we set up
  the deploy?", "find where I debugged the rate limit", "what did Codex say about
  the manifold timeout?", "search my past sessions for X". Returns ranked sessions
  with highlighted snippets and can print any full transcript.
---

# Sessions Search

`sessions-search` indexes every local agent session into a SQLite full-text (FTS5)
index and searches it in milliseconds. It covers **Claude Code, Codex, opencode,
Hermes, and Grok**, so you can find a conversation no matter which agent it happened in —
including sessions that did **not** belong to you, the currently running agent.

It searches **conversation text only** (user + assistant messages and reasoning),
not tool output or shell commands.

## When to use this skill

- The user asks to find, recall, or locate a past session/conversation by topic.
- The relevant session may belong to a different agent than the one you are.
- The user references something "we discussed before" but not where/when.

## How to use it

All commands are non-interactive. **Always pass `--json` when searching** so you
can parse the results.

1. **Keep the index current** (incremental, only new/changed sessions — fast):

   ```bash
   sessions-search reindex
   ```

2. **Search:**

   ```bash
   sessions-search search "QUERY" --json
   ```

   Options:
    - `--agent claude|codex|opencode|hermes|grok` (repeatable) — limit to specific agents.
   - `--limit N` — max sessions to return (default 50).

3. **Read a full transcript** of a hit (use the `agent` and `source_id` fields from
   the search result):

   ```bash
   sessions-search show <agent> <source_id>
   ```

4. **Inventory** (per-agent counts, index size, last indexed):

   ```bash
   sessions-search stats
   ```

### Search result fields (`search --json`)

Each result object contains:

| field | meaning |
|-------|---------|
| `agent` | which agent the session belongs to |
| `title` | derived title (first real user message) |
| `project` | cwd / directory / platform |
| `source_id` | pass to `sessions-search show <agent> <source_id>` |
| `source_path` | underlying file (or `db#id` for opencode) |
| `started_at` / `ended_at` / `match_ts` | epoch seconds (UTC) |
| `match_count` | matches found in that session |
| `snippet` | highlighted excerpt (match wrapped in `«…»`) |

### Query syntax

- Plain words are ANDed, with prefix matching on the last token (good for partial words).
- `"double quotes"` — exact phrase.
- `OR`, `NOT`, `*` — FTS5 boolean / prefix operators.

## Recommended workflow

1. Run `sessions-search reindex` (cheap), then `sessions-search search "<topic>" --json`.
2. Summarize the top matches for the user: agent, title, date, and the snippet —
   grouped or sorted by relevance (results are already ranked best-first).
3. If one looks right, run `sessions-search show <agent> <source_id>` to pull the
   full transcript and answer from it. Offer this rather than dumping everything.
4. Narrow with `--agent` if the user names a specific agent.

## Notes

- If `sessions-search` is not on `PATH`, use `python -m sessions_search …` from the
  project directory, or the project's `.venv/bin/sessions-search`.
- The index lives at `~/.local/share/sessions-search/index.db` (derived data, safe to
  delete; `reindex` rebuilds it). `sessions-search reindex --full` forces a full rebuild.
- Source locations: Claude `~/.claude/projects`, Codex `~/.codex/sessions`, opencode
  `~/.local/share/opencode/opencode.db` (read-only), Hermes `~/.hermes/sessions`,
  Grok `~/.grok/sessions`.
