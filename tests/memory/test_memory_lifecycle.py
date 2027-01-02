"""L0/L1/L2 记忆闭环回归：项目隔离路径、FTS、证据原子与维护 API。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from novelforge.control_plane.orchestrator import _persist_draft
from novelforge.db.connection import init_db
from novelforge.db.l0 import load_latest_draft_text
from novelforge.memory.l1_atoms import persist_proposal_atoms
from novelforge.memory.recall import _fts_search


def test_l0_relative_path_is_resolved_per_project(tmp_path):
    db_a = tmp_path / "a" / "novel.db"
    db_b = tmp_path / "b" / "novel.db"
    db_a.parent.mkdir()
    db_b.parent.mkdir()
    a = init_db(db_a)
    b = init_db(db_b)
    try:
        assert _persist_draft(a, "甲项目唯一正文", 1, "a", str(db_a))
        assert _persist_draft(b, "乙项目唯一正文", 1, "b", str(db_b))
        assert load_latest_draft_text(a, 1) == "甲项目唯一正文"
        assert load_latest_draft_text(b, 1) == "乙项目唯一正文"
    finally:
        a.close()
        b.close()


def test_persist_draft_indexes_latest_revision_for_as_of_recall(tmp_path):
    db = tmp_path / "project" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        _persist_draft(conn, "第一版在青云山门遭遇守卫。", 1, "p", str(db))
        hits = _fts_search("青云山门", 1, 10, conn)
        assert len(hits) == 1
        assert hits[0]["chapter"] == 1
        assert "青云山门" in hits[0]["snippet"]
        assert _fts_search("青云山门", 0, 10, conn) == []

        _persist_draft(conn, "第二版改为进入玄铁矿洞。", 1, "p", str(db))
        assert _fts_search("青云山门", 1, 10, conn) == []
        assert "玄铁矿洞" in _fts_search("玄铁矿洞", 1, 10, conn)[0]["snippet"]
        assert conn.execute("SELECT COUNT(*) FROM drafts_fts").fetchone()[0] == 1
    finally:
        conn.close()


def test_l1_atoms_are_idempotent_and_evidence_linked(tmp_path):
    db = tmp_path / "project" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        text = "林枫踏入青云山门。\n他从守门弟子手中取得玄铁令。"
        draft_id = _persist_draft(conn, text, 1, "p", str(db))
        proposal = {
            "op": "add",
            "fact_type": "item",
            "entity": "林枫",
            "new": {"subject": "林枫", "predicate": "获得", "object": "玄铁令"},
            "valid_from_chapter": 1,
        }
        first = persist_proposal_atoms(
            conn,
            chapter=1,
            draft_id=draft_id,
            draft_text=text,
            proposals=[proposal],
            candidate_ids=["cand_1"],
        )
        second = persist_proposal_atoms(
            conn,
            chapter=1,
            draft_id=draft_id,
            draft_text=text,
            proposals=[proposal],
            candidate_ids=["cand_1"],
        )
        assert first == second == {"atoms": 1, "anchored": 1, "unanchored": 0}
        row = conn.execute("SELECT * FROM l1_atoms").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM l1_atoms").fetchone()[0] == 1
        assert row["draft_id"] == draft_id
        assert row["candidate_id"] == "cand_1"
        assert row["source_line_start"] == 2
        assert row["status"] == "active"
        assert json.loads(row["payload_json"])["new"]["object"] == "玄铁令"
        draft = conn.execute("SELECT l1_status FROM draft_index WHERE id=?", (draft_id,)).fetchone()
        assert draft["l1_status"] == "completed"
    finally:
        conn.close()


def test_new_revision_supersedes_old_l1_and_backfill_never_rebinds_legacy_candidate(
    tmp_path,
):
    from novelforge.memory.l1_atoms import rebuild_l1_atoms

    db = tmp_path / "revision" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        old_text = "旧稿中林枫取得玄铁令。"
        old_id = _persist_draft(conn, old_text, 1, "p", str(db))
        proposal = {
            "op": "add",
            "fact_type": "item",
            "entity": "林枫",
            "new": {"subject": "林枫", "predicate": "获得", "object": "玄铁令"},
            "valid_from_chapter": 1,
        }
        persist_proposal_atoms(
            conn,
            chapter=1,
            draft_id=old_id,
            draft_text=old_text,
            proposals=[proposal],
            candidate_ids=["legacy_cand"],
        )
        conn.execute(
            "INSERT INTO fact_candidates(candidate_id,proposal_json,op,fact_type,status,"
            " risk_tier,source_chapter) VALUES(?,?,?,?,?,?,?)",
            (
                "legacy_cand",
                json.dumps(proposal, ensure_ascii=False),
                "add",
                "item",
                "proposed",
                "low",
                1,
            ),
        )
        conn.commit()

        new_id = _persist_draft(conn, "新稿改为林枫空手离开。", 1, "p", str(db))
        assert new_id != old_id
        assert (
            conn.execute("SELECT status FROM l1_atoms WHERE draft_id=?", (old_id,)).fetchone()[
                "status"
            ]
            == "superseded"
        )

        stats = rebuild_l1_atoms(conn, force=True)
        assert stats["ambiguous_legacy_candidates"] == 1
        assert (
            conn.execute("SELECT COUNT(*) FROM l1_atoms WHERE draft_id=?", (new_id,)).fetchone()[0]
            == 0
        )
        # 历史审计仍保留，且不会被 force 全表删除。
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM l1_atoms WHERE draft_id=? AND status='superseded'",
                (old_id,),
            ).fetchone()[0]
            == 1
        )
    finally:
        conn.close()


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
    for name in ("NOVELFORGE_ENABLE_L2", "NOVELFORGE_ENABLE_VECTOR"):
        monkeypatch.delenv(name, raising=False)
    import novelforge.app.deps as deps_mod

    deps_mod._DATA_ROOT = tmp_path
    deps_mod._REGISTRY_FILE = tmp_path / "projects.json"
    deps_mod._registry = None
    from novelforge.app.main import app

    with TestClient(app) as client:
        yield client
    deps_mod._registry = None


def test_memory_health_settings_and_rebuild_api(api_client):
    created = api_client.post("/v1/projects", json={"name": "记忆闭环", "genre": "xuanhuan"}).json()
    pid = created["project_id"]
    from novelforge.app.deps import get_registry

    registry = get_registry()
    conn = registry.open_conn(pid)
    try:
        text = "林枫进入青云山门，并从长老处得到玄铁令。"
        draft_id = _persist_draft(conn, text, 1, pid, created["db_path"])
        proposal = {
            "op": "add",
            "fact_type": "item",
            "entity": "林枫",
            "new": {"subject": "林枫", "predicate": "获得", "object": "玄铁令"},
            "valid_from_chapter": 1,
        }
        conn.execute(
            "INSERT INTO fact_candidates(candidate_id,proposal_json,op,fact_type,status,"
            " risk_tier,source_chapter) VALUES(?,?,?,?,?,?,?)",
            (
                "cand_memory",
                json.dumps(proposal, ensure_ascii=False),
                "add",
                "item",
                "proposed",
                "low",
                1,
            ),
        )
        conn.commit()
        assert draft_id
    finally:
        conn.close()

    settings = api_client.get(f"/v1/{pid}/memory/settings")
    assert settings.status_code == 200
    assert settings.json()["enable_l2"] is True
    assert settings.json()["enable_vector"] is True

    patched = api_client.patch(f"/v1/{pid}/memory/settings", json={"l2_every_n_chapters": 3})
    assert patched.status_code == 200
    assert patched.json()["l2_every_n_chapters"] == 3

    rebuilt = api_client.post(
        f"/v1/{pid}/memory/rebuild",
        json={
            "rebuild_l0": True,
            "rebuild_l1": True,
            "rebuild_l2": True,
            "rebuild_vectors": True,
            "force": True,
        },
    )
    assert rebuilt.status_code == 200, rebuilt.text
    result = rebuilt.json()["result"]
    assert result["l0"]["drafts"] == 1
    assert result["l1"]["atoms"] == 1
    assert result["l2"]["processed"] == 1
    assert result["vectors"]["indexed"] >= 1

    health = api_client.get(f"/v1/{pid}/memory/health")
    assert health.status_code == 200
    layers = health.json()["layers"]
    assert layers["l0"]["coverage_pct"] == 100.0
    assert layers["l1"]["coverage_pct"] == 100.0
    assert layers["l2"]["coverage_pct"] == 100.0

    recall = api_client.post(
        f"/v1/{pid}/recall",
        json={"entities": [], "as_of_chapter": 1, "keyword_query": "青云山门", "top_k": 20},
    )
    assert recall.status_code == 200
    sources = {item["source"] for item in recall.json()["items"]}
    assert "bm25" in sources
    assert "l2_scene" in sources


def test_project_and_env_memory_settings_reject_invalid_values(tmp_path, monkeypatch):
    from novelforge.config import (
        NovelForgeConfig,
        apply_project_memory_settings,
        apply_runtime_env,
        memory_env_overrides,
    )

    conn = init_db(tmp_path / "settings.db")
    try:
        conn.execute(
            "INSERT INTO meta_kv(key,value) VALUES('memory_settings',?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (
                json.dumps(
                    {
                        "enable_l2": "false",
                        "enable_vector": 1,
                        "l2_max_scenes_per_chapter": -5,
                        "vector_top_k": "9",
                    }
                ),
            ),
        )
        conn.commit()
        cfg = NovelForgeConfig()
        apply_project_memory_settings(cfg, conn)
        assert cfg.memory.enable_l2 is True
        assert cfg.recall.enable_vector is True
        assert cfg.memory.l2_max_scenes_per_chapter == 6
        assert cfg.memory.vector_top_k == 8

        monkeypatch.setenv("NOVELFORGE_ENABLE_L2", "typo")
        monkeypatch.setenv("NOVELFORGE_L2_MAX_SCENES", "-3")
        monkeypatch.setenv("NOVELFORGE_VECTOR_TOP_K", "999")
        monkeypatch.setenv("NOVELFORGE_RRF_K", "-1")
        monkeypatch.setenv("NOVELFORGE_EMBEDDING_DIM", "-8")
        apply_runtime_env(cfg)
        assert cfg.memory.enable_l2 is True
        assert cfg.memory.l2_max_scenes_per_chapter == 6
        assert cfg.memory.vector_top_k == 8
        assert cfg.memory.rrf_k == 60
        assert cfg.memory.embedding_dim == 256
        assert "enable_l2" not in memory_env_overrides()
        assert "l2_max_scenes_per_chapter" not in memory_env_overrides()
        assert "vector_top_k" not in memory_env_overrides()
    finally:
        conn.close()


def test_embedding_env_never_reuses_rest_auth_secret(monkeypatch):
    from novelforge.config import NovelForgeConfig, apply_embedding_env

    monkeypatch.setenv("NOVELFORGE_EMBEDDING_PROVIDER", "openai")
    monkeypatch.setenv("NOVELFORGE_API_KEY", "rest-auth-secret")
    for name in ("NOVELFORGE_EMBEDDING_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    cfg = NovelForgeConfig()
    apply_embedding_env(cfg)
    assert cfg.memory.embedding_api_key is None


def test_force_rebuild_embeds_each_scene_once_and_preserves_old_index_on_failure(
    tmp_path,
    monkeypatch,
):
    import novelforge.memory.maintenance as maintenance_mod
    from novelforge.config import NovelForgeConfig
    from novelforge.memory.maintenance import rebuild_memory

    db = tmp_path / "rebuild" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        text = "一段用于验证维护重建事务与 embedding 调用次数的场景正文。"
        assert _persist_draft(conn, text, 1, "p", str(db))

        class CountingEmbedder:
            name = "counting"
            version = "v1"
            dim = 3

            def __init__(self):
                self.calls = 0

            def embed(self, texts):
                self.calls += 1
                return [[1.0, 0.0, 0.0] for _ in texts]

        counting = CountingEmbedder()
        monkeypatch.setattr(maintenance_mod, "build_embedder", lambda *a, **k: counting)
        cfg = NovelForgeConfig(db_path=str(db))
        cfg.memory.enable_l2 = True
        cfg.recall.enable_vector = True
        result = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=True,
            rebuild_vectors=True,
            force=True,
        )
        assert result["l2"]["processed"] == 1
        assert result["vectors"]["indexed"] == 1
        assert counting.calls == 1

        conn.execute("UPDATE l2_scenes SET summary='保留的高质量摘要'")
        conn.commit()
        before_vec = conn.execute("SELECT vec_json FROM scene_vec").fetchone()["vec_json"]

        class BrokenEmbedder:
            name = "broken"
            version = "v2"
            dim = 3

            def embed(self, texts):
                raise RuntimeError("embedding down")

        monkeypatch.setattr(maintenance_mod, "build_embedder", lambda *a, **k: BrokenEmbedder())
        with pytest.raises(RuntimeError, match="embedding down"):
            rebuild_memory(
                conn,
                cfg,
                rebuild_l0=False,
                rebuild_l1=False,
                rebuild_l2=True,
                rebuild_vectors=True,
                force=True,
            )
        assert (
            conn.execute("SELECT summary FROM l2_scenes").fetchone()["summary"]
            == "保留的高质量摘要"
        )
        assert conn.execute("SELECT vec_json FROM scene_vec").fetchone()["vec_json"] == before_vec
    finally:
        conn.close()


def test_memory_health_counts_only_current_vectors_and_reports_orphans(tmp_path):
    from novelforge.config import NovelForgeConfig
    from novelforge.memory.embedding import HashEmbedder
    from novelforge.memory.l2_aggregate import aggregate_chapter_scenes
    from novelforge.memory.maintenance import memory_health

    db = tmp_path / "health" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        assert _persist_draft(conn, "山门旧事场景。", 1, "p", str(db))
        aggregate_chapter_scenes(conn, None, 1, "山门旧事场景。", embedder=HashEmbedder(dim=64))
        conn.execute(
            "INSERT INTO scene_vec(scene_id,chapter,dim,vec_json,model,version)"
            " VALUES('orphan',1,128,'[]','hash','v1')"
        )
        conn.commit()

        cfg = NovelForgeConfig(db_path=str(db))
        cfg.memory.embedding_dim = 128
        cfg.recall.enable_vector = True
        health = memory_health(conn, cfg)
        details = health["layers"]["l2"]["details"]
        assert details["vectors"] == 0
        assert details["stale_vectors"] == 1
        assert details["orphan_vectors"] == 1
        assert details["vector_coverage_pct"] == 0.0
    finally:
        conn.close()


def test_rebuild_memory_batches_embeddings_and_avoids_duplicate_l2_updates(
    tmp_path,
    monkeypatch,
):
    import novelforge.memory.maintenance as maintenance_mod
    from novelforge.config import NovelForgeConfig
    from novelforge.memory.maintenance import rebuild_memory

    db = tmp_path / "batch_rebuild" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        for i in range(10):
            conn.execute(
                "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary)"
                " VALUES(?,?,?,?,?)",
                (f"l2_{i}", i // 2 + 1, i % 2, f"正文 {i}", f"摘要 {i}"),
            )
        conn.execute(
            "INSERT INTO scene_vec(scene_id, chapter, dim, vec_json, model, version)"
            " VALUES('orphan_scene', 1, 3, '[1,0,0]', 'old', 'v0')"
        )
        conn.commit()

        class BatchCountingEmbedder:
            name = "batched"
            version = "v1"
            dim = 3

            def __init__(self):
                self.batch_sizes: list[int] = []

            def embed(self, texts):
                self.batch_sizes.append(len(texts))
                return [[1.0, 0.0, 0.0] for _ in texts]

        embedder = BatchCountingEmbedder()
        monkeypatch.setattr(maintenance_mod, "build_embedder", lambda *a, **k: embedder)

        sql_counts = {"vec_upserts": 0, "l2_updates": 0}

        def _trace(sql: str) -> None:
            upper = sql.lstrip().upper()
            if upper.startswith("INSERT INTO SCENE_VEC"):
                sql_counts["vec_upserts"] += 1
            elif upper.startswith("UPDATE L2_SCENES"):
                sql_counts["l2_updates"] += 1

        cfg = NovelForgeConfig(db_path=str(db))
        cfg.recall.enable_vector = True
        cfg.memory.embedding_batch_size = 4
        cfg.memory.embedding_max_workers = 1

        conn.set_trace_callback(_trace)
        try:
            result = rebuild_memory(
                conn,
                cfg,
                rebuild_l0=False,
                rebuild_l1=False,
                rebuild_l2=False,
                rebuild_vectors=True,
            )
        finally:
            conn.set_trace_callback(None)

        assert result["vectors"]["indexed"] == 10
        assert embedder.batch_sizes == [4, 4, 2]
        assert sql_counts["vec_upserts"] == 10
        assert sql_counts["l2_updates"] == 10
        details = result["health"]["layers"]["l2"]["details"]
        assert details["vectors"] == 10
        assert details["stale_vectors"] == 0
        assert details["orphan_vectors"] == 0
        assert details["vector_coverage_pct"] == 100.0
    finally:
        conn.close()


def test_rebuild_memory_rolls_back_first_chunk_when_second_chunk_fails(
    tmp_path,
    monkeypatch,
):
    import novelforge.memory.maintenance as maintenance_mod
    from novelforge.config import NovelForgeConfig
    from novelforge.memory.maintenance import rebuild_memory

    db = tmp_path / "batch_rollback" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        for i in range(6):
            conn.execute(
                "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary)"
                " VALUES(?,?,?,?,?)",
                (f"l2_{i}", i + 1, 0, f"场景正文 {i}", f"场景摘要 {i}"),
            )
        conn.commit()

        class GoodEmbedder:
            name = "good"
            version = "v1"
            dim = 3

            def embed(self, texts):
                return [[1.0, 0.0, 0.0] for _ in texts]

        cfg = NovelForgeConfig(db_path=str(db))
        cfg.recall.enable_vector = True
        cfg.memory.embedding_batch_size = 4
        cfg.memory.embedding_max_workers = 1

        monkeypatch.setattr(maintenance_mod, "build_embedder", lambda *a, **k: GoodEmbedder())
        first = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=False,
            rebuild_vectors=True,
        )
        assert first["vectors"]["indexed"] == 6

        before_vecs = [
            dict(r)
            for r in conn.execute(
                "SELECT scene_id, vec_json, model, version FROM scene_vec ORDER BY scene_id"
            ).fetchall()
        ]
        before_meta = [
            dict(r)
            for r in conn.execute(
                "SELECT id, embedding_model, embedding_dim, embedding_version, indexed_at"
                " FROM l2_scenes ORDER BY id"
            ).fetchall()
        ]

        class FailOnSecondChunkEmbedder:
            name = "next-model"
            version = "v2"
            dim = 3

            def __init__(self):
                self.calls = 0

            def embed(self, texts):
                self.calls += 1
                if self.calls == 2:
                    raise RuntimeError("second chunk failed")
                return [[0.0, 1.0, 0.0] for _ in texts]

        flaky = FailOnSecondChunkEmbedder()
        monkeypatch.setattr(maintenance_mod, "build_embedder", lambda *a, **k: flaky)

        with pytest.raises(RuntimeError, match="second chunk failed"):
            rebuild_memory(
                conn,
                cfg,
                rebuild_l0=False,
                rebuild_l1=False,
                rebuild_l2=False,
                rebuild_vectors=True,
            )

        assert flaky.calls == 2
        after_vecs = [
            dict(r)
            for r in conn.execute(
                "SELECT scene_id, vec_json, model, version FROM scene_vec ORDER BY scene_id"
            ).fetchall()
        ]
        after_meta = [
            dict(r)
            for r in conn.execute(
                "SELECT id, embedding_model, embedding_dim, embedding_version, indexed_at"
                " FROM l2_scenes ORDER BY id"
            ).fetchall()
        ]
        assert after_vecs == before_vecs
        assert after_meta == before_meta
    finally:
        conn.close()


def test_aggregate_chapter_scenes_updates_l2_embedding_metadata_once_per_scene(tmp_path):
    from novelforge.memory.embedding import HashEmbedder
    from novelforge.memory.l2_aggregate import aggregate_chapter_scenes

    db = tmp_path / "l2_dedup" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        draft = "第一幕：林枫踏入青云山门，与守山弟子交手。\n***\n第二幕：长老现身赐予玄铁令。"
        assert _persist_draft(conn, draft, 1, "p", str(db))

        meta_updates = 0

        def _trace(sql: str) -> None:
            nonlocal meta_updates
            upper = sql.lstrip().upper()
            if upper.startswith("UPDATE L2_SCENES SET EMBEDDING_MODEL="):
                meta_updates += 1

        conn.set_trace_callback(_trace)
        try:
            count = aggregate_chapter_scenes(
                conn,
                None,
                1,
                draft,
                embedder=HashEmbedder(dim=64),
            )
        finally:
            conn.set_trace_callback(None)

        assert count == 2
        assert meta_updates == 2
        rows = conn.execute(
            "SELECT embedding_model, embedding_dim, embedding_version, indexed_at"
            " FROM l2_scenes ORDER BY scene_seq"
        ).fetchall()
        assert len(rows) == 2
        for r in rows:
            assert r["embedding_model"] == "hash"
            assert r["embedding_dim"] == 64
            assert r["embedding_version"] == "v1"
            assert r["indexed_at"]
    finally:
        conn.close()


def test_incremental_rebuild_skips_unchanged_and_reembeds_only_affected(
    tmp_path,
    monkeypatch,
):
    import novelforge.memory.maintenance as maintenance_mod
    from novelforge.config import NovelForgeConfig
    from novelforge.memory.maintenance import rebuild_memory

    db = tmp_path / "incremental" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        for i in range(4):
            conn.execute(
                "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary)"
                " VALUES(?,?,?,?,?)",
                (f"s{i}", i + 1, 0, f"正文{i}", f"摘要{i}"),
            )
        conn.commit()

        class TrackingEmbedder:
            name = "tracking"

            def __init__(self, version="v1"):
                self.version = version
                self.dim = 3
                self.batches: list[list[str]] = []

            def embed(self, texts):
                self.batches.append(list(texts))
                return [[float(len(t)), 1.0, 0.0] for t in texts]

        emb_v1 = TrackingEmbedder(version="v1")
        monkeypatch.setattr(maintenance_mod, "build_embedder", lambda *a, **k: emb_v1)
        cfg = NovelForgeConfig(db_path=str(db))
        cfg.recall.enable_vector = True

        # 第一次非强制重建：全部 4 条场景落库
        r1 = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=False,
            rebuild_vectors=True,
            force=False,
        )
        assert r1["vectors"] == {"indexed": 4, "skipped": 0}
        assert len(emb_v1.batches) == 1
        assert len(emb_v1.batches[0]) == 4

        # 第二次非强制重建：未变更 → 零次 embed() 调用
        emb_v1.batches.clear()
        r2 = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=False,
            rebuild_vectors=True,
            force=False,
        )
        assert r2["vectors"] == {"indexed": 0, "skipped": 4}
        assert emb_v1.batches == []

        # 修改一条场景摘要 → 仅重嵌该场景
        conn.execute("UPDATE l2_scenes SET summary='修改后的摘要1' WHERE id='s1'")
        conn.commit()
        r3 = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=False,
            rebuild_vectors=True,
            force=False,
        )
        assert r3["vectors"] == {"indexed": 1, "skipped": 3}
        assert emb_v1.batches == [["修改后的摘要1"]]

        # 切换 embedder.version → 全部 4 条重嵌
        emb_v2 = TrackingEmbedder(version="v2")
        monkeypatch.setattr(maintenance_mod, "build_embedder", lambda *a, **k: emb_v2)
        r4 = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=False,
            rebuild_vectors=True,
            force=False,
        )
        assert r4["vectors"] == {"indexed": 4, "skipped": 0}
        assert len(emb_v2.batches) == 1
        assert len(emb_v2.batches[0]) == 4

        # force=True → 忽略 content_hash，全量重嵌
        emb_v2.batches.clear()
        r5 = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=False,
            rebuild_vectors=True,
            force=True,
        )
        assert r5["vectors"] == {"indexed": 4, "skipped": 0}
        assert len(emb_v2.batches) == 1
        assert len(emb_v2.batches[0]) == 4
    finally:
        conn.close()


def test_concurrent_batched_rebuild_bounds_workers_and_preserves_vectors_on_failure(
    tmp_path,
    monkeypatch,
):
    import math
    import threading
    import time

    import novelforge.memory.maintenance as maintenance_mod
    from novelforge.config import NovelForgeConfig
    from novelforge.memory.maintenance import rebuild_memory

    db = tmp_path / "concurrent" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        total_scenes = 25
        batch_size = 4
        max_workers = 3
        for i in range(total_scenes):
            conn.execute(
                "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary)"
                " VALUES(?,?,?,?,?)",
                (f"sc_{i:02d}", (i // 5) + 1, i % 5, f"正文{i}", f"场景摘要{i}"),
            )
        conn.commit()

        class ConcurrentEmbedder:
            name = "concurrent"
            version = "v1"
            dim = 3

            def __init__(self):
                self._lock = threading.Lock()
                self.active = 0
                self.peak_active = 0
                self.calls = 0
                self.batch_sizes: list[int] = []
                self.ensure_client_threads: list[int] = []

            def _ensure_client(self):
                self.ensure_client_threads.append(threading.get_ident())

            def embed(self, texts):
                with self._lock:
                    self.calls += 1
                    self.batch_sizes.append(len(texts))
                    self.active += 1
                    self.peak_active = max(self.peak_active, self.active)
                try:
                    time.sleep(0.02)
                    return [[float(len(t)), 1.0, 2.0] for t in texts]
                finally:
                    with self._lock:
                        self.active -= 1

        emb = ConcurrentEmbedder()
        monkeypatch.setattr(maintenance_mod, "build_embedder", lambda *a, **k: emb)
        cfg = NovelForgeConfig(db_path=str(db))
        cfg.memory.embedding_batch_size = batch_size
        cfg.memory.embedding_max_workers = max_workers
        cfg.recall.enable_vector = True

        main_tid = threading.get_ident()
        res = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=False,
            rebuild_vectors=True,
            force=False,
        )
        assert res["vectors"] == {"indexed": total_scenes, "skipped": 0}
        assert emb.calls == math.ceil(total_scenes / batch_size)
        assert max(emb.batch_sizes) <= batch_size
        assert 2 <= emb.peak_active <= max_workers
        assert emb.ensure_client_threads == [main_tid]

        before = {
            r["scene_id"]: (r["vec_json"], r["version"], r["content_hash"])
            for r in conn.execute("SELECT scene_id, vec_json, version, content_hash FROM scene_vec")
        }
        assert len(before) == total_scenes

        class PartialFailEmbedder:
            name = "concurrent"
            version = "v2"
            dim = 3

            def __init__(self):
                self._lock = threading.Lock()
                self.seen = 0

            def embed(self, texts):
                with self._lock:
                    self.seen += 1
                    idx = self.seen
                if idx == 3:
                    raise RuntimeError("batch 3 failed")
                return [[9.0, 9.0, 9.0] for _ in texts]

        monkeypatch.setattr(
            maintenance_mod, "build_embedder", lambda *a, **k: PartialFailEmbedder()
        )
        with pytest.raises(RuntimeError, match="batch 3 failed"):
            rebuild_memory(
                conn,
                cfg,
                rebuild_l0=False,
                rebuild_l1=False,
                rebuild_l2=False,
                rebuild_vectors=True,
                force=False,
            )

        after = {
            r["scene_id"]: (r["vec_json"], r["version"], r["content_hash"])
            for r in conn.execute("SELECT scene_id, vec_json, version, content_hash FROM scene_vec")
        }
        assert after == before
    finally:
        conn.close()


def test_openai_embedder_thread_safe_dim_discovery():
    import time
    from concurrent.futures import ThreadPoolExecutor

    from novelforge.memory.embedding import OpenAIEmbedder

    class SlowFakeEmbeddings:
        def create(self, *, model, input, **kw):
            time.sleep(0.01)
            data = [type("D", (), {"embedding": [1.0, 2.0, 3.0, 4.0]})() for _ in input]
            return type("R", (), {"data": data})()

    class FakeClient:
        def __init__(self):
            self.embeddings = SlowFakeEmbeddings()

    emb = OpenAIEmbedder(model="text-embedding-3-small", client=FakeClient())
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(emb.embed, [[f"t{i}"] for i in range(8)]))
    assert len(results) == 8
    assert emb.dim == 4


def test_fts_search_batches_draft_lookups_and_reads_each_chapter_once(tmp_path, monkeypatch):
    from pathlib import Path

    from novelforge.db.l0 import load_draft_text_by_id

    db = tmp_path / "fts_batch" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        chapters = {
            1: "\n\n".join(f"第一章第{i}段：林枫在青云山门巡视石阶。" for i in range(1, 5)),
            2: "\r\n\r\n".join(f"第二章第{i}段：青云山门外风雪骤起。" for i in range(1, 5)),
            3: "\n\n".join(f"第三章第{i}段：守山弟子在青云山门点燃烽火。" for i in range(1, 5)),
        }
        for ch, text in chapters.items():
            assert _persist_draft(conn, text, ch, "p", str(db))

        l0_root = (db.parent / "l0").resolve()
        orig_read_text = Path.read_text
        l0_reads: list[Path] = []

        def _counting_read_text(self: Path, *args, **kwargs) -> str:
            resolved = self.resolve()
            try:
                resolved.relative_to(l0_root)
            except ValueError:
                pass
            else:
                l0_reads.append(resolved)
            return orig_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _counting_read_text)

        sql_counts = {"draft_index": 0, "pragma_database_list": 0}

        def _trace(sql: str) -> None:
            upper = " ".join(sql.upper().split())
            if "FROM DRAFT_INDEX" in upper:
                sql_counts["draft_index"] += 1
            if "PRAGMA DATABASE_LIST" in upper:
                sql_counts["pragma_database_list"] += 1

        conn.set_trace_callback(_trace)
        try:
            hits = _fts_search("青云山门", 3, 30, conn)
        finally:
            conn.set_trace_callback(None)

        assert len(hits) == 12
        assert sql_counts["draft_index"] == 1
        assert sql_counts["pragma_database_list"] == 1
        assert len(l0_reads) == 3

        # 验证每条召回片段与逐条读取单稿切行结果完全一致。
        for hit in hits:
            text = load_draft_text_by_id(conn, hit["draft_id"])
            assert text is not None
            lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            start = max(1, int(hit["line_start"] or 1))
            end = max(start, int(hit["line_end"] or start))
            expected = "\n".join(lines[start - 1 : end]).strip()
            assert hit["snippet"] == expected

        # 空 FTS 结果不得触发 draft_index 查询、PRAGMA database_list 或文件读取。
        sql_counts["draft_index"] = 0
        sql_counts["pragma_database_list"] = 0
        l0_reads.clear()
        conn.set_trace_callback(_trace)
        try:
            empty_hits = _fts_search("绝不存在的词条", 3, 30, conn)
        finally:
            conn.set_trace_callback(None)

        assert empty_hits == []
        assert sql_counts["draft_index"] == 0
        assert sql_counts["pragma_database_list"] == 0
        assert l0_reads == []
    finally:
        conn.close()


def test_fts_search_batch_falls_back_to_tokenized_snippet_per_draft(tmp_path):
    db = tmp_path / "fts_fallback" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        good_id = _persist_draft(
            conn,
            "第一章首段：林枫拾起玄铁令。\n\n第一章次段：玄铁令泛起寒光。",
            1,
            "p",
            str(db),
        )
        missing_id = _persist_draft(
            conn,
            "第二章首段：缺失文件里的玄铁令。\n\n第二章次段：另一段玄铁令线索。",
            2,
            "p",
            str(db),
        )
        escape_id = _persist_draft(
            conn,
            "第三章首段：越界路径里的玄铁令。\n\n第三章次段：越界路径次段玄铁令。",
            3,
            "p",
            str(db),
        )
        unreadable_id = _persist_draft(
            conn,
            "第四章首段：坏编码文件里的玄铁令。\n\n第四章次段：坏编码次段玄铁令。",
            4,
            "p",
            str(db),
        )
        assert good_id and missing_id and escape_id and unreadable_id

        # 第 2 章：删除 L0 文件
        missing_rel = conn.execute(
            "SELECT file_path FROM draft_index WHERE id=?", (missing_id,)
        ).fetchone()["file_path"]
        (db.parent / missing_rel).unlink()

        # 第 3 章：file_path 越出 l0 目录
        (tmp_path / "secret.txt").write_text("机密内容不应泄露", encoding="utf-8")
        conn.execute(
            "UPDATE draft_index SET file_path=? WHERE id=?",
            ("../secret.txt", escape_id),
        )
        conn.commit()

        # 第 4 章：写入非法 UTF-8 字节导致读取失败
        unreadable_rel = conn.execute(
            "SELECT file_path FROM draft_index WHERE id=?", (unreadable_id,)
        ).fetchone()["file_path"]
        (db.parent / unreadable_rel).write_bytes(b"\xff\xfe\xfd")

        hits = _fts_search("玄铁令", 4, 20, conn)
        assert len(hits) == 8

        by_chapter: dict[int, list[dict]] = {}
        for hit in hits:
            by_chapter.setdefault(hit["chapter"], []).append(hit)

        assert set(by_chapter.keys()) == {1, 2, 3, 4}
        assert {h["snippet"] for h in by_chapter[1]} == {
            "第一章首段：林枫拾起玄铁令。",
            "第一章次段：玄铁令泛起寒光。",
        }
        for broken_chapter in (2, 3, 4):
            for hit in by_chapter[broken_chapter]:
                assert hit["tokenized_snippet"]
                assert hit["snippet"] == hit["tokenized_snippet"]
                assert "机密内容不应泄露" not in hit["snippet"]
    finally:
        conn.close()


def test_load_draft_texts_by_ids_in_memory_fallback_and_chunking(tmp_path, monkeypatch):
    from novelforge.db.connection import connect, init_db_from_conn
    from novelforge.db.l0 import atomic_write_l0, load_draft_texts_by_ids

    monkeypatch.chdir(tmp_path)
    atomic_write_l0(tmp_path / "l0", "ch0001_r00.txt", "内存库回退正文")

    conn = connect(":memory:")
    init_db_from_conn(conn)
    try:
        conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256)"
            " VALUES('d_mem', 1, 0, 'l0/ch0001_r00.txt', 'abc')"
        )
        conn.commit()

        # 空输入或仅含空值时不查询数据库
        assert load_draft_texts_by_ids(conn, []) == {}
        assert load_draft_texts_by_ids(conn, [None, ""]) == {}

        # 内存库保持 Path.cwd() 回退，且 >500 个 ID 自动分片查询
        ids = [f"missing_{i}" for i in range(505)] + ["d_mem", "d_mem"]
        draft_index_queries = 0

        def _trace(sql: str) -> None:
            nonlocal draft_index_queries
            if "FROM DRAFT_INDEX" in " ".join(sql.upper().split()):
                draft_index_queries += 1

        conn.set_trace_callback(_trace)
        try:
            texts = load_draft_texts_by_ids(conn, ids)
        finally:
            conn.set_trace_callback(None)

        assert texts == {"d_mem": "内存库回退正文"}
        assert draft_index_queries == 2
    finally:
        conn.close()


def test_l2_scenes_fts_revision_invalidation_health_and_rebuild(tmp_path):
    from novelforge.config import NovelForgeConfig
    from novelforge.memory.l2_aggregate import aggregate_chapter_scenes
    from novelforge.memory.maintenance import memory_health, rebuild_memory
    from novelforge.memory.recall import _lexical_rank_scenes

    db = tmp_path / "l2_fts_lifecycle" / "novel.db"
    db.parent.mkdir()
    conn = init_db(db)
    try:
        text_v1 = "第一版场景：林枫在玄铁矿洞深处发现残剑。"
        assert _persist_draft(conn, text_v1, 1, "p", str(db))
        aggregate_chapter_scenes(conn, None, 1, text_v1)
        assert conn.execute("SELECT COUNT(*) FROM l2_scenes_fts").fetchone()[0] == 1
        assert len(_lexical_rank_scenes(conn, "玄铁矿洞", as_of=5, limit=5)) == 1

        cfg = NovelForgeConfig(db_path=str(db))
        health_ok = memory_health(conn, cfg)
        assert health_ok["layers"]["l2"]["details"]["fts_scenes"] == 1
        assert health_ok["layers"]["l2"]["details"]["fts_coverage_pct"] == 100.0
        assert health_ok["layers"]["l2"]["details"]["orphan_fts_scenes"] == 0

        # 换稿修订必须清除旧章 l2_scenes_fts 条目
        text_v2 = "第二版场景：林枫改道前往碧水寒潭闭关。"
        assert _persist_draft(conn, text_v2, 1, "p", str(db))
        assert conn.execute("SELECT COUNT(*) FROM l2_scenes_fts").fetchone()[0] == 0

        # 手动制造缺失 + 孤儿 FTS 条目以验证健康检查与 rebuild 修复
        aggregate_chapter_scenes(conn, None, 1, text_v2)
        conn.execute("DELETE FROM l2_scenes_fts")
        conn.execute(
            "INSERT INTO l2_scenes_fts(scene_id, chapter, summary_tok, scene_text_tok)"
            " VALUES('orphan_scene', 1, '孤儿', '孤儿')"
        )
        conn.commit()

        health_bad = memory_health(conn, cfg)
        l2_details = health_bad["layers"]["l2"]["details"]
        assert l2_details["fts_scenes"] == 0
        assert l2_details["fts_coverage_pct"] == 0.0
        assert l2_details["orphan_fts_scenes"] == 1
        assert any("词法索引" in w for w in health_bad["warnings"])

        rebuilt = rebuild_memory(
            conn,
            cfg,
            rebuild_l0=False,
            rebuild_l1=False,
            rebuild_l2=True,
            rebuild_vectors=False,
            force=False,
        )
        assert rebuilt["l2"]["fts_scenes"] == 1
        rebuilt_details = rebuilt["health"]["layers"]["l2"]["details"]
        assert rebuilt_details["fts_scenes"] == 1
        assert rebuilt_details["fts_coverage_pct"] == 100.0
        assert rebuilt_details["orphan_fts_scenes"] == 0
        assert len(_lexical_rank_scenes(conn, "碧水寒潭", as_of=5, limit=5)) == 1
        assert _lexical_rank_scenes(conn, "玄铁矿洞", as_of=5, limit=5) == []
    finally:
        conn.close()


def test_memory_health_uses_constant_sql_and_single_l1_scan_at_scale(tmp_path):
    from novelforge.config import NovelForgeConfig
    from novelforge.db.l0 import atomic_write_l0
    from novelforge.memory.maintenance import memory_health

    def _seed_and_trace(name: str, num_chapters: int) -> tuple[dict, list[str], list[tuple]]:
        db = tmp_path / name / "novel.db"
        db.parent.mkdir()
        l0_dir = db.parent / "l0"
        conn = init_db(db)
        try:
            for ch in range(1, num_chapters + 1):
                fname = f"ch{ch:04d}_r00.txt"
                atomic_write_l0(l0_dir, fname, f"第{ch}章正文\n第二行")
                old_did = f"old_{ch}"
                did = f"d_{ch}"
                conn.execute(
                    "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256,"
                    " l1_status, l2_status) VALUES(?, ?, 0, ?, 'h0', 'completed', 'completed')",
                    (old_did, ch, f"l0/old_{fname}"),
                )
                conn.execute(
                    "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256,"
                    " l1_status, l2_status) VALUES(?, ?, 1, ?, 'h', 'completed', 'completed')",
                    (did, ch, f"l0/{fname}"),
                )
                conn.execute(
                    "INSERT INTO l1_atoms(id, chapter, draft_id, atom_text,"
                    " source_line_start, source_line_end, status)"
                    " VALUES(?, ?, ?, ?, 1, 2, 'active')",
                    (f"a_{ch}_ok", ch, did, "有效原子"),
                )
                conn.execute(
                    "INSERT INTO l1_atoms(id, chapter, draft_id, atom_text, status)"
                    " VALUES(?, ?, ?, ?, 'superseded')",
                    (f"a_{ch}_old", ch, old_did, "过期原子"),
                )
                sid = f"s_{ch}"
                conn.execute(
                    "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary,"
                    " embedding_model, embedding_dim, embedding_version, indexed_at)"
                    " VALUES(?, ?, 0, '场景', '摘要', 'hash', 256, 'v1', '2026-01-01')",
                    (sid, ch),
                )
                conn.execute(
                    "INSERT INTO scene_vec(scene_id, chapter, dim, vec_json, model, version)"
                    " VALUES(?, ?, 256, '[]', 'hash', 'v1')",
                    (sid, ch),
                )
            conn.commit()

            cfg = NovelForgeConfig(db_path=str(db))
            traced: list[str] = []
            conn.set_trace_callback(traced.append)
            try:
                health = memory_health(conn, cfg)
            finally:
                conn.set_trace_callback(None)

            l1_sqls = [sql for sql in traced if "FROM L1_ATOMS" in " ".join(sql.upper().split())]
            assert len(l1_sqls) == 1
            plan = [tuple(r) for r in conn.execute("EXPLAIN QUERY PLAN " + l1_sqls[0]).fetchall()]
            return health, traced, plan
        finally:
            conn.close()

    small_health, small_sqls, _ = _seed_and_trace("small_5", 5)
    large_health, large_sqls, large_plan = _seed_and_trace("large_500", 500)

    pragma_calls = [s for s in large_sqls if "PRAGMA DATABASE_LIST" in " ".join(s.upper().split())]
    l1_queries = [s for s in large_sqls if "L1_ATOMS" in " ".join(s.upper().split())]
    orphan_vec_queries = [
        s
        for s in large_sqls
        if "FROM SCENE_VEC" in " ".join(s.upper().split())
        and "LEFT JOIN L2_SCENES" in " ".join(s.upper().split())
    ]

    assert len(pragma_calls) <= 1
    assert len(l1_queries) == 1
    assert orphan_vec_queries == []
    # SQL 语句总数与章节数无关（O(1)）
    assert len(large_sqls) == len(small_sqls)

    # EXPLAIN QUERY PLAN 验证 l1_atoms 仅扫描一次
    l1_scans = [
        row[3] for row in large_plan if "SCAN a" in str(row[3]) or "l1_atoms" in str(row[3])
    ]
    assert len(l1_scans) == 1

    assert small_health["layers"]["l0"]["details"]["files_present"] == 5
    assert large_health["layers"]["l0"]["details"]["files_present"] == 500
    assert large_health["layers"]["l0"]["details"]["files_missing"] == 0
    assert large_health["layers"]["l1"]["rows"] == 500
    assert large_health["layers"]["l1"]["chapters"] == 500
    assert large_health["layers"]["l1"]["details"]["anchored"] == 500
    assert large_health["layers"]["l1"]["details"]["unanchored"] == 0
    assert large_health["layers"]["l1"]["details"]["total_rows"] == 1000
    assert large_health["layers"]["l1"]["details"]["superseded"] == 500
    assert large_health["layers"]["l2"]["details"]["vectors"] == 500
    assert large_health["layers"]["l2"]["details"]["orphan_vectors"] == 0


def test_memory_health_edge_cases_empty_escaping_atoms_vectors_and_in_memory(tmp_path, monkeypatch):
    import os

    from novelforge.config import NovelForgeConfig
    from novelforge.db.connection import connect, init_db_from_conn
    from novelforge.db.l0 import atomic_write_l0
    from novelforge.memory.maintenance import memory_health

    # 1. 空项目
    empty_db = tmp_path / "empty" / "novel.db"
    empty_db.parent.mkdir()
    empty_conn = init_db(empty_db)
    try:
        cfg_empty = NovelForgeConfig(db_path=str(empty_db))
        traced_empty: list[str] = []
        empty_conn.set_trace_callback(traced_empty.append)
        try:
            empty_health = memory_health(empty_conn, cfg_empty)
        finally:
            empty_conn.set_trace_callback(None)
        assert not any("PRAGMA DATABASE_LIST" in s.upper() for s in traced_empty)
        assert empty_health["latest_chapter"] == 0
        assert empty_health["layers"]["l0"]["chapters"] == 0
        assert empty_health["layers"]["l0"]["details"]["files_present"] == 0
        assert empty_health["layers"]["l0"]["details"]["files_missing"] == 0
        assert empty_health["layers"]["l1"]["rows"] == 0
        assert empty_health["layers"]["l1"]["details"] == {
            "anchored": 0,
            "unanchored": 0,
            "failed_chapters": 0,
            "total_rows": 0,
            "superseded": 0,
        }
        assert empty_health["layers"]["l2"]["details"]["orphan_vectors"] == 0
        assert empty_health["warnings"] == []
    finally:
        empty_conn.close()

    # 2. 混合场景：正常/缺失/路径越界/符号链接越界 + superseded/unanchored/NULL draft_id + stale/orphan vectors
    proj = tmp_path / "mixed"
    outside = tmp_path / "outside"
    proj.mkdir()
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("机密", encoding="utf-8")

    db = proj / "novel.db"
    conn = init_db(db)
    try:
        atomic_write_l0(proj / "l0", "ch0001_r00.txt", "第一章\n第二行")
        symlink_created = False
        escape_link = proj / "l0" / "escape_link.txt"
        try:
            escape_link.symlink_to(secret)
            symlink_created = True
        except OSError:
            if os.name != "nt":
                raise

        conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, l1_status, l2_status)"
            " VALUES('d1_old', 1, 0, 'l0/ch0001_old.txt', 'h', 'completed', 'completed')"
        )
        conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, l1_status, l2_status)"
            " VALUES('d1', 1, 1, 'l0/ch0001_r00.txt', 'h', 'completed', 'completed')"
        )
        conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, l1_status, l2_status)"
            " VALUES('d2_missing', 2, 0, 'l0/missing.txt', 'h', 'completed', 'completed')"
        )
        conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, l1_status, l2_status)"
            " VALUES('d3_escape', 3, 0, '../outside/secret.txt', 'h', 'failed', 'failed')"
        )
        expected_missing = 2
        if symlink_created:
            conn.execute(
                "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, l1_status, l2_status)"
                " VALUES('d4_symlink', 4, 0, 'l0/escape_link.txt', 'h', 'completed', 'completed')"
            )
            expected_missing = 3

        # l1_atoms:
        # - d1 anchored active (counted in l1_atoms, l1_chapters, l1_anchored)
        # - d1 unanchored active with invalid lines (counted in l1_atoms, NOT anchored)
        # - d2_missing active with valid lines (counted in l1_atoms, l1_chapters, NOT anchored because file missing)
        # - d1_old superseded (NOT in latest, counted in total_rows and superseded)
        # - NULL draft_id active (NOT in latest, counted in total_rows only)
        conn.execute(
            "INSERT INTO l1_atoms(id, chapter, draft_id, atom_text, source_line_start, source_line_end, status)"
            " VALUES('a1', 1, 'd1', '已锚定', 1, 2, 'active')"
        )
        conn.execute(
            "INSERT INTO l1_atoms(id, chapter, draft_id, atom_text, source_line_start, source_line_end, status)"
            " VALUES('a2', 1, 'd1', '无行号', 3, 2, 'active')"
        )
        conn.execute(
            "INSERT INTO l1_atoms(id, chapter, draft_id, atom_text, source_line_start, source_line_end, status)"
            " VALUES('a3', 2, 'd2_missing', '缺文件', 1, 1, 'active')"
        )
        conn.execute(
            "INSERT INTO l1_atoms(id, chapter, draft_id, atom_text, source_line_start, source_line_end, status)"
            " VALUES('a4', 1, 'd1_old', '已替代', 1, 1, 'superseded')"
        )
        conn.execute(
            "INSERT INTO l1_atoms(id, chapter, draft_id, atom_text, source_line_start, source_line_end, status)"
            " VALUES('a5', 1, NULL, '无draft', 1, 1, 'active')"
        )

        # l2_scenes & scene_vec: 1 usable, 1 stale, 1 orphan
        conn.execute(
            "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary,"
            " embedding_model, embedding_dim, embedding_version, indexed_at)"
            " VALUES('s_ok', 1, 0, '场景1', '摘要1', 'hash', 256, 'v1', '2026-01-01')"
        )
        conn.execute(
            "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary,"
            " embedding_model, embedding_dim, embedding_version, indexed_at)"
            " VALUES('s_stale', 1, 1, '场景2', '摘要2', 'old', 64, 'v0', '2026-01-01')"
        )
        conn.execute(
            "INSERT INTO scene_vec(scene_id, chapter, dim, vec_json, model, version)"
            " VALUES('s_ok', 1, 256, '[]', 'hash', 'v1')"
        )
        conn.execute(
            "INSERT INTO scene_vec(scene_id, chapter, dim, vec_json, model, version)"
            " VALUES('s_stale', 1, 64, '[]', 'old', 'v0')"
        )
        conn.execute(
            "INSERT INTO scene_vec(scene_id, chapter, dim, vec_json, model, version)"
            " VALUES('s_orphan', 1, 256, '[]', 'hash', 'v1')"
        )
        conn.commit()

        cfg = NovelForgeConfig(db_path=str(db))
        health = memory_health(conn, cfg)
        assert health["layers"]["l0"]["details"]["files_present"] == 1
        assert health["layers"]["l0"]["details"]["files_missing"] == expected_missing
        assert health["layers"]["l1"]["rows"] == 3
        assert health["layers"]["l1"]["chapters"] == 2
        assert health["layers"]["l1"]["details"] == {
            "anchored": 1,
            "unanchored": 2,
            "failed_chapters": 1,
            "total_rows": 5,
            "superseded": 1,
        }
        l2_details = health["layers"]["l2"]["details"]
        assert l2_details["vectors"] == 1
        assert l2_details["vector_rows"] == 3
        assert l2_details["stale_vectors"] == 1
        assert l2_details["orphan_vectors"] == 1
        assert any("L0 文件缺失" in w for w in health["warnings"])
        assert any("过期" in w for w in health["warnings"])
        assert any("孤儿记录" in w for w in health["warnings"])
    finally:
        conn.close()

    # 3. 整个 l0 目录是指向外部的符号链接时，不应抛错，所有章计为 missing，l1_atoms 仍准确统计
    esc_proj = tmp_path / "escaping_l0_proj"
    esc_proj.mkdir()
    try:
        (esc_proj / "l0").symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
    else:
        esc_conn = init_db(esc_proj / "novel.db")
        try:
            esc_conn.execute(
                "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256)"
                " VALUES('d_esc', 1, 0, 'l0/secret.txt', 'h')"
            )
            esc_conn.execute(
                "INSERT INTO l1_atoms(id, chapter, draft_id, atom_text, source_line_start, source_line_end, status)"
                " VALUES('a_esc', 1, 'd_esc', '原子', 1, 1, 'active')"
            )
            esc_conn.commit()
            esc_health = memory_health(
                esc_conn, NovelForgeConfig(db_path=str(esc_proj / "novel.db"))
            )
            assert esc_health["layers"]["l0"]["details"]["files_present"] == 0
            assert esc_health["layers"]["l0"]["details"]["files_missing"] == 1
            assert esc_health["layers"]["l1"]["rows"] == 1
            assert esc_health["layers"]["l1"]["chapters"] == 1
            assert esc_health["layers"]["l1"]["details"]["anchored"] == 0
            assert esc_health["layers"]["l1"]["details"]["unanchored"] == 1
        finally:
            esc_conn.close()

    # 4. 内存 SQLite 连接回退到 CWD
    mem_dir = tmp_path / "mem_cwd"
    mem_dir.mkdir()
    monkeypatch.chdir(mem_dir)
    atomic_write_l0(mem_dir / "l0", "ch0001_r00.txt", "内存库正文")
    mem_conn = connect(":memory:")
    init_db_from_conn(mem_conn)
    try:
        mem_conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256)"
            " VALUES('d_mem', 1, 0, 'l0/ch0001_r00.txt', 'h')"
        )
        mem_conn.commit()
        mem_health = memory_health(mem_conn, NovelForgeConfig())
        assert mem_health["layers"]["l0"]["details"]["files_present"] == 1
        assert mem_health["layers"]["l0"]["details"]["files_missing"] == 0
    finally:
        mem_conn.close()
