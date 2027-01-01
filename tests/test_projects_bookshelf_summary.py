"""Tests for embedded bookshelf summaries in GET /v1/projects."""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from novelforge.app.agent_runtime import _CHECKPOINT_DDL
from novelforge.app.deps import get_registry
from novelforge.coldstart import get_cold_start_manager
from novelforge.coldstart.batch import ColdStartJob


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
    import novelforge.app.deps as deps_mod
    import novelforge.coldstart.batch as batch_mod

    monkeypatch.setattr(deps_mod, "_DATA_ROOT", tmp_path)
    monkeypatch.setattr(deps_mod, "_REGISTRY_FILE", tmp_path / "projects.json")
    deps_mod._registry = None
    batch_mod._manager = None
    yield tmp_path
    deps_mod._registry = None
    batch_mod._manager = None


@pytest.fixture
def client(tmp_data):
    from novelforge.app.main import app

    with TestClient(app) as c:
        yield c


def _insert_session_checkpoint(
    conn: sqlite3.Connection,
    project_id: str,
    session_id: str,
    *,
    stage: str,
    status: str,
    next_node: str | None,
    started_at: str,
    current_chapter: int = 1,
) -> None:
    conn.execute(
        "INSERT INTO sessions(id, actor, client, started_at) VALUES(?, 'agent:guided', 'web', ?)",
        (session_id, started_at),
    )
    conn.execute(_CHECKPOINT_DDL)
    state = {
        "project_id": project_id,
        "session_id": session_id,
        "interaction_mode": "guided",
        "stage": stage,
        "status": status,
        "current_chapter": current_chapter,
    }
    conn.execute(
        "INSERT INTO agent_checkpoints(session_id, state_json, next_node) VALUES(?, ?, ?)",
        (session_id, json.dumps(state, ensure_ascii=False), next_node),
    )
    conn.commit()


def test_list_projects_embeds_latest_session_and_active_import_job(client):
    p1 = client.post("/v1/projects", json={"name": "排行测试", "genre": "xuanhuan"}).json()[
        "project_id"
    ]
    p2 = client.post("/v1/projects", json={"name": "导入失败", "genre": "xianxia"}).json()[
        "project_id"
    ]
    p3 = client.post("/v1/projects", json={"name": "已完成导入", "genre": "dushi"}).json()[
        "project_id"
    ]

    registry = get_registry()
    conn = registry.open_conn(p1)
    try:
        # Older awaiting_choice should beat newer finished session (rank 4 vs rank 1)
        _insert_session_checkpoint(
            conn,
            p1,
            "sess_await",
            stage="draft_choice",
            status="awaiting_choice",
            next_node="choose",
            started_at="2026-08-01T08:00:00Z",
            current_chapter=4,
        )
        _insert_session_checkpoint(
            conn,
            p1,
            "sess_finished",
            stage="finished",
            status="finished",
            next_node=None,
            started_at="2026-08-02T08:00:00Z",
            current_chapter=5,
        )
    finally:
        conn.close()

    mgr = get_cold_start_manager()
    mgr._jobs["csj_p1_run"] = ColdStartJob(
        job_id="csj_p1_run",
        project_id=p1,
        status="running",
        chapters_total=10,
        chapters_done=3,
        proposals_extracted=12,
        started_at="2026-08-03T10:00:00Z",
    )
    mgr._jobs["csj_p2_err"] = ColdStartJob(
        job_id="csj_p2_err",
        project_id=p2,
        status="error",
        chapters_total=5,
        chapters_done=1,
        error="import failed",
        started_at="2026-08-03T09:00:00Z",
    )
    mgr._jobs["csj_p3_done"] = ColdStartJob(
        job_id="csj_p3_done",
        project_id=p3,
        status="completed",
        chapters_total=4,
        chapters_done=4,
        started_at="2026-08-03T08:00:00Z",
    )

    resp = client.get("/v1/projects")
    assert resp.status_code == 200
    by_id = {item["project_id"]: item for item in resp.json()}

    assert by_id[p1]["latest_session"]["session_id"] == "sess_await"
    assert by_id[p1]["latest_session"]["stage"] == "draft_choice"
    assert by_id[p1]["latest_session"]["status"] == "awaiting_choice"
    assert by_id[p1]["latest_session"]["state"] == {"current_chapter": 4}
    assert by_id[p1]["active_import_job"]["job_id"] == "csj_p1_run"
    assert by_id[p1]["active_import_job"]["status"] == "running"
    assert by_id[p1]["active_import_job"]["chapters_done"] == 3

    assert by_id[p2]["latest_session"] is None
    assert by_id[p2]["active_import_job"]["job_id"] == "csj_p2_err"
    assert by_id[p2]["active_import_job"]["status"] == "error"

    assert by_id[p3]["latest_session"] is None
    assert by_id[p3]["active_import_job"] is None

    # Single-project GET must expose identical embedded summaries.
    single = client.get(f"/v1/projects/{p1}")
    assert single.status_code == 200
    assert single.json()["latest_session"]["session_id"] == "sess_await"
    assert single.json()["active_import_job"]["job_id"] == "csj_p1_run"


def test_list_projects_opens_each_sqlite_connection_once(client, monkeypatch):
    project_ids = [
        client.post("/v1/projects", json={"name": f"书目{i}", "genre": "xuanhuan"}).json()[
            "project_id"
        ]
        for i in range(5)
    ]
    registry = get_registry()
    conn = registry.open_conn(project_ids[0])
    try:
        _insert_session_checkpoint(
            conn,
            project_ids[0],
            "sess_one_conn",
            stage="story_plan",
            status="awaiting_choice",
            next_node="choose",
            started_at="2026-08-05T08:00:00Z",
        )
    finally:
        conn.close()

    opened: list[str] = []
    original_open = registry.open_conn

    def counting_open(pid: str):
        opened.append(pid)
        return original_open(pid)

    monkeypatch.setattr(registry, "open_conn", counting_open)

    resp = client.get("/v1/projects")
    assert resp.status_code == 200
    assert len(opened) == len(project_ids)
    assert sorted(opened) == sorted(project_ids)


def test_list_projects_isolates_unreadable_session_checkpoint(client):
    healthy_id = client.post("/v1/projects", json={"name": "健康书", "genre": "xuanhuan"}).json()[
        "project_id"
    ]
    corrupt_id = client.post("/v1/projects", json={"name": "损坏检查点", "genre": "wuxia"}).json()[
        "project_id"
    ]

    registry = get_registry()
    conn = registry.open_conn(healthy_id)
    try:
        _insert_session_checkpoint(
            conn,
            healthy_id,
            "sess_healthy",
            stage="post_chapter",
            status="awaiting_choice",
            next_node="choose",
            started_at="2026-08-06T08:00:00Z",
            current_chapter=2,
        )
    finally:
        conn.close()

    # Corrupt the agent_checkpoints table on corrupt_id so reading it raises OperationalError.
    corrupt_conn = registry.open_conn(corrupt_id)
    try:
        corrupt_conn.execute(
            "INSERT INTO sessions(id, actor, client, started_at)"
            " VALUES('sess_bad', 'agent:guided', 'web', '2026-08-06T08:00:00Z')"
        )
        corrupt_conn.execute("CREATE TABLE agent_checkpoints (broken_col TEXT)")
        corrupt_conn.commit()
    finally:
        corrupt_conn.close()

    resp = client.get("/v1/projects")
    assert resp.status_code == 200
    by_id = {item["project_id"]: item for item in resp.json()}

    assert by_id[healthy_id]["latest_session"]["session_id"] == "sess_healthy"
    assert by_id[corrupt_id]["latest_session"] is None


def test_list_projects_archived_preserves_embedded_fields(client):
    pid = client.post("/v1/projects", json={"name": "归档书", "genre": "xuanyi"}).json()[
        "project_id"
    ]
    assert client.delete(f"/v1/projects/{pid}").status_code == 204

    resp = client.get("/v1/projects", params={"include_archived": "true"})
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert items[0]["archived"] is True
    assert "latest_session" in items[0]
    assert "active_import_job" in items[0]
    assert items[0]["latest_session"] is None
    assert items[0]["active_import_job"] is None
