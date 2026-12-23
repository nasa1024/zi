"""P1 第二批测试：细纲契约（#7）/ 文风锚点（#9）/ 爽点循环完成率（#10）。

spec: docs/superpowers/specs/2026-06-13-p1-batch2-design.md
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def conn():
    from novelforge.db.connection import init_db_from_conn

    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    init_db_from_conn(c)
    yield c
    c.close()


# ── API fixtures（与 test_p1_core 同款）──────────────────────────────────────


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVELFORGE_DATA", str(tmp_path))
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
    resp = client.post("/v1/projects", json={"name": "P1批2测试", "genre": "xuanhuan"})
    assert resp.status_code == 201
    return resp.json()["project_id"]


# ── #7 钩子枚举与归一 ─────────────────────────────────────────────────────────


class TestHookNormalize:
    def test_exact_enum_key_passthrough(self):
        from novelforge.craft.hooks import normalize_hook_type

        assert normalize_hook_type("reversal", "ending") == "reversal"
        assert normalize_hook_type("suspense", "opening") == "suspense"

    def test_chinese_keyword_maps_to_enum(self):
        from novelforge.craft.hooks import normalize_hook_type

        assert normalize_hook_type("反转式", "ending") == "reversal"
        assert normalize_hook_type("命悬一线", "ending") == "cliffhanger"
        assert normalize_hook_type("悬念开局", "opening") == "suspense"

    def test_unrecognizable_returns_other(self):
        from novelforge.craft.hooks import normalize_hook_type

        assert normalize_hook_type("写得很好看", "ending") == "other"
        assert normalize_hook_type("", "ending") == "other"
        assert normalize_hook_type(None, "opening") == "other"

    def test_wrong_kind_enum_not_passthrough(self):
        from novelforge.craft.hooks import normalize_hook_type

        # cliffhanger 是章尾式，不在章首 7 式里
        assert normalize_hook_type("cliffhanger", "opening") == "other"

    def test_hook_label_renders_chinese(self):
        from novelforge.craft.hooks import hook_label

        assert hook_label("reversal") == "反转"
        assert hook_label("other") == "other"


# ── #7 volume_plan 生产侧 ─────────────────────────────────────────────────────


class TestVolumePlanContract:
    def test_system_prompt_lists_hook_enums(self):
        from novelforge.skills.volume_plan_skill import _SYSTEM

        for marker in (
            "target_emotion",
            "opening_hook_type",
            "hook_type",
            "expectation_score",
            "悬念",
            "反转",
            "相邻两章",
        ):
            assert marker in _SYSTEM, f"prompt 缺契约标记: {marker}"

    def test_parse_normalizes_and_clamps(self):
        from novelforge.skills.volume_plan_skill import _parse_plans

        raw = json.dumps(
            [
                {
                    "chapter": 3,
                    "title": "t",
                    "goal": "g",
                    "hook_text": "h",
                    "target_emotion": "紧张",
                    "opening_hook_type": "危机开局",
                    "hook_type": "大反转",
                    "expectation_score": 9,
                    "beats": [{"beat_type": "hook", "summary": "s"}],
                }
            ],
            ensure_ascii=False,
        )
        plans = _parse_plans(f"```plans\n{raw}\n```", 3, 3)
        assert plans[0]["opening_hook_type"] == "crisis"
        assert plans[0]["hook_type"] == "reversal"
        assert plans[0]["expectation_score"] == 5  # clamp 到 1-5
        assert plans[0]["target_emotion"] == "紧张"

    def test_parse_missing_fields_tolerant(self):
        from novelforge.skills.volume_plan_skill import _parse_plans

        raw = json.dumps(
            [{"chapter": 3, "title": "t", "goal": "g", "hook_text": "h", "beats": []}],
            ensure_ascii=False,
        )
        plans = _parse_plans(f"```plans\n{raw}\n```", 3, 3)
        assert plans[0]["hook_type"] == "other"
        assert plans[0]["expectation_score"] is None


# ── #7 消费侧：chapter_goal 注入 + 评委 ground truth ──────────────────────────


class TestContractConsumption:
    def test_chapter_goal_includes_contract_line(self, conn):
        from novelforge.app.chapter_suggest import assemble_chapter_goal

        conn.execute(
            "INSERT INTO chapter_cards(id, chapter, title, goal, target_emotion,"
            " opening_hook_type, hook_type, expectation_score)"
            " VALUES('c1', 5, '风起', '主角入城', '紧张', 'crisis', 'reversal', 4)"
        )
        conn.commit()
        goal, sources = assemble_chapter_goal(conn, 5)
        assert "细纲契约" in goal
        assert "紧张" in goal and "危机" in goal and "反转" in goal and "4/5" in goal
        assert "chapter_card_contract" in sources

    def test_chapter_goal_no_contract_when_fields_empty(self, conn):
        from novelforge.app.chapter_suggest import assemble_chapter_goal

        conn.execute(
            "INSERT INTO chapter_cards(id, chapter, title, goal) VALUES('c1', 5, 't', 'g')"
        )
        conn.commit()
        goal, sources = assemble_chapter_goal(conn, 5)
        assert "细纲契约" not in goal
        assert "chapter_card_contract" not in sources

    def test_judge_prompts_mention_contract(self):
        from novelforge.craft.candidate_judge import _JUDGE_SYSTEM, _SCORE_SYSTEM

        assert "承诺" in _JUDGE_SYSTEM
        assert "承诺" in _SCORE_SYSTEM


# ── #7 确定性检查：连续两章同型钩子 ───────────────────────────────────────────


def _seed_cards(conn, *rows):
    """rows: (chapter, hook_type)"""
    for i, (ch, ht) in enumerate(rows):
        conn.execute(
            "INSERT INTO chapter_cards(id, chapter, hook_type) VALUES(?,?,?)", (f"card{i}", ch, ht)
        )
    conn.commit()


class TestHookRepeatCheck:
    def _run(self, conn, chapter):
        from novelforge.skills.craft_check_skill import _check_hook_repeat

        return _check_hook_repeat(conn, chapter)

    def test_same_type_adjacent_warns(self, conn):
        _seed_cards(conn, (4, "reversal"), (5, "reversal"))
        issues = self._run(conn, 5)
        assert len(issues) == 1
        assert issues[0].severity == "warn"
        assert issues[0].check == "hook_repeat"

    def test_different_type_no_warn(self, conn):
        _seed_cards(conn, (4, "reversal"), (5, "cliffhanger"))
        assert self._run(conn, 5) == []

    def test_other_or_missing_skipped(self, conn):
        _seed_cards(conn, (4, "other"), (5, "other"))
        assert self._run(conn, 5) == []
        assert self._run(conn, 99) == []  # 无卡

    def test_null_hook_type_skipped(self, conn):
        _seed_cards(conn, (4, None), (5, "reversal"))
        assert self._run(conn, 5) == []


# ── #9 style_anchors API ─────────────────────────────────────────────────────


class TestStyleAnchorApi:
    def test_crud_roundtrip(self, client, project):
        r = client.post(
            f"/v1/{project}/style-anchors",
            json={
                "emotion": "紧张",
                "title": "某书第3章",
                "content": "刀光一闪。" * 20,
                "rights_confirmed": True,
            },
        )
        assert r.status_code == 201
        aid = r.json()["id"]
        rows = client.get(f"/v1/{project}/style-anchors", params={"emotion": "紧张"}).json()
        assert len(rows) == 1 and rows[0]["enabled"] is True
        r = client.patch(f"/v1/{project}/style-anchors/{aid}", json={"enabled": False})
        assert r.json()["enabled"] is False
        assert client.delete(f"/v1/{project}/style-anchors/{aid}").status_code == 204
        assert client.get(f"/v1/{project}/style-anchors").json() == []

    def test_content_length_validated(self, client, project):
        r = client.post(f"/v1/{project}/style-anchors", json={"emotion": "x", "content": "短"})
        assert r.status_code == 422

    def test_rights_confirmation_required(self, client, project):
        r = client.post(
            f"/v1/{project}/style-anchors",
            json={
                "emotion": "紧张",
                "content": "这是一段用于测试的足够长文风锚点。" * 8,
            },
        )
        assert r.status_code == 422

    def test_language_rights_and_profile_tags_roundtrip(self, client, project):
        created = client.post(
            f"/v1/{project}/style-anchors",
            json={
                "emotion": "suspense",
                "content": "A licensed reference passage with controlled suspense. " * 3,
                "language": "en-US",
                "source_type": "licensed",
                "source_note": "Licensed for project use",
                "rights_confirmed": True,
                "profile_tags": ["mystery"],
            },
        )
        assert created.status_code == 201
        body = created.json()
        assert body["language"] == "en-US"
        assert body["rights_confirmed"] is True
        assert body["profile_tags"] == ["mystery"]

        rows = client.get(
            f"/v1/{project}/style-anchors",
            params={"language": "en-US"},
        ).json()
        assert [row["id"] for row in rows] == [body["id"]]

    def test_patch_missing_404(self, client, project):
        r = client.patch(f"/v1/{project}/style-anchors/nope", json={"enabled": False})
        assert r.status_code == 404


# ── #9 锚点选取与注入 ─────────────────────────────────────────────────────────


def _seed_anchor(conn, emotion, content, enabled=1):
    from novelforge.ids import new_id

    aid = new_id("anchor")
    conn.execute(
        "INSERT INTO style_anchors("
        "id, emotion, content, enabled, rights_confirmed) VALUES(?,?,?,?,1)",
        (aid, emotion, content, enabled),
    )
    conn.commit()
    return aid


class TestStyleAnchorPick:
    def test_exact_emotion_match(self, conn):
        from novelforge.craft.style_anchor import pick_style_anchors

        _seed_anchor(conn, "紧张", "刀光一闪，他后背瞬间绷紧。" * 10)
        picked = pick_style_anchors(conn, "紧张")
        assert len(picked) == 1
        assert picked[0]["emotion"] == "紧张"

    def test_fuzzy_emotion_match_bigram(self, conn):
        from novelforge.craft.style_anchor import pick_style_anchors

        _seed_anchor(conn, "紧张刺激", "内容" * 50)
        picked = pick_style_anchors(conn, "紧张")
        assert len(picked) == 1

    def test_no_match_returns_empty_fail_fast(self, conn):
        from novelforge.craft.style_anchor import pick_style_anchors

        _seed_anchor(conn, "悲怆", "内容" * 50)
        assert pick_style_anchors(conn, "扬眉吐气") == []  # 不退化为随便选

    def test_empty_emotion_returns_empty(self, conn):
        from novelforge.craft.style_anchor import pick_style_anchors

        _seed_anchor(conn, "紧张", "内容" * 50)
        assert pick_style_anchors(conn, "") == []
        assert pick_style_anchors(conn, None) == []

    def test_disabled_excluded_and_limit_2(self, conn):
        from novelforge.craft.style_anchor import pick_style_anchors

        _seed_anchor(conn, "紧张", "A" * 100, enabled=0)
        for i in range(3):
            _seed_anchor(conn, "紧张", f"B{i}" * 60)
        picked = pick_style_anchors(conn, "紧张")
        assert len(picked) == 2
        assert all("A" not in p["content"] for p in picked)

    def test_render_block_format(self, conn):
        from novelforge.craft.style_anchor import pick_style_anchors, render_anchor_block

        _seed_anchor(conn, "紧张", "刀光一闪。" * 20)
        block = render_anchor_block(pick_style_anchors(conn, "紧张"))
        assert "文风参考" in block and "禁止照搬" in block and "紧张" in block
        assert render_anchor_block([]) == ""


class TestStyleAnchorInjection:
    def _run_draft(self, conn, workspace):
        from novelforge.control_plane.budget import BudgetLedger
        from novelforge.control_plane.llm.fake_provider import FakeProvider
        from novelforge.control_plane.llm.gateway import LLMGateway
        from novelforge.control_plane.skill_base import SkillContext
        from novelforge.skills.chapter_draft_skill import ChapterDraftSkill

        provider = FakeProvider(
            responses=["```draft\n" + "正文" * 600 + "\n```\n```proposals\n[]\n```"]
        )
        gw = LLMGateway(provider, BudgetLedger())
        ctx = SkillContext(
            "proj", 1, "auto_promote", 0, BudgetLedger(), gw, conn, workspace=workspace
        )
        ChapterDraftSkill().run(ctx)
        # FakeProvider.calls 记录全部调用——取唯一一次 draft 调用的 user 消息
        return provider.calls[0]["messages"][-1].content

    def test_draft_prompt_contains_anchor_block(self, conn):
        sent = self._run_draft(
            conn,
            {
                "beats": [{"beat_type": "hook", "summary": "s"}],
                "style_anchor_block": (
                    "## 文风参考（仿其笔触与节奏，禁止照搬内容/人名/情节）\n【参考段 1】测试锚点"
                ),
            },
        )
        assert "文风参考" in sent and "测试锚点" in sent
        # 锚点块在本章任务之前（动态段，不挤进稳定前缀逻辑）
        assert sent.index("文风参考") < sent.index("本章任务")

    def test_draft_prompt_clean_without_anchor(self, conn):
        sent = self._run_draft(conn, {"beats": [{"beat_type": "hook", "summary": "s"}]})
        assert "文风参考" not in sent


# ── #10 爽点循环完成率 ────────────────────────────────────────────────────────


class TestPayoffLoopRate:
    def test_three_evidence_sources_close_loop(self, conn):
        from novelforge.app.api.orchestrator import _payoff_closed_chapters
        from novelforge.ids import new_id

        # 章1：伏笔 payoff
        conn.execute(
            "INSERT INTO foreshadow(id, label, description, planted_chapter)"
            " VALUES('f1', 'l', 'd', 1)"
        )
        conn.execute(
            "INSERT INTO foreshadow_log(id, foreshadow_id, chapter, action)"
            " VALUES('fl1', 'f1', 1, 'payoff')"
        )
        # 章2：境界突破
        eid = new_id("ent")
        conn.execute(
            "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?, '陆天', 'character')",
            (eid,),
        )
        conn.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order)"
            " VALUES('pr1', '修真', '筑基', 2)"
        )
        conn.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id,"
            " rank_order, change_chapter, change_type)"
            " VALUES('cpl1', ?, '修真', 'pr1', 2, 2, 'breakthrough')",
            (eid,),
        )
        # 章3：获得道具
        iid = new_id("ent")
        conn.execute(
            "INSERT INTO entities(id, canonical_name, entity_type) VALUES(?, '玄铁剑', 'item')",
            (iid,),
        )
        conn.execute(
            "INSERT INTO item_log(id, item_entity_id, quantity_delta,"
            " change_chapter, change_type) VALUES('il1', ?, 1, 3, 'acquire')",
            (iid,),
        )
        # 章4：injury_drop / consume 不算爽点
        conn.execute(
            "INSERT INTO character_power_log(id, entity_id, system_name, rank_id,"
            " rank_order, change_chapter, change_type)"
            " VALUES('cpl2', ?, '修真', 'pr1', 1, 4, 'injury_drop')",
            (eid,),
        )
        conn.execute(
            "INSERT INTO item_log(id, item_entity_id, quantity_delta,"
            " change_chapter, change_type) VALUES('il2', ?, -1, 4, 'consume')",
            (iid,),
        )
        conn.commit()
        assert _payoff_closed_chapters(conn) == {1, 2, 3}

    def test_empty_db_returns_empty(self, conn):
        from novelforge.app.api.orchestrator import _payoff_closed_chapters

        assert _payoff_closed_chapters(conn) == set()

    def test_stats_endpoint_exposes_payoff_fields(self, client, project):
        body = client.get(f"/v1/{project}/pipeline/stats").json()
        assert "payoff_loop_rate" in body
        assert body["payoff_loop_rate"] is None  # 无完成章 → None
