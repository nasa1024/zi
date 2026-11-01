"""评委/评分 prompt 的正文可见性：超预算时保留首尾（章末钩子可见），短文原样。

全部 FakeProvider，无网络。
"""
from __future__ import annotations

from novelforge.control_plane.budget import BudgetLedger
from novelforge.control_plane.llm.fake_provider import FakeProvider
from novelforge.control_plane.llm.gateway import LLMGateway
from novelforge.craft.candidate_judge import (
    _head_tail,
    score_chapter_detailed,
    select_best,
)

_VERDICT = '{"winner": 0, "scores": [7, 6], "reason": "ok"}'
# 逆序调用：展示位 1 即原候选 0，两序一致才采纳
_VERDICT_REV = '{"winner": 1, "scores": [6, 7], "reason": "ok"}'
_SCORE = ('{"score": 7.0, "dimensions": {"hook": 7, "pacing": 7,'
          ' "character": 7, "prose": 7}, "reason": "ok"}')


def _gw(responses: list[str]) -> tuple[LLMGateway, FakeProvider]:
    fake = FakeProvider(responses=responses)
    return LLMGateway(fake, BudgetLedger(max_tokens=10**7, max_usd=100.0)), fake


def _zh_long(tag: str) -> tuple[str, str]:
    ending = f"{tag}章末：门后传来第三个人的呼吸声。"
    body = f"{tag}开篇，夜雨压城。" + "他沿着长街慢慢走，心里盘算着明日的约。" * 400
    return body + ending, ending


def _user_prompt(fake: FakeProvider, index: int = 0) -> str:
    return str(fake.calls[index]["messages"][-1].content)


def test_head_tail_keeps_budget_and_both_ends():
    text = "首" * 3000 + "尾巴在此。"
    out = _head_tail(text, 2500)
    assert len(out) <= 2500
    assert out.startswith("首" * 100)
    assert out.endswith("尾巴在此。")
    assert "…[中略 " in out
    assert _head_tail("短文", 2500) == "短文"


def test_pairwise_judge_sees_long_candidate_endings():
    text_a, end_a = _zh_long("甲")
    text_b, end_b = _zh_long("乙")
    gw, fake = _gw([_VERDICT, _VERDICT_REV])
    report = select_best(
        [{"draft_text": text_a, "proposals": []},
         {"draft_text": text_b, "proposals": []}],
        gateway=gw,
    )
    assert report["judge_used"] is True
    prompt = _user_prompt(fake)
    assert end_a in prompt and end_b in prompt
    assert prompt.count("…[中略 ") == 2
    # 每个候选块仍在 2500 字预算内
    for block in prompt.split("### 候选 ")[1:]:
        assert len(block.split("\n", 1)[1].rstrip("\n")) <= 2500


def test_pairwise_judge_passes_short_candidates_unchanged():
    text_a = "甲稿正文。" * 240
    text_b = "乙稿正文。" * 240
    gw, fake = _gw([_VERDICT, _VERDICT_REV])
    select_best(
        [{"draft_text": text_a, "proposals": []},
         {"draft_text": text_b, "proposals": []}],
        gateway=gw,
    )
    prompt = _user_prompt(fake)
    assert f"### 候选 0\n{text_a}\n" in prompt
    assert f"### 候选 1\n{text_b}\n" in prompt
    assert "中略" not in prompt


def test_score_chapter_sees_long_draft_ending():
    text, ending = _zh_long("丙")
    gw, fake = _gw([_SCORE])
    detail = score_chapter_detailed(gw, "mid", "目标", text)
    assert detail and detail["score"] == 7.0
    prompt = _user_prompt(fake)
    assert prompt.endswith(ending)
    assert "…[中略 " in prompt
    assert len(prompt.split("\n\n", 1)[1]) <= 4000


def test_score_chapter_passes_short_draft_unchanged():
    text = "短章正文，结尾有钩子。" * 50
    gw, fake = _gw([_SCORE])
    score_chapter_detailed(gw, "mid", "目标", text)
    assert _user_prompt(fake) == f"本章目标：目标\n\n{text}"


def test_english_score_uses_english_marker():
    ending = "Behind the door, a third person was breathing."
    text = "Mara walked the long road and counted her debts. " * 200 + ending
    gw, fake = _gw([_SCORE])
    score_chapter_detailed(gw, "mid", "Mara opens the door.", text,
                           {"content_language": "en-US"})
    prompt = _user_prompt(fake)
    assert prompt.endswith(ending)
    assert "chars omitted]…" in prompt
    assert "中略" not in prompt
