"""scene_vec 向量存取 + 暴力余弦检索测试（§06.4.3）。

:memory: SQLite，纯 Python，无 numpy/网络。
"""

from __future__ import annotations

import math
import sys
from array import array

import pytest

from novelforge.db.connection import connect, init_db_from_conn
from novelforge.memory.embedding import HashEmbedder, OpenAIEmbedder, cosine
from novelforge.memory.vector_store import (
    _SEARCH_SCENE_VEC_SQL,
    SceneVectorStore,
    scene_content_hash,
)


@pytest.fixture
def conn():
    c = connect(":memory:")
    init_db_from_conn(c)
    yield c
    c.close()


def _seed_scene(conn, scene_id: str, chapter: int, seq: int, text: str):
    conn.execute(
        "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
        (scene_id, chapter, seq, text, text),
    )
    conn.commit()


class TestSceneVectorStore:
    def test_upsert_and_count(self, conn):
        emb = HashEmbedder(dim=128)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_a", 1, 0, "叶凡突破仙台境界")
        store.upsert("l2_a", 1, "叶凡突破仙台境界")
        row = conn.execute(
            "SELECT scene_id, chapter, dim, model, version FROM scene_vec"
        ).fetchone()
        assert row["scene_id"] == "l2_a"
        assert row["chapter"] == 1
        assert row["dim"] == 128
        assert row["model"] == "hash" and row["version"] == "v1"

    def test_upsert_idempotent(self, conn):
        """同 scene_id 重复 upsert 不产生重复行（PK 冲突走更新）。"""
        emb = HashEmbedder(dim=64)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_a", 1, 0, "原文")
        store.upsert("l2_a", 1, "原文")
        store.upsert("l2_a", 1, "改了的原文")
        n = conn.execute("SELECT COUNT(*) AS c FROM scene_vec").fetchone()["c"]
        assert n == 1

    def test_search_returns_most_similar_first(self, conn):
        emb = HashEmbedder(dim=512)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_fire", 1, 0, "叶凡施展焚天火焰击败妖兽")
        _seed_scene(conn, "l2_city", 2, 0, "周末都市白领在咖啡馆闲聊")
        store.upsert("l2_fire", 1, "叶凡施展焚天火焰击败妖兽")
        store.upsert("l2_city", 2, "周末都市白领在咖啡馆闲聊")

        hits = store.search("叶凡用火焰焚天之力", as_of=99, limit=2)
        assert hits[0][0] == "l2_fire"  # (scene_id, score)
        assert hits[0][1] >= hits[-1][1]  # 分数降序

    def test_search_respects_as_of(self, conn):
        """只召回 chapter<=as_of 的场景（防剧透，与硬召回一致语义）。"""
        emb = HashEmbedder(dim=256)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_early", 1, 0, "主角觉醒血脉")
        _seed_scene(conn, "l2_late", 10, 0, "主角觉醒血脉")
        store.upsert("l2_early", 1, "主角觉醒血脉")
        store.upsert("l2_late", 10, "主角觉醒血脉")

        hits = store.search("血脉觉醒", as_of=5, limit=10)
        ids = [h[0] for h in hits]
        assert "l2_early" in ids
        assert "l2_late" not in ids

    def test_search_skips_same_dimension_from_different_model(self, conn):
        """同维度但不同模型/版本的向量不在同一空间，必须跳过。"""
        emb = HashEmbedder(dim=64)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_a", 1, 0, "青云山门")
        store.upsert("l2_a", 1, "青云山门")
        conn.execute("UPDATE scene_vec SET model='other-model', version='v9' WHERE scene_id='l2_a'")
        conn.commit()
        assert store.search("青云山门", as_of=1, limit=5) == []

    def test_search_skips_vector_when_scene_metadata_is_stale(self, conn):
        emb = HashEmbedder(dim=64)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_stale", 1, 0, "旧场景")
        store.upsert("l2_stale", 1, "旧场景")
        conn.execute(
            "UPDATE l2_scenes SET scene_text='新场景', summary='新场景',"
            " embedding_model=NULL, embedding_dim=NULL, embedding_version=NULL, indexed_at=NULL"
            " WHERE id='l2_stale'"
        )
        conn.commit()
        assert store.search("旧场景", as_of=1, limit=5) == []

    def test_search_limit(self, conn):
        emb = HashEmbedder(dim=128)
        store = SceneVectorStore(conn, emb)
        for i in range(5):
            sid = f"l2_{i}"
            _seed_scene(conn, sid, i + 1, 0, f"场景内容编号{i}")
            store.upsert(sid, i + 1, f"场景内容编号{i}")
        hits = store.search("场景内容", as_of=99, limit=3)
        assert len(hits) == 3

    def test_search_empty_store(self, conn):
        emb = HashEmbedder(dim=64)
        store = SceneVectorStore(conn, emb)
        assert store.search("任意查询", as_of=99, limit=5) == []

    def test_upsert_batch_chunks_and_updates_scene_metadata(self, conn):
        class RecordingEmbedder:
            name = "rec"
            version = "v2"
            dim = 4

            def __init__(self):
                self.batch_sizes: list[int] = []

            def embed(self, texts: list[str]) -> list[list[float]]:
                self.batch_sizes.append(len(texts))
                return [[float(i + 1), 0.5, 0.25, 0.125] for i, _ in enumerate(texts)]

        emb = RecordingEmbedder()
        store = SceneVectorStore(conn, emb)
        items = []
        for i in range(10):
            sid = f"l2_batch_{i}"
            chapter = i // 2 + 1
            text = f"批量场景内容 {i}"
            _seed_scene(conn, sid, chapter, i % 2, text)
            items.append((sid, chapter, text))

        count = store.upsert_batch(items, batch_size=4)
        conn.commit()

        assert count == 10
        assert emb.batch_sizes == [4, 4, 2]
        assert conn.execute("SELECT COUNT(*) FROM scene_vec").fetchone()[0] == 10
        vec_rows = conn.execute(
            "SELECT scene_id, content_hash FROM scene_vec ORDER BY scene_id"
        ).fetchall()
        assert {r["scene_id"]: r["content_hash"] for r in vec_rows} == {
            sid: scene_content_hash(text) for sid, _, text in items
        }
        meta_rows = conn.execute(
            "SELECT embedding_model, embedding_dim, embedding_version, indexed_at FROM l2_scenes"
        ).fetchall()
        assert len(meta_rows) == 10
        for r in meta_rows:
            assert r["embedding_model"] == "rec"
            assert r["embedding_dim"] == 4
            assert r["embedding_version"] == "v2"
            assert r["indexed_at"]

    def test_upsert_batch_empty_input_is_noop(self, conn):
        class NeverCallEmbedder:
            name = "never"
            version = "v1"
            dim = 4

            def embed(self, texts: list[str]) -> list[list[float]]:
                raise AssertionError("embed() should not be called for empty input")

        store = SceneVectorStore(conn, NeverCallEmbedder())
        assert store.upsert_batch([], batch_size=4) == 0

    @pytest.mark.parametrize("bad_size", [0, -1, True])
    def test_upsert_batch_rejects_invalid_batch_size(self, conn, bad_size):
        store = SceneVectorStore(conn, HashEmbedder(dim=16))
        with pytest.raises(ValueError, match="batch_size"):
            store.upsert_batch([("l2_a", 1, "文本")], batch_size=bad_size)

    def test_upsert_batch_rejects_mismatched_vector_count(self, conn):
        class ShortEmbedder:
            name = "short"
            version = "v1"
            dim = 3

            def embed(self, texts: list[str]) -> list[list[float]]:
                return [[1.0, 0.0, 0.0]]  # fewer than len(texts)

        _seed_scene(conn, "l2_1", 1, 0, "场景1")
        _seed_scene(conn, "l2_2", 1, 1, "场景2")
        store = SceneVectorStore(conn, ShortEmbedder())
        with pytest.raises(ValueError, match="数量不匹配"):
            store.upsert_batch([("l2_1", 1, "场景1"), ("l2_2", 1, "场景2")], batch_size=4)
        assert conn.execute("SELECT COUNT(*) FROM scene_vec").fetchone()[0] == 0

    def test_upsert_batch_rejects_empty_vector(self, conn):
        class EmptyVecEmbedder:
            name = "empty"
            version = "v1"
            dim = 3

            def embed(self, texts: list[str]) -> list[list[float]]:
                return [[1.0, 0.0, 0.0], []]

        _seed_scene(conn, "l2_1", 1, 0, "场景1")
        _seed_scene(conn, "l2_2", 1, 1, "场景2")
        store = SceneVectorStore(conn, EmptyVecEmbedder())
        with pytest.raises(ValueError, match="空向量"):
            store.upsert_batch([("l2_1", 1, "场景1"), ("l2_2", 1, "场景2")], batch_size=4)
        assert conn.execute("SELECT COUNT(*) FROM scene_vec").fetchone()[0] == 0

    def test_upsert_stores_deterministic_content_hash(self, conn):
        emb = HashEmbedder(dim=64)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_h", 1, 0, "叶凡突破仙台境界")
        meta = store.upsert("l2_h", 1, "叶凡突破仙台境界")
        expected = scene_content_hash("叶凡突破仙台境界")
        assert meta["content_hash"] == expected
        row = conn.execute("SELECT content_hash FROM scene_vec WHERE scene_id='l2_h'").fetchone()
        assert row["content_hash"] == expected

    def test_upsert_precomputed_batch_writes_vectors_and_scene_metadata(self, conn):
        emb = HashEmbedder(dim=4)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_1", 1, 0, "第一场")
        _seed_scene(conn, "l2_2", 1, 1, "第二场")
        written = store.upsert_precomputed_batch(
            [
                ("l2_1", 1, scene_content_hash("第一场"), [1.0, 0.0, 0.0, 0.0]),
                ("l2_2", 1, scene_content_hash("第二场"), [0.0, 1.0, 0.0, 0.0]),
            ]
        )
        assert written == 2
        rows = conn.execute(
            "SELECT s.id, s.embedding_model, s.embedding_dim, s.embedding_version, s.indexed_at,"
            " v.content_hash, v.dim FROM l2_scenes s JOIN scene_vec v ON v.scene_id=s.id"
            " ORDER BY s.scene_seq"
        ).fetchall()
        assert len(rows) == 2
        assert rows[0]["content_hash"] == scene_content_hash("第一场")
        assert rows[1]["content_hash"] == scene_content_hash("第二场")
        assert all(
            r["embedding_model"] == "hash"
            and r["embedding_version"] == "v1"
            and r["embedding_dim"] == 4
            and r["indexed_at"]
            for r in rows
        )

        with pytest.raises(ValueError, match="空向量"):
            store.upsert_precomputed_batch([("l2_1", 1, "h", [])])

    def test_upsert_writes_normalized_little_endian_float32_blob_and_keeps_json(self, conn):
        emb = HashEmbedder(dim=4)
        store = SceneVectorStore(conn, emb)
        _seed_scene(conn, "l2_1", 1, 0, "场景1")
        raw = [3.0, 4.0, 0.0, 0.0]
        store.upsert_precomputed_batch([("l2_1", 1, "h1", raw)])
        row = conn.execute(
            "SELECT vec_json, vec_blob FROM scene_vec WHERE scene_id='l2_1'"
        ).fetchone()
        assert row["vec_json"] == "[3.0, 4.0, 0.0, 0.0]"
        blob = row["vec_blob"]
        assert isinstance(blob, bytes)
        assert len(blob) == 4 * 4
        arr = array("f")
        arr.frombytes(blob)
        if sys.byteorder != "little":
            arr.byteswap()
        assert list(arr) == pytest.approx([0.6, 0.8, 0.0, 0.0], abs=1e-6)
        assert math.sqrt(math.sumprod(arr, arr)) == pytest.approx(1.0, abs=1e-6)

    def test_search_sql_filters_mismatches_and_uses_lookup_index(self, conn):
        emb = HashEmbedder(dim=4)
        store = SceneVectorStore(conn, emb)
        for seq, (sid, ch) in enumerate(
            (
                ("l2_ok", 1),
                ("l2_bad_model", 1),
                ("l2_bad_ver", 1),
                ("l2_bad_dim", 1),
                ("l2_future", 5),
                ("l2_unindexed", 1),
                ("l2_stale_meta", 1),
            )
        ):
            _seed_scene(conn, sid, ch, seq, sid)
            store.upsert_precomputed_batch([(sid, ch, f"h_{sid}", [1.0, 0.0, 0.0, 0.0])])

        conn.execute("UPDATE scene_vec SET model='other' WHERE scene_id='l2_bad_model'")
        conn.execute("UPDATE scene_vec SET version='v9' WHERE scene_id='l2_bad_ver'")
        conn.execute("UPDATE scene_vec SET dim=8 WHERE scene_id='l2_bad_dim'")
        conn.execute("UPDATE l2_scenes SET indexed_at=NULL WHERE id='l2_unindexed'")
        conn.execute("UPDATE l2_scenes SET embedding_model='other' WHERE id='l2_stale_meta'")
        conn.commit()

        # Verify SQL query itself returns only l2_ok
        sql_rows = conn.execute(_SEARCH_SCENE_VEC_SQL, ("hash", "v1", 4, 2)).fetchall()
        assert [r["scene_id"] for r in sql_rows] == ["l2_ok"]

        plan = " ".join(
            r["detail"]
            for r in conn.execute(
                f"EXPLAIN QUERY PLAN {_SEARCH_SCENE_VEC_SQL}", ("hash", "v1", 4, 2)
            ).fetchall()
        )
        assert "idx_scene_vec_lookup" in plan

        hits = store.search("任意文本", as_of=2, limit=10)
        assert [sid for sid, _ in hits] == ["l2_ok"]

    def test_search_blob_and_json_fallback_parity_including_zero_and_mixed_rows(self, conn):
        class FixedEmbedder:
            name = "fixed"
            version = "v1"
            dim = 4

            def __init__(self, qvec: list[float]):
                self._qvec = qvec

            def embed(self, texts: list[str]) -> list[list[float]]:
                return [list(self._qvec) for _ in texts]

        query_vec = [2.0, 1.0, -1.0, 0.5]
        emb = FixedEmbedder(query_vec)
        store = SceneVectorStore(conn, emb)

        vectors = {
            "l2_blob_a": [1.0, 2.0, -0.5, 0.25],
            "l2_blob_b": [3.0, 0.5, -2.0, 1.0],
            "l2_blob_zero": [0.0, 0.0, 0.0, 0.0],
            "l2_legacy_a": [1.0, 2.0, -0.5, 0.25],
            "l2_legacy_b": [-1.0, 0.0, 1.0, 0.0],
            "l2_legacy_zero": [0.0, 0.0, 0.0, 0.0],
        }
        for idx, (sid, vec) in enumerate(vectors.items()):
            _seed_scene(conn, sid, 1, idx, sid)
            store.upsert_precomputed_batch([(sid, 1, f"h_{sid}", vec)])

        # Simulate legacy rows migrated from v24 where vec_blob IS NULL
        conn.execute(
            "UPDATE scene_vec SET vec_blob=NULL"
            " WHERE scene_id IN ('l2_legacy_a', 'l2_legacy_b', 'l2_legacy_zero')"
        )
        # Corrupted legacy JSON and wrong-length blob should be skipped gracefully
        _seed_scene(conn, "l2_corrupt_json", 1, 90, "bad json")
        store.upsert_precomputed_batch([("l2_corrupt_json", 1, "hc", [1.0, 0.0, 0.0, 0.0])])
        conn.execute(
            "UPDATE scene_vec SET vec_blob=NULL, vec_json='not-json' WHERE scene_id='l2_corrupt_json'"
        )
        _seed_scene(conn, "l2_corrupt_blob", 1, 91, "bad blob")
        store.upsert_precomputed_batch([("l2_corrupt_blob", 1, "hb", [1.0, 0.0, 0.0, 0.0])])
        conn.execute("UPDATE scene_vec SET vec_blob=X'0001' WHERE scene_id='l2_corrupt_blob'")
        conn.commit()

        hits = store.search("query", as_of=1, limit=10)
        hit_map = dict(hits)
        assert set(hit_map) == set(vectors)
        # Scores descending
        scores = [s for _, s in hits]
        assert scores == sorted(scores, reverse=True)
        # Parity between vec_blob and vec_json fallback + exact cosine baseline
        for sid, vec in vectors.items():
            expected = cosine(query_vec, vec)
            assert hit_map[sid] == pytest.approx(expected, abs=1e-5)
        assert hit_map["l2_blob_a"] == pytest.approx(hit_map["l2_legacy_a"], abs=1e-5)
        assert hit_map["l2_blob_zero"] == 0.0
        assert hit_map["l2_legacy_zero"] == 0.0

        # Zero query vector returns 0.0 for all valid rows
        zero_store = SceneVectorStore(conn, FixedEmbedder([0.0, 0.0, 0.0, 0.0]))
        zero_hits = zero_store.search("", as_of=1, limit=10)
        assert set(dict(zero_hits)) == set(vectors)
        assert all(score == 0.0 for _, score in zero_hits)

    def test_search_resolves_lazy_openai_embedder_dim_before_sql_filter(self, conn):
        class FakeClient:
            class _Emb:
                def create(self, *, model, input, **kw):
                    data = [
                        type("D", (), {"embedding": [float(len(t)), 1.0, 2.0]})() for t in input
                    ]
                    return type("R", (), {"data": data})()

            embeddings = _Emb()

        # Index with one instance
        writer_emb = OpenAIEmbedder(model="text-embedding-3-small", client=FakeClient())
        _seed_scene(conn, "l2_lazy", 1, 0, "场景文本")
        SceneVectorStore(conn, writer_emb).upsert("l2_lazy", 1, "场景文本")
        conn.commit()

        # Search with a fresh lazy instance whose dim is initially 0
        reader_emb = OpenAIEmbedder(model="text-embedding-3-small", client=FakeClient())
        assert reader_emb.dim == 0
        hits = SceneVectorStore(conn, reader_emb).search("查询文本", as_of=1, limit=5)
        assert reader_emb.dim == 3
        assert len(hits) == 1
        assert hits[0][0] == "l2_lazy"
        assert hits[0][1] == pytest.approx(1.0, abs=1e-5)
