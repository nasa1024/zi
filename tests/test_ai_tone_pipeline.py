"""AI 腔修订与选稿：补丁只在确实变好时采用；越界项明显更多的候选出局。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from novelforge.craft import candidate_judge
from novelforge.craft.ai_tone import repair_ai_tone, scan_ai_tone
from novelforge.craft.candidate_judge import select_best

_HEAD = (
    "库房在户部最北的角上，冬天晒不到太阳，墙根常年返潮。沈砚到的时候，老书吏正把一摞旧账往竹筐里码，"
    "见他进来，只抬了抬下巴，示意东墙那排柜子归他。柜门上的铜锁早锈死了，他借了把錾子撬开，里面是永和三年到五年的漕粮册，"
    "纸边被虫蛀出一圈细孔。他搬了条长凳坐下，从三年正月看起。头两个月的数目对得上，三月起每一船都少报了四石，"
    "少得不多，经手的仓官却换了三个人。他把这几页折了角，起身去找五年的册子，才发现那一格是空的。"
)
_TAIL = (
    "傍晚落了雨，老书吏收拾东西要走，临出门问他明天还来不来。沈砚说来，又问五年的册子是谁借走的。"
    "老书吏想了想，说上个月主事房来过人，拿着条子，他没细看。沈砚把折了角的几册用油纸包好，夹在腋下出了门，"
    "巷口卖馄饨的摊子还没收，他要了一碗，坐在棚子底下吃完，雨也小了。"
)


def _draft(*extra: str) -> str:
    return "\n\n".join([_HEAD, *extra, _TAIL])


_FLIP = "他翻开最后一页，看到的不是缺失的银两，而是一行被人刻意涂改过的日期。"
_PARADE = "他的脸上没有惊慌，没有愤怒，只有一种说不出的疲惫。"


class _PatchGateway:
    """按给定补丁回复的假网关（只实现 generate_patches 用到的接口）。"""

    def __init__(self, patches):
        self.patches = patches
        self.calls = 0

    def generate(self, tier, messages, **kwargs):
        self.calls += 1
        return SimpleNamespace(text=json.dumps(self.patches, ensure_ascii=False))


def test_clean_draft_makes_no_call():
    gw = _PatchGateway([])
    text, info = repair_ai_tone(gw, "mid", _draft(), "zh-CN")
    assert info["status"] == "clean" and gw.calls == 0 and text == _draft()


def test_patch_that_removes_the_tell_is_applied():
    draft = _draft(_FLIP)
    assert scan_ai_tone(draft, "zh-CN").out_of_band >= 1
    fixed = "他翻开最后一页，看到一行被人刻意涂改过的日期。"
    text, info = repair_ai_tone(
        _PatchGateway([{"find": _FLIP, "replace": fixed}]), "mid", draft, "zh-CN"
    )
    assert info["status"] == "applied"
    assert fixed in text and _FLIP not in text
    assert scan_ai_tone(text, "zh-CN").out_of_band < scan_ai_tone(draft, "zh-CN").out_of_band


def test_patch_that_swaps_in_another_tell_is_rejected():
    draft = _draft(_FLIP)
    text, info = repair_ai_tone(
        _PatchGateway([{"find": _FLIP, "replace": _PARADE}]),
        "mid",
        draft,
        "zh-CN",
    )
    assert info["status"] == "rejected" and text == draft


def test_patch_that_adds_exclamations_is_rejected():
    draft = _draft(_FLIP)
    loud = "他翻开最后一页！一行日期被人刻意涂改过！墨迹还没干透！"
    text, info = repair_ai_tone(
        _PatchGateway([{"find": _FLIP, "replace": loud}]), "mid", draft, "zh-CN"
    )
    assert info["status"] == "rejected" and text == draft


def test_unanchored_patch_keeps_draft():
    draft = _draft(_FLIP)
    text, info = repair_ai_tone(
        _PatchGateway([{"find": "草稿里没有这句话", "replace": "x"}]),
        "mid",
        draft,
        "zh-CN",
    )
    assert info["status"] == "not_applied" and text == draft


def test_whitelisted_sentence_is_left_alone():
    gw = _PatchGateway([])
    text, info = repair_ai_tone(gw, "mid", _draft(_FLIP), "zh-CN", whitelist=[_FLIP])
    assert info["status"] == "clean" and gw.calls == 0


def test_select_best_drops_candidate_with_clearly_more_ai_tone(monkeypatch):
    monkeypatch.setattr(candidate_judge, "_MIN_DRAFT_CHARS", 100)  # 短样稿也进漏斗
    tells = "\n\n".join(
        [
            _FLIP,
            _PARADE,
            "掌柜开口了，声音不大，却让满屋子的人都停了手。",
        ]
    )
    candidates = [
        {"draft_text": _draft(tells), "proposals": []},
        {"draft_text": _draft(), "proposals": []},
    ]
    report = select_best(candidates, writing_profile={"content_language": "zh-CN"})
    assert report["winner"] == 1 and report["reason"] == "ai_tone_veto"
    assert report["ai_tone_out_of_band"][0] >= report["ai_tone_out_of_band"][1] + 2

    report_off = select_best(
        candidates, writing_profile={"content_language": "zh-CN"}, ai_tone=False
    )
    assert report_off["reason"] != "ai_tone_veto"
