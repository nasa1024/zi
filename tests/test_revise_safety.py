"""revise/polish 安全性：长稿全文重写不丢章尾、revise 轮数不撞熔断、系统提示词常量化。

全部 FakeProvider，无网络。continuity/craft 检查用确定性桩替换，只测编排逻辑。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

# ── fixtures（与 test_p1_core 同款）──────────────────────────────────────────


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
    resp = client.post("/v1/projects", json={"name": "修订安全测试", "genre": "xuanhuan"})
    assert resp.status_code == 201
    return resp.json()["project_id"]


def _open_conn(project_id):
    from novelforge.app.deps import get_registry

    return get_registry().open_conn(project_id)


_BEATS_JSON = json.dumps(
    [
        {"beat_type": "setup", "summary": "开场", "value_axis": "平静→波澜"},
        {"beat_type": "hook", "summary": "章末悬念", "value_axis": "悬念↑"},
    ],
    ensure_ascii=False,
)

MARKER = "他的境界是炼气三层"
FIXED = "他的境界是炼气一层"
HOOK = "章末钩子：山门外忽然传来一声长啸，那柄断剑竟自行出鞘，直指北方。"


def _long_body(paragraphs: int) -> str:
    filler = "陆天沿着蜿蜒的山道缓步前行，松涛阵阵，他心中反复盘算着入门试炼的每一个细节。"
    parts = [f"陆天踏入山门，{MARKER}。"]
    parts += [f"（{i}）{filler * 2}" for i in range(paragraphs)]
    parts.append(HOOK)
    return "\n\n".join(parts)


def _draft_response(body: str) -> str:
    return f"```draft\n{body}\n```\n```proposals\n[]\n```"


def _stub_skill(name: str, run):
    return SimpleNamespace(contract=SimpleNamespace(name=name), run=run)


def _continuity_stub(ctx):
    """草稿含 MARKER 即报一条 structural block（跳过补丁，直接走全文重写）。"""
    from novelforge.control_plane.skill_base import SkillResult

    text = ctx.workspace.get("draft_text", "")
    ctx.workspace["continuity_issues"] = (
        [
            {
                "source": "continuity",
                "check": "power_rank",
                "category": "2.3",
                "severity": "block",
                "issue": "境界跳级",
                "evidence": MARKER,
                "repair_scope": "structural",
            }
        ]
        if MARKER in text
        else []
    )
    return SkillResult(skill_name="continuity_check", ok=True)


def _craft_stub(ctx):
    from novelforge.control_plane.skill_base import SkillResult

    ctx.workspace["craft_issues"] = []
    return SkillResult(skill_name="craft_check", ok=True)


def _make_fake(factory):
    """FakeProvider 额外记录 max_tokens。"""
    from novelforge.control_plane.llm.fake_provider import FakeProvider

    class _Fake(FakeProvider):
        def generate(self, messages, *, max_tokens=4096, **kw):
            resp = super().generate(messages, max_tokens=max_tokens, **kw)
            self._calls[-1]["max_tokens"] = max_tokens
            return resp

    return _Fake(factory=factory)


def _build_orch(project, factory, *, ledger=None, quality=False):
    from novelforge.config import NovelForgeConfig
    from novelforge.control_plane.budget import BudgetLedger
    from novelforge.control_plane.llm.gateway import LLMGateway
    from novelforge.control_plane.orchestrator import Orchestrator
    from novelforge.control_plane.skill_registry import SkillRegistry
    from novelforge.skills import register_default_skills

    fake = _make_fake(factory)
    gw = LLMGateway(
        fake, ledger or BudgetLedger(max_tokens=10_000_000, max_usd=100.0, max_revise_rounds=100)
    )
    reg = SkillRegistry()
    register_default_skills(reg)
    reg.register(_stub_skill("continuity_check", _continuity_stub))
    reg.register(_stub_skill("craft_check", _craft_stub))
    cfg = NovelForgeConfig(project_id=project)
    cfg.provider.provider = "fake"
    cfg.candidates.n_candidates = 1
    cfg.quality.enabled = quality
    cfg.recall.enable_summaries = False
    cfg.settle.enabled = False
    return Orchestrator(gw, reg, cfg), fake


def _revise_calls(fake):
    return [c for c in fake.calls if "一致性问题" in str(c["messages"][-1].content)]


def _detail(conn, run_id):
    row = conn.execute(
        "SELECT status, detail_json FROM pipeline_run WHERE run_id=?",
        (run_id,),
    ).fetchone()
    return row["status"], json.loads(row["detail_json"] or "{}")


def _echo_rewrite_factory(body: str, *, fix_on_call: int = 1, scores=None):
    """修订调用把收到的草稿原样回显，第 fix_on_call 次起把 MARKER 改成 FIXED。"""
    state = {"revise": 0}
    score_queue = list(scores or [])

    def factory(messages, model=""):
        user = str(messages[-1].content) if messages else ""
        if "一致性问题" in user:
            state["revise"] += 1
            received = user.split("当前草稿：\n", 1)[1]
            if state["revise"] >= fix_on_call:
                return received.replace(MARKER, FIXED)
            return received.replace(MARKER, MARKER + "。陆天又看了一眼自己的手")
        if "规划任务" in user:
            return _BEATS_JSON
        if "本章任务" in user:
            return _draft_response(body)
        if "本章目标" in user:  # 质量评分
            return score_queue.pop(0) if score_queue else '{"score": 5}'
        return "[]"

    return factory, state


# ── (1) 长稿全文重写不丢章尾 ─────────────────────────────────────────────────


class TestFullRewriteKeepsTail:
    def test_long_chinese_draft_keeps_final_paragraph(self, client, project):
        body = _long_body(paragraphs=70)
        assert 4000 < len(body) < 6500, len(body)  # 典型长章：超过旧的 [:4000] 截断
        factory, _ = _echo_rewrite_factory(body)
        orch, fake = _build_orch(project, factory)
        conn = _open_conn(project)
        try:
            outcome = orch.generate_chapter(1, conn, chapter_goal="入门")
        finally:
            conn.close()
        assert outcome.ok, outcome.error
        calls = _revise_calls(fake)
        assert len(calls) == 1
        # 整章送入模型，max_tokens 随长度放大且不超过上限
        assert HOOK in str(calls[0]["messages"][-1].content)
        assert len(body) <= calls[0]["max_tokens"] <= 8192
        # 修订生效且章尾钩子保留
        assert FIXED in outcome.draft_text and MARKER not in outcome.draft_text
        assert outcome.draft_text.rstrip().endswith(HOOK)

    def test_overlong_draft_skips_rewrite_and_keeps_draft(self, client, project):
        body = _long_body(paragraphs=90)
        assert len(body) > 6600, len(body)  # 超出整章重写上限
        factory, _ = _echo_rewrite_factory(body)
        orch, fake = _build_orch(project, factory)
        conn = _open_conn(project)
        try:
            outcome = orch.generate_chapter(1, conn, chapter_goal="入门")
            status, detail = _detail(conn, outcome.run_id)
        finally:
            conn.close()
        assert outcome.ok, outcome.error
        assert _revise_calls(fake) == []  # 不拿前缀去整章替换
        assert outcome.draft_text.strip() == body.strip()
        assert any(i.get("severity") == "block" for i in outcome.issues)
        assert status == "completed"
        assert detail["full_rewrite_skipped"]["revise"]["reason"] == "draft_too_long"
        assert detail["revise_stopped_early"]["reason"] == "full_rewrite_skipped"


class TestFullRewriteUnit:
    """直接调 _revise / _polish：英文路径与截断回复。"""

    def _orch_and_ctx(self, draft: str, language: str, factory, *, stop_reason="end_turn"):
        from novelforge.config import NovelForgeConfig
        from novelforge.control_plane.budget import BudgetLedger
        from novelforge.control_plane.llm.fake_provider import FakeProvider
        from novelforge.control_plane.llm.gateway import LLMGateway
        from novelforge.control_plane.orchestrator import Orchestrator

        class _Fake(FakeProvider):
            def generate(self, messages, *, max_tokens=4096, **kw):
                resp = super().generate(messages, max_tokens=max_tokens, **kw)
                self._calls[-1]["max_tokens"] = max_tokens
                resp.stop_reason = stop_reason
                return resp

        fake = _Fake(factory=factory)
        gw = LLMGateway(fake, BudgetLedger(max_tokens=10_000_000, max_usd=100.0))
        orch = Orchestrator(gw, cfg=NovelForgeConfig(project_id="p"))
        ctx = SimpleNamespace(
            workspace={
                "draft_text": draft,
                "stable_context": "",
                "writing_profile": {"content_language": language},
            },
            llm=gw,
            conn=None,
            target_chapter=1,
        )
        return orch, ctx, fake

    def test_english_revise_sends_full_chapter(self):
        sentence = "Lin walked the mountain road, counting every step of the trial ahead. "
        draft = "The gate opened.\n\n" + sentence * 200 + "\n\nThen the sword hummed."
        assert len(draft) > 9000  # 旧的 [:9000] 会截掉结尾

        def factory(messages, model=""):
            return str(messages[-1].content).split("Current draft:\n", 1)[1]

        orch, ctx, fake = self._orch_and_ctx(draft, "en-US", factory)
        result = orch._revise(
            ctx, [{"severity": "block", "issue": "x", "repair_scope": "structural"}]
        )
        assert result["draft_text"].endswith("Then the sword hummed.")
        assert 4096 <= fake.calls[-1]["max_tokens"] <= 8192

    # "length"：OpenAI 兼容 provider（deepseek/openai_compat）透传的 finish_reason
    @pytest.mark.parametrize("stop_reason", ["max_tokens", "length"])
    def test_truncated_rewrite_is_not_applied(self, stop_reason):
        draft = _long_body(paragraphs=20)

        def factory(messages, model=""):
            return str(messages[-1].content).split("当前草稿：\n", 1)[1][:500]

        orch, ctx, _ = self._orch_and_ctx(draft, "zh-CN", factory, stop_reason=stop_reason)
        assert (
            orch._revise(ctx, [{"severity": "block", "issue": "x", "repair_scope": "structural"}])
            == {}
        )
        assert orch._polish(ctx, []) == draft
        skipped = ctx.workspace["full_rewrite_skipped"]
        assert skipped["revise"]["reason"] == "truncated"
        assert skipped["polish"]["reason"] == "truncated"


# ── (2) 卷中段 revise 撞账本上限不再整章失败 ─────────────────────────────────


class TestReviseRoundsClamp:
    def test_midpoint_revise_stops_at_ledger_cap(self, client, project):
        from novelforge.control_plane.budget import BudgetLedger
        from novelforge.control_plane.llm.provider import Message
        from novelforge.control_plane.llm.tiers import ModelTier

        body = _long_body(paragraphs=10)
        # 修订永不修好 MARKER → block 一直残留，revise 会用满预算
        factory, state = _echo_rewrite_factory(body, fix_on_call=99)
        ledger = BudgetLedger(max_tokens=10_000_000, max_usd=100.0)  # 默认 max_revise_rounds=3
        orch, fake = _build_orch(project, factory, ledger=ledger)
        assert orch.config.max_revise_loops == 2 and orch.config.midpoint_boost
        conn = _open_conn(project)
        try:
            conn.execute(
                "INSERT INTO volumes(id, volume_no, title, start_chapter, end_chapter)"
                " VALUES('vol1', 1, '第一卷', 1, 11)",
            )
            conn.commit()
            outcome = orch.generate_chapter(6, conn, chapter_goal="中段")  # 进度 0.5 → 预算 3
            status, detail = _detail(conn, outcome.run_id)
        finally:
            conn.close()
        assert outcome.ok, outcome.error
        assert status == "completed"
        # 夹紧到 max_revise_rounds-1 = 2 轮，账本未触顶，之后的调用不会熔断
        assert state["revise"] == 2
        assert ledger.revise_rounds == 2
        orch.gateway.generate(ModelTier.FAST, [Message(role="user", content="ping")])
        assert any(i.get("severity") == "block" for i in outcome.issues)
        assert detail["revise_stopped_early"] == {
            "reason": "revise_rounds_cap",
            "planned_rounds": 3,
            "allowed_rounds": 2,
            "unresolved_blocks": 1,
        }

    def test_polish_skipped_when_no_revise_round_left(self, client, project):
        from novelforge.control_plane.budget import BudgetLedger

        body = _long_body(paragraphs=10)
        # 第 2 次修订才修好 → 用满 2 轮；随后低分本应触发润色（也记一轮）
        factory, state = _echo_rewrite_factory(body, fix_on_call=2, scores=['{"score": 4.0}'])
        ledger = BudgetLedger(max_tokens=10_000_000, max_usd=100.0)
        orch, fake = _build_orch(project, factory, ledger=ledger, quality=True)
        conn = _open_conn(project)
        try:
            outcome = orch.generate_chapter(1, conn, chapter_goal="入门")
            status, detail = _detail(conn, outcome.run_id)
        finally:
            conn.close()
        assert outcome.ok, outcome.error
        assert state["revise"] == 2 and ledger.revise_rounds == 2
        assert not [c for c in fake.calls if "工艺问题" in str(c["messages"][-1].content)]
        assert detail["polish_skipped"] == "revise_rounds_cap"
        assert "revise_stopped_early" not in detail


# ── (3) 系统提示词常量化（逐字节不变，调用时读取模块全局）──────────────────

_EXPECTED_PROMPTS = {
    "_POLISH_SYSTEM": (
        "你是 NovelForge 润色助手。在不改变情节走向、人物行为与事实设定的前提下"
        "润色草稿，重点解决列出的工艺问题。只输出润色后的完整草稿，不要其他说明。"
    ),
    "_POLISH_SYSTEM_EN": (
        "You are zi's prose editor. Fix only the listed craft problems while preserving "
        "plot direction, character actions, facts, point of view, tense, and American "
        "English spelling. Return only the complete polished chapter."
    ),
    "_REVISE_SYSTEM": (
        "你是 NovelForge 修订助手。根据以下一致性问题修改草稿。只输出修改后的完整草稿，不要其他说明。"
    ),
    "_REVISE_SYSTEM_EN": (
        "You are zi's revision editor. Correct the listed continuity and profile "
        "violations while preserving unaffected events and prose. Keep the configured "
        "point of view, tense, and American English. Return only the complete revised chapter."
    ),
    "_VOLUME_ROLLUP_SYSTEM": (
        "你是 NovelForge 的卷情节梳理助手。把各章摘要压缩成不超过 300 字的本卷剧情概要，"
        "保留主线推进、关键转折与当前悬而未决的冲突。只输出概要正文。"
    ),
    "_VOLUME_ROLLUP_SYSTEM_EN": (
        "You are zi's volume summarizer. Compress the chapter summaries into at most "
        "250 English words, retaining main-line movement, key turns, and unresolved "
        "pressures. Return only the summary."
    ),
    "_GLOBAL_SYNOPSIS_SYSTEM": (
        "你是 NovelForge 的全书梗概助手。把以下各卷概要与近期章节摘要压缩成"
        "不超过 400 字的全书至此梗概：主线推进、主要人物当前处境、最大的未解冲突。"
        "只输出梗概正文。"
    ),
    "_GLOBAL_SYNOPSIS_SYSTEM_EN": (
        "You are zi's whole-story summarizer. Compress the volume summaries and recent "
        "chapters into at most 300 English words covering main-line movement, each major "
        "character's current position, and the largest unresolved pressure. Return only "
        "the synopsis."
    ),
}


class TestPromptConstants:
    def test_constants_match_previous_inline_strings(self):
        import novelforge.control_plane.orchestrator as orch_mod

        for name, expected in _EXPECTED_PROMPTS.items():
            value = getattr(orch_mod, name)
            assert isinstance(value, str) and value, name
            assert value == expected, name

    def test_revise_and_polish_send_constants(self):
        from novelforge.control_plane import orchestrator as orch_mod
        from novelforge.writing_profiles import compile_system_prompt

        unit = TestFullRewriteUnit()
        for language in ("zh-CN", "en-US"):
            profile = {"content_language": language}
            orch, ctx, fake = unit._orch_and_ctx(
                "正文。" * 50, language, lambda m, model="": "改写稿"
            )
            orch._revise(ctx, [{"severity": "block", "issue": "x", "repair_scope": "structural"}])
            orch._polish(ctx, [])  # 先走锚点补丁（返回非 JSON → 无补丁），再回退全文润色

            def _system_of(*markers):
                hits = [
                    c["system"]
                    for c in fake.calls
                    if any(m in str(c["messages"][-1].content) for m in markers)
                ]
                assert len(hits) == 1, markers
                return hits[0]

            revise_sys = _system_of("一致性问题：", "Issues to correct:")
            polish_sys = _system_of("工艺问题：", "Craft issues:")
            assert revise_sys == compile_system_prompt(
                orch_mod._REVISE_SYSTEM, profile, english_system=orch_mod._REVISE_SYSTEM_EN
            )
            assert polish_sys == compile_system_prompt(
                orch_mod._POLISH_SYSTEM, profile, english_system=orch_mod._POLISH_SYSTEM_EN
            )

    def test_summary_prompts_read_at_call_time(self, client, project, monkeypatch):
        from novelforge.control_plane import orchestrator as orch_mod

        monkeypatch.setattr(orch_mod, "_VOLUME_ROLLUP_SYSTEM", "卷摘要覆盖提示")
        monkeypatch.setattr(orch_mod, "_GLOBAL_SYNOPSIS_SYSTEM", "梗概覆盖提示")
        orch, fake = _build_orch(project, lambda m, model="": "概要。")
        conn = _open_conn(project)
        try:
            conn.execute(
                "INSERT INTO volumes(id, volume_no, title, start_chapter, end_chapter)"
                " VALUES('vol1', 1, '第一卷', 1, 10)",
            )
            conn.execute(
                "INSERT INTO chapter_summaries(id, chapter, summary, volume_no)"
                " VALUES('cs1', 1, '第一章摘要', 1)",
            )
            conn.commit()
            orch_mod._rollup_volume_summary(conn, orch.gateway, 1)
            orch_mod._update_global_synopsis(conn, orch.gateway, as_of_chapter=1)
        finally:
            conn.close()
        systems = [c["system"] for c in fake.calls]
        assert systems[0].startswith("卷摘要覆盖提示\n\n")
        assert systems[1].startswith("梗概覆盖提示\n\n")
