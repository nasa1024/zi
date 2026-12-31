"""Inline passage revision helper (rewrite, expand, shorten, continue).

Operates directly through LLMGateway.generate at ModelTier.MID so authors can
revise highlighted passages or continue prose at the cursor without running
Orchestrator.generate_chapter or mutating draft_index.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..app.security import sanitize_user_text
from ..control_plane.llm.gateway import LLMGateway
from ..control_plane.llm.provider import Message
from ..control_plane.llm.tiers import ModelTier
from ..writing_profiles import compile_system_prompt

_PASSAGE_SYSTEM_ZH = """\
你是 zi 的行内段落润色与续写助手。请严格遵循项目的写作风格、视角、时态与语言要求，\
针对作者选中的局部段落或光标位置产出可直接替换/插入的正文。

规则：
- 只输出修订或续写后的纯正文片段，不要添加任何解释、标题、序号、引号包裹或 Markdown 代码块。
- 保持与前后文语气、人物性格、称呼与叙事节奏的自然衔接，不要复述前文或后文已有内容。
- 未经指令要求，不要擅自改动既定剧情事实或引入与章节目标冲突的新设定。
"""

_PASSAGE_SYSTEM_EN = """\
You are zi's inline passage revision and continuation assistant. Strictly follow the project's \
writing profile, point of view, tense, spelling variant, and tone to produce prose that can be \
spliced directly into the chapter.

Rules:
- Output ONLY the revised or continued prose passage. Do not add commentary, labels, bullet \
lists, surrounding quotes, or Markdown code fences.
- Maintain seamless continuity in voice, character, tense, and pacing with the surrounding \
context. Do not repeat text already present in the preceding or following context.
- Preserve established plot facts and align with the chapter goal unless explicitly instructed \
otherwise.
"""

_ACTION_DIRECTIVES_ZH: dict[str, str] = {
    "rewrite": "改写以下选中段落：优化语感、画面感与节奏，保持原有情节含义与前后衔接。",
    "expand": "扩写以下选中段落：补充更丰富的细节、感官描写与情绪层次，同时与上下文自然衔接。",
    "shorten": "精简以下选中段落：压缩冗余表述、提炼核心动作与情绪，保留关键信息与人物口吻。",
    "continue": "在光标处自然续写 2 到 3 句正文，紧接前文并顺畅衔接到后文（如有），不要重复前文内容。",
}

_ACTION_DIRECTIVES_EN: dict[str, str] = {
    "rewrite": (
        "Rewrite the selected passage to improve flow, imagery, and pacing while preserving "
        "its plot meaning and continuity."
    ),
    "expand": (
        "Expand the selected passage with richer sensory detail, emotion, and rhythm while "
        "staying seamless with the surrounding context."
    ),
    "shorten": (
        "Shorten and tighten the selected passage by cutting filler while keeping every "
        "essential plot beat and character voice."
    ),
    "continue": (
        "Write 2 to 3 natural continuation sentences immediately following the preceding "
        "context (bridging smoothly toward any following context). Do not repeat the preceding text."
    ),
}

_CODE_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n```\s*$", re.DOTALL)


@dataclass
class PassageReviseResult:
    proposed_text: str
    tokens: int
    usd: float
    cache_read_tokens: int
    model: str


def _is_english_profile(writing_profile: Mapping[str, Any] | None) -> bool:
    if not writing_profile:
        return False
    lang = str(writing_profile.get("content_language") or writing_profile.get("language") or "")
    return lang.lower().startswith("en")


def _clean_passage_output(text: str) -> str:
    cleaned = text.strip()
    match = _CODE_FENCE_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()
    return cleaned


def build_passage_prompts(
    *,
    action: str,
    selected_text: str,
    prefix_context: str = "",
    suffix_context: str = "",
    instruction: str | None = None,
    writing_profile: Mapping[str, Any] | None = None,
    chapter_goal: str | None = None,
) -> tuple[str, str]:
    """Build (system_prompt, user_prompt) respecting content_language and writing_profile."""
    english = _is_english_profile(writing_profile)
    lang = str(
        (writing_profile or {}).get("content_language")
        or (writing_profile or {}).get("language")
        or ("en-US" if english else "zh-CN")
    )
    if writing_profile:
        system_prompt = compile_system_prompt(
            _PASSAGE_SYSTEM_ZH,
            writing_profile,
            english_system=_PASSAGE_SYSTEM_EN,
        )
    else:
        system_prompt = _PASSAGE_SYSTEM_EN if english else _PASSAGE_SYSTEM_ZH

    if lang == "en-GB":
        system_prompt += "\n\nContent language: British English (en-GB spelling and conventions)."
    elif lang == "en-US":
        system_prompt += "\n\nContent language: American English (en-US spelling and conventions)."

    directives = _ACTION_DIRECTIVES_EN if english else _ACTION_DIRECTIVES_ZH
    directive = directives.get(action, directives["rewrite"])

    sections: list[str] = []
    if english:
        sections.append(f"## Task\n{directive}")
    else:
        sections.append(f"## 任务\n{directive}")

    clean_instruction = sanitize_user_text((instruction or "").strip(), max_length=1000)
    if clean_instruction:
        label = "## Author Instruction" if english else "## 作者自定义指令"
        sections.append(f"{label}\n{clean_instruction}")

    clean_goal = (chapter_goal or "").strip()
    if clean_goal:
        label = "## Chapter Contract Goal" if english else "## 本章目标"
        sections.append(f"{label}\n{clean_goal}")

    if prefix_context:
        label = "## Preceding Context" if english else "## 前文上下文"
        sections.append(f"{label}\n{prefix_context}")

    if selected_text:
        label = "## Selected Passage" if english else "## 选中段落"
        sections.append(f"{label}\n{selected_text}")

    if suffix_context:
        label = "## Following Context" if english else "## 后文上下文"
        sections.append(f"{label}\n{suffix_context}")

    return system_prompt, "\n\n".join(sections)


def revise_passage(
    gateway: LLMGateway,
    *,
    action: str,
    selected_text: str,
    prefix_context: str = "",
    suffix_context: str = "",
    instruction: str | None = None,
    writing_profile: Mapping[str, Any] | None = None,
    chapter_goal: str | None = None,
    max_tokens: int = 2048,
    temperature: float = 0.8,
) -> PassageReviseResult:
    """Execute a single inline passage revision through LLMGateway at ModelTier.MID."""
    system_prompt, user_prompt = build_passage_prompts(
        action=action,
        selected_text=selected_text,
        prefix_context=prefix_context,
        suffix_context=suffix_context,
        instruction=instruction,
        writing_profile=writing_profile,
        chapter_goal=chapter_goal,
    )
    tokens_before = gateway.ledger.tokens_spent
    usd_before = gateway.ledger.usd_spent
    cache_before = gateway.ledger.cache_read_tokens

    resp = gateway.generate(
        ModelTier.MID,
        [Message(role="user", content=user_prompt)],
        system=system_prompt,
        max_tokens=max_tokens,
        temperature=temperature,
    )
    proposed = _clean_passage_output(resp.text)
    model_id = (getattr(resp.usage, "model", "") or "") or gateway.model_for(ModelTier.MID)
    return PassageReviseResult(
        proposed_text=proposed,
        tokens=max(0, gateway.ledger.tokens_spent - tokens_before),
        usd=max(0.0, gateway.ledger.usd_spent - usd_before),
        cache_read_tokens=max(0, gateway.ledger.cache_read_tokens - cache_before),
        model=model_id,
    )
