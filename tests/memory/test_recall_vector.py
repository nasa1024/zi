"""向量召回通道 + RRF 融合测试（§06.4.3 / §06.4.5）。

向量召回为"增强、非主路、可关闭"：默认 enable_vector=False → similar_scenes 恒空，
旧行为不变。开启时与词法排名 RRF 融合（k=60，只用排名）。:memory:，无网络。
"""

from __future__ import annotations

import pytest

from novelforge.db.connection import connect, init_db_from_conn
from novelforge.memory.embedding import HashEmbedder
from novelforge.memory.recall import (
    gather_hard_context,
    rrf_fuse,
    search_similar_scenes,
)
from novelforge.memory.vector_store import SceneVectorStore


@pytest.fixture
def conn():
    c = connect(":memory:")
    init_db_from_conn(c)
    yield c
    c.close()


def _seed_scene(conn, emb, scene_id, chapter, seq, text):
    conn.execute(
        "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
        (scene_id, chapter, seq, text, text),
    )
    SceneVectorStore(conn, emb).upsert(scene_id, chapter, text)
    conn.commit()


# ── rrf_fuse ─────────────────────────────────────────────────────────────────


class TestRRF:
    def test_empty(self):
        assert rrf_fuse([]) == []
        assert rrf_fuse([[], []]) == []

    def test_item_in_both_lists_ranks_first(self):
        # b 在两个列表都靠前 → 融合分最高
        fused = rrf_fuse([["a", "b", "c"], ["b", "x", "y"]], k=60)
        ids = [d for d, _ in fused]
        assert ids[0] == "b"

    def test_scores_descending(self):
        fused = rrf_fuse([["a", "b"], ["a", "c"]], k=60)
        scores = [s for _, s in fused]
        assert scores == sorted(scores, reverse=True)

    def test_single_list(self):
        fused = rrf_fuse([["a", "b", "c"]], k=60)
        assert [d for d, _ in fused] == ["a", "b", "c"]


# ── search_similar_scenes ────────────────────────────────────────────────────


class TestSimilarScenes:
    def test_returns_relevant_first(self, conn):
        emb = HashEmbedder(dim=512)
        _seed_scene(conn, emb, "l2_fire", 1, 0, "叶凡施展焚天火焰焚烧妖兽群")
        _seed_scene(conn, emb, "l2_talk", 2, 0, "众人围坐茶楼闲谈家长里短")
        out = search_similar_scenes(conn, emb, "焚天火焰焚烧", as_of=9, top_k=2)
        assert out and out[0]["scene_id"] == "l2_fire"
        assert "chapter" in out[0] and "summary" in out[0]

    def test_respects_as_of(self, conn):
        emb = HashEmbedder(dim=256)
        _seed_scene(conn, emb, "l2_early", 1, 0, "血脉觉醒之章")
        _seed_scene(conn, emb, "l2_late", 12, 0, "血脉觉醒之章")
        out = search_similar_scenes(conn, emb, "血脉觉醒", as_of=5, top_k=5)
        ids = [o["scene_id"] for o in out]
        assert "l2_early" in ids and "l2_late" not in ids

    def test_empty_when_no_scenes(self, conn):
        emb = HashEmbedder(dim=128)
        assert search_similar_scenes(conn, emb, "任意", as_of=9, top_k=5) == []


# ── gather_hard_context 集成 ──────────────────────────────────────────────────


class TestGatherIntegration:
    def test_disabled_by_default(self, conn):
        """不传 embedder / enable_vector=False → similar_scenes 恒空（旧行为）。"""
        pack = gather_hard_context([], as_of=9, conn=conn)
        assert pack.similar_scenes == []

    def test_enabled_populates_similar_scenes(self, conn):
        emb = HashEmbedder(dim=512)
        _seed_scene(conn, emb, "l2_fire", 1, 0, "叶凡施展焚天火焰焚烧妖兽群")
        pack = gather_hard_context(
            [],
            as_of=9,
            conn=conn,
            embedder=emb,
            enable_vector=True,
            scene_query="焚天火焰焚烧妖兽",
        )
        assert pack.similar_scenes
        assert pack.similar_scenes[0]["scene_id"] == "l2_fire"

    def test_enabled_but_no_query_stays_empty(self, conn):
        emb = HashEmbedder(dim=128)
        pack = gather_hard_context(
            [], as_of=9, conn=conn, embedder=emb, enable_vector=True, scene_query=None
        )
        assert pack.similar_scenes == []

    def test_dynamic_context_renders_similar_scenes(self, conn):
        emb = HashEmbedder(dim=512)
        _seed_scene(conn, emb, "l2_fire", 1, 0, "叶凡施展焚天火焰焚烧妖兽群")
        pack = gather_hard_context(
            [],
            as_of=9,
            conn=conn,
            embedder=emb,
            enable_vector=True,
            scene_query="焚天火焰",
        )
        rendered = pack.to_dynamic_context_str()
        assert "相似" in rendered  # 相似桥段通道出现在动态层


class TestLexicalSceneFTS5:
    def test_uses_fts5_without_loading_scene_text(self, conn):
        from novelforge.db.connection import index_scene_fts
        from novelforge.memory.recall import _lexical_rank_scenes

        conn.execute(
            "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
            ("s_target", 2, 0, "林枫在青云山门祭出玄铁重剑击退妖修。", "青云山门迎战"),
        )
        conn.execute(
            "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
            ("s_other", 3, 0, "城中集市人声鼎沸，商旅往来不绝。", "集市漫步"),
        )
        index_scene_fts(conn, "s_target", 2, "青云山门迎战", "林枫在青云山门祭出玄铁重剑击退妖修。")
        index_scene_fts(conn, "s_other", 3, "集市漫步", "城中集市人声鼎沸，商旅往来不绝。")
        conn.commit()

        traced: list[str] = []
        conn.set_trace_callback(traced.append)
        try:
            ranked = _lexical_rank_scenes(conn, "玄铁重剑 妖修", as_of=5, limit=5)
        finally:
            conn.set_trace_callback(None)

        assert ranked == ["s_target"]
        assert any("l2_scenes_fts" in sql and "bm25" in sql.lower() for sql in traced)
        assert not any("scene_text" in sql and "FROM l2_scenes" in sql for sql in traced)

    def test_as_of_filtering_and_operator_sanitization(self, conn):
        from novelforge.db.connection import index_scene_fts
        from novelforge.memory.recall import _lexical_rank_scenes

        for sid, ch, text in (
            ("s_ch1", 1, "青云剑阵在山巅展开，寒芒逼人。"),
            ("s_ch8", 8, "青云剑阵再度开启，剑气纵横千里。"),
        ):
            conn.execute(
                "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary)"
                " VALUES(?,?,?,?,?)",
                (sid, ch, 0, text, text),
            )
            index_scene_fts(conn, sid, ch, text, text)
        conn.commit()

        assert _lexical_rank_scenes(conn, "青云剑阵", as_of=5, limit=5) == ["s_ch1"]
        # 包含 FTS5 操作符与引号/通配符的查询不得抛出语法错误
        safe_hits = _lexical_rank_scenes(
            conn, '青云剑阵 AND NOT "foo*" OR NEAR/2 (bar:baz)', as_of=5, limit=5
        )
        assert "s_ch1" in safe_hits
        assert "s_ch8" not in safe_hits

    def test_english_and_custom_project_terms(self, conn):
        import json

        from novelforge.db.connection import index_scene_fts, set_meta
        from novelforge.memory.recall import _lexical_rank_scenes

        set_meta(conn, "content_language", "en-US")
        set_meta(conn, "tokenizer_user_terms_json", json.dumps(["Starforge"]))
        conn.execute(
            "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
            (
                "s_en_1",
                1,
                0,
                "Rowan activated the Starforge beacon above the frozen harbor.",
                "Starforge beacon awakens",
            ),
        )
        conn.execute(
            "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
            (
                "s_en_2",
                2,
                0,
                "Merchants bargained quietly in the lantern market.",
                "Quiet market scene",
            ),
        )
        index_scene_fts(
            conn,
            "s_en_1",
            1,
            "Starforge beacon awakens",
            "Rowan activated the Starforge beacon above the frozen harbor.",
        )
        index_scene_fts(
            conn,
            "s_en_2",
            2,
            "Quiet market scene",
            "Merchants bargained quietly in the lantern market.",
        )
        conn.commit()

        ranked = _lexical_rank_scenes(conn, "Starforge beacon", as_of=5, limit=5)
        assert ranked == ["s_en_1"]

    def test_fallback_when_fts_unpopulated_or_absent(self, conn):
        from novelforge.memory.recall import _lexical_rank_scenes

        conn.execute(
            "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
            ("s_direct", 2, 0, "叶凡施展焚天火焰焚烧妖兽群", "焚天火焰"),
        )
        conn.execute(
            "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
            ("s_future", 10, 0, "叶凡施展焚天火焰焚烧妖兽群", "焚天火焰"),
        )
        conn.commit()

        # 1) 表存在但未填充（直接 INSERT l2_scenes 夹具）→ 安全回退且遵守 as_of
        assert _lexical_rank_scenes(conn, "焚天火焰", as_of=5, limit=5) == ["s_direct"]

        # 2) 表缺失（旧库）→ 安全回退且不抛异常
        conn.execute("DROP TABLE l2_scenes_fts")
        conn.commit()
        assert _lexical_rank_scenes(conn, "焚天火焰", as_of=5, limit=5) == ["s_direct"]
