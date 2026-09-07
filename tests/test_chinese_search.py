"""Chinese fragments must match inside messages, including existing indexes."""

from __future__ import annotations

import json

import pytest

from sessions_search import db
from sessions_search.cli import main
from sessions_search.search import search


@pytest.fixture
def message_index(tmp_path):
    conn = db.connect(tmp_path / "index.db")

    def add(source_id, messages, *, agent="codex"):
        cursor = conn.execute(
            "INSERT INTO sessions(agent, source_id, source_path, title, fingerprint) "
            "VALUES (?, ?, ?, ?, ?)",
            (agent, source_id, "fixture.jsonl", "Unrelated title", "fixture"),
        )
        for seq, (text, ts) in enumerate(messages):
            conn.execute(
                "INSERT INTO messages(session_id, seq, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                (cursor.lastrowid, seq, "assistant", ts, text),
            )
        conn.commit()

    yield conn, add
    conn.close()


@pytest.mark.parametrize(("query", "text"), [
    ("历史", "后来我们讨论了历史对话搜索和结果定位的问题"),
    ("历史对话", "后来我们讨论了历史对话搜索和结果定位的问题"),
    ("历史，对话", "后来我们讨论了历史对话搜索和结果定位的问题"),
    ("結果定位", "稍後我們討論了結果定位的問題"),
    ("𠮷野", "这是关于𠮷野家的讨论"),
    ("codex历史", "后来我们讨论了Codex历史搜索"),
])
def test_chinese_fragments_inside_messages(message_index, query, text):
    conn, add = message_index
    add("match", [(text, 100)])
    add("unrelated", [("An unrelated conversation", 200)])
    assert [hit.source_id for hit in search(conn, query)] == ["match"]


def test_chinese_search_includes_substrings_even_when_fts_has_hits(message_index):
    conn, add = message_index
    add("whole-word", [("历史对话", 100)])
    add("substring", [("后来我们讨论了历史对话搜索的问题", 200)])
    assert {hit.source_id for hit in search(conn, "历史对话")} == {
        "whole-word", "substring",
    }


@pytest.mark.parametrize("query", ["settings 历史对话", "历史对话 run"])
def test_mixed_queries_preserve_english_stemming_and_prefixes(message_index, query):
    conn, add = message_index
    add("both", [("The setting is running，后来我们讨论了历史对话搜索", 100)])
    add("chinese-only", [("后来我们讨论了历史对话搜索", 200)])
    add("english-only", [("The setting is running", 300)])
    add("separate-messages", [("The setting is running", 400), ("历史对话", 401)])
    assert [hit.source_id for hit in search(conn, query)] == ["both"]


def test_chinese_terms_are_anded_and_sql_wildcards_are_literal(message_index):
    conn, add = message_index
    add("both", [("处理中文_索引，并检查历史对话搜索", 100)])
    add("wildcard-decoy", [("处理中文X索引，并检查历史对话搜索", 200)])
    add("one-term", [("处理中文_索引", 300)])
    assert [hit.source_id for hit in search(conn, "中文_索引 历史对话")] == ["both"]


def test_chinese_search_filters_by_agent_and_message_date(message_index):
    conn, add = message_index
    for source_id, agent, ts in [
        ("old", "codex", 99), ("start", "codex", 100),
        ("end", "codex", 200), ("new", "codex", 201),
        ("other-agent", "claude", 150), ("undated", "codex", None),
    ]:
        add(source_id, [("后来我们讨论了历史对话搜索", ts)], agent=agent)
    hits = search(conn, "历史对话", agents=["codex"], since=100, until=200)
    assert [hit.source_id for hit in hits] == ["end", "start"]


def test_chinese_search_counts_message_hits_and_respects_limits(message_index):
    conn, add = message_index
    add("twice", [("先查看历史对话", 100), ("再查看历史对话", 300)])
    add("once", [("需要历史对话", 200)])
    hits = search(conn, "历史对话", max_sessions=1)
    assert len(hits) == 1
    assert (hits[0].source_id, hits[0].match_count, hits[0].match_ts) == ("twice", 2, 300)
    assert sum(hit.match_count for hit in search(conn, "历史对话", scan_limit=2)) == 2


def test_chinese_snippet_is_bounded_and_highlights_original_text(message_index):
    conn, add = message_index
    text = "前" * 300 + "历史对话搜索" + "后" * 300
    add("long", [(text, 100)])
    snippet = search(conn, "历史对话", hl_open="<hit>", hl_close="</hit>")[0].snippet
    assert "<hit>历史对话</hit>" in snippet
    assert snippet.startswith("…") and snippet.endswith("…")
    assert len(snippet) < 220


def test_mixed_query_snippet_shows_chinese_hit_even_after_english_match(message_index):
    conn, add = message_index
    add("long", [("setting " + "前" * 300 + "历史对话搜索" + "后" * 300, 100)])
    hit = search(conn, "settings 历史对话")[0]
    assert "\x02历史对话\x03" in hit.snippet


def test_mixed_snippet_highlights_english_stems_and_prefixes(message_index):
    conn, add = message_index
    add("mixed", [("The setting is running，后来讨论了历史对话搜索", 100)])
    snippet = search(conn, "settings 历史对话 run", hl_open="<hit>", hl_close="</hit>")[0].snippet
    for term in ("setting", "running", "历史对话"):
        assert f"<hit>{term}</hit>" in snippet


def test_mixed_snippet_merges_overlapping_fts_and_substring_highlights(message_index):
    conn, add = message_index
    add("overlap", [("Codex历史检索", 100)])
    snippet = search(conn, "历史 co", hl_open="<hit>", hl_close="</hit>")[0].snippet
    assert snippet == "<hit>Codex历史检索</hit>"


def test_mixed_snippet_clips_highlights_at_excerpt_boundaries(message_index):
    conn, add = message_index
    add("long-token", [("Codex" + "前" * 300 + "历史对话" + "后" * 300, 100)])
    snippet = search(conn, "历史对话 co", hl_open="<hit>", hl_close="</hit>")[0].snippet
    assert snippet.startswith("…<hit>") and snippet.endswith("</hit>…")
    assert snippet.count("<hit>") == snippet.count("</hit>") == 1
    assert "历史对话" in snippet and len(snippet) < 200


def test_substring_highlight_uses_the_same_case_rules_as_matching(message_index):
    conn, add = message_index
    # Python's Unicode IGNORECASE equates long s with s; SQLite does not.
    add("case", [("ſ中文" + "前" * 200 + "s中文", 100)])
    snippet = search(conn, "s中文")[0].snippet
    assert "\x02s中文\x03" in snippet
    assert "ſ中文" not in snippet


@pytest.mark.parametrize(("text", "query"), [
    ("before\x00后来讨论了历史对话搜索", "历史对话"),
    ("before\x00后来讨论了Codex历史搜索", "codex历史"),
    ("前" + "中" * 50001 + "后", "中" * 50001),
], ids=["nul-chinese", "nul-mixed", "long-fragment"])
def test_literal_search_handles_nul_text_and_long_fragments(message_index, text, query):
    conn, add = message_index
    add("literal", [(text, 100)])
    assert [hit.source_id for hit in search(conn, query)] == ["literal"]


def test_explicit_fts_syntax_keeps_existing_token_semantics(message_index):
    conn, add = message_index
    add("whole-word", [("历史对话", 100)])
    add("substring", [("后来讨论了历史对话搜索", 200)])
    add("english", [("widget", 300)])
    assert {hit.source_id for hit in search(conn, '"历史对话" OR widget')} == {
        "whole-word", "english",
    }
    assert search(conn, "历史对话 AND") == []


def test_chinese_search_uses_existing_read_only_index(message_index, tmp_path):
    _conn, add = message_index
    add("existing", [("后来讨论了历史对话搜索", 100)])
    with db.connect(tmp_path / "index.db", read_only=True) as ro:
        assert [hit.source_id for hit in search(ro, "历史对话")] == ["existing"]


def test_chinese_search_cli_json(message_index, tmp_path, monkeypatch, capsys):
    _conn, add = message_index
    add("codex-match", [("后来讨论了历史对话搜索", 100)])
    add("claude-match", [("后来讨论了历史对话搜索", 200)], agent="claude")
    monkeypatch.setattr("sessions_search.config.INDEX_DB", tmp_path / "index.db")
    assert main(["search", "历史对话", "--agent", "codex", "--json"]) == 0
    results = json.loads(capsys.readouterr().out)
    assert [hit["source_id"] for hit in results] == ["codex-match"]
    assert "«历史对话»" in results[0]["snippet"]
