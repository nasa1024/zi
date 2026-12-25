"""AI 腔检测与一轮局部修订（确定性检测，中英文各一套规则）。

中文规则在 ``ai_tone_zh``，英文规则在 ``ai_tone_en``：两种语言的 AI 腔不是同一
套表达习惯，规则、词表、阈值都不共用，这里只放共享的数据结构、分发和修订流程。

口径：只报"超出人类区间"的问题。``pattern`` 类规则在真人语料里几乎不出现，
命中一次即报；``density`` 类规则人类也会用，只在命中数与千字（千词）密度都
越过门槛时才报。出现一次"仿佛"不算问题。

修订只做一轮锚点补丁（不整章重写）。复检后必须同时满足：被点名的问题变少、
没有冒出新的越界类别、各类命中总数下降、感叹号没有变多、正文没有明显变长，
否则保留原稿——闭环改稿最常见的副作用是用另一种套路顶替原来的套路。

来源与许可见 ``THIRD_PARTY_NOTICES.md``。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ToneHit:
    rule: str  # 稳定 id，如 "zh.negation_flip" / "en.stock_phrase"
    label: str  # 规则名（与规则同语言）
    kind: str  # "pattern" | "density"
    count: int
    per_k: float  # 每千汉字 / 每千词
    examples: tuple[str, ...]  # 逐字摘自原文的片段（≤3 条），供补丁锚定
    fix: str  # 一句修法（与规则同语言）


@dataclass(frozen=True)
class ToneReport:
    language: str  # "zh" | "en"
    units: float  # 扫描的叙述量：千汉字 / 千词
    counts: Mapping[str, int] = field(default_factory=dict)  # 每条规则的原始命中数（含未越界的）
    hits: tuple[ToneHit, ...] = ()  # 越界规则，按严重度排序

    @property
    def out_of_band(self) -> int:
        return len(self.hits)


def _is_english(language: str | None) -> bool:
    return str(language or "").lower().replace("_", "-").startswith("en")


def scan_ai_tone(text: str, language: str | None, *, whitelist: Iterable[str] = ()) -> ToneReport:
    """按项目语言分发到中文或英文规则。"""
    if _is_english(language):
        from .ai_tone_en import scan
    else:
        from .ai_tone_zh import scan
    return scan(text or "", whitelist=whitelist)


def profile_whitelist(profile: Mapping[str, Any] | None) -> tuple[str, ...]:
    """作者确认保留的原文片段：writing profile 的 quality_rules.ai_tone_whitelist（逐字匹配）。"""
    rules = (profile or {}).get("quality_rules")
    raw = rules.get("ai_tone_whitelist") if isinstance(rules, Mapping) else None
    if isinstance(raw, str) or not isinstance(raw, Iterable):
        return ()
    return tuple(s for s in (str(x).strip() for x in raw) if s)


def ai_tone_findings(report: ToneReport, *, limit: int = 6) -> list[dict[str, Any]]:
    """越界规则 → craft finding（每个原文片段一条，便于补丁逐条锚定），最多 limit 条。"""
    english = report.language == "en"
    findings: list[dict[str, Any]] = []
    for hit in report.hits:
        if hit.count <= 1:
            detail = hit.label
        elif english:
            detail = f"{hit.label}: {hit.count} in this chapter"
            if hit.kind == "density":
                detail += f" ({hit.per_k:.1f} per 1,000 words)"
        else:
            detail = f"{hit.label}：本章 {hit.count} 处"
            if hit.kind == "density":
                detail += f"（每千字 {hit.per_k:.1f}）"
        for example in hit.examples or ("",):
            if len(findings) >= max(0, limit):
                return findings
            findings.append(
                {
                    "check": "ai_tone",
                    "category": hit.rule,
                    "severity": "warn",
                    "issue": detail,
                    "detail": detail,
                    "evidence": example,
                    "span": example,
                    "fix": hit.fix,
                    "repair_scope": "local",
                    "source": "ai_tone",
                }
            )
    return findings


_EXCLAMATIONS = ("!", "！")
_MAX_GROWTH = 1.05


def repair_accepted(before: ToneReport, after: ToneReport, old_text: str, new_text: str) -> bool:
    """补丁稿只在确实变好、且没有用新套路顶替旧套路时采用。"""
    targeted = {h.rule for h in before.hits}
    if not targeted or not {h.rule for h in after.hits} <= targeted:
        return False
    if sum(after.counts.get(r, 0) for r in targeted) >= sum(
        before.counts.get(r, 0) for r in targeted
    ):
        return False
    if sum(after.counts.values()) >= sum(before.counts.values()):
        return False
    if (
        sum(new_text.count(c) for c in _EXCLAMATIONS)
        > sum(old_text.count(c) for c in _EXCLAMATIONS) + 1
    ):
        return False
    return len(new_text) <= len(old_text) * _MAX_GROWTH


_REPAIR_HEADER = (
    "以下是本章超出人类常见区间的 AI 腔，逐条修改所引原文：删掉，或改成准确、具体的写法。"
    "不要换成另一个固定说法或别的身体动作，不加原文没有的情节、动作和感官细节，"
    "改后的句子不比原句长；对白里的原话保持不动。"
)
_REPAIR_HEADER_EN = (
    "These AI-tone patterns are above the usual human range for this chapter. Fix each quoted "
    "excerpt: cut it, or rewrite it plainly and specifically. Do not swap in another stock phrase "
    "or gesture, do not add events, actions or sensory detail the draft does not have, do not make "
    "the sentence longer, and leave dialogue wording alone."
)


def repair_ai_tone(
    gateway,
    tier,
    draft_text: str,
    language: str | None,
    *,
    stable_context: str = "",
    contract_context: str = "",
    writing_profile: dict | None = None,
    whitelist: Iterable[str] = (),
    max_findings: int = 6,
) -> tuple[str, dict[str, Any]]:
    """一轮 AI 腔锚点补丁 → (正文, 记录)。未改善、无补丁或调用失败时原样返回原稿。"""
    from ..text_metrics import chapter_window
    from .findings import findings_to_issues_str
    from .patch_revise import apply_patches, generate_patches

    whitelist = tuple(whitelist)
    before = scan_ai_tone(draft_text, language, whitelist=whitelist)
    info: dict[str, Any] = {
        "before": before.out_of_band,
        "rules": [h.rule for h in before.hits],
    }
    if not before.hits:
        return draft_text, {**info, "status": "clean"}
    english = _is_english(language)
    findings = ai_tone_findings(before, limit=max_findings)
    issues_str = (
        (_REPAIR_HEADER_EN if english else _REPAIR_HEADER)
        + "\n"
        + findings_to_issues_str(
            findings,
            english=english,
        )
    )
    patches = generate_patches(
        gateway,
        tier,
        stable_context=stable_context,
        draft_text=chapter_window(draft_text, english=english),
        issues_str=issues_str,
        task_label="AI Tone Patch Task" if english else "AI 腔补丁任务",
        writing_profile=writing_profile,
        contract_context=contract_context,
        english=english,
    )
    if not patches:
        return draft_text, {**info, "status": "no_patches"}
    result = apply_patches(draft_text, patches)
    info.update(patches=len(patches), applied=result.applied, failed=result.failed)
    if result.applied == 0:
        return draft_text, {**info, "status": "not_applied"}
    after = scan_ai_tone(result.text, language, whitelist=whitelist)
    info["after"] = after.out_of_band
    if not repair_accepted(before, after, draft_text, result.text):
        return draft_text, {**info, "status": "rejected"}
    return result.text, {**info, "status": "applied"}
