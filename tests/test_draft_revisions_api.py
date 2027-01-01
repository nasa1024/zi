"""Tests for L0 chapter draft revision listing, inspection, and non-destructive restore."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "fake")
    monkeypatch.delenv("NOVELFORGE_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    import novelforge.app.autopilot_manager as autopilot_mod
    import novelforge.app.deps as deps_mod

    monkeypatch.setattr(deps_mod, "_DATA_ROOT", tmp_path)
    monkeypatch.setattr(deps_mod, "_REGISTRY_FILE", tmp_path / "projects.json")
    deps_mod._registry = None
    autopilot_mod._manager = None
    yield tmp_path
    deps_mod._registry = None
    autopilot_mod._manager = None


@pytest.fixture
def client(tmp_data):
    from novelforge.app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def project(client):
    response = client.post("/v1/projects", json={"name": "草稿历史测试", "genre": "xuanyi"})
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def _save_draft(client: TestClient, project_id: str, chapter: int, text: str, base_id: str | None):
    resp = client.patch(
        f"/v1/{project_id}/chapters/{chapter}/draft",
        json={"draft_text": text, "base_revision_id": base_id},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestDraftRevisionsAPI:
    def test_list_revisions_paginated_descending_with_accurate_is_current(self, client, project):
        r0 = _save_draft(client, project, 1, "第零稿：钟摆静止在午夜。", None)
        r1 = _save_draft(client, project, 1, "第一稿：林默推开站台铁门。", r0["revision_id"])
        r2 = _save_draft(client, project, 1, "第二稿：潮汐钟发出低鸣。", r1["revision_id"])

        # Another chapter should not leak into chapter 1's list.
        _save_draft(client, project, 2, "第二章正文。", None)

        page1 = client.get(f"/v1/{project}/chapters/1/draft/revisions?limit=2&offset=0")
        assert page1.status_code == 200, page1.text
        data1 = page1.json()
        assert data1["chapter"] == 1
        assert data1["total"] == 3
        assert data1["limit"] == 2
        assert data1["offset"] == 0
        assert [item["revision_round"] for item in data1["revisions"]] == [2, 1]
        assert [item["revision_id"] for item in data1["revisions"]] == [
            r2["revision_id"],
            r1["revision_id"],
        ]
        assert [item["is_current"] for item in data1["revisions"]] == [True, False]
        for item in data1["revisions"]:
            assert item["word_count"] > 0
            assert item["status"] == "draft"
            assert item["sha256"]
            assert item["created_at"]

        # Second page must NOT mark its first item as is_current.
        page2 = client.get(f"/v1/{project}/chapters/1/draft/revisions?limit=2&offset=2")
        assert page2.status_code == 200, page2.text
        data2 = page2.json()
        assert data2["total"] == 3
        assert [item["revision_round"] for item in data2["revisions"]] == [0]
        assert data2["revisions"][0]["revision_id"] == r0["revision_id"]
        assert data2["revisions"][0]["is_current"] is False

    def test_get_revision_returns_exact_text_and_enforces_isolation(self, client, project):
        r0 = _save_draft(client, project, 1, "第一章初稿原文。\n第二段细节。", None)
        r1 = _save_draft(client, project, 1, "第一章修改稿。", r0["revision_id"])
        ch2 = _save_draft(client, project, 2, "第二章初稿。", None)

        # Second project for cross-project isolation check.
        other_resp = client.post("/v1/projects", json={"name": "隔离项目", "genre": "xuanyi"})
        assert other_resp.status_code == 201
        other_project = other_resp.json()["project_id"]

        fetched = client.get(f"/v1/{project}/chapters/1/draft/revisions/{r0['revision_id']}")
        assert fetched.status_code == 200, fetched.text
        body = fetched.json()
        assert body["revision_id"] == r0["revision_id"]
        assert body["revision_round"] == 0
        assert body["draft_text"] == "第一章初稿原文。\n第二段细节。"
        assert body["is_current"] is False

        fetched_head = client.get(f"/v1/{project}/chapters/1/draft/revisions/{r1['revision_id']}")
        assert fetched_head.status_code == 200
        assert fetched_head.json()["is_current"] is True

        # Cross-chapter ID rejected with 404.
        cross_ch = client.get(f"/v1/{project}/chapters/1/draft/revisions/{ch2['revision_id']}")
        assert cross_ch.status_code == 404

        # Cross-project ID rejected with 404.
        cross_proj = client.get(
            f"/v1/{other_project}/chapters/1/draft/revisions/{r0['revision_id']}"
        )
        assert cross_proj.status_code == 404

        # Unknown ID rejected with 404.
        unknown = client.get(f"/v1/{project}/chapters/1/draft/revisions/draft_missing")
        assert unknown.status_code == 404

    def test_get_and_restore_return_404_when_l0_file_missing(self, client, project):
        from novelforge.app.deps import get_registry

        r0 = _save_draft(client, project, 1, "待删除文件的草稿。", None)
        r1 = _save_draft(client, project, 1, "当前有效草稿。", r0["revision_id"])

        registry = get_registry()
        proj = registry.get(project)
        assert proj is not None
        conn = registry.open_conn(project)
        try:
            row = conn.execute(
                "SELECT file_path FROM draft_index WHERE id=?",
                (r0["revision_id"],),
            ).fetchone()
            assert row is not None
            l0_file = Path(proj.db_path).parent / row["file_path"]
            assert l0_file.exists()
            l0_file.unlink()
        finally:
            conn.close()

        get_resp = client.get(f"/v1/{project}/chapters/1/draft/revisions/{r0['revision_id']}")
        assert get_resp.status_code == 404

        restore_resp = client.post(
            f"/v1/{project}/chapters/1/draft/revisions/{r0['revision_id']}/restore",
            json={"base_revision_id": r1["revision_id"]},
        )
        assert restore_resp.status_code == 404

    def test_restore_appends_new_head_enforces_lock_invalidates_alignment_and_is_undoable(
        self,
        client,
        project,
    ):
        from novelforge.app.deps import get_registry

        r0 = _save_draft(client, project, 1, "初版正文：站台上有雾。", None)
        r1 = _save_draft(client, project, 1, "二版正文：AI 改写后的段落。", r0["revision_id"])

        # Seed current actuals and alignment report to verify invalidation on restore.
        conn = get_registry().open_conn(project)
        try:
            conn.execute(
                "INSERT INTO chapter_actuals("
                "id, chapter, draft_id, payload_json, extractor_version, status"
                ") VALUES('act-1', 1, ?, '{}', 'v1', 'current')",
                (r1["revision_id"],),
            )
            conn.execute(
                "INSERT INTO plan_alignment_reports("
                "id, chapter, actuals_id, goal_score, beat_score, arc_score,"
                " volume_score, reveal_score, divergence_score, divergence_level,"
                " evaluator_version, status"
                ") VALUES("
                "'rep-1', 1, 'act-1', 0.9, 0.9, 0.9, 0.9, 1.0, 0.12, 'normal', 'v1', 'current'"
                ")"
            )
            conn.commit()
        finally:
            conn.close()

        # Stale base_revision_id must return HTTP 409.
        stale = client.post(
            f"/v1/{project}/chapters/1/draft/revisions/{r0['revision_id']}/restore",
            json={"base_revision_id": r0["revision_id"]},
        )
        assert stale.status_code == 409, stale.text
        details = stale.json()["error"]["details"]
        assert details["expected_revision_id"] == r0["revision_id"]
        assert details["current_revision_id"] == r1["revision_id"]

        # Valid restore appends revision_round=2 with r0's text.
        restored = client.post(
            f"/v1/{project}/chapters/1/draft/revisions/{r0['revision_id']}/restore",
            json={"base_revision_id": r1["revision_id"]},
        )
        assert restored.status_code == 200, restored.text
        r2 = restored.json()
        assert r2["chapter"] == 1
        assert r2["revision_round"] == 2
        assert r2["revision_id"] != r0["revision_id"]
        assert r2["revision_id"] != r1["revision_id"]
        assert r2["draft_text"] == "初版正文：站台上有雾。"
        assert r2["alignment_status"] == "stale"
        assert r2["restored_from_revision_id"] == r0["revision_id"]

        # Alignment and actuals rows must be superseded.
        conn = get_registry().open_conn(project)
        try:
            actual_status = conn.execute(
                "SELECT status FROM chapter_actuals WHERE id='act-1'"
            ).fetchone()["status"]
            report_status = conn.execute(
                "SELECT status FROM plan_alignment_reports WHERE id='rep-1'"
            ).fetchone()["status"]
            assert actual_status == "superseded"
            assert report_status == "superseded"
        finally:
            conn.close()

        # Undo the restore by restoring the immediately preceding revision (r1).
        undone = client.post(
            f"/v1/{project}/chapters/1/draft/revisions/{r1['revision_id']}/restore",
            json={"base_revision_id": r2["revision_id"]},
        )
        assert undone.status_code == 200, undone.text
        r3 = undone.json()
        assert r3["revision_round"] == 3
        assert r3["draft_text"] == "二版正文：AI 改写后的段落。"

        # All 4 revisions remain intact in history.
        history = client.get(f"/v1/{project}/chapters/1/draft/revisions").json()
        assert history["total"] == 4
        assert [item["revision_round"] for item in history["revisions"]] == [3, 2, 1, 0]
        assert [item["is_current"] for item in history["revisions"]] == [
            True,
            False,
            False,
            False,
        ]
