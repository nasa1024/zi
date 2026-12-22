"""Regression tests for tokenizer term caching and hoisted FTS rebuild context."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import novelforge.db.connection as conn_mod
import novelforge.tokenizer as tok_mod
from novelforge.db.connection import (
    index_draft_fts,
    init_db,
    init_db_from_conn,
    rebuild_drafts_fts,
    rebuild_facts_fts,
    set_meta,
)
from novelforge.db.l0 import atomic_write_l0


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return init_db_from_conn(conn)


@pytest.fixture
def isolated_tokenizer_state(monkeypatch):
    """Isolate process-global tokenizer caches for deterministic assertions."""
    zh_terms: set[str] = set()
    by_lang: dict[str, set[str]] = {"zh-CN": zh_terms}
    monkeypatch.setattr(tok_mod, "_USER_TERMS", zh_terms)
    monkeypatch.setattr(tok_mod, "_USER_TERMS_BY_LANGUAGE", by_lang)
    monkeypatch.setattr(tok_mod, "_USER_TERMS_SNAPSHOT_BY_LANGUAGE", {})
    monkeypatch.setattr(tok_mod, "_REGISTERED_JIEBA_TERMS", set())
    monkeypatch.setattr(tok_mod, "_REGISTERED_JIEBA_SNAPSHOTS", tok_mod.OrderedDict())
    tok_mod._normalize_terms_cached.cache_clear()
    tok_mod._get_fallback_matcher.cache_clear()
    yield
    tok_mod._normalize_terms_cached.cache_clear()
    tok_mod._get_fallback_matcher.cache_clear()


def test_cut_and_tokenize_register_each_jieba_term_at_most_once(
    isolated_tokenizer_state,
    monkeypatch,
):
    if not tok_mod._HAS_JIEBA:
        pytest.skip("jieba is not installed")

    added: list[str] = []
    orig_add_word = tok_mod.jieba.add_word

    def spy_add_word(word, *args, **kwargs):
        added.append(word)
        return orig_add_word(word, *args, **kwargs)

    monkeypatch.setattr(tok_mod.jieba, "add_word", spy_add_word)

    terms = ("青莲剑宗", "太虚秘境", "筑基圆满")
    first = tok_mod.cut("林枫在青莲剑宗进入太虚秘境突破筑基圆满。", "zh-CN", user_terms=terms)
    second = tok_mod.cut("太虚秘境中青莲剑宗弟子云集。", "zh-CN", user_terms=terms)
    third = tok_mod.tokenize("筑基圆满后离开青莲剑宗。", "zh-CN", user_terms=terms)

    assert sorted(added) == sorted(terms)
    assert len(added) == 3
    assert "青莲剑宗" in first
    assert "太虚秘境" in second
    assert "筑基圆满" in third

    # Adding one new term alongside existing terms should only register the new term.
    extended = (*terms, "玄天圣殿")
    tok_mod.cut("玄天圣殿开启。", "zh-CN", user_terms=extended)
    assert added.count("玄天圣殿") == 1
    assert len(added) == 4


def test_add_user_terms_deduplicates_jieba_registration_and_updates_fallback(
    isolated_tokenizer_state,
    monkeypatch,
):
    if tok_mod._HAS_JIEBA:
        added: list[str] = []
        orig_add_word = tok_mod.jieba.add_word

        def spy_add_word(word, *args, **kwargs):
            added.append(word)
            return orig_add_word(word, *args, **kwargs)

        monkeypatch.setattr(tok_mod.jieba, "add_word", spy_add_word)

        tok_mod.add_user_terms(["星辰古殿", "九霄雷诀"], "zh-CN")
        tok_mod.add_user_terms(["星辰古殿", "九霄雷诀", "天元灵珠"], "zh-CN")
        tok_mod.cut("星辰古殿藏着九霄雷诀与天元灵珠。", "zh-CN")

        assert sorted(added) == ["九霄雷诀", "天元灵珠", "星辰古殿"]

    # Fallback mode with user_terms=None picks up hot-added terms immediately.
    monkeypatch.setattr(tok_mod, "_HAS_JIEBA", False)
    tok_mod.add_user_terms(["青云宗"], "zh-CN")
    before = tok_mod.cut("他来到青云宗学习太古剑诀。", "zh-CN")
    assert "青云宗" in before
    assert "太古剑诀" not in before

    tok_mod.add_user_terms(["太古剑诀"], "zh-CN")
    after = tok_mod.cut("他来到青云宗学习太古剑诀。", "zh-CN")
    assert "青云宗" in after
    assert "太古剑诀" in after


def test_fallback_cut_caches_matcher_matches_overlaps_and_avoids_double_normalization(
    isolated_tokenizer_state,
    monkeypatch,
):
    monkeypatch.setattr(tok_mod, "_HAS_JIEBA", False)

    # Include overlapping/prefix/suffix terms to verify single-pass Aho-Corasick parity.
    terms = ("青云", "青云宗", "云宗", "林枫", "林枫剑", "筑基", "筑基期")
    text = "林枫手持林枫剑来到青云宗，在青云宗突破筑基期。Alpha123"

    # Baseline reference: set of matched terms + CJK unigrams/bigrams + Latin words.
    expected_matched = {t for t in terms if t in text}

    toks1 = tok_mod._fallback_cut(text, terms)
    info1 = tok_mod._get_fallback_matcher.cache_info()
    toks2 = tok_mod._fallback_cut(text, terms)
    info2 = tok_mod._get_fallback_matcher.cache_info()

    assert toks1 == toks2
    assert info2.hits == info1.hits + 1
    assert info2.misses == info1.misses

    # Every overlapping term is emitted once at the prefix of the token list.
    prefix = toks1[: len(expected_matched)]
    assert len(prefix) == len(expected_matched)
    assert set(prefix) == expected_matched
    assert "alpha123" in toks1

    # Calling cut() in fallback mode should not normalize terms twice.
    norm_calls = 0
    orig_normalize = tok_mod._normalize_term

    def spy_normalize(term, language):
        nonlocal norm_calls
        norm_calls += 1
        return orig_normalize(term, language)

    monkeypatch.setattr(tok_mod, "_normalize_term", spy_normalize)
    fresh_terms = ["苍穹阁", "灵泉谷"]
    tok_mod.cut("苍穹阁位于灵泉谷。", "zh-CN", user_terms=fresh_terms)
    assert norm_calls == len(fresh_terms)


def test_english_projects_remain_isolated_from_jieba(
    isolated_tokenizer_state,
    monkeypatch,
):
    if not tok_mod._HAS_JIEBA:
        pytest.skip("jieba is not installed")

    added: list[str] = []
    monkeypatch.setattr(tok_mod.jieba, "add_word", lambda w, *a, **kw: added.append(w))

    zh_version_before = tok_mod.tokenizer_version("zh-CN")
    tok_mod.add_user_terms(["Starfall", "Moon-Blade"], "en-US")
    toks = tok_mod.cut(
        "Mara drew her Moon-Blade at Starfall.", "en-US", user_terms=("Starfall", "Moon-Blade")
    )
    fts = tok_mod.tokenize(
        "Mara drew her Moon-Blade at Starfall.", "en-US", user_terms=("Starfall", "Moon-Blade")
    )

    assert added == []
    assert tok_mod._REGISTERED_JIEBA_TERMS == set()
    assert tok_mod.tokenizer_version("zh-CN") == zh_version_before
    assert "starfall" in toks
    assert "moonblade" in fts


def test_rebuild_drafts_fts_hoists_project_tokenizer_context_and_avoids_per_chunk_add_word(
    isolated_tokenizer_state,
    tmp_path: Path,
    monkeypatch,
):
    db_path = tmp_path / "novel.db"
    l0_dir = tmp_path / "l0"
    conn = init_db(db_path)
    try:
        for i in range(10):
            conn.execute(
                "INSERT INTO entities(id, entity_type, canonical_name) VALUES(?, 'character', ?)",
                (f"e_{i}", f"星海剑修{i}"),
            )
        for ch in range(1, 6):
            text = "\n\n".join(
                f"第{ch}章第{p}段：星海剑修{p % 10}在玄霜谷修炼。" for p in range(1, 5)
            )
            rel = f"ch{ch:04d}_r00.txt"
            _, sha = atomic_write_l0(l0_dir, rel, text)
            conn.execute(
                "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, word_count)"
                " VALUES(?, ?, 0, ?, ?, ?)",
                (f"d_{ch}", ch, f"l0/{rel}", sha, len(text)),
            )
        conn.commit()

        context_calls = 0
        orig_ctx = conn_mod.project_tokenizer_context

        def spy_ctx(c):
            nonlocal context_calls
            context_calls += 1
            return orig_ctx(c)

        monkeypatch.setattr(conn_mod, "project_tokenizer_context", spy_ctx)

        add_word_calls: list[str] = []
        if tok_mod._HAS_JIEBA:
            orig_add_word = tok_mod.jieba.add_word

            def spy_add_word(word, *args, **kwargs):
                add_word_calls.append(word)
                return orig_add_word(word, *args, **kwargs)

            monkeypatch.setattr(tok_mod.jieba, "add_word", spy_add_word)

        stats = rebuild_drafts_fts(conn)
        assert stats == {"drafts": 5, "chunks": 20, "missing_files": 0}
        assert context_calls == 1
        if tok_mod._HAS_JIEBA:
            assert len(add_word_calls) == 10
            assert len(set(add_word_calls)) == 10

        # Verify FTS recall parity on rebuilt drafts_fts.
        lang, terms = orig_ctx(conn)
        q = tok_mod.tokenize("星海剑修3", lang, user_terms=terms)
        hit = conn.execute(
            "SELECT draft_id FROM drafts_fts WHERE drafts_fts MATCH ?",
            (f'"{q}"',),
        ).fetchone()
        assert hit is not None
    finally:
        conn.close()


def test_rebuild_facts_fts_does_not_repeat_jieba_add_word_across_fields(
    isolated_tokenizer_state,
    monkeypatch,
):
    if not tok_mod._HAS_JIEBA:
        pytest.skip("jieba is not installed")

    conn = _memory_db()
    try:
        for i in range(8):
            conn.execute(
                "INSERT INTO entities(id, entity_type, canonical_name) VALUES(?, 'character', ?)",
                (f"e_{i}", f"紫霄真人{i}"),
            )
        for i in range(15):
            fid = f"fact_{i}"
            conn.execute(
                "INSERT INTO facts(id, fact_type, subject, predicate, object, detail_json,"
                " status, valid_from_chapter, current_revision_id)"
                " VALUES(?, 'event', ?, '传授心法给', ?, ?, 'canon', 1, ?)",
                (
                    fid,
                    f"紫霄真人{i % 8}",
                    f"紫霄真人{(i + 1) % 8}",
                    json.dumps({"note": f"紫霄真人{i % 8}在紫霄宫论道"}, ensure_ascii=False),
                    fid,
                ),
            )
        conn.commit()

        add_word_calls: list[str] = []
        orig_add_word = tok_mod.jieba.add_word

        def spy_add_word(word, *args, **kwargs):
            add_word_calls.append(word)
            return orig_add_word(word, *args, **kwargs)

        monkeypatch.setattr(tok_mod.jieba, "add_word", spy_add_word)

        n = rebuild_facts_fts(conn)
        assert n == 15
        # 8 unique entities registered once, not 15 * 4 * 8 = 480 times.
        assert len(add_word_calls) == 8
        assert len(set(add_word_calls)) == 8
    finally:
        conn.close()


def test_caches_remain_bounded_under_many_term_snapshots(
    isolated_tokenizer_state,
    monkeypatch,
):
    monkeypatch.setattr(tok_mod, "_HAS_JIEBA", False)
    for i in range(tok_mod._TERM_CACHE_MAXSIZE + 40):
        terms = (f"临时词条{i}",)
        tok_mod.cut(f"这是临时词条{i}", "zh-CN", user_terms=terms)

    assert tok_mod._normalize_terms_cached.cache_info().currsize <= tok_mod._TERM_CACHE_MAXSIZE
    assert tok_mod._get_fallback_matcher.cache_info().currsize <= tok_mod._TERM_CACHE_MAXSIZE


def test_index_draft_fts_preserves_caller_transaction_and_query_parity(
    isolated_tokenizer_state,
):
    conn = _memory_db()
    try:
        set_meta(conn, "content_language", "zh-CN")
        conn.execute(
            "INSERT INTO entities(id, entity_type, canonical_name) VALUES('e1', 'character', '慕容寒霜')",
        )
        count = index_draft_fts(conn, "d1", 1, "慕容寒霜在落霞峰悟道。\n\n次日踏入苍梧城。")
        assert count == 2
        # Caller controls transaction: rolling back undoes index_draft_fts.
        assert conn.in_transaction
        conn.commit()

        lang, terms = conn_mod.project_tokenizer_context(conn)
        query_tok = tok_mod.tokenize("慕容寒霜", lang, user_terms=terms)
        row = conn.execute(
            "SELECT draft_id FROM drafts_fts WHERE drafts_fts MATCH ?",
            (f'"{query_tok}"',),
        ).fetchone()
        assert row is not None and row["draft_id"] == "d1"
    finally:
        conn.close()
