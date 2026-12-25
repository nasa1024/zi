"""MVP3 测试：FastAPI 端点契约 + revert + circuit breaker + bible render。

全部使用 in-memory SQLite + FakeProvider，无网络调用。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    """把 NOVELFORGE_DATA 指向临时目录，隔离每个测试的项目注册表。"""
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
    # 重置单例
    import novelforge.app.deps as deps_mod

    deps_mod._registry = None
    yield tmp_path
    deps_mod._registry = None


@pytest.fixture
def client(tmp_data):
    from novelforge.app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def project(client):
    """创建一个测试项目，返回 project_id。"""
    resp = client.post("/v1/projects", json={"name": "测试小说", "genre": "xuanhuan"})
    assert resp.status_code == 201
    return resp.json()["project_id"]


# ── 辅助 ─────────────────────────────────────────────────────────────────────


def _seed_entity(conn, name="主角"):
    from novelforge.ids import new_id

    eid = new_id("ent")
    conn.execute(
        "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?,?,?)",
        (eid, name, "character"),
    )
    conn.commit()
    return eid


def _seed_canon_fact(conn, eid, predicate="境界", obj="炼气一层", fact_type="character_trait"):
    from novelforge.ids import new_id

    fid = new_id("fact")
    rid = new_id("rev")
    # fact
    conn.execute(
        "INSERT INTO facts(id, entity_id, subject, fact_type, predicate, object,"
        "  status, valid_from_chapter, current_revision_id)"
        " VALUES(?,?,?,?,?,?,'canon',1,?)",
        (fid, eid, eid, fact_type, predicate, obj, rid),
    )
    # fact_revision (enables revert)
    conn.execute(
        "INSERT INTO fact_revisions(id, fact_id, revision_no, op, new_object, new_status,"
        "  valid_from_chapter, reason, actor, policy_mode)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (rid, fid, 1, "add", obj, "canon", 1, "init", "system", "human_gate"),
    )
    conn.commit()
    return fid, rid


def _open_project_conn(client, project_id: str) -> sqlite3.Connection:
    """通过 registry 打开项目连接（测试用）。"""
    from novelforge.app.deps import get_registry

    reg = get_registry()
    return reg.open_conn(project_id)


# ── 1. Projects CRUD ─────────────────────────────────────────────────────────


class TestProjects:
    def test_create_returns_201(self, client, tmp_data):
        r = client.post("/v1/projects", json={"name": "新书", "genre": "wuxia"})
        assert r.status_code == 201
        body = r.json()
        assert body["name"] == "新书"
        assert body["genre"] == "wuxia"
        assert "project_id" in body

    def test_list_projects(self, client, project):
        r = client.get("/v1/projects")
        assert r.status_code == 200
        ids = [p["project_id"] for p in r.json()]
        assert project in ids

    def test_get_project(self, client, project):
        r = client.get(f"/v1/projects/{project}")
        assert r.status_code == 200
        assert r.json()["project_id"] == project

    def test_get_nonexistent_returns_404(self, client, tmp_data):
        r = client.get("/v1/projects/nonexistent_id")
        assert r.status_code == 404

    def test_archive_project(self, client, project):
        r = client.delete(f"/v1/projects/{project}")
        assert r.status_code == 204
        # 归档后不出现在默认列表
        r2 = client.get("/v1/projects")
        ids = [p["project_id"] for p in r2.json()]
        assert project not in ids

    def test_list_projects_include_archived_and_restore(self, client, tmp_data, project):
        # 再创建一个活跃项目，确认活跃与归档项目都能正确区分
        active_resp = client.post("/v1/projects", json={"name": "活跃小说", "genre": "wuxia"})
        assert active_resp.status_code == 201
        active_id = active_resp.json()["project_id"]

        # 归档第一个项目
        arch_resp = client.delete(f"/v1/projects/{project}")
        assert arch_resp.status_code == 204

        # 本地 SQLite 文件必须完整保留
        project_info = client.get(f"/v1/projects/{project}")
        assert project_info.status_code == 200
        db_file = Path(project_info.json()["db_path"])
        assert db_file.exists()

        # 默认列表仅含活跃项目
        default_list = client.get("/v1/projects")
        assert default_list.status_code == 200
        default_ids = [p["project_id"] for p in default_list.json()]
        assert active_id in default_ids
        assert project not in default_ids

        # include_archived=true 包含归档项目且 archived=True
        all_list = client.get("/v1/projects", params={"include_archived": "true"})
        assert all_list.status_code == 200
        by_id = {p["project_id"]: p for p in all_list.json()}
        assert active_id in by_id and by_id[active_id]["archived"] is False
        assert project in by_id and by_id[project]["archived"] is True

        # 恢复归档项目
        restore_resp = client.post(f"/v1/projects/{project}/restore")
        assert restore_resp.status_code == 200
        restored = restore_resp.json()
        assert restored["project_id"] == project
        assert restored["archived"] is False

        # 恢复后重新出现在默认列表
        after_restore = client.get("/v1/projects")
        assert after_restore.status_code == 200
        after_ids = [p["project_id"] for p in after_restore.json()]
        assert project in after_ids

    def test_restore_nonexistent_returns_404(self, client, tmp_data):
        r = client.post("/v1/projects/nonexistent_id/restore")
        assert r.status_code == 404


# ── 2. Health ─────────────────────────────────────────────────────────────────


class TestHealth:
    def test_health(self, client, tmp_data):
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"


# ── 3. Capture ────────────────────────────────────────────────────────────────


class TestCapture:
    def test_capture_returns_candidate_ids(self, client, project):
        r = client.post(
            f"/v1/{project}/capture",
            json={
                "source_chapter": 1,
                "source_kind": "manual",
                "proposals": [
                    {
                        "op": "add",
                        "fact_type": "style",
                        "entity": None,
                        "new": {"predicate": "hair", "object": "black"},
                        "valid_from_chapter": 1,
                    },
                ],
            },
        )
        assert r.status_code == 202
        body = r.json()
        assert len(body["candidate_ids"]) == 1

    def test_capture_multiple_proposals(self, client, project):
        r = client.post(
            f"/v1/{project}/capture",
            json={
                "source_chapter": 2,
                "source_kind": "draft",
                "proposals": [
                    {"op": "add", "fact_type": "style", "new": {}, "valid_from_chapter": 2},
                    {"op": "add", "fact_type": "misc", "new": {}, "valid_from_chapter": 2},
                ],
            },
        )
        assert r.status_code == 202
        assert len(r.json()["candidate_ids"]) == 2


# ── 4. Reviews ────────────────────────────────────────────────────────────────


class TestReviews:
    def _add_candidate(self, conn, project_id, fact_type="style"):
        from novelforge.ids import new_id

        cid = new_id("cand")
        prop = json.dumps(
            {
                "op": "add",
                "fact_type": fact_type,
                "new": {"subject": "x", "predicate": "p", "object": "o"},
                "valid_from_chapter": 1,
            }
        )
        conn.execute(
            "INSERT INTO fact_candidates"
            "(candidate_id, op, entity_id, fact_type, proposal_json, status, risk_tier, source_chapter)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (cid, "add", None, fact_type, prop, "pending_review", "low", 1),
        )
        from novelforge.ids import new_id as nid

        conn.execute(
            "INSERT INTO review_queue(id, candidate_id, priority, risk_tier, reason, status)"
            " VALUES(?,?,?,?,?,?)",
            (nid("rq"), cid, 100, "low", "policy_review", "pending"),
        )
        conn.commit()
        return cid

    def test_list_reviews(self, client, project):
        conn = _open_project_conn(client, project)
        cid = self._add_candidate(conn, project)
        conn.close()

        r = client.get(f"/v1/{project}/reviews")
        assert r.status_code == 200
        ids = [item["candidate_id"] for item in r.json()]
        assert cid in ids

    def test_approve_review(self, client, project):
        conn = _open_project_conn(client, project)
        # 需要一个实体来支持 commit（entity-less style fact）
        cid = self._add_candidate(conn, project, fact_type="style")
        conn.close()

        r = client.post(f"/v1/{project}/reviews/{cid}/approve", json={"actor": "test_user"})
        assert r.status_code == 200
        body = r.json()
        assert body["candidate_id"] == cid
        assert "fact_id" in body

    def test_reject_review(self, client, project):
        conn = _open_project_conn(client, project)
        cid = self._add_candidate(conn, project)
        conn.close()

        r = client.post(
            f"/v1/{project}/reviews/{cid}/reject", json={"actor": "test_user", "reason": "证据不足"}
        )
        assert r.status_code == 204

    def test_batch_approve(self, client, project):
        conn = _open_project_conn(client, project)
        cids = [self._add_candidate(conn, project) for _ in range(2)]
        conn.close()

        r = client.post(
            f"/v1/{project}/reviews/batch_approve",
            json={"candidate_ids": cids, "actor": "batch_user"},
        )
        assert r.status_code == 200
        body = r.json()
        assert len(body["approved"]) + len(body["skipped"]) == 2


# ── 4b. Staging（暂存待审）+ approve 错误收敛 ────────────────────────────────────


class TestStaging:
    def _add_proposed(self, conn, fact_type="style", risk="medium"):
        """插入一个 proposed 态 candidate（不入 review_queue），模拟 seed 未自动晋升。"""
        from novelforge.ids import new_id

        cid = new_id("cand")
        prop = json.dumps(
            {
                "op": "add",
                "fact_type": fact_type,
                "new": {"subject": "x", "predicate": "p", "object": "o"},
                "valid_from_chapter": 1,
            }
        )
        conn.execute(
            "INSERT INTO fact_candidates"
            "(candidate_id, op, entity_id, fact_type, proposal_json, status, risk_tier, source_chapter)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (cid, "add", None, fact_type, prop, "proposed", risk, 1),
        )
        conn.commit()
        return cid

    def test_staging_lists_proposed(self, client, project):
        """proposed 态 candidate 出现在 /staging，但不在 /reviews（review_queue）。"""
        conn = _open_project_conn(client, project)
        cid = self._add_proposed(conn)
        conn.close()

        r = client.get(f"/v1/{project}/staging")
        assert r.status_code == 200
        ids = [it["candidate_id"] for it in r.json()]
        assert cid in ids

        # /reviews 查 review_queue，proposed-only candidate 不应出现
        rq = client.get(f"/v1/{project}/reviews")
        assert cid not in [it["candidate_id"] for it in rq.json()]

    def test_staging_approve_promotes(self, client, project):
        """对暂存 candidate（style，无 entity 依赖）approve → 晋升 canon。"""
        conn = _open_project_conn(client, project)
        cid = self._add_proposed(conn, fact_type="style")
        conn.close()

        r = client.post(f"/v1/{project}/reviews/{cid}/approve", json={"actor": "web"})
        assert r.status_code == 200
        # 晋升后离开暂存区
        assert cid not in [it["candidate_id"] for it in client.get(f"/v1/{project}/staging").json()]

    def test_approve_item_without_entity_returns_422(self, client, project):
        """item fact 缺前置 entity → commit 失败，端点收敛为 422 而非 500。"""
        conn = _open_project_conn(client, project)
        cid = self._add_proposed(conn, fact_type="item")
        conn.close()

        r = client.post(f"/v1/{project}/reviews/{cid}/approve", json={"actor": "web"})
        assert r.status_code == 422


# ── 5. Revert ─────────────────────────────────────────────────────────────────


class TestRevert:
    def test_revert_fact(self, client, project):
        conn = _open_project_conn(client, project)
        eid = _seed_entity(conn)
        fid, rid1 = _seed_canon_fact(conn, eid, obj="炼气一层")

        # 追加第二次修订（有前一版本才能 revert）
        from novelforge.ids import new_id

        rid2 = new_id("rev")
        conn.execute(
            "INSERT INTO fact_revisions(id, fact_id, revision_no, op,"
            "  old_object, new_object, old_status, new_status,"
            "  valid_from_chapter, reason, actor, policy_mode)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid2,
                fid,
                2,
                "update",
                "炼气一层",
                "炼气二层",
                "canon",
                "canon",
                3,
                "upgrade",
                "system",
                "human_gate",
            ),
        )
        conn.execute(
            "UPDATE facts SET object='炼气二层', current_revision_id=?, version=1 WHERE id=?",
            (rid2, fid),
        )
        conn.commit()
        conn.close()

        r = client.post(
            f"/v1/{project}/facts/{fid}/revert", json={"actor": "editor", "reason": "境界写错了"}
        )
        assert r.status_code == 200
        body = r.json()
        assert body["fact_id"] == fid
        assert "promotion_log_id" in body

    def test_revert_nonexistent_fact(self, client, project):
        r = client.post(
            f"/v1/{project}/facts/nonexistent/revert", json={"actor": "editor", "reason": "测试"}
        )
        assert r.status_code == 404


# ── 6. Bible render ───────────────────────────────────────────────────────────


class TestBible:
    def test_bible_empty_db(self, client, project):
        r = client.get(f"/v1/{project}/bible")
        assert r.status_code == 200
        body = r.json()
        assert body["is_readonly"] is True
        assert "Story Bible" in body["content"]

    def test_bible_with_facts(self, client, project):
        conn = _open_project_conn(client, project)
        eid = _seed_entity(conn, "林尘")
        _seed_canon_fact(conn, eid, predicate="境界", obj="金丹期")
        conn.close()

        r = client.get(f"/v1/{project}/bible")
        assert r.status_code == 200
        content = r.json()["content"]
        assert "林尘" in content
        assert "金丹期" in content

    def test_bible_json_format(self, client, project):
        r = client.get(f"/v1/{project}/bible?format=json")
        assert r.status_code == 200
        # content 是合法 JSON 字符串
        parsed = json.loads(r.json()["content"])
        assert "entities" in parsed


# ── 7. State query ────────────────────────────────────────────────────────────


class TestState:
    def test_state_query(self, client, project):
        conn = _open_project_conn(client, project)
        eid = _seed_entity(conn, "主角")
        from novelforge.ids import new_id

        pr_id = new_id("pr")
        conn.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?,?,?,?)",
            (pr_id, "修仙", "炼气一层", 1),
        )
        conn.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id, rank_order,"
            " change_chapter, change_type) VALUES(?,?,?,?,?,?,?)",
            (new_id("cpl"), eid, "修仙", pr_id, 1, 1, "init"),
        )
        conn.commit()
        conn.close()

        r = client.post(f"/v1/{project}/state", json={"as_of_chapter": 5})
        assert r.status_code == 200
        body = r.json()
        assert body["as_of_chapter"] == 5
        assert "主角" in body["power_ranks"]
        assert body["power_ranks"]["主角"] == "炼气一层"


# ── 8. Circuit breaker ────────────────────────────────────────────────────────


class TestCircuitBreaker:
    def test_revise_rounds_limit(self):
        from novelforge.control_plane.budget import BudgetLedger, CircuitBreaker, CircuitTripped

        ledger = BudgetLedger(max_tokens=999999, max_usd=999.0, max_revise_rounds=2)
        cb = CircuitBreaker(ledger)

        ledger.charge_revise_round()
        ledger.charge_revise_round()
        # 第3次 guard 应触发 CircuitTripped
        with pytest.raises(CircuitTripped) as exc_info:
            cb.guard(100, 100, "deepseek-v4-pro")
        assert exc_info.value.reason == "revise_rounds"

    def test_token_limit(self):
        from novelforge.control_plane.budget import BudgetLedger, CircuitBreaker, CircuitTripped

        ledger = BudgetLedger(max_tokens=1000, max_usd=999.0)
        cb = CircuitBreaker(ledger)
        with pytest.raises(CircuitTripped) as exc_info:
            cb.guard(600, 500, "deepseek-v4-pro")
        assert exc_info.value.reason == "tokens"

    def test_no_trip_within_budget(self):
        from novelforge.control_plane.budget import BudgetLedger, CircuitBreaker

        ledger = BudgetLedger(max_tokens=100_000, max_usd=10.0, max_revise_rounds=3)
        cb = CircuitBreaker(ledger)
        cb.guard(1000, 1000, "deepseek-v4-flash")  # 不应抛出


# ── 9. Pipeline run（FakeProvider）───────────────────────────────────────────


class TestPipelineRun:
    def test_pipeline_run_fake(self, client, project):
        """用 FakeProvider 跑 pipeline，验证端点不崩溃。"""
        r = client.post(
            f"/v1/{project}/pipeline/run",
            json={
                "chapter_no": 1,
                "chapter_goal": "主角觉醒",
            },
        )
        # FakeProvider 没有 api_key，应返回 200（outcome.ok 可能 False 但端点不崩溃）
        assert r.status_code == 200
        body = r.json()
        assert "run_id" in body
        assert body["chapter_no"] == 1


# ── 10. Pipeline next（「下一章」自动建议）────────────────────────────────────


class TestPipelineNext:
    def test_empty_project_starts_at_1(self, client, project):
        r = client.get(f"/v1/{project}/pipeline/next")
        assert r.status_code == 200
        body = r.json()
        assert body["next_chapter"] == 1
        assert body["last_completed_chapter"] == 0
        assert body["suggested_goal"] == ""
        assert body["sources"] == []

    def test_unknown_project_404(self, client, tmp_data):
        r = client.get("/v1/proj_nonexistent/pipeline/next")
        assert r.status_code == 404

    def test_advances_past_completed_runs(self, client, project):
        conn = _open_project_conn(client, project)
        conn.execute(
            "INSERT INTO pipeline_run(run_id, chapter, project_id, status)"
            " VALUES('run_t1', 3, ?, 'completed')",
            (project,),
        )
        # running 的章不计入
        conn.execute(
            "INSERT INTO pipeline_run(run_id, chapter, project_id, status)"
            " VALUES('run_t2', 7, ?, 'running')",
            (project,),
        )
        conn.commit()

        r = client.get(f"/v1/{project}/pipeline/next")
        assert r.status_code == 200
        body = r.json()
        assert body["last_completed_chapter"] == 3
        assert body["next_chapter"] == 4

    def test_draft_index_counts_as_completed(self, client, project):
        conn = _open_project_conn(client, project)
        conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, word_count)"
            " VALUES('draft_t1', 5, 0, 'l0/ch0005_r00.txt', 'x', 3000)",
        )
        conn.commit()

        r = client.get(f"/v1/{project}/pipeline/next")
        assert r.json()["next_chapter"] == 6

    def test_goal_assembled_from_plans(self, client, project):
        conn = _open_project_conn(client, project)
        conn.execute(
            "INSERT INTO pipeline_run(run_id, chapter, project_id, status)"
            " VALUES('run_t1', 2, ?, 'completed')",
            (project,),
        )
        # 上一章钩子 + 下一章章节卡
        conn.execute(
            "INSERT INTO chapter_cards(id, chapter, hook_text) VALUES('cc2', 2, '神秘黑袍人现身')",
        )
        conn.execute(
            "INSERT INTO chapter_cards(id, chapter, title, goal) VALUES('cc3', 3, '夜探藏经阁', '主角发现功法残页')",
        )
        # 所属卷大纲
        conn.execute(
            "INSERT INTO volumes(id, volume_no, title, synopsis, start_chapter, end_chapter)"
            " VALUES('vol1', 1, '初入宗门', '主角从凡人到外门弟子', 1, 50)",
        )
        # 到期伏笔（due <= next+2）
        conn.execute(
            "INSERT INTO foreshadow(id, label, description, state, planted_chapter, due_chapter)"
            " VALUES('fs1', '黑袍人身份', '黑袍人真实身份', 'planted', 1, 4)",
        )
        # 已计划节拍
        conn.execute(
            "INSERT INTO beats(id, chapter, seq, beat_type, summary, status)"
            " VALUES('bt1', 3, 1, 'setup', '潜入藏经阁', 'planned')",
        )
        conn.commit()

        r = client.get(f"/v1/{project}/pipeline/next")
        assert r.status_code == 200
        body = r.json()
        assert body["next_chapter"] == 3
        goal = body["suggested_goal"]
        assert "夜探藏经阁" in goal
        assert "神秘黑袍人现身" in goal
        assert "初入宗门" in goal
        assert "黑袍人身份" in goal
        assert "潜入藏经阁" in goal
        assert body["sources"] == [
            "chapter_card",
            "prev_hook",
            "volume",
            "foreshadow",
            "beats",
        ]
