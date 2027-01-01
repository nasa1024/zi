"""MVP5 冷启动反向抽取测试（FakeProvider，无网络）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
    # 确保无 API key → 使用 FakeProvider
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("NOVELFORGE_API_KEY", raising=False)
    import novelforge.app.autopilot_manager as ap_mod
    import novelforge.app.deps as deps_mod

    deps_mod._registry = None
    ap_mod._manager = None
    yield tmp_path
    deps_mod._registry = None
    ap_mod._manager = None


@pytest.fixture
def client(tmp_data):
    from novelforge.app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def project(client):
    resp = client.post("/v1/projects", json={"name": "冷启动测试", "genre": "xuanhuan"})
    assert resp.status_code == 201
    return resp.json()["project_id"]


# ── 冷启动测试 ────────────────────────────────────────────────────────────────


class TestColdStart:
    def test_cold_start_basic(self, client, project):
        """单章冷启动：返回 202，候选进入 staging。"""
        r = client.post(
            f"/v1/{project}/cold_start",
            json={
                "chapters": [
                    {
                        "chapter_no": 1,
                        "text": "陆天突破了筑基境，获得了天道之眼，击败了师兄赵猛。",
                    }
                ],
                "actor": "test_cold",
            },
        )
        assert r.status_code == 202
        body = r.json()
        assert body["chapters_processed"] == 1
        assert isinstance(body["candidate_ids"], list)
        assert isinstance(body["atom_ids"], list)
        assert len(body["atom_ids"]) == 1

    def test_cold_start_multi_chapter(self, client, project):
        """多章冷启动：每章产生独立 atom。"""
        r = client.post(
            f"/v1/{project}/cold_start",
            json={
                "chapters": [
                    {"chapter_no": 1, "text": "第一章内容：主角觉醒。"},
                    {"chapter_no": 2, "text": "第二章内容：主角拜师。"},
                    {"chapter_no": 3, "text": "第三章内容：第一次战斗。"},
                ],
                "actor": "batch_extract",
            },
        )
        assert r.status_code == 202
        body = r.json()
        assert body["chapters_processed"] == 3
        assert len(body["atom_ids"]) == 3

    def test_cold_start_candidates_in_staging(self, client, project):
        """提案应全部以 proposed 状态进入 fact_candidates，不自动 canon。"""
        client.post(
            f"/v1/{project}/cold_start",
            json={
                "chapters": [{"chapter_no": 1, "text": "主角陆天，修炼境界：炼气一层。"}],
                "actor": "test",
            },
        )
        # 直接查库
        from novelforge.app.deps import get_registry

        conn = get_registry().open_conn(project)
        rows = conn.execute("SELECT status, source_skill FROM fact_candidates").fetchall()
        conn.close()
        # 所有 cold_start 来的候选必须是 proposed，不能是 canon
        for row in rows:
            if row["source_skill"] == "cold_extract":
                assert row["status"] == "proposed", (
                    f"cold_start 候选不应自动 canon，实际 status={row['status']}"
                )

    def test_cold_start_atoms_cold_start_flag(self, client, project):
        """l1_atoms 中 cold_start=1。"""
        r = client.post(
            f"/v1/{project}/cold_start",
            json={
                "chapters": [{"chapter_no": 5, "text": "某章文本。"}],
                "actor": "test",
            },
        )
        atom_ids = r.json()["atom_ids"]
        from novelforge.app.deps import get_registry

        conn = get_registry().open_conn(project)
        for aid in atom_ids:
            row = conn.execute(
                "SELECT cold_start, draft_id, source_line_start, source_line_end, status"
                " FROM l1_atoms WHERE id=?",
                (aid,),
            ).fetchone()
            assert row is not None
            assert row["cold_start"] == 1
            assert row["draft_id"] is not None
            assert row["source_line_start"] == 1
            assert row["source_line_end"] >= 1
            assert row["status"] == "active"
        conn.close()

    def test_repeating_same_cold_start_is_idempotent_for_current_source(self, client, project):
        payload = {
            "chapters": [{"chapter_no": 2, "text": "同一份存量正文重复导入。"}],
            "actor": "test",
        }
        first = client.post(f"/v1/{project}/cold_start", json=payload)
        second = client.post(f"/v1/{project}/cold_start", json=payload)
        assert first.status_code == second.status_code == 202
        assert first.json()["atom_ids"] == second.json()["atom_ids"]

        from novelforge.app.deps import get_registry

        conn = get_registry().open_conn(project)
        try:
            assert (
                conn.execute("SELECT COUNT(*) FROM draft_index WHERE chapter=2").fetchone()[0] == 1
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM l1_atoms WHERE chapter=2"
                    " AND atom_type='cold_start_source' AND status='active'"
                ).fetchone()[0]
                == 1
            )
        finally:
            conn.close()

    def test_cold_start_project_not_found(self, client, tmp_data):
        r = client.post(
            "/v1/nonexistent/cold_start",
            json={
                "chapters": [{"chapter_no": 1, "text": "test"}],
                "actor": "x",
            },
        )
        assert r.status_code == 404

    def test_cold_start_empty_chapters_validation(self, client, project):
        """chapters 不能为空数组（min_length=1）。"""
        r = client.post(
            f"/v1/{project}/cold_start",
            json={
                "chapters": [],
                "actor": "x",
            },
        )
        assert r.status_code == 422

    def test_cold_start_preview_stateless_without_projects(self, client, tmp_data, monkeypatch):
        """POST /v1/cold_start/preview 无需项目即可切章预览，且不创建任何项目。"""
        import novelforge.app.deps as deps_mod

        monkeypatch.setattr(deps_mod, "_DATA_ROOT", tmp_data)
        monkeypatch.setattr(deps_mod, "_REGISTRY_FILE", tmp_data / "projects.json")
        deps_mod._registry = None

        manuscript = "第一章 初入山门\n陆天踏入青云宗。\n\n第二章 试炼\n他通过了外门考核。"
        r = client.post("/v1/cold_start/preview", json={"full_text": manuscript})
        assert r.status_code == 200
        body = r.json()
        assert body["chapters_total"] == 2
        assert len(body["chapters"]) == 2
        assert body["chapters"][0]["chapter_no"] == 1
        assert "初入山门" in body["chapters"][0]["title"]
        assert body["chapters"][0]["chars"] > 0
        assert body["chapters"][1]["chapter_no"] == 2

        # Registry must remain empty
        projects = client.get("/v1/projects")
        assert projects.status_code == 200
        assert projects.json() == []

    def test_cold_start_preview_with_chapters_list(self, client, tmp_data):
        r = client.post(
            "/v1/cold_start/preview",
            json={
                "chapters": [
                    {"chapter_no": 1, "text": "第一章正文内容。"},
                    {"chapter_no": 2, "text": "第二章正文内容。"},
                ]
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["chapters_total"] == 2
        assert body["chapters"][0]["title"] == "第 1 章"
        assert body["chapters"][1]["title"] == "第 2 章"

    @pytest.mark.parametrize(
        "payload",
        [
            {"full_text": ""},
            {"full_text": "   \n\t  "},
            {},
        ],
    )
    def test_cold_start_preview_empty_text_returns_422(self, client, tmp_data, payload):
        r = client.post("/v1/cold_start/preview", json=payload)
        assert r.status_code == 422

    def test_cold_start_import_dry_run_preserved(self, client, project):
        """保留 POST /v1/{project_id}/cold_start/import dry_run=True 行为。"""
        r = client.post(
            f"/v1/{project}/cold_start/import",
            json={
                "full_text": "第一章 开端\n正文一。\n第二章 发展\n正文二。",
                "dry_run": True,
            },
        )
        assert r.status_code == 202
        body = r.json()
        assert body["chapters_total"] == 2
        assert len(body["chapters"]) == 2

    def test_cold_start_import_dedups_before_write_transaction(self, client, project, monkeypatch):
        """ColdStartJobManager._run 应在写事务开启前完成去重，不持锁扫库。"""
        import time

        import novelforge.coldstart.batch as batch_mod

        real_dedup = batch_mod.dedup_proposals
        observed: list[dict] = []

        def spy_dedup(proposals, conn=None, *, near_threshold=0.6, language="zh-CN"):
            l1_count = (
                conn.execute("SELECT COUNT(*) FROM l1_atoms").fetchone()[0]
                if conn is not None
                else None
            )
            observed.append(
                {
                    "in_transaction": conn.in_transaction if conn is not None else None,
                    "l1_count": l1_count,
                }
            )
            return real_dedup(
                proposals,
                conn,
                near_threshold=near_threshold,
                language=language,
            )

        monkeypatch.setattr(batch_mod, "dedup_proposals", spy_dedup)

        r = client.post(
            f"/v1/{project}/cold_start/import",
            json={
                "full_text": "第一章 开端\n陆天踏入青云宗。\n\n第二章 试炼\n他通过了外门考核。",
                "dry_run": False,
            },
        )
        assert r.status_code == 202
        job_id = r.json()["job_id"]

        deadline = time.monotonic() + 10.0
        status = None
        while time.monotonic() < deadline:
            poll = client.get(f"/v1/{project}/cold_start/jobs/{job_id}")
            assert poll.status_code == 200
            status = poll.json()["status"]
            if status in ("completed", "error"):
                break
            time.sleep(0.05)

        assert status == "completed"
        assert len(observed) == 1
        assert observed[0]["in_transaction"] is False
        assert observed[0]["l1_count"] == 0

    def test_english_dedup_preloaded_scales_with_single_facts_query(self):
        """英文大批量去重仅执行一次 facts 查询，无逐提案全表扫描。"""
        import sqlite3
        import time

        from novelforge.coldstart import dedup_proposals
        from novelforge.db.connection import init_db_from_conn

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db_from_conn(conn)
        try:
            canon_rows = [
                (
                    f"f_{i}",
                    "character_trait",
                    f"Character{i}",
                    "Role",
                    f"Title {i}",
                    "canon",
                    1,
                    f"f_{i}",
                )
                for i in range(2000)
            ]
            conn.executemany(
                "INSERT INTO facts(id, fact_type, subject, predicate, object, status,"
                " valid_from_chapter, current_revision_id) VALUES(?,?,?,?,?,?,?,?)",
                canon_rows,
            )
            conn.commit()

            proposals = [
                {
                    "fact_type": "character_trait",
                    "entity": f"character{i}",
                    "new": {"predicate": "role", "object": f"title {i}"},
                }
                for i in range(500)
            ] + [
                {
                    "fact_type": "character_trait",
                    "entity": f"NewHero{i}",
                    "new": {"predicate": "role", "object": f"wanderer {i}"},
                }
                for i in range(500)
            ]

            queries: list[str] = []
            conn.set_trace_callback(queries.append)
            t0 = time.perf_counter()
            kept, dropped = dedup_proposals(proposals, conn, language="en-US")
            elapsed = time.perf_counter() - t0
            conn.set_trace_callback(None)

            facts_queries = [q for q in queries if "facts" in q.lower()]
            assert len(facts_queries) == 1
            assert dropped == 500
            assert len(kept) == 500
            assert elapsed < 2.0
        finally:
            conn.close()
