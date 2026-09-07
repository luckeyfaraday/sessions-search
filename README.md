# sessions-search

Fast full-text search across **all** your agent session histories — Claude Code,
Codex, opencode, and Hermes — from one place. Type a keyword, phrase, or topic and
instantly see every session, from any agent, that mentions it.

## How it works

A small Python indexer reads each agent's on-disk sessions, normalizes them into a
uniform shape, and stores the **conversation text** (your messages + the assistant's
replies and reasoning — no tool noise) in a local **SQLite FTS5** index. Word searches
use that prebuilt index; Chinese fragments also search the stored message text.
Indexing is decoupled and **incremental**: only new or changed sessions are reparsed.

| Agent | Source |
|-------|--------|
| Claude Code | `~/.claude/projects/*/*.jsonl` |
| Codex | `~/.codex/sessions/**/rollout-*.jsonl` |
| opencode | `~/.local/share/opencode/opencode.db` (read-only; override on Windows if your install stores it elsewhere) |
| Hermes | `~/.hermes/sessions/*.json` and `*.jsonl` |

The index lives at `~/.local/share/sessions-search/index.db` on Linux/macOS and
`%LOCALAPPDATA%\sessions-search\index.db` on Windows (derived data — safe to
delete; it rebuilds).

## Install

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

## Use

```bash
sessions-search                       # incremental reindex, then the live TUI
sessions-search reindex [--full]      # (re)build the index
sessions-search search "manifold"     # headless ranked results
sessions-search search "exact phrase" --agent codex --json
sessions-search show codex <source_id>   # print a full transcript by agent + id
sessions-search stats                 # per-agent counts + index size
```

### Live TUI

Type and results stream in as you go. `↑`/`↓` to move, `Enter` to open a session's
full transcript (query terms highlighted), `Esc`/`q` to go back.

Keys `1`–`4` filter by agent (Claude / Codex / opencode / Hermes). With nothing
selected, all agents are shown; the first press **focuses** that one agent, further
keys add more agents, pressing a key again removes it, and selecting all four returns
to showing everything. The status line shows which agents are active. (While the
search box is focused, digits type into your query — press `Enter`/`Tab` to move to
the results list, then `1`–`4` filter.)

### Query syntax

Plain words are ANDed with prefix matching on the last token (great for as-you-type).
Use `"quotes"` for an exact phrase and `OR` / `NOT` / `*` for FTS5 boolean queries.

For ordinary queries, terms containing Chinese characters match anywhere inside a
message. For example, `历史对话` finds `后来我们讨论了历史对话搜索`, and
`settings 历史对话` requires both terms in the same message. Separate English terms
keep their existing stemming and last-token prefix behavior. Results show a short,
highlighted excerpt around a Chinese match, including English FTS matches within
that excerpt. Han-containing terms are literal substrings with ASCII case folding;
they do not use stemming, accent folding, or traditional/simplified conversion.
Quotes and explicit FTS5 operators still use FTS token semantics; omit them when
searching for a Chinese fragment.

This works with existing indexes without rebuilding or additional dependencies.
Chinese-only queries scan stored message text and show newest matching messages
first, so they can be slower on large histories. Mixed queries use the English
FTS terms to narrow and rank candidates. Agent and date filters apply to both.

## Agent skill

This repo ships a Claude Agent Skill at [`skills/sessions-search/SKILL.md`](skills/sessions-search/SKILL.md)
so an agent can search *your other agents'* sessions on your behalf ("find the session
where we set up the deploy"). Install it by copying or symlinking the skill directory
into your skills folder, e.g.:

```bash
ln -s "$PWD/skills/sessions-search" ~/.claude/skills/sessions-search
```

The skill drives the headless commands: `sessions-search search "<query>" --json`,
then `sessions-search show <agent> <source_id>` for a full transcript.

## Development

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
```

PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```

Each agent has an adapter in `sessions_search/adapters/`; add a new agent by writing
one adapter (`iter_keys()` + `load_one()`) and registering it in `adapters/__init__.py`.

## License

[MIT](LICENSE)
