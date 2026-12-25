"""English "AI tone" (slop) detector for fiction chapters.

Deterministic, no network, no LLM.  ``scan`` returns a ``ToneReport`` (see
``ai_tone.py``) that lists only the rules whose count goes beyond what human
fiction does.

Sources and licenses
--------------------
* ``_ai_tone_en_phrases.PHRASES`` is the phrase list of
  sam-paech/antislop-sampler (``slop_phrases_2025-04-07.json``), licensed
  Apache-2.0, Copyright Sam Paech.  Modified: filtered (count >= 150, no
  first/second-person, quote or name fragments, nothing that occurs in a
  corpus of public-domain novels) and pronoun-normalized (his/her/their/its/my
  collapsed to one class).
* The ``not X but Y``, ``a/the <abstract noun> of <noun>`` and scene-meaning
  rules re-express guidance from Nanako0129/sepia (MIT,
  Copyright (c) 2026 Nanako Tsai) and blader/humanizer (MIT, Copyright (c)
  2025 Siqi Chen) as regular expressions.  The sepia whitelist guidance is
  followed too: a single em dash or semicolon is not evidence, and no
  punctuation or single-adverb rule exists here.
* Thresholds were calibrated against public-domain human fiction
  (Project Gutenberg, split into ~2500-word pseudo-chapters).  The stock-phrase
  list was filtered against all 33 novels, so its human hit rate below is zero
  by construction; with the list as filtered on 16 other novels only, the rule
  fired on 0.6% of chunks of 12 unseen novels and on 0% of 5 more.

Calibration (1039 human chunks of 33 novels; 36 English chapters from the
ctx-v1 eval; "fires" = the rule is in ``hits``):

    rule                    human chunks firing   our chapters firing
    en.stock_phrase               0.0%                 63.9%
    en.stock_phrase_repeat        0.0%                  2.8%
    en.not_x_but_y                0.5%                 33.3%
    en.abstract_noun_of           0.4%                  2.8%
    en.meaning_naming             0.3%                  0.0%
    en.personified_insult         0.0%                  2.8%
    en.meta_leak                  0.1%                 13.9%

``en.abstract_noun_of`` barely separates AI from human text on this sample
(0.21 vs 0.12 per 1000 words); it only catches extreme density.  A filter-word
rule (felt/seemed/noticed...) was dropped: human chunks used those words about
twice as often as our chapters (2.6 vs 1.3 per 1000 words).

Rules
-----
Prose rules scan narration only (text inside "..." and curly double quotes is
masked).  ``en.meta_leak`` scans the whole text.

``pattern`` rules are essentially absent from human fiction (<= 2% of
~2500-word human chunks): one occurrence is reported.  ``density`` rules are
reported only when BOTH the raw count and the count per 1000 narration words
reach the table entries in ``THRESHOLDS`` (>=).  Those two numbers were set so
that <= 5% of the human chunks fire the rule.

``units`` is narration words / 1000 (at least 0.1), so ``per_k`` is per 1000
narration words.  ``whitelist`` holds strings; a match whose text contains one
of them (case-insensitive) is ignored for every rule.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from ._ai_tone_en_phrases import PHRASES
from .ai_tone import ToneHit, ToneReport

__all__ = ["scan", "THRESHOLDS", "Threshold", "RULE_IDS"]


@dataclass(frozen=True)
class Threshold:
    kind: str  # "pattern" | "density"
    min_count: int = 1  # density: fire only when count >= min_count ...
    min_per_k: float = 0.0  # ... and count / narration-kiloword >= min_per_k


# Single table for every tunable number.  Calibrated on public-domain human
# fiction: pattern rules fire on <= 2% of human chunks, density rules on <= 5%.
THRESHOLDS: dict[str, Threshold] = {
    "en.stock_phrase": Threshold("density", 2, 0.5),
    "en.stock_phrase_repeat": Threshold("pattern"),
    "en.not_x_but_y": Threshold("density", 2, 0.6),
    "en.abstract_noun_of": Threshold("density", 3, 1.0),
    "en.meaning_naming": Threshold("pattern"),
    "en.personified_insult": Threshold("pattern"),
    "en.meta_leak": Threshold("pattern"),
}

_LABELS = {
    "en.stock_phrase": "Stock phrases",
    "en.stock_phrase_repeat": "Repeated stock phrase",
    "en.not_x_but_y": "Not-X-but-Y contrast",
    "en.abstract_noun_of": "Abstract-noun wrapper",
    "en.meaning_naming": "Scene-meaning sentence",
    "en.personified_insult": "Personified-object insult simile",
    "en.meta_leak": "Assistant or markdown residue",
}

_FIXES = {
    "en.stock_phrase": (
        "Replace each stock phrase with a specific action, sensory detail or line of dialogue "
        "that belongs to this scene, or cut it; do not swap in another stock gesture."
    ),
    "en.stock_phrase_repeat": (
        "The same stock phrase recurs in this chapter; keep at most one use and rewrite or cut "
        "the repeats with details that are specific to the scene."
    ),
    "en.not_x_but_y": (
        "State the point directly instead of first denying something nobody claimed; keep a "
        "contrast only when the denied half corrects a belief the reader actually holds."
    ),
    "en.abstract_noun_of": (
        "Name the concrete thing the character does, sees or says instead of wrapping the feeling "
        "in 'a sense/wave/flicker of ...'; or cut the wrapper noun."
    ),
    "en.meaning_naming": (
        "Cut the sentence that tells the reader what the scene meant; end on a concrete action, "
        "image or line of dialogue and let the reader draw the conclusion."
    ),
    "en.personified_insult": (
        "Cut the simile that treats an object as if it had insulted the character; if the "
        "irritation matters, show it through a specific action or line of dialogue."
    ),
    "en.meta_leak": (
        "Remove the assistant or markdown residue (preamble, sign-off, code fence, heading, bullet "
        "or bold markup) so that only the chapter text remains."
    ),
}

# Report order inside a kind is by per_k; this fixes counts-dict order.
RULE_IDS: tuple[str, ...] = tuple(THRESHOLDS)

# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

_QUOTE_RE = re.compile(r'"[^"]*(?:"|$)|“[^”]*(?:”|$)')
_WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_SENT_END_RE = re.compile(r"[.!?…][\"”’')\]]*\s")
_EXAMPLE_MAX = 160
_EXAMPLES_PER_HIT = 3


def _mask_dialogue(text: str) -> str:
    """Blank out quoted speech with NUL characters, keeping offsets and line breaks.

    NUL is neither a word character nor whitespace, so a pattern cannot bridge
    two narration words across a removed quotation.

    A quote left open at the end of a paragraph (speech that continues in the
    next paragraph) is masked to the end of that paragraph.
    """
    if '"' not in text and "“" not in text:
        return text
    return "\n".join(
        _QUOTE_RE.sub(lambda m: "\x00" * len(m.group(0)), line)
        if ('"' in line or "“" in line)
        else line
        for line in text.split("\n")
    )


def _excerpt(text: str, start: int, end: int) -> str:
    """The sentence around ``text[start:end]``: an exact substring, <= 160 chars."""
    left = text.rfind("\n", 0, start) + 1
    for m in _SENT_END_RE.finditer(text, left, start):
        left = m.end()
    nl = text.find("\n", end)
    limit = len(text) if nl < 0 else nl
    match = _SENT_END_RE.search(text, end, limit)
    right = match.start() + 1 if match else limit
    while right < limit and text[right] in "\"”’')]":
        right += 1
    if right - left > _EXAMPLE_MAX:
        if end - start >= _EXAMPLE_MAX:
            left, right = start, min(right, start + _EXAMPLE_MAX)
        else:
            a = max(left, start - (_EXAMPLE_MAX - (end - start)) // 2)
            b = min(right, a + _EXAMPLE_MAX)
            a = max(left, b - _EXAMPLE_MAX)
            while a > left and a < start and not text[a - 1].isspace():
                a += 1  # start on a word boundary
            left, right = a, b
        while right < len(text) and right > end and not text[right].isspace():
            right -= 1  # end on a word boundary
    while left < right and text[left].isspace():
        left += 1
    while right > left and text[right - 1].isspace():
        right -= 1
    return text[left:right]


# ---------------------------------------------------------------------------
# Stock-phrase matcher: one trie-compressed alternation regex
# ---------------------------------------------------------------------------

_POSS = "his|her|their|its|my"
_PRON_TOKEN = "{p}"
_PHRASE_TOKEN_RE = re.compile(r"\{p\}|[a-z]+(?:'[a-z]+)*|[,;:.!?—–-]")


def _phrase_steps(phrase: str) -> list[str]:
    """Regex fragments, one per token, whitespace-tolerant."""
    toks = _PHRASE_TOKEN_RE.findall(phrase.replace("’", "'").lower())
    steps: list[str] = []
    after_punct = True
    for i, tok in enumerate(toks):
        if tok == _PRON_TOKEN or tok[0].isalpha():
            frag = f"(?:{_POSS})" if tok == _PRON_TOKEN else re.escape(tok).replace("'", "['’]")
            sep = "" if i == 0 else (r"\s*" if after_punct else r"\s+")
            steps.append(sep + frag)
            after_punct = False
        else:
            steps.append(r"\s*[-‐]\s*" if tok == "-" else r"\s*" + re.escape(tok))
            after_punct = True
    return steps


def _trie_regex(phrases: Iterable[str]) -> str:
    root: dict = {}
    for phrase in phrases:
        node = root
        for step in _phrase_steps(phrase):
            node = node.setdefault(step, {})
        node[""] = {}

    def render(node: dict) -> str:
        alts = [key + render(child) for key, child in sorted(node.items()) if key]
        if not alts:
            return ""
        body = alts[0] if len(alts) == 1 else "(?:" + "|".join(alts) + ")"
        if "" in node:  # a shorter phrase ends here; the longer one is tried first
            body = "(?:" + body + ")?"
        return body

    return render(root)


def build_phrase_regex(phrases: Iterable[str]) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + _trie_regex(phrases) + r")\b", re.I)


_STOCK_RE = build_phrase_regex(PHRASES)
_POSS_WORD_RE = re.compile(rf"\b(?:{_POSS})\b")


def _phrase_key(matched: str) -> str:
    key = re.sub(r"\s+", " ", matched.lower().replace("’", "'"))
    key = re.sub(r"\s*([,;:.!?—–-])\s*", r"\1 ", key).strip()
    return _POSS_WORD_RE.sub(_PRON_TOKEN, key)


# ---------------------------------------------------------------------------
# Regex rules
# ---------------------------------------------------------------------------

_SUBJ = r"(?:it|this|that|he|she|they|there|these|those|what)"
_BE = r"(?:was|were|is|are|am)"
_NEG = r"(?:n['’]t|\s+not)"
_AUX2 = r"(?:['’]s|['’]re|\s+" + _BE + r"|\s+had|\s+has|\s+did|\s+meant)"

_NOT_X_BUT_Y_RE = re.compile(
    "|".join(
        [
            # It wasn't fear; it was something else.  He was not angry, he was tired.
            # (across a sentence break the subject must repeat: "It was not X. It was Y.")
            rf"\b(?P<subj>{_SUBJ})\s*(?:['’]s|['’]re|\s+{_BE})?\s*{_NEG}\b[^.!?;\n]{{1,70}}?(?:[;,—–:]\s*{_SUBJ}|[.!]\s+(?P=subj))\s*{_AUX2}\b",
            # This does not mean X. It means Y.
            r"\b(?:this|that|it)\s+(?:does|did|do)(?:\s+not|n['’]t)\s+mean\b[^.!?\n]{1,120}[.!?]\s+(?:it|that|this)\s+(?:means|meant)\b",
            # was not a request, but a command
            rf"\b(?:{_BE}|{_SUBJ}['’]s)\s*(?:not|n['’]t)\s+(?:an?|the)\b[^.!?;\n]{{1,50}}?,\s+but\s+(?:an?|the)\b",
            # not because X, but because Y / not out of X, but out of Y
            r"\bnot\s+(?:because|out of|from|by|with|for)\b[^.!?;\n]{1,60}?[,;—–]\s*(?:but\s+)?(?:because|out of|from|by|with|for)\b",
        ]
    ),
    re.I,
)

_ABS_NOUNS = (
    "mix|mixture|sense|wave|flicker|pang|surge|hint|rush|knot|tangle|swirl|blend|twinge|jolt|"
    "ripple|mingling|tinge|undercurrent|glimmer|sliver|cascade|stab|whirl"
)
_ABS_ADJ = (
    "faint|slight|brief|sudden|small|sharp|familiar|odd|strange|curious|deep|growing|dull|cold|"
    "warm|tiny|distant|quiet|fleeting|bitter|fresh|renewed|new|strong|sickening|dizzying|heady|"
    "momentary|complex|potent|volatile|toxic|fragile|unfamiliar|unexpected|unsettling|peculiar"
)
_ABS_SKIP_OBJ = (
    "the|a|an|his|her|their|its|my|our|your|this|that|these|those|him|them|us|me|it|one|two|three|"
    "some|any|every|each|all|many|people|men|women|children|trees|light|water|wind|air|smoke|dust|"
    "fire|flame|hand|hands|fingers|teeth|snow|rain|steel|metal|colou?r|gr[ae]y|white|black|red|"
    "blue|green|gold|silver|amber"
)
_ABSTRACT_RE = re.compile(
    rf"\b(?:a|an|the)\s+(?:(?:{_ABS_ADJ})\s+)?(?:{_ABS_NOUNS})\s+of\s+(?!(?:{_ABS_SKIP_OBJ})\b)[a-z]",
    re.I,
)

_MEANING_RE = re.compile(
    "|".join(
        [
            r"\b(?:the\s+)?(?:message|lesson|meaning|point|implication|warning)\s+(?:was|is)\s+(?:clear|unmistakable)\b",
            r"\b(?:it|this|that)\s+(?:was|is)\s+(?:a|an)\s+(?:lesson|reminder|testament|masterclass)\s+(?:in|of|to|that)\b",
            r"\b(?:a|the)\s+testament\s+to\b",
            r"\bsomething\s+(?:fundamental\s+|essential\s+|important\s+|vital\s+)?(?:had\s+)?(?:shifted|changed)\b",
            r"\bin\s+that\s+(?:moment|instant|heartbeat|breath|second)\b,?\s+(?:\w+\s+){0,2}?(?:understood|realized|realised|knew|grasped|recognized)\b",
            r"\b(?:this|that|it)\s+(?:was|is)\s+(?:only|just|merely)\s+the\s+(?:beginning|start)\b",
            r"\b(?:nothing|things)\s+(?:would|will)\s+(?:ever\s+)?be\s+the\s+same\b",
            r"\bthe\s+(?:stakes|game)\s+(?:had|have)\s+(?:just\s+)?(?:changed|shifted|been\s+raised)\b",
        ]
    ),
    re.I,
)

_INSULT_VERBS = (
    "insulted|offended|wronged|slighted|affronted|betrayed|cheated|mocked|snubbed|disrespected"
)
_PERSONIFIED_RE = re.compile(
    "|".join(
        [
            rf"\bas\s+(?:if|though)\s+(?:it|the\s+(?:\w+\s+){{0,2}}\w+|that\s+\w+|this\s+\w+)\s+(?:had|has|would\s+have)\s+(?:personally\s+|deliberately\s+|somehow\s+|just\s+|only\s+)?(?:{_INSULT_VERBS})\b",
            r"\bpersonally\s+(?:insulted|offended|wronged|affronted|betrayed|slighted)\b",
            r"\bas\s+(?:if|though)\s+(?:it|the\s+\w+)\s+(?:were|was)\s+(?:a\s+)?(?:personal|mortal|sworn)\s+(?:enemy|insult|affront|offen[cs]e|rival|foe)\b",
            r"\b(?:as\s+(?:if|though)|like)\s+(?:it|the\s+\w+)\s+owed\s+(?:him|her|them|me)\b",
        ]
    ),
    re.I,
)

_META_RE = re.compile(
    "|".join(
        [
            r"\bas\s+an?\s+(?:AI|A\.I\.|artificial\s+intelligence|(?:large\s+)?language\s+model|LLM)\b",
            r"(?im:^[ \t]*(?:certainly|sure|of\s+course|absolutely)\s*(?:!|[,:.]?\s+(?:here(?:['’]s|\s+is|\s+are)|I(?:['’]ll|\s+will|\s+can))\b))",
            r"(?im:^[ \t]*(?:\*\*|#+\s*)?here(?:['’]s|\s+is|\s+are)\s+(?:the|your|a|an|my)\s+(?:\w+\s+){0,4}?(?:chapter|draft|revision|revised|rewrite|rewritten|version|continuation|scene|passage)\b)",
            r"\bI\s+hope\s+(?:this|that)\s+(?:helps|works|meets|chapter|draft|is\s+what)\b",
            r"\blet\s+me\s+know\s+if\s+you(?:['’]d|\s+would)?\s+(?:like|want|need)\b",
            r"\bwould\s+you\s+like\s+me\s+to\s+(?:continue|expand|revise|adjust|write|rewrite)\b",
            r"(?m:^[ \t]{0,3}#{1,6}[ \t]+\S)",
            r"(?m:^[ \t]*[-*+•][ \t]+(?![-*+•\s]*$)\S)",
            r"\*\*[^*\n]+\*\*",
            r"(?m:^[ \t]*```)",
            r"(?im:^[ \t]*[\[(]?\s*(?:word\s+count|end\s+of\s+(?:chapter|draft|scene))\b)",
        ]
    ),
    re.I,
)


# ---------------------------------------------------------------------------
# Scan
# ---------------------------------------------------------------------------


def _ignored(matched: str, whitelist: tuple[str, ...]) -> bool:
    if not whitelist:
        return False
    low = matched.casefold()
    return any(w in low for w in whitelist)


def _spans(
    rx: re.Pattern[str], text: str, whitelist: tuple[str, ...]
) -> list[tuple[int, int, str]]:
    return [
        (m.start(), m.end(), m.group(0))
        for m in rx.finditer(text)
        if not _ignored(m.group(0), whitelist)
    ]


def _examples(original: str, spans: list[tuple[int, int, str]]) -> tuple[str, ...]:
    out: list[str] = []
    for start, end, _ in spans:
        ex = _excerpt(original, start, end)
        if ex and ex not in out:
            out.append(ex)
            if len(out) == _EXAMPLES_PER_HIT:
                break
    return tuple(out)


def _fires(rule: str, count: int, per_k: float) -> bool:
    th = THRESHOLDS[rule]
    if th.kind == "pattern":
        return count >= 1
    return count >= th.min_count and per_k >= th.min_per_k


def scan(text: str, *, whitelist: Iterable[str] = ()) -> ToneReport:
    """Scan one English chapter and return the rules that exceed human ranges."""
    original = text or ""
    if isinstance(whitelist, str):
        whitelist = (whitelist,)
    wl = tuple(w.casefold() for w in whitelist if w)
    narration = _mask_dialogue(original)
    units = max(len(_WORD_RE.findall(narration)) / 1000.0, 0.1)

    spans: dict[str, list[tuple[int, int, str]]] = {rule: [] for rule in RULE_IDS}
    stock = _spans(_STOCK_RE, narration, wl)
    spans["en.stock_phrase"] = stock
    seen: dict[str, list[tuple[int, int, str]]] = {}
    for sp in stock:
        seen.setdefault(_phrase_key(sp[2]), []).append(sp)
    spans["en.stock_phrase_repeat"] = [group[1] for group in seen.values() if len(group) >= 2]
    spans["en.not_x_but_y"] = _spans(_NOT_X_BUT_Y_RE, narration, wl)
    spans["en.abstract_noun_of"] = _spans(_ABSTRACT_RE, narration, wl)
    spans["en.meaning_naming"] = _spans(_MEANING_RE, narration, wl)
    spans["en.personified_insult"] = _spans(_PERSONIFIED_RE, narration, wl)
    spans["en.meta_leak"] = _spans(_META_RE, original, wl)

    counts: dict[str, int] = {}
    hits: list[ToneHit] = []
    for rule in RULE_IDS:
        found = spans[rule]
        count = len(found)
        counts[rule] = count
        per_k = count / units
        if not count or not _fires(rule, count, per_k):
            continue
        hits.append(
            ToneHit(
                rule=rule,
                label=_LABELS[rule],
                kind=THRESHOLDS[rule].kind,
                count=count,
                per_k=round(per_k, 3),
                examples=_examples(original, found),
                fix=_FIXES[rule],
            )
        )
    hits.sort(key=lambda h: (h.kind != "pattern", -h.per_k))
    return ToneReport(language="en", units=round(units, 3), counts=counts, hits=tuple(hits))
