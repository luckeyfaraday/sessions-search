"""Unit tests for adapters, the incremental indexer, and search."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from sessions_search import db
from sessions_search.adapters.claude import ClaudeAdapter
from sessions_search.adapters.codex import CodexAdapter
from sessions_search.adapters.grok import GrokAdapter
from sessions_search.adapters.hermes import HermesAdapter
from sessions_search.adapters.opencode import OpencodeAdapter
from sessions_search.indexer import reindex
from sessions_search.models import parse_ts
from sessions_search.search import build_match, search


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


@pytest.fixture
def claude_root(tmp_path: Path) -> Path:
    root = tmp_path / "claude"
    write_jsonl(
        root / "proj" / "11111111-1111-1111-1111-111111111111.jsonl",
        [
            {"type": "user", "cwd": "/work/app", "timestamp": "2026-05-01T10:00:00Z",
             "message": {"role": "user", "content": "How do I configure the widget pipeline?"}},
            {"type": "assistant", "timestamp": "2026-05-01T10:00:05Z",
             "message": {"role": "assistant", "content": [
                 {"type": "thinking", "thinking": "considering the pipeline options"},
                 {"type": "text", "text": "Use the manifold adapter."},
                 {"type": "tool_use", "name": "bash", "input": {"cmd": "ls"}},
             ]}},
            {"type": "user", "timestamp": "2026-05-01T10:00:06Z",
             "message": {"role": "user", "content": [
                 {"type": "tool_result", "content": "secret_tool_output_token"},
             ]}},
        ],
    )
    return root


@pytest.fixture
def codex_root(tmp_path: Path) -> Path:
    root = tmp_path / "codex"
    write_jsonl(
        root / "2026" / "05" / "01" / "rollout-2026-05-01T09-00-00-abc.jsonl",
        [
            {"timestamp": "2026-05-01T09:00:00Z", "type": "session_meta",
             "payload": {"id": "codex-sess-1", "cwd": "/work/api"}},
            {"timestamp": "2026-05-01T09:00:01Z", "type": "response_item",
             "payload": {"type": "message", "role": "developer",
                         "content": [{"type": "input_text", "text": "boilerplate permissions"}]}},
            {"timestamp": "2026-05-01T09:00:02Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "Investigate the manifold timeout"}]}},
            {"timestamp": "2026-05-01T09:00:03Z", "type": "event_msg",
             "payload": {"type": "agent_message", "message": "DUPLICATE should be ignored"}},
            {"timestamp": "2026-05-01T09:00:04Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant",
                         "content": [{"type": "output_text", "text": "The timeout is in config.toml"}]}},
            {"timestamp": "2026-05-01T09:00:05Z", "type": "response_item",
             "payload": {"type": "reasoning", "encrypted_content": "gAAAA..."}},
        ],
    )
    return root


@pytest.fixture
def hermes_root(tmp_path: Path) -> Path:
    root = tmp_path / "hermes"
    root.mkdir(parents=True)
    (root / "session_a.json").write_text(json.dumps({
        "session_id": "a", "platform": "telegram",
        "messages": [
            {"role": "user", "content": "Research the manifold market", "timestamp": "2026-05-02T12:00:00"},
            {"role": "assistant", "content": "Here are the findings.",
             "reasoning": "let me think about manifolds", "timestamp": "2026-05-02T12:00:10"},
            {"role": "tool", "content": "tool_noise_should_skip", "timestamp": "2026-05-02T12:00:11"},
        ],
    }), encoding="utf-8")
    write_jsonl(root / "session_b.jsonl", [
        {"role": "user", "content": "ping about widgets", "timestamp": "2026-05-03T08:00:00"},
        {"role": "assistant", "content": "pong", "timestamp": "2026-05-03T08:00:01"},
    ])
    return root


@pytest.fixture
def grok_root(tmp_path: Path) -> Path:
    root = tmp_path / "grok"
    sess = root / "%2Fwork%2Fapp" / "019f7fa1-489d-7e93-8cd0-1a10feef0724"
    write_jsonl(
        sess / "chat_history.jsonl",
        [
            {"type": "system", "content": "system_noise_should_skip"},
            {"type": "user", "content": [{"type": "text", "text": "Fix the manifold widget"}]},
            {"type": "reasoning",
             "summary": [{"type": "summary_text", "text": "thinking about the widget"}]},
            {"type": "assistant", "content": "Fixed it in widget.py",
             "tool_calls": [{"id": "c1", "name": "bash", "arguments": "{}"}]},
            {"type": "tool_result", "tool_call_id": "c1", "content": "tool_noise_should_skip"},
        ],
    )
    (sess / "summary.json").write_text(json.dumps({
        "info": {"id": "019f7fa1-489d-7e93-8cd0-1a10feef0724", "cwd": "/work/app"},
        "generated_title": "Manifold widget fix",
        "created_at": "2026-05-04T09:00:00Z",
        "updated_at": "2026-05-04T09:30:00Z",
    }), encoding="utf-8")
    return root


@pytest.fixture
def opencode_db(tmp_path: Path) -> Path:
    path = tmp_path / "opencode.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE session(id TEXT PRIMARY KEY, title TEXT, directory TEXT,
                             time_created INTEGER, time_updated INTEGER);
        CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, data TEXT, time_created INTEGER);
        CREATE TABLE part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, data TEXT, time_created INTEGER);
        """
    )
    conn.execute("INSERT INTO session VALUES('ses1','Pipeline chat','/work/x',1775481917000,1775481920000)")
    conn.execute("INSERT INTO message VALUES('m1','ses1',?,1775481917100)", (json.dumps({"role": "user"}),))
    conn.execute("INSERT INTO message VALUES('m2','ses1',?,1775481917200)", (json.dumps({"role": "assistant"}),))
    conn.execute("INSERT INTO part VALUES('p1','m1','ses1',?,1)", (json.dumps({"type": "text", "text": "explain the manifold"}),))
    conn.execute("INSERT INTO part VALUES('p2','m2','ses1',?,2)", (json.dumps({"type": "reasoning", "text": "thinking about it"}),))
    conn.execute("INSERT INTO part VALUES('p3','m2','ses1',?,3)", (json.dumps({"type": "text", "text": "Done."}),))
    conn.execute("INSERT INTO part VALUES('p4','m2','ses1',?,4)", (json.dumps({"type": "tool", "text": "tool_noise_should_skip"}),))
    conn.commit()
    conn.close()
    return path


# --------------------------------------------------------------------------- #
# adapter tests
# --------------------------------------------------------------------------- #
def test_claude_adapter_extracts_conversation_only(claude_root):
    sessions = list(ClaudeAdapter(claude_root).iter_sessions())
    assert len(sessions) == 1
    s = sessions[0]
    assert s.meta.agent == "claude"
    assert s.meta.project == "/work/app"
    assert s.meta.title.startswith("How do I configure")
    texts = "\n".join(m.text for m in s.messages)
    assert "manifold adapter" in texts
    assert "considering the pipeline" in texts  # thinking kept
    assert "secret_tool_output_token" not in texts  # tool_result dropped
    assert all(m.role in ("user", "assistant") for m in s.messages)


def test_codex_adapter_dedups_and_skips_boilerplate(codex_root):
    sessions = list(CodexAdapter(codex_root).iter_sessions())
    assert len(sessions) == 1
    s = sessions[0]
    assert s.meta.source_id == "codex-sess-1"
    assert s.meta.project == "/work/api"
    texts = [m.text for m in s.messages]
    assert "Investigate the manifold timeout" in texts
    assert "The timeout is in config.toml" in texts
    assert "DUPLICATE should be ignored" not in texts  # event_msg ignored
    # developer-role boilerplate is excluded
    assert all("permissions" not in t for t in texts)


def test_hermes_adapter_both_shapes(hermes_root):
    sessions = {s.meta.source_id: s for s in HermesAdapter(hermes_root).iter_sessions()}
    assert set(sessions) == {"session_a.json", "session_b.jsonl"}
    a = sessions["session_a.json"]
    assert a.meta.project == "telegram"
    texts = "\n".join(m.text for m in a.messages)
    assert "Research the manifold market" in texts
    assert "let me think about manifolds" in texts  # assistant reasoning merged in
    assert "tool_noise_should_skip" not in texts


def test_grok_adapter_reads_chat_history(grok_root):
    sessions = list(GrokAdapter(grok_root).iter_sessions())
    assert len(sessions) == 1
    s = sessions[0]
    assert s.meta.agent == "grok"
    assert s.meta.source_id == "019f7fa1-489d-7e93-8cd0-1a10feef0724"
    assert s.meta.project == "/work/app"  # from summary.json, not the encoded dir
    assert s.meta.title == "Manifold widget fix"
    assert s.meta.started_at == parse_ts("2026-05-04T09:00:00Z")
    assert s.meta.ended_at == parse_ts("2026-05-04T09:30:00Z")
    texts = "\n".join(m.text for m in s.messages)
    assert "Fix the manifold widget" in texts
    assert "thinking about the widget" in texts  # reasoning merged into assistant turn
    assert "Fixed it in widget.py" in texts
    assert "system_noise_should_skip" not in texts
    assert "tool_noise_should_skip" not in texts
    assert all(m.role in ("user", "assistant") for m in s.messages)


def test_grok_adapter_without_summary_json(grok_root):
    sess = next(grok_root.glob("*/*"))
    (sess / "summary.json").unlink()
    s = next(iter(GrokAdapter(grok_root).iter_sessions()))
    assert s.meta.project == "/work/app"  # falls back to decoding the dir name
    assert s.meta.title.startswith("Fix the manifold widget")  # first user message
    assert s.meta.started_at is None


def test_opencode_adapter_reads_db(opencode_db):
    sessions = list(OpencodeAdapter(opencode_db).iter_sessions())
    assert len(sessions) == 1
    s = sessions[0]
    assert s.meta.title == "Pipeline chat"
    texts = "\n".join(m.text for m in s.messages)
    assert "explain the manifold" in texts
    assert "thinking about it" in texts  # reasoning kept
    assert "tool_noise_should_skip" not in texts  # tool part skipped


# --------------------------------------------------------------------------- #
# indexer + search tests
# --------------------------------------------------------------------------- #
@pytest.fixture
def indexed(tmp_path, claude_root, codex_root, hermes_root, opencode_db, grok_root):
    conn = db.connect(tmp_path / "index.db")
    adapters = [
        ClaudeAdapter(claude_root),
        CodexAdapter(codex_root),
        HermesAdapter(hermes_root),
        OpencodeAdapter(opencode_db),
        GrokAdapter(grok_root),
    ]
    stats = reindex(conn, adapters)
    return conn, adapters, stats


def test_search_finds_across_agents(indexed):
    conn, _adapters, _stats = indexed
    hits = search(conn, "manifold")
    agents = {h.agent for h in hits}
    # "manifold" appears in every agent's fixture
    assert agents == {"claude", "codex", "hermes", "opencode", "grok"}


def test_search_agent_filter(indexed):
    conn, _a, _s = indexed
    hits = search(conn, "manifold", agents=["codex"])
    assert hits and all(h.agent == "codex" for h in hits)


def test_search_phrase(indexed):
    conn, _a, _s = indexed
    assert search(conn, '"manifold timeout"')  # exact phrase present in codex
    assert not search(conn, '"timeout manifold"')  # reversed phrase absent


def test_search_snippet_highlights(indexed):
    conn, _a, _s = indexed
    hit = search(conn, "manifold", agents=["hermes"])[0]
    assert "\x02" in hit.snippet and "\x03" in hit.snippet  # highlight sentinels


def test_incremental_reindex_skips_unchanged(indexed, claude_root):
    conn, adapters, first = indexed
    assert first["claude"].added == 1
    second = reindex(conn, adapters)
    assert second["claude"].skipped == 1
    assert second["claude"].changed == 0

    # touch the claude file -> it should be re-indexed, not skipped
    f = next((claude_root).glob("*/*.jsonl"))
    f.write_text(f.read_text() + "\n", encoding="utf-8")
    third = reindex(conn, adapters)
    assert third["claude"].updated == 1


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def test_build_match():
    assert build_match("hello world") == '"hello" "world"*'
    assert build_match('"exact phrase"') == '"exact phrase"'
    assert build_match("foo OR bar") == "foo OR bar"
    assert build_match("   ") is None


def test_parse_ts():
    from datetime import datetime, timezone
    expected = int(datetime(2026, 5, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp())
    assert parse_ts("2026-05-01T10:00:00Z") == expected
    assert parse_ts("2026-05-01T10:00:00+00:00") == expected
    assert parse_ts(1775481917000) == 1775481917  # ms -> s
    assert parse_ts(None) is None
    assert parse_ts("not a date") is None


def test_read_only_index_connection_accepts_platform_paths(tmp_path):
    path = tmp_path / "index.db"
    conn = db.connect(path)
    conn.close()

    ro = db.connect(path, read_only=True)
    try:
        assert db.get_meta(ro, "schema_version") is not None
    finally:
        ro.close()
