"""LLM 输出 JSON 宽容解析：continuity 软检查 / craft 纸片人检查 / dedup 仲裁。

Gemini flash 等常把 JSON 包在 ```json 围栏里或附说明文字；三处解析器曾只认
startswith("[") / 整段 json.loads，导致静默返回 [] / store。这里覆盖
围栏、裸 JSON、说明文字+JSON、垃圾输出四种形态（FakeProvider，无网络）。
"""

from __future__ import annotations

import json
import logging

import pytest

from novelforge.contracts import FactCandidate
from novelforge.control_plane.budget import BudgetLedger
from novelforge.control_plane.llm.fake_provider import FakeProvider
from novelforge.control_plane.llm.gateway import LLMGateway
from novelforge.control_plane.skill_base import SkillContext
from novelforge.dedup.dedup_engine import DeduplicationEngine
from novelforge.skills.continuity_check_skill import _run_soft_check, extract_llm_json
from novelforge.skills.craft_check_skill import _check_flat_character_llm

EVIDENCE = "林舟把剑递给了陌生人"
DRAFT = EVIDENCE + "，没有任何犹豫。" + "夜色沉沉，城门外的风很冷。" * 30

FINDINGS = [
    {
        "category": "flat_character",
        "severity": "block",
        "issue": "动机缺失",
        "evidence": EVIDENCE,
        "fix": "补一句动机",
    }
]
FINDINGS_JSON = json.dumps(FINDINGS, ensure_ascii=False)

LIST_OUTPUTS = {
    "fenced": f"```json\n{FINDINGS_JSON}\n```",
    "bare": FINDINGS_JSON,
    "prose": f"根据[设定]检查，发现以下问题：\n{FINDINGS_JSON}\n以上，共 1 条。",
}

VERDICT = {"action": "merge", "reason": "同一事实"}
VERDICT_JSON = json.dumps(VERDICT, ensure_ascii=False)

DICT_OUTPUTS = {
    "fenced": f"```json\n{VERDICT_JSON}\n```",
    "bare": VERDICT_JSON,
    "prose": f"判断如下 {{见说明}}：{VERDICT_JSON}\n理由同上。",
}

GARBAGE = "抱歉，我无法完成这个检查 [请重试"


def _ctx(text: str) -> SkillContext:
    gw = LLMGateway(FakeProvider(responses=[text]), BudgetLedger())
    return SkillContext(
        "proj",
        1,
        "auto_promote",
        0,
        BudgetLedger(),
        gw,
        None,
        workspace={"writing_profile": {"content_language": "zh-CN"}},
    )


# ── 共享 helper ──────────────────────────────────────────────────────────────


class TestExtractLlmJson:
    @pytest.mark.parametrize("kind", sorted(LIST_OUTPUTS))
    def test_list_forms(self, kind):
        assert extract_llm_json(LIST_OUTPUTS[kind], list) == FINDINGS

    @pytest.mark.parametrize("kind", sorted(DICT_OUTPUTS))
    def test_dict_forms(self, kind):
        assert extract_llm_json(DICT_OUTPUTS[kind], dict) == VERDICT

    def test_plain_fence_and_empty_array(self):
        assert extract_llm_json("```\n[]\n```", list) == []

    def test_nested_value_is_not_top_level(self):
        # 期望 list 时不应钻进对象内部取嵌套数组
        assert extract_llm_json('{"issues": [{"a": 1}]}', list) is None

    @pytest.mark.parametrize("text", ["", "   ", GARBAGE])
    def test_garbage_returns_none(self, text):
        assert extract_llm_json(text, list) is None
        assert extract_llm_json(text, dict) is None


# ── continuity 软检查 ────────────────────────────────────────────────────────


class TestContinuitySoftCheck:
    @pytest.mark.parametrize("kind", sorted(LIST_OUTPUTS))
    def test_parses_wrapped_output(self, kind):
        findings = _run_soft_check(DRAFT, [], _ctx(LIST_OUTPUTS[kind]))
        assert len(findings) == 1
        assert findings[0]["severity"] == "block"
        assert findings[0]["source"] == "llm_soft"

    def test_garbage_fails_open_with_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="novelforge.skills.continuity_check_skill"):
            assert _run_soft_check(DRAFT, [], _ctx(GARBAGE)) == []
        assert "unparseable" in caplog.text

    def test_empty_output_no_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="novelforge.skills.continuity_check_skill"):
            assert _run_soft_check(DRAFT, [], _ctx("")) == []
        assert "unparseable" not in caplog.text


# ── craft 纸片人检查 ─────────────────────────────────────────────────────────


class TestCraftFlatCharacter:
    @pytest.mark.parametrize("kind", sorted(LIST_OUTPUTS))
    def test_parses_wrapped_output(self, kind):
        issues = _check_flat_character_llm(DRAFT, _ctx(LIST_OUTPUTS[kind]), language="zh-CN")
        assert len(issues) == 1
        assert issues[0].check == "flat_character"
        assert issues[0].span == EVIDENCE

    def test_garbage_fails_open_with_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="novelforge.skills.craft_check_skill"):
            assert _check_flat_character_llm(DRAFT, _ctx(GARBAGE), language="zh-CN") == []
        assert "unparseable" in caplog.text


# ── dedup 仲裁 ───────────────────────────────────────────────────────────────


def _cand() -> FactCandidate:
    return FactCandidate(
        candidate_id="c-new",
        entity_id=None,
        fact_type="attribute",
        proposal_json=json.dumps(
            {"new": {"subject": "林舟", "predicate": "持有", "object": "青锋剑"}},
            ensure_ascii=False,
        ),
        status="proposed",
        risk_tier="low",
        source_chapter=1,
    )


def _arbiter(text: str):
    gw = LLMGateway(FakeProvider(responses=[text]), BudgetLedger())
    engine = DeduplicationEngine(llm_gateway=gw)
    # conn=None：_hit_summary 失败回退 str(hit)，仲裁解析不依赖 DB
    return engine._arbiter(_cand(), {"fact_id": "f-1"}, "fact", None)


class TestDedupArbiter:
    @pytest.mark.parametrize("kind", sorted(DICT_OUTPUTS))
    def test_parses_wrapped_output(self, kind):
        verdict = _arbiter(DICT_OUTPUTS[kind])
        assert verdict.action == "merge"
        assert verdict.target_id == "f-1"
        assert verdict.reason == "同一事实"

    def test_garbage_fails_open_with_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="novelforge.dedup.dedup_engine"):
            verdict = _arbiter(GARBAGE)
        assert verdict.action == "store"
        assert verdict.reason == "arbiter_error:unparseable"
        assert "unparseable" in caplog.text
