"""M4 测试：④ volume_plan 卷级批量预规划。全部 FakeProvider，无网络。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from novelforge.skills.volume_plan_skill import _parse_plans

# ── fixtures ──────────────────────────────────────────────────────────────────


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
    resp = client.post("/v1/projects", json={"name": "M4测试", "genre": "xuanhuan"})
    assert resp.status_code == 201
    return resp.json()["project_id"]


def _open_conn(project_id):
    from novelforge.app.deps import get_registry

    return get_registry().open_conn(project_id)


def _plans_response(chapters: list[int]) -> str:
    items = []
    for ch in chapters:
        items.append(
            {
                "chapter": ch,
                "title": f"第{ch}章标题",
                "goal": f"第{ch}章目标：主角遭遇冲突并爆发爽点",
                "hook_text": f"第{ch}章末黑影逼近",
                "beats": [
                    {"beat_type": "setup", "summary": "铺垫", "value_axis": "平静→紧张"},
                    {"beat_type": "turn", "summary": "转折", "value_axis": "紧张→危机"},
                    {"beat_type": "hook", "summary": "钩子", "value_axis": "危机→悬念"},
                ],
            }
        )
    return "```plans\n" + json.dumps(items, ensure_ascii=False) + "\n```"


def _patch_gateway(monkeypatch, response_text: str, captured_cfg: dict | None = None):
    """让 volumes API 的 build_gateway 返回 FakeProvider 网关。"""
    import novelforge.control_plane.llm.factory as factory_mod
    from novelforge.control_plane.budget import BudgetLedger
    from novelforge.control_plane.llm.fake_provider import FakeProvider
    from novelforge.control_plane.llm.gateway import LLMGateway

    def fake_build(cfg, ledger=None):
        if captured_cfg is not None:
            captured_cfg.update(
                {
                    "enable_l2": cfg.memory.enable_l2,
                    "l2_every_n_chapters": cfg.memory.l2_every_n_chapters,
                }
            )
        return LLMGateway(
            FakeProvider(responses=[response_text]),
            BudgetLedger(max_tokens=1_000_000, max_usd=10.0),
        )

    monkeypatch.setattr(factory_mod, "build_gateway", fake_build)


def _create_volume(client, project, *, start=1, end=10):
    r = client.post(
        f"/v1/{project}/volumes",
        json={
            "volume_no": 1,
            "title": "初入宗门",
            "synopsis": "主角从凡人到外门弟子",
            "start_chapter": start,
            "end_chapter": end,
        },
    )
    assert r.status_code == 201


# ── _parse_plans 单元测试 ─────────────────────────────────────────────────────


class TestParsePlans:
    def test_normal_block(self):
        plans = _parse_plans(_plans_response([1, 2, 3]), 1, 3)
        assert [p["chapter"] for p in plans] == [1, 2, 3]
        assert plans[0]["hook_text"] == "第1章末黑影逼近"
        assert plans[0]["beats"][0]["seq"] == 1

    def test_out_of_range_filtered(self):
        plans = _parse_plans(_plans_response([1, 2, 99]), 1, 3)
        assert [p["chapter"] for p in plans] == [1, 2]

    def test_truncated_json_rescued(self):
        full = json.dumps(
            [{"chapter": 1, "title": "t", "goal": "g", "hook_text": "h", "beats": []}],
            ensure_ascii=False,
        )
        truncated = "```plans\n" + full[:-1]  # 去掉收尾 ]
        plans = _parse_plans(truncated, 1, 3)
        assert len(plans) == 1

    def test_invalid_beat_type_dropped(self):
        raw = (
            "```plans\n"
            '[{"chapter":1,"title":"t","goal":"g","hook_text":"h",'
            '"beats":[{"beat_type":"bogus","summary":"x"},'
            '{"beat_type":"hook","summary":"y"}]}]\n```'
        )
        plans = _parse_plans(raw, 1, 1)
        assert len(plans[0]["beats"]) == 1
        assert plans[0]["beats"][0]["beat_type"] == "hook"

    def test_garbage_returns_empty(self):
        assert _parse_plans("不是 JSON", 1, 3) == []


# ── API 集成测试 ──────────────────────────────────────────────────────────────


class TestVolumePlanAPI:
    def test_plan_honors_project_memory_settings_and_env(
        self,
        client,
        project,
        monkeypatch,
    ):
        _create_volume(client, project)
        patched = client.patch(
            f"/v1/{project}/memory/settings",
            json={"enable_l2": False, "enable_summaries": False, "summary_window_chapters": 9},
        )
        assert patched.status_code == 200
        monkeypatch.setenv("NOVELFORGE_L2_EVERY_N", "7")

        import novelforge.memory.recall as recall_mod

        original_gather = recall_mod.gather_hard_context
        recall_args: dict = {}

        def gather_spy(*args, **kwargs):
            recall_args.update(kwargs)
            return original_gather(*args, **kwargs)

        monkeypatch.setattr(recall_mod, "gather_hard_context", gather_spy)
        captured_cfg: dict = {}
        _patch_gateway(monkeypatch, _plans_response([1]), captured_cfg)

        response = client.post(
            f"/v1/{project}/volumes/1/plan",
            json={"from_chapter": 1, "to_chapter": 1},
        )
        assert response.status_code == 200, response.text
        assert recall_args["enable_summaries"] is False
        assert recall_args["summary_window"] == 9
        assert captured_cfg["enable_l2"] is False
        assert captured_cfg["l2_every_n_chapters"] == 7

    def test_plan_persists_cards_and_feeds_next_suggestion(self, client, project, monkeypatch):
        _create_volume(client, project)
        _patch_gateway(monkeypatch, _plans_response([1, 2, 3]))

        r = client.post(f"/v1/{project}/volumes/1/plan", json={"to_chapter": 3})
        assert r.status_code == 200
        body = r.json()
        assert body["error"] is None
        assert [c["chapter"] for c in body["planned"]] == [1, 2, 3]
        assert body["planned"][0]["beats"][-1]["beat_type"] == "hook"

        # 章节卡入库 → /pipeline/next 立即变为大纲驱动
        nxt = client.get(f"/v1/{project}/pipeline/next").json()
        assert nxt["next_chapter"] == 1
        assert "chapter_card" in nxt["sources"]
        assert "第1章目标" in nxt["suggested_goal"]
        assert "beats" in nxt["sources"]

    def test_drafted_chapter_protected(self, client, project, monkeypatch):
        """已有草稿/已非 planned 的章不被覆盖。"""
        _create_volume(client, project)
        conn = _open_conn(project)
        conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, word_count)"
            " VALUES('d1', 2, 0, 'l0/ch0002_r00.txt', 'x', 3000)",
        )
        conn.execute(
            "INSERT INTO chapter_cards(id, chapter, title, goal, status)"
            " VALUES('cc2', 2, '已写章', '已写目标', 'drafted')",
        )
        conn.commit()
        conn.close()

        _patch_gateway(monkeypatch, _plans_response([1, 2, 3]))
        r = client.post(f"/v1/{project}/volumes/1/plan", json={"from_chapter": 1, "to_chapter": 3})
        body = r.json()
        assert body["skipped"] == [2]
        assert [c["chapter"] for c in body["planned"]] == [1, 3]

        conn = _open_conn(project)
        row = conn.execute("SELECT goal FROM chapter_cards WHERE chapter=2").fetchone()
        conn.close()
        assert row["goal"] == "已写目标"  # 未被覆盖

    def test_range_clamped_to_10_chapters(self, client, project, monkeypatch):
        _create_volume(client, project, start=1, end=50)
        _patch_gateway(monkeypatch, _plans_response(list(range(1, 11))))
        r = client.post(f"/v1/{project}/volumes/1/plan", json={})
        body = r.json()
        assert body["from_chapter"] == 1
        assert body["to_chapter"] == 10  # ≤10 章

    def test_replan_overwrites_planned(self, client, project, monkeypatch):
        _create_volume(client, project)
        _patch_gateway(monkeypatch, _plans_response([1]))
        assert client.post(f"/v1/{project}/volumes/1/plan", json={"to_chapter": 1}).json()[
            "planned"
        ]

        # 二次规划：同章 planned 卡可被覆盖，beats 不重复堆积
        _patch_gateway(monkeypatch, _plans_response([1]))
        r2 = client.post(f"/v1/{project}/volumes/1/plan", json={"to_chapter": 1})
        assert r2.status_code == 200
        conn = _open_conn(project)
        n_beats = conn.execute(
            "SELECT COUNT(*) AS n FROM beats WHERE chapter=1 AND status='planned'"
        ).fetchone()["n"]
        n_cards = conn.execute(
            "SELECT COUNT(*) AS n FROM chapter_cards WHERE chapter=1"
        ).fetchone()["n"]
        conn.close()
        assert n_beats == 3
        assert n_cards == 1

    def test_volume_without_start_422(self, client, project):
        r = client.post(f"/v1/{project}/volumes", json={"volume_no": 1, "title": "无起点卷"})
        assert r.status_code == 201
        r2 = client.post(f"/v1/{project}/volumes/1/plan", json={})
        assert r2.status_code == 422

    def test_patch_card(self, client, project, monkeypatch):
        _create_volume(client, project)
        _patch_gateway(monkeypatch, _plans_response([1]))
        client.post(f"/v1/{project}/volumes/1/plan", json={"to_chapter": 1})

        r = client.patch(f"/v1/{project}/chapter-cards/1", json={"goal": "人工改后的目标"})
        assert r.status_code == 200
        assert r.json()["goal"] == "人工改后的目标"

        nxt = client.get(f"/v1/{project}/pipeline/next").json()
        assert "人工改后的目标" in nxt["suggested_goal"]

    def test_patch_missing_card_404(self, client, project):
        r = client.patch(f"/v1/{project}/chapter-cards/99", json={"goal": "x"})
        assert r.status_code == 404


class TestListChapterCards:
    @staticmethod
    def _seed_cards_and_beats(project_id: str) -> None:
        conn = _open_conn(project_id)
        try:
            cards = [
                (
                    "cc1",
                    1,
                    "第一章",
                    "目标1",
                    "钩子1",
                    "planned",
                    "紧张",
                    "悬念",
                    "反转",
                    4,
                    2,
                    1,
                    "dec-1",
                    None,
                    json.dumps(["arc-a"]),
                    json.dumps(["kr-1"]),
                    json.dumps(["ms-1"]),
                    json.dumps(["adv-1"]),
                    json.dumps(["res-1"]),
                    json.dumps(["ent-1"]),
                    json.dumps(["no-rev-1"]),
                    json.dumps(["no-res-1"]),
                    json.dumps(["forbid-1"]),
                    json.dumps({"hp": 80}),
                    json.dumps(["ok-1"]),
                ),
                (
                    "cc2",
                    2,
                    "第二章",
                    "目标2",
                    "钩子2",
                    "drafted",
                    "燃",
                    None,
                    "悬念",
                    5,
                    1,
                    0,
                    None,
                    None,
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "{}",
                    "[]",
                ),
                (
                    "cc3",
                    3,
                    "第三章（无节拍）",
                    "目标3",
                    None,
                    "planned",
                    None,
                    None,
                    None,
                    None,
                    1,
                    0,
                    None,
                    None,
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "{}",
                    "[]",
                ),
                (
                    "cc5",
                    5,
                    "第五章",
                    "目标5",
                    "钩子5",
                    "planned",
                    "压抑",
                    "危机",
                    "伏笔",
                    3,
                    1,
                    1,
                    "dec-5",
                    None,
                    json.dumps(["arc-b"]),
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    "[]",
                    json.dumps({"loc": "山门"}),
                    "[]",
                ),
            ]
            conn.executemany(
                "INSERT INTO chapter_cards("
                " id, chapter, title, goal, hook_text, status,"
                " target_emotion, opening_hook_type, hook_type, expectation_score,"
                " plan_version, locked, source_decision_id, current_plan_version_id,"
                " arc_targets_json, volume_kr_targets_json, milestone_targets_json,"
                " must_advance_json, must_resolve_json, must_include_entities_json,"
                " must_not_reveal_json, must_not_resolve_json,"
                " forbidden_state_changes_json, target_state_json, success_criteria_json"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                cards,
            )
            beats = [
                # Chapter 1: 2 planned beats (inserted out of seq order) + 1 drafted beat
                (
                    "b1-2",
                    1,
                    2,
                    "hook",
                    "章末钩子",
                    "紧张→悬念",
                    "arc-a",
                    "hard",
                    "planned",
                    '["林墨"]',
                ),
                (
                    "b1-1",
                    1,
                    1,
                    "setup",
                    "开篇铺垫",
                    "平静→紧张",
                    "arc-a",
                    "soft",
                    "planned",
                    '["师兄"]',
                ),
                ("b1-3", 1, 3, "turn", "已成稿节拍不应出现", None, None, "soft", "drafted", "[]"),
                # Chapter 2: only non-planned beats -> beats should be []
                ("b2-1", 2, 1, "setup", "已满足", None, None, "soft", "satisfied", "[]"),
                ("b2-2", 2, 2, "turn", "已丢弃", None, None, "soft", "dropped", "[]"),
                # Chapter 3: zero beats at all -> beats should be []
                # Chapter 4: orphan planned beat without a matching chapter_cards row
                ("b4-1", 4, 1, "setup", "孤儿节拍不应出现", None, None, "soft", "planned", "[]"),
                # Chapter 5: 1 planned beat
                (
                    "b5-1",
                    5,
                    1,
                    "payoff_beat",
                    "第五章爽点",
                    "压抑→释放",
                    "arc-b",
                    "hard",
                    "planned",
                    '["长老"]',
                ),
            ]
            conn.executemany(
                "INSERT INTO beats("
                " id, chapter, seq, beat_type, summary, value_axis,"
                " arc_id, constraint_level, status, witnesses_json"
                ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                beats,
            )
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _trace_open_conn(monkeypatch) -> list[str]:
        from novelforge.app.deps import get_registry

        registry = get_registry()
        original_open_conn = registry.open_conn
        queries: list[str] = []

        def traced_open_conn(pid: str):
            conn = original_open_conn(pid)
            conn.set_trace_callback(queries.append)
            return conn

        monkeypatch.setattr(registry, "open_conn", traced_open_conn)
        return queries

    def test_batched_payload_matches_single_loader_and_uses_two_queries(
        self,
        client,
        project,
        monkeypatch,
    ):
        from novelforge.app.api.volumes import _load_chapter_card

        self._seed_cards_and_beats(project)

        # Baseline (before): SELECT chapter + _load_chapter_card() per chapter = 2C + 1 queries
        baseline_queries: list[str] = []
        conn = _open_conn(project)
        try:
            conn.set_trace_callback(baseline_queries.append)
            ch_rows = conn.execute(
                "SELECT chapter FROM chapter_cards WHERE chapter BETWEEN ? AND ? ORDER BY chapter",
                (1, 10),
            ).fetchall()
            expected = [
                c.model_dump()
                for r in ch_rows
                if (c := _load_chapter_card(conn, r["chapter"])) is not None
            ]
        finally:
            conn.close()

        assert len(expected) == 4
        assert len(baseline_queries) == 2 * len(expected) + 1  # 9 queries for 4 chapters

        # Batched endpoint (after): at most 2 queries with identical response payload
        queries = self._trace_open_conn(monkeypatch)
        resp = client.get(
            f"/v1/{project}/chapter-cards", params={"from_chapter": 1, "to_chapter": 10}
        )
        assert resp.status_code == 200
        body = resp.json()

        assert body == expected
        assert [c["chapter"] for c in body] == [1, 2, 3, 5]
        # Chapter 1 planned beats sorted by seq, drafted beat excluded
        assert [b["seq"] for b in body[0]["beats"]] == [1, 2]
        assert body[0]["beats"][0]["witnesses"] == ["师兄"]
        assert body[0]["locked"] is True
        assert body[0]["target_state"] == {"hp": 80}
        # Chapter 2 (only non-planned beats) and Chapter 3 (zero beats) return beats: []
        assert body[1]["beats"] == []
        assert body[2]["beats"] == []
        # Chapter 4 orphan beat excluded, Chapter 5 beat included
        assert [b["seq"] for b in body[3]["beats"]] == [1]

        assert len(queries) == 2
        assert len(queries) < len(baseline_queries)

    def test_empty_range_executes_single_query(self, client, project, monkeypatch):
        self._seed_cards_and_beats(project)
        queries = self._trace_open_conn(monkeypatch)

        resp = client.get(
            f"/v1/{project}/chapter-cards", params={"from_chapter": 100, "to_chapter": 200}
        )
        assert resp.status_code == 200
        assert resp.json() == []
        assert len(queries) == 1

    def test_reversed_bounds_returns_empty_with_single_query(self, client, project, monkeypatch):
        self._seed_cards_and_beats(project)
        queries = self._trace_open_conn(monkeypatch)

        resp = client.get(
            f"/v1/{project}/chapter-cards", params={"from_chapter": 10, "to_chapter": 1}
        )
        assert resp.status_code == 200
        assert resp.json() == []
        assert len(queries) == 1

    def test_chapter_with_zero_beats_subrange(self, client, project, monkeypatch):
        self._seed_cards_and_beats(project)
        queries = self._trace_open_conn(monkeypatch)

        resp = client.get(
            f"/v1/{project}/chapter-cards", params={"from_chapter": 3, "to_chapter": 3}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 1
        assert body[0]["chapter"] == 3
        assert body[0]["beats"] == []
        assert len(queries) == 2
