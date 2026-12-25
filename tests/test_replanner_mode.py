"""Unit and API tests for mode-aware replanning (patch vs replan)."""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from novelforge.planning.models import DecisionOptionDraft
from novelforge.planning.replanner import build_replan_context, render_replan_hints
from novelforge.planning.service import GeneratedPlanWindow, PlanningService


@pytest.fixture
def conn():
    from novelforge.db.connection import init_db_from_conn

    value = sqlite3.connect(":memory:")
    value.row_factory = sqlite3.Row
    value.execute("PRAGMA foreign_keys=ON")
    init_db_from_conn(value)
    yield value
    value.close()


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "fake")
    for env_key in (
        "NOVELFORGE_API_KEY",
        "DEEPSEEK_API_KEY",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    import novelforge.app.autopilot_manager as autopilot_mod
    import novelforge.app.deps as deps_mod

    monkeypatch.setattr(deps_mod, "_DATA_ROOT", tmp_path)
    monkeypatch.setattr(deps_mod, "_REGISTRY_FILE", tmp_path / "projects.json")
    deps_mod._registry = None
    autopilot_mod._manager = None

    from novelforge.app.main import app

    with TestClient(app) as client:
        yield client

    deps_mod._registry = None
    autopilot_mod._manager = None


def _seed_replan_window(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO chapter_plan_versions(id,chapter,version,payload_json,status,activated_at)"
        " VALUES('pv-2',2,1,?,'active',datetime('now'))",
        (
            json.dumps(
                {"chapter": 2, "title": "旧第二章", "goal": "保持原节奏"}, ensure_ascii=False
            ),
        ),
    )
    conn.execute(
        "INSERT INTO chapter_plan_versions(id,chapter,version,payload_json,status,activated_at)"
        " VALUES('pv-3',3,1,?,'active',datetime('now'))",
        (json.dumps({"chapter": 3, "title": "旧第三章", "goal": "推进调查"}, ensure_ascii=False),),
    )
    conn.execute(
        "INSERT INTO chapter_cards(chapter,title,goal,status,locked,current_plan_version_id)"
        " VALUES(2,'旧第二章','保持原节奏','planned',1,'pv-2')"
    )
    conn.execute(
        "INSERT INTO chapter_cards(chapter,title,goal,status,locked,current_plan_version_id)"
        " VALUES(3,'旧第三章','推进调查','planned',0,'pv-3')"
    )
    conn.execute(
        "INSERT INTO facts(id,fact_type,subject,predicate,object,valid_from_chapter,status,current_revision_id)"
        " VALUES('fact-1','item','林默','持有','古镜',1,'canon','rev-1')"
    )
    conn.commit()


def test_build_replan_context_records_mode_and_preserves_immutable_chapters(conn):
    _seed_replan_window(conn)

    patch_ctx = build_replan_context(
        conn,
        source_chapter=1,
        horizon=3,
        reason="微调后续节奏",
        mode="patch",
    )
    replan_ctx = build_replan_context(
        conn,
        source_chapter=1,
        horizon=3,
        reason="重排后续窗口",
        mode="replan",
    )

    assert patch_ctx["mode"] == "patch"
    assert replan_ctx["mode"] == "replan"
    assert [item["chapter"] for item in patch_ctx["immutable_chapters"]] == [2]
    assert [item["chapter"] for item in replan_ctx["immutable_chapters"]] == [2]
    assert len(patch_ctx["original_plans"]) == 2
    assert len(replan_ctx["original_plans"]) == 2

    with pytest.raises(ValueError, match="unsupported replan mode"):
        build_replan_context(
            conn,
            source_chapter=1,
            horizon=3,
            reason=None,
            mode="unknown",  # type: ignore[arg-type]
        )


def test_render_replan_hints_emits_distinct_rules_for_patch_and_replan(conn):
    _seed_replan_window(conn)

    patch_ctx = build_replan_context(
        conn,
        source_chapter=1,
        horizon=3,
        reason="保留主线",
        mode="patch",
    )
    replan_ctx = build_replan_context(
        conn,
        source_chapter=1,
        horizon=3,
        reason="重写后续",
        mode="replan",
    )

    patch_hints = render_replan_hints(patch_ctx)
    replan_hints = render_replan_hints(replan_ctx)

    assert patch_hints != replan_hints
    assert "patch（局部补丁）" in patch_hints
    assert "最小必要修改" in patch_hints
    assert "original_plans" in patch_hints
    assert "replan（完整重排）" in replan_hints
    assert "完整重排与结构重组" in replan_hints
    for rendered in (patch_hints, replan_hints):
        assert "immutable_chapters" in rendered
        assert "Canon" in rendered

    overridden = render_replan_hints(patch_ctx, mode="replan")
    assert "replan（完整重排）" in overridden
    assert '"mode": "replan"' in overridden


def test_replan_after_chapter_preview_passes_distinct_mode_hints(api_client, monkeypatch):
    created = api_client.post("/v1/projects", json={"name": "模式重排测试", "genre": "xuanhuan"})
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]

    captured: list[dict] = []

    def fake_generate_window(self, conn, **kwargs):
        captured.append(kwargs)
        start = kwargs["start_chapter"]
        horizon = kwargs["horizon"]
        options = [
            DecisionOptionDraft(
                title=f"路线-{idx}",
                summary=f"候选摘要 {idx}",
                payload={
                    "route_title": f"路线-{idx}",
                    "route_summary": f"候选摘要 {idx}",
                    "chapters": [
                        {
                            "chapter": start + offset,
                            "title": f"第{start + offset}章-方案{idx}",
                            "goal": f"推进方案{idx}",
                        }
                        for offset in range(horizon)
                    ],
                },
                score=9.0 - idx,
            )
            for idx in (1, 2)
        ]
        return GeneratedPlanWindow(
            project_id=kwargs["project_id"],
            start_chapter=start,
            horizon=horizon,
            source=kwargs["source"],
            options=options,
            metadata={"fake": True},
        )

    monkeypatch.setattr(PlanningService, "generate_window", fake_generate_window)

    patch_res = api_client.post(
        f"/v1/{project_id}/chapters/1/replan",
        json={
            "mode": "patch",
            "horizon": 3,
            "preserve_locked": True,
            "reason": "只微调下一章衔接",
            "apply": False,
        },
    )
    assert patch_res.status_code == 201, patch_res.text
    assert patch_res.json()["applied"] is None
    assert patch_res.json()["decision"]["decision_id"]

    replan_res = api_client.post(
        f"/v1/{project_id}/chapters/1/replan",
        json={
            "mode": "replan",
            "horizon": 3,
            "preserve_locked": True,
            "reason": "重构未来三章走势",
            "apply": False,
        },
    )
    assert replan_res.status_code == 201, replan_res.text
    assert replan_res.json()["applied"] is None
    assert replan_res.json()["decision"]["decision_id"]

    assert len(captured) == 2
    patch_hints = captured[0]["hints"]
    replan_hints = captured[1]["hints"]
    assert patch_hints != replan_hints
    assert "patch（局部补丁）" in patch_hints
    assert '"mode": "patch"' in patch_hints
    assert "replan（完整重排）" in replan_hints
    assert '"mode": "replan"' in replan_hints
