"""Language-aware text metrics used by drafting and quality checks.

The legacy Chinese pipeline treats Python code points as its content unit.  We
keep that behaviour for compatibility while giving English projects a real
Unicode-aware word count (contractions and hyphenated compounds count once).
"""

from __future__ import annotations

import re

# ``[^\W\d_]`` is a Unicode letter without depending on a third-party regex
# package.  Apostrophes inside contractions and hyphens inside compounds stay
# within one token: ``don't``, ``dragon-rider`` and ``O’Malley`` are one word.
_LETTER = r"[^\W\d_]"
_WORD_RE = re.compile(
    rf"{_LETTER}+(?:[\'’]{_LETTER}+)*(?:-{_LETTER}+(?:[\'’]{_LETTER}+)*)*"
    r"|\d+(?:[.,]\d+)*",
    re.UNICODE,
)
_LATIN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_OTHER_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)
_ENGLISH_MARKERS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "but",
    "by",
    "for",
    "from",
    "had",
    "has",
    "he",
    "her",
    "his",
    "i",
    "in",
    "is",
    "it",
    "not",
    "of",
    "on",
    "or",
    "she",
    "that",
    "the",
    "their",
    "they",
    "this",
    "to",
    "was",
    "we",
    "were",
    "with",
    "you",
}
_OTHER_LATIN_MARKERS = {
    # High-frequency Spanish/French/German function words.  They are used only
    # as a strong negative signal (three or more), never to identify a locale.
    "avec",
    "dans",
    "das",
    "del",
    "der",
    "des",
    "die",
    "du",
    "el",
    "elle",
    "est",
    "et",
    "hacia",
    "la",
    "las",
    "le",
    "les",
    "los",
    "mais",
    "nicht",
    "para",
    "pero",
    "por",
    "pour",
    "que",
    "qui",
    "seine",
    "un",
    "una",
    "une",
    "und",
    "von",
    "zur",
}


def count_words(text: str) -> int:
    """Return a deterministic Unicode word count.

    Punctuation and standalone symbols do not count.  Decimal/grouped numbers
    count as one token.  The function is intentionally tokenizer-independent so
    persisted counts do not change when optional NLP packages are installed.
    """

    return sum(1 for _ in _WORD_RE.finditer(text or ""))


def count_characters(text: str) -> int:
    """Return the legacy-compatible Python code-point count.

    Whitespace is included because the existing Chinese draft pipeline uses
    ``len(text)``.  Changing that meaning here would silently alter old project
    thresholds and stored chapter statistics.
    """

    return len(text or "")


def count_content_units(text: str, language: str) -> int:
    """Count words for English and characters for all other languages."""

    if _language_base(language) == "en":
        return count_words(text)
    return count_characters(text)


def language_matches(text: str, language: str) -> bool:
    """Return whether the dominant script plausibly matches ``language``.

    This is a deterministic guard, not a probabilistic language detector.  It
    deliberately allows a small amount of cross-script text for names, quoted
    terms and system labels.  Empty/symbol-only content never matches.
    """

    value = text or ""
    if not value.strip():
        return False

    latin = len(_LATIN_RE.findall(value))
    cjk = len(_CJK_RE.findall(value))
    all_letters = len(_OTHER_LETTER_RE.findall(value))
    other = max(0, all_letters - latin - cjk)
    total = latin + cjk + other
    if total == 0:
        return False

    base = _language_base(language)
    if base == "en":
        # English prose may contain occasional CJK names/labels, but Latin must
        # remain overwhelmingly dominant.
        if latin <= 0 or latin / total < 0.70:
            return False
        words = [match.group(0).casefold() for match in _WORD_RE.finditer(value)]
        if len(words) >= 8:
            english_hits = sum(word in _ENGLISH_MARKERS for word in words)
            other_hits = sum(word in _OTHER_LATIN_MARKERS for word in words)
            if other_hits >= 3 and other_hits > english_hits * 1.5:
                return False
        return True
    if base == "zh":
        # Chinese technical prose often embeds ASCII identifiers, hence the
        # slightly more permissive threshold.
        return cjk > 0 and cjk / total >= 0.50
    # No deterministic implementation is promised for other locales yet.  A
    # non-empty letter-bearing text is the safest non-blocking fallback.
    return total > 0


def iter_words(text: str):
    """Yield regex matches for callers that also need evidence spans."""

    yield from _WORD_RE.finditer(text or "")


def _language_base(language: str | None) -> str:
    return str(language or "").strip().lower().replace("_", "-").split("-", 1)[0]


# 超预算正文保留首 60% / 尾 40%：章末钩子、终场转折和状态变化多在结尾，
# 硬截前 N 字会让评委 / 摘要 / 抽取 / 检查系统性看不到它们。
_HEAD_RATIO = 0.6


def elision_marker(omitted: int, english: bool) -> str:
    """独占一行的省略标记，形制与正文明显不同，避免被模型当作正文。"""
    if english:
        return f"\n…[{omitted} chars omitted]…\n"
    return f"\n…[中略 {omitted} 字]…\n"


def head_tail(text: str, budget: int, *, english: bool = False) -> str:
    """把 text 压进 budget 字符：未超预算原样返回；超出时 首段 + 省略标记 + 尾段。

    标记长度计入预算（按全文长度估位数，实际省略数只会更小），
    因此结果长度 ≤ budget，prompt 体积与旧的 text[:budget] 截断持平。
    """
    if budget <= 0 or len(text) <= budget:
        return text
    keep = max(0, budget - len(elision_marker(len(text), english)))
    head = int(keep * _HEAD_RATIO)
    tail = keep - head
    return text[:head] + elision_marker(len(text) - keep, english) + text[len(text) - tail :]


# 整章喂给摘要 / 抽取 / 检查 / 补丁时的字符预算：覆盖常见章长（英文 ~3k 词
# ≈ 18k 字符；中文 ~6k 字），只有超长章才走 head_tail。
CHAPTER_CHARS_EN = 24_000
CHAPTER_CHARS_ZH = 12_000


def chapter_window(text: str, *, english: bool) -> str:
    """整章正文的模型输入：常见章长原样，超长时保留首尾（结尾不丢）。"""
    budget = CHAPTER_CHARS_EN if english else CHAPTER_CHARS_ZH
    return head_tail(text, budget, english=english)


# 上一章结尾原文的取量：中文约 1000 字、英文约 500 词，按段落边界取整。
TAIL_UNITS_ZH = 1000
TAIL_UNITS_EN = 500
# 西文 . ! ? 只有后接空白或文末才算句末（小数 3.5、缩写 U.S.A 中间的点不算）
_SENTENCE_END_RE = re.compile(r"(?:[。！？…]|[.!?](?=[\"”’』」)）]*(?:\s|$)))[\"”’』」)）]*\s*")


def _sentence_tail(segment: str, units: int, *, english: bool) -> str:
    """取 segment 末尾约 units 个内容单位，再对齐到句首（找不到句末则原样返回）。"""
    if english:
        words = list(_WORD_RE.finditer(segment))
        cut = words[-units].start() if len(words) > units else 0
    else:
        cut = max(0, len(segment) - units)
    rest = segment[cut:]
    m = _SENTENCE_END_RE.search(rest)
    return rest[m.end() :] if m and m.end() < len(rest) else rest


def tail_paragraphs(text: str, *, english: bool, budget: int | None = None) -> str:
    """取正文末尾约 budget 个内容单位（中文字 / 英文词），从段落开头切入，不切断段落。

    从最后一段往前累加整段，累计达到 budget 即停；最后一段本身就超过 budget 的
    极端情况（整章不分段）退回到句子边界，保证结果以完整句开头。末尾几段很短、
    再往前一段会超出预算时，用该段的句子对齐末尾补足预算，而不是只返回短结尾。
    """
    body = (text or "").strip()
    if not body:
        return ""
    budget = budget or (TAIL_UNITS_EN if english else TAIL_UNITS_ZH)
    language = "en" if english else "zh"
    paragraphs = list(re.finditer(r"[^\n]+", body))
    total = 0
    start = len(body)
    for match in reversed(paragraphs):
        units = count_content_units(match.group(0), language)
        if total and total + units > budget * 1.5:
            # 整段放不下：只补该段的句子对齐末尾，凑满预算
            part = _sentence_tail(match.group(0), budget - total, english=english)
            start = match.end() - len(part)
            break
        total += units
        start = match.start()
        if total >= budget:
            break
    tail = body[start:]
    if total > budget * 1.5:
        # 单个超长段落：保留末尾 budget 个单位，再对齐到句首
        tail = _sentence_tail(tail, budget, english=english)
    return tail.strip()


__all__ = [
    "count_words",
    "count_characters",
    "count_content_units",
    "chapter_window",
    "head_tail",
    "language_matches",
    "tail_paragraphs",
]
