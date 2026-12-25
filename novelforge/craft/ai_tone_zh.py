"""中文 AI 腔检测（确定性规则，无网络、无 LLM）。

Ported from zenstory-ai/oh-story-claudecode (MIT, Copyright (c) 2025-2026
oh-story-claudecode), skills/story-deslop/scripts/check-ai-patterns.js and
check-degeneration.js. 许可全文见 ``THIRD_PARTY_NOTICES.md``。

相对源脚本的改动：
- JS 改写为 Python（``re``，正则预编译）；输出由逐处 finding 改成 :class:`ToneReport`：
  每条规则一个原始命中数，越界规则出一条 :class:`ToneHit`（≤3 条逐字例句）。
- 删除 em-dash（破折号）规则：本项目不把 —— 当 AI 腔。
- 不移植：引号强调（quote-emphasis-tic：在本项目章节里多命中拟声词与世界观专名，"去掉引号"会伤专名）、
  长段落/碎排版类（long-paragraph）、系统公告公文腔（题材专用）、
  跨段/同动词工整并列（formulaic-parallelism，源脚本逐处报且自称有正常用法）、
  截断检测（truncated，由生成端 finish_reason 判更准）、字符名/标点规范化、markdown 格式检查、
  check-degeneration 的 tier2 章节词（本章/下一章/前文/读者…，源脚本也只作 advisory，
  故事内读书时会误报）。
- 新增：check-degeneration 之外补了中文"对话式前后缀"泄漏（"以下是续写的内容""续写如下："
  "希望这段符合你的要求"），仅匹配行首/行尾且只扫引号外，源脚本只有英文开场白。
- ``units``/密度分母只数引号外叙述的汉字（源脚本还数字母数字），章标题/列表/引用等结构行不计。
- 代码围栏只抹标记行、内容照扫（小说里 ``` 是模型套在整章外的包装，源脚本整块跳过会让整章零命中）。
- 跨段"不是A。（空行）是B"的跳空补上全角空格（\\u3000，中文段首缩进），源脚本只跳半角空白。
- 章标题识别容忍"第 1 章"这种数字两侧带空格的写法。
- 电报体分布（overcompressed / low_connective）是整章判断：越界时按一处 pattern 报，``counts`` 记 0/1。
- ``whitelist``：命中片段与白名单字面量互相包含即忽略（源脚本是先把字面量抹成占位符）。

口径：``pattern`` 规则在真人语料里几乎不出现，命中一次即报；``density`` 规则人类也会用，
命中数与每千汉字密度都越过 :data:`THRESHOLDS` 才报。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .ai_tone import ToneHit, ToneReport

# ── 阈值（可调）──────────────────────────────────────────────────────────────
# min_hits / min_per_k 同时越过才报；pattern 类取 1 / 0（命中即报）。
# 其余键是该规则的附加门槛。括号内是源脚本 check-ai-patterns.js 的行号。
THRESHOLDS: dict[str, dict[str, float]] = {
    # pattern：命中一次即报
    "zh.negation_flip": {"min_hits": 1, "min_per_k": 0.0},  # :1446-1542
    "zh.reverse_negation": {"min_hits": 1, "min_per_k": 0.0},  # :237-238
    "zh.negation_parade": {"min_hits": 1, "min_per_k": 0.0},  # :217-220
    "zh.voice_contrast": {"min_hits": 1, "min_per_k": 0.0},  # :206
    "zh.trailer_ending": {"min_hits": 1, "min_per_k": 0.0, "window_chars": 600},  # :246-247
    "zh.trailer_summary": {"min_hits": 1, "min_per_k": 0.0, "window_chars": 600},  # :262
    # check-degeneration.js:26-28 / :32-44 / :61
    "zh.repeat_loop": {
        "min_hits": 1,
        "min_per_k": 0.0,
        "min_sentence": 12,
        "min_repeat": 3,
        "min_adjacent": 8,
    },
    "zh.meta_leak": {"min_hits": 1, "min_per_k": 0.0},
    "zh.pipeline_term_leak": {"min_hits": 1, "min_per_k": 0.0},
    # density：次数与千字密度双门槛
    "zh.stock_phrase": {"min_hits": 8, "min_per_k": 12.0},  # :124-125
    "zh.simile": {"min_hits": 7, "min_per_k": 3.0},  # :132-133
    "zh.stock_reaction": {"min_hits": 4, "min_per_k": 1.5},  # :83,88
    "zh.abstract_summary": {"min_hits": 3, "min_per_k": 4.0},  # :108-109
    "zh.micro_action": {"min_hits": 5, "min_per_k": 6.0},  # :63,68
    "zh.negation_pair": {"min_hits": 3, "min_per_k": 0.0},  # :67（源只设次数门槛）
    "zh.reasoning_chain": {
        "min_hits": 8,
        "min_per_k": 18.0,
        "core_min_hits": 4,
        "min_buckets": 2,
    },  # :143-146
    # 以下两条的源门槛按"段/句式"计：一段/一串满足即成立（:94-95、:54-55）
    "zh.action_list": {"min_hits": 1, "min_per_k": 0.0, "min_verbs": 5, "min_separators": 4},
    "zh.period_stutter": {"min_hits": 1, "min_per_k": 0.0, "min_run": 6, "max_sentence": 5},
    # 电报体分布：count 是短段/短句数，附加门槛里的"偏少"是上限（:165-169、:175-179）
    "zh.overcompressed": {
        "min_hits": 1,
        "min_per_k": 0.0,
        "min_chars": 1200,
        "min_paras": 45,
        "short_max_chars": 15,
        "short_ratio": 0.58,
        "particle_per_k": 85.0,
    },
    "zh.low_connective": {
        "min_hits": 1,
        "min_per_k": 0.0,
        "min_chars": 800,
        "function_per_k": 100.0,
        "plain_per_k": 65.0,
        "long_sentence_chars": 30,
        "long_sentence_ratio": 0.08,
        "short_sentence_chars": 12,
    },
}

_EXAMPLE_LIMIT = 120
_MAX_EXAMPLES = 3
_MIN_UNITS = 0.1

# ── 文本预处理 ───────────────────────────────────────────────────────────────
# 成对引号（台词/系统播报/弹幕）。片段不跨行：漏一个收引号不能把后面整段叙述吞掉（源 :191-196）。
_QUOTE_PAIRS = (
    ("「", "」"),
    ("『", "』"),
    ("【", "】"),
    ("“", "”"),
    ("‘", "’"),
    ('"', '"'),
    ("'", "'"),
)
_QUOTE_RES = tuple(
    re.compile(f"{re.escape(o)}[^{re.escape(c)}\\n]*{re.escape(c)}") for o, c in _QUOTE_PAIRS
)
_CUT = "\x00"  # 被引号吃掉的位置；长度不变，偏移不漂

_STOP = frozenset("。！？!?\n")
_SOFT_SEP = frozenset("，,、；;：:")
_HARD_SEP = frozenset("。.！!？?")
_TAG_PARTICLES = frozenset("吗吧嘛")
_AFFIRM_PARTICLES = frozenset("的啊呀呢")
_AFFIRM_BOUNDARY = frozenset(
    [
        "",
        "，",
        ",",
        "。",
        ".",
        "！",
        "!",
        "？",
        "?",
        "、",
        "；",
        ";",
        "：",
        ":",
        "\n",
        "\r",
        "\t",
        " ",
    ]
)
_EITHER_OR_PREV = frozenset("不就也")
_GAP_CHARS = frozenset(" \t\r\n　")

_HAN_RE = re.compile(r"[一-鿿]")
_DIVIDER_RE = re.compile(r"^(?:-{3,}|[*_]{3,})$")
_STRUCTURAL_RE = re.compile(r"^(?:#{1,6}\s|>\s?|[-*+]\s|\d+[.)]\s|\|)")
_TITLE_HEAD_RE = re.compile(r"^第\s*[零一二三四五六七八九十百千万两\d]+\s*章")
_TITLE_LINE_RE = re.compile(r"^第\s*[零一二三四五六七八九十百千万两\d]+\s*章(?:\s|_|$)")
_FENCE_RE = re.compile(r"^(?:`{3,}|~{3,})")
_YAML_FIELD_RE = re.compile(r"^[A-Za-z0-9_-]+:\s*")
_SENTENCE_RE = re.compile(r"[^。！？!?]+")


def _han_len(s: str) -> int:
    return len(_HAN_RE.findall(s))


def _quote_cut(line: str) -> str:
    """成对引号内片段（含引号）换成 \\x00，顺序与源 stripQuoted/maskQuoted 一致。"""
    out = line
    for rx in _QUOTE_RES:
        out = rx.sub(lambda m: _CUT * len(m.group()), out)
    return out


def _quoted_ranges(text: str) -> list[tuple[int, int]]:
    """各引号对分别匹配的 [start, end)，供 not-is 豁免台词、引号强调判嵌套（源 quotedRanges）。"""
    return [(m.start(), m.end()) for rx in _QUOTE_RES for m in rx.finditer(text)]


def _mask_comments(
    line: str, open_before: bool, idx: int, unclosed: frozenset
) -> tuple[str, bool, tuple | None]:
    """行内 HTML 注释换成等长空格；``unclosed`` 里的 ``<!--`` 到文末都没闭合，只抹这四个字符。"""
    out: list[str] = []
    is_open = open_before
    cursor = 0
    opened_at = None
    n = len(line)
    while cursor < n:
        if is_open:
            close = line.find("-->", cursor)
            end = n if close == -1 else close + 3
            out.append(" " * (end - cursor))
            cursor = end
            if close != -1:
                is_open = False
            continue
        start = line.find("<!--", cursor)
        if start == -1:
            out.append(line[cursor:])
            break
        out.append(line[cursor:start] + "    ")
        cursor = start + 4
        if (idx, start) in unclosed:
            continue
        is_open = True
        opened_at = (idx, start)
    return "".join(out), is_open, opened_at


def _has_front_matter(lines: list[str]) -> bool:
    if not lines or lines[0].strip() != "---":
        return False
    saw_field = False
    for raw in lines[1:40]:
        t = raw.strip()
        if t == "---":
            return saw_field
        if _YAML_FIELD_RE.match(t):
            saw_field = True
    return False


def _blank_non_prose(text: str) -> str:
    """front matter、代码围栏标记行、HTML 注释抹成空格（长度与换行不变），其余原样。

    围栏只抹标记行、内容照扫：小说正文里没有代码块，``` 是模型套在整章外的包装，
    源脚本把围栏内整体跳过会让一整章静默变成零命中。
    """
    raw = text.split("\n")
    unclosed: frozenset = frozenset()
    while True:
        out: list[str] = []
        in_front = _has_front_matter(raw)
        comment_open = False
        comment_start = None
        for i, line in enumerate(raw):
            t = line.strip()
            if in_front:
                if i > 0 and t == "---":
                    in_front = False
                out.append(" " * len(line))
                continue
            if _FENCE_RE.match(t) and not comment_open:
                out.append(" " * len(line))
                continue
            masked, comment_open, opened_at = _mask_comments(line, comment_open, i, unclosed)
            if opened_at is not None:
                comment_start = opened_at
            out.append(masked)
        if comment_open and comment_start is not None:
            unclosed = unclosed | {comment_start}
            continue
        return "\n".join(out)


class _Line:
    """一行（注释/围栏已抹空）及其引号外叙述。"""

    __slots__ = ("start", "text", "trimmed", "prose", "cut", "narr", "idx", "_masked")

    def __init__(self, start: int, text: str):
        self.start = start
        self.text = text
        self.trimmed = text.strip()
        self.cut = _quote_cut(text)
        chars, idx = [], []
        for i, c in enumerate(self.cut):
            if c != _CUT:
                chars.append(c)
                idx.append(i)
        self.narr = "".join(chars)  # stripQuoted：引号片段删掉
        self.idx = idx  # narr 下标 -> 行内下标
        self._masked: str | None = None
        t = self.trimmed
        self.prose = (
            bool(t)
            and not _DIVIDER_RE.match(t)
            and not _STRUCTURAL_RE.match(t)
            and not _TITLE_LINE_RE.match(t)
        )

    @property
    def masked(self) -> str:
        """maskQuoted：引号片段换成等长全角问号，偏移与原文一致。"""
        if self._masked is None:
            self._masked = self.cut.replace(_CUT, "？")
        return self._masked

    def span(self, a: int, b: int) -> tuple[int, int]:
        """narr 内 [a, b) 映射回全文偏移（中间若夹着引号片段则一并包含）。"""
        return self.start + self.idx[a], self.start + self.idx[max(a, b - 1)] + 1


_M = tuple[int, int, str]  # (start, end, tag)：命中区间（全文偏移，右开）与规则内部标签


class _Doc:
    def __init__(self, text: str):
        self.text = text
        self.work = _blank_non_prose(text)
        self.lines: list[_Line] = []
        pos = 0
        for raw in self.work.split("\n"):
            self.lines.append(_Line(pos, raw))
            pos += len(raw) + 1
        self.prose = [ln for ln in self.lines if ln.prose]
        self.inq = bytearray(len(text))
        for ln in self.lines:
            for i, c in enumerate(ln.cut):
                if c == _CUT:
                    self.inq[ln.start + i] = 1
        self.narration_han = sum(_han_len(ln.narr) for ln in self.prose)
        self._quoted: list[tuple[int, int]] | None = None
        # degeneration 口径：非空、非 # 标题、非分隔线；首个内容行若是章标题则不算
        content = [
            ln
            for ln in self.lines
            if ln.trimmed
            and not ln.trimmed.startswith("#")
            and not re.match(r"^-{3,}$", ln.trimmed)
        ]
        if content and _TITLE_HEAD_RE.match(content[0].trimmed):
            content = content[1:]
        self.content = content

    @property
    def quoted(self) -> list[tuple[int, int]]:
        if self._quoted is None:
            self._quoted = _quoted_ranges(self.work)
        return self._quoted

    def _boundary(self, p: int) -> bool:
        """p 处是句界：引号外的句末标点，或紧贴收引号的引号内句末标点（「走。」后另起一句）。"""
        w, q, n = self.work, self.inq, len(self.work)
        if w[p] not in _STOP:
            return False
        return not q[p] or (p + 1 < n and bool(q[p + 1]) and (p + 2 >= n or not q[p + 2]))

    def example(self, a: int, b: int) -> str:
        """包含 [a, b) 的整句，逐字取自原文，≤120 字；引号内部的句读不断句。"""
        w, q, n = self.work, self.inq, len(self.work)
        lo = a
        while lo > 0 and not self._boundary(lo - 1):
            lo -= 1
        if lo > 0 and q[lo - 1]:
            lo += 1  # 句界是引号内的句号：从收引号之后起
        hi = b
        while hi < n and not self._boundary(hi):
            hi += 1
        if hi < n:
            hi += 2 if q[hi] else (0 if w[hi] == "\n" else 1)  # 带上句末标点（和紧随的收引号）
        hi = min(hi, n)
        if hi - lo > _EXAMPLE_LIMIT:
            win_lo = max(lo, a - 30)
            hi = min(hi, win_lo + _EXAMPLE_LIMIT)
            lo = max(lo, hi - _EXAMPLE_LIMIT)
        return self.text[lo:hi].strip()


def _inside(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in ranges)


# ── blocking 类（pattern）────────────────────────────────────────────────────


def _at(w: str, i: int) -> str:
    return w[i] if 0 <= i < len(w) else ""


def _skip_gap(w: str, i: int) -> int:
    """跳过空白与换行（含空行、全角段首缩进），停在下一个实义字符。"""
    n = len(w)
    while i < n and w[i] in _GAP_CHARS:
        i += 1
    return i


def _is_affirmation_at(w: str, i: int) -> bool:
    """「是的/是啊/是呀/是呢」+ 标点：承接确认语，不是肯定翻转。"""
    return (
        _at(w, i) == "是"
        and _at(w, i + 1) in _AFFIRM_PARTICLES
        and _at(w, i + 2) in _AFFIRM_BOUNDARY
    )


def _flip_marker_end(w: str, start: int) -> int:
    """源 findPositiveFlipEnd：从「不是」后找「而是 / ，是 / 。是 / 紧贴的是」，返回翻转词末位，没有则 -1。"""
    n = len(w)
    index = start + 2
    scanned = 0
    crossed = False
    while index < n and scanned <= 80:
        ch = w[index]
        if w.startswith("而是", index):
            return index + 2
        if ch in _SOFT_SEP:
            nxt = _skip_gap(w, index + 1)
            if w.startswith("而是", nxt):
                return nxt + 2
            if (
                _at(w, nxt) == "是"
                and _at(w, nxt + 1) not in _TAG_PARTICLES
                and not _is_affirmation_at(w, nxt)
            ):
                return nxt + 1
            crossed = True
        if ch in _HARD_SEP:
            nxt = _skip_gap(w, index + 1)
            if (
                _at(w, nxt) == "是"
                and _at(w, nxt + 1) not in _TAG_PARTICLES
                and not _is_affirmation_at(w, nxt)
            ):
                return nxt + 1
            if ch != ".":
                break
            crossed = True
        if ch in _STOP:
            break
        # 紧贴形「不是A是B」只认第一个分句内；「不是A就是B / 也是B」的是属连词，不算
        if ch == "是" and _at(w, index - 1) not in _EITHER_OR_PREV and not crossed:
            return index + 1
        index += 1
        scanned += 1
    return -1


def _f_negation_flip(doc: _Doc, th: dict) -> list[_M]:
    w, n = doc.work, len(doc.work)
    out: list[_M] = []
    offset = 0
    while offset < n:
        start = w.find("不是", offset)
        if start == -1:
            break
        if _inside(start, doc.quoted):  # 引号内台词：口语里「不是A，是B」是正常辩解
            offset = start + 2
            continue
        if start > 0 and w[start - 1] == "是":  # 「是不是」
            offset = start + 2
            continue
        marker_end = _flip_marker_end(w, start)
        if marker_end == -1:
            offset = start + 2
            continue
        end, limit = marker_end, min(n, marker_end + 80)
        while end < limit and w[end] not in _STOP:
            end += 1
        while end > start and (w[end - 1].isspace() or w[end - 1] in "|）)】]"):
            end -= 1
        if end - start >= 4:
            out.append((start, end, ""))
        offset = start + max(end - start, 2)
    return out


_REVERSE_RE = re.compile(r"是([^。！？!?\n，,]{1,12})[，,]\s*(?:而)?不是([^。！？!?\n]{1,20})")
_REVERSE_PREV_EXCLUDE = frozenset(
    "不就也还只可但于倒像若要正便总老更最算怕凡或即自竟原本仍许净光单尽"
)


def _f_reverse_negation(doc: _Doc, th: dict) -> list[_M]:
    out: list[_M] = []
    for ln in doc.prose:
        m_text = ln.masked
        for m in _REVERSE_RE.finditer(m_text):
            s = m.start()
            if s > 0 and m_text[s - 1] in _REVERSE_PREV_EXCLUDE:  # 还是/只是/可是…里的「是」
                continue
            if _at(m_text, s + 1) == "不":  # 「是不是」问句
                continue
            if _is_affirmation_at(m_text, s):  # 「是的，…」
                continue
            if m.group(2)[:1] in ("吗", "么", "吧"):  # 「…，不是吗」反问尾巴
                continue
            out.append((ln.start + s, ln.start + m.end(), ""))
    return out


_PARADE_RES = (
    re.compile(r"(?:没有[^。！？!?\n，,]{1,12}[，,]){2}"),
    # 光杆「没」排除黏着语素（沉没/淹没…）与时间惯用语（没多久/没等…）
    re.compile(
        r"(?<![沉淹埋出隐湮吞覆漫泯])没(?!有?过?多久)(?:有)?[^。！？!?\n，,]{1,12}[，,]\s*"
        r"没(?!有?过?多久)(?:有)?[^。！？!?\n，,]{1,16}[，,。.][^。！？!?\n，,]{0,6}只(?:是|会|有)"
    ),
)


def _f_negation_parade(doc: _Doc, th: dict) -> list[_M]:
    out: list[_M] = []
    for ln in doc.prose:
        spans = sorted((m.start(), m.end()) for rx in _PARADE_RES for m in rx.finditer(ln.masked))
        last_end = -1
        for s, e in spans:  # 两条正则可能重叠命中同一片文字，按区间去重
            if s < last_end:
                last_end = max(last_end, e)
                continue
            last_end = e
            out.append((ln.start + s, ln.start + e, ""))
    return out


_VOICE_RE = re.compile(r"声音(?:并)?不[大高响亮][^。！？!?\n]{0,16}[却但偏]")


def _f_voice_contrast(doc: _Doc, th: dict) -> list[_M]:
    return [
        (ln.start + m.start(), ln.start + m.end(), "")
        for ln in doc.prose
        for m in _VOICE_RE.finditer(ln.masked)
    ]


_TRAILER_ENDING_RE = re.compile(
    r"没人知道|谁也不知道|谁也没想到|殊不知|(?:这)?才刚刚开(?:始|头)"
    r"|正(?:朝着|向着)[^。！？!?\n]{0,24}(?:压|涌|袭|逼)(?:了?过去|了?过来|来)"
    r"|(?<!正式)拉开(?:序幕|帷幕)|即将(?:开始|来临|降临)"
)
_TRAILER_SUMMARY_RE = re.compile(
    r"这一(?:夜|天|刻|战|年|局|役)[，,]?[^。！？!?，,\n]{0,6}(?<!命中)(?<!是)注定[^。！？!?\n]{0,8}[。！]"
    r"|就这样[，,][^。！？!?，,\n]{0,8}(?:一切|全部)[^。！？!?，,\n]{0,4}(?:结束了|落幕|收场)[。！]"
    r"|这一切[，,]?[^。！？!?，,\n]{0,6}(?:都)?(?:说明|意味着|结束了)(?!的)(?:(?!什么)[^。！？!?\n]){0,6}[。！]"
    r"|(?:新的篇章|新的旅程|崭新的篇章|新的人生)[^。！？!?\n]{0,6}(?:开始|拉开|展开)"
    r"|命运[^。！？!?\n]{0,6}齿轮"
)


def _trailer_lines(doc: _Doc, window: int) -> list[_Line]:
    """文末窗口：从文末往回取叙述行，直到引号外汉字数达到 window（按行取整）。"""
    picked: list[_Line] = []
    acc = 0
    for ln in reversed(doc.prose):
        if acc >= window:
            break
        picked.append(ln)
        acc += _han_len(ln.narr)
    return picked[::-1]


def _trailer_matches(doc: _Doc, th: dict, rx: re.Pattern) -> list[_M]:
    return [
        (ln.start + m.start(), ln.start + m.end(), "")
        for ln in _trailer_lines(doc, int(th["window_chars"]))
        for m in rx.finditer(ln.masked)
    ]


def _f_trailer_ending(doc: _Doc, th: dict) -> list[_M]:
    return _trailer_matches(doc, th, _TRAILER_ENDING_RE)


def _f_trailer_summary(doc: _Doc, th: dict) -> list[_M]:
    return _trailer_matches(doc, th, _TRAILER_SUMMARY_RE)


# ── check-degeneration：复读 / 元信息泄漏 ────────────────────────────────────


def _f_repeat_loop(doc: _Doc, th: dict) -> list[_M]:
    out: list[_M] = []
    body = doc.content
    covered: set[str] = set()
    # 紧邻整行重复（即时循环）；纯台词/弹幕复沓（引号外叙述很短）豁免
    for prev, cur in zip(body, body[1:]):
        if cur.trimmed == prev.trimmed and _han_len(cur.narr) >= th["min_adjacent"]:
            a = cur.start + (len(cur.text) - len(cur.text.lstrip()))
            out.append((a, a + len(cur.trimmed), ""))
            covered.add(cur.trimmed)
    # 长句在全文出现 ≥ min_repeat 次；只看引号外叙述
    first: dict[str, tuple[int, int, str]] = {}
    counts: dict[str, int] = {}
    for ln in body:
        for m in _SENTENCE_RE.finditer(ln.narr):
            s = m.group().strip()
            if _han_len(s) < th["min_sentence"]:
                continue
            counts[s] = counts.get(s, 0) + 1
            if s not in first:
                a = m.start() + (len(m.group()) - len(m.group().lstrip()))
                first[s] = (*ln.span(a, a + len(s)), ln.trimmed)
    for s, c in counts.items():
        if c >= th["min_repeat"] and first[s][2] not in covered:
            out.append((first[s][0], first[s][1], ""))
    return sorted(out)


# hard：整行都判；soft：只在引号外判（角色台词里「我无法答应你」是正常对话）；
# lead：只看行首（英文开场白，源 :40）
_PLACEHOLDER_RULES: tuple[tuple[str, re.Pattern], ...] = (
    ("hard", re.compile(r"�")),
    (
        "lead",
        re.compile(r"(?:Sure|Certainly|Here'?s|As an AI|I (?:cannot|can't|am unable|apologize))"),
    ),
    (
        "hard",
        re.compile(r"[（(](?:此处|以下|这里|下文|后续)?\s*(?:省略|略)(?:去|过)?[^）)]{0,10}[）)]"),
    ),
    ("hard", re.compile(r"未完待续|TODO|占位符|placeholder")),
    (
        "soft",
        re.compile(
            r"作为(?:一个)?(?:AI|人工智能|大?语言模型|智能助手|聊天助手)(?:语言模型|大?模型|助手|机器人)?"
            r"(?=[，,。、；;：:！!？?\s）)」』\"】]|我|无法|不能|没法|$)"
        ),
    ),
    (
        "soft",
        re.compile(
            r"我(?:无法|不能)(?:继续(?:写|创作|生成|下去)|生成(?:内容|文本|正文)?|创作|续写|完成(?:这个|本)?(?:章|篇|创作|请求))"
        ),
    ),
    # 新增：对话式前后缀（行首/行尾锚定，避免误伤叙述）
    (
        "soft",
        re.compile(
            r"^\s*(?:(?:好的|当然|没问题|可以|收到)[，,！!。：:\s]*)?(?:以下|下面)(?:是|为)"
            r"[^。！？!?\n]{0,16}(?:续写|改写|重写|润色|修改|正文|章节|本章|内容|版本|如下)"
        ),
    ),
    (
        "soft",
        re.compile(
            r"^\s*[^。！？!?\n]{0,12}(?:续写|改写|重写|润色|修改|正文)(?:的?内容|的?版本)?如下[：:]?\s*$"
        ),
    ),
    (
        "soft",
        re.compile(
            r"^\s*(?:希望(?:这|以上|这段|这个)[^。！？!?\n]{0,12}(?:满意|帮助|符合|喜欢)"
            r"|如(?:果你|果您|需)[^。！？!?\n]{0,10}(?:调整|修改|继续)|需要我(?:继续|调整|修改))"
        ),
    ),
)


def _f_meta_leak(doc: _Doc, th: dict) -> list[_M]:
    out: list[_M] = []
    for ln in doc.content:
        lead = len(ln.text) - len(ln.text.lstrip())
        for mode, rx in _PLACEHOLDER_RULES:  # 每行只报第一处
            m = (
                rx.match(ln.text, lead)
                if mode == "lead"
                else rx.search(ln.text if mode == "hard" else ln.masked)
            )
            if m:
                out.append((ln.start + m.start(), ln.start + max(m.end(), m.start() + 1), ""))
                break
    return out


# tier1：纯写作流水线术语，正文里几乎永不合法（源 check-degeneration.js:61）；只判引号外
_PIPELINE_TERM_RE = re.compile(r"细纲|情节点|卷纲|功能标签|目标情绪|字数目标|章首钩子|章尾钩子")


def _f_pipeline_term_leak(doc: _Doc, th: dict) -> list[_M]:
    return [
        (ln.start + m.start(), ln.start + m.end(), "")
        for ln in doc.content
        for m in [_PIPELINE_TERM_RE.search(ln.masked)]
        if m
    ]


# ── 密度类（density）────────────────────────────────────────────────────────


def _narr_matches(doc: _Doc, patterns: Iterable[re.Pattern], tag: str = "") -> list[_M]:
    out: list[_M] = []
    for ln in doc.prose:
        for rx in patterns:
            for m in rx.finditer(ln.narr):
                if m.end() > m.start():
                    out.append((*ln.span(m.start(), m.end()), tag))
    return out


# 微动作复读（源 :62）
_MICRO_RE = re.compile(r"了(?:[一两三几半])?[下阵圈道声眼口气会]")
# 否定对偶「没A，也没B」（源 :66）
_NEG_PAIR_RE = re.compile(
    r"(?:没有|没|不)[^，。！？；,!?\n]{1,10}[，,；]\s*[^，。！？；,!?\n]{0,6}?也(?:没有|没|不)"
)
# 套式反应细节（源 :74-82）
_STOCK_REACTION_RES = tuple(
    re.compile(p)
    for p in (
        r"(?:指尖|手指|指节|手背|掌心|拳头|袖口|衣角|裙角|下唇|嘴唇|唇角|嘴角|眉头|眼底|眸光|目光|视线|肩膀|呼吸)[^。！？!?\n]{0,16}(?:轻轻|微微|缓缓|悄然|不自觉|无意识|下意识|攥紧|握紧|收紧|绞紧|泛白|发白|叩|敲|摩挲|抿紧|抿成|移开|垂下|躲开|一颤|颤了?一下|停了?一下|顿了?一下)",
        r"(?:语气|声音)[^。！？!?\n]{0,12}(?:平静|冷静|平淡|冷淡|淡漠|平直)[^。！？!?\n]{0,12}(?:像|仿佛|如同|好像)[^。！？!?\n]{0,16}(?:念|读|报|说|陈述|宣判|背诵)",
        r"(?:胸口|心口)[^。！？!?\n]{0,16}(?:像|仿佛|如同|好像)[^。！？!?\n]{0,16}(?:撞|锤|压|攥|堵)[^。！？!?\n]{0,8}(?:一下|一记|一拳)?",
        r"(?:声音|嗓音|语气)[^。！？!?\n]{0,12}(?:放轻|压低|发紧|发颤|很轻|轻了些)",
        r"(?:喉结|喉头|喉咙)[^。！？!?\n]{0,10}(?:滚|动|紧|堵|发涩|发干)",
        r"(?:眼眶|眼圈|鼻子)[^。！？!?\n]{0,8}(?:发红|红了|发热|发酸|一酸)",
        r"(?:抿了?下唇|抿了?抿唇|抿了?下嘴|抿着笑)",
    )
)
# 抽象总结（源 :99-107）
_ABSTRACT_RES = tuple(
    re.compile(p)
    for p in (
        r"这一刻[，,]?[^\n。！？!?]{0,24}(?:终于|才)(?:明白|意识到)",
        r"从这一刻开始",
        r"(?:命运|宿命)[^\n。！？!?]{0,28}(?:齿轮|棋局|獠牙|改写|推向|安排)",
        r"早已[^\n。！？!?]{0,8}(?:布好|安排好)[^\n。！？!?]{0,8}(?:棋局|局)",
        r"前所未有的(?:决意|清醒|勇气|力量|恐惧|平静|信念)",
        r"(?:反击|复仇|战争|较量|故事|命运)[^\n。！？!?]{0,12}才刚刚开始",
        r"(?:新的开始|全新的开始)",
    )
)
# 套词（源 :113-123）
_CLICHE_RES = tuple(
    re.compile(p)
    for p in (
        r"仿佛|犹如|宛若|如同",
        r"一丝|一抹|些许|几分|隐约",
        r"深吸一口气|缓缓|微微|轻轻|淡淡",
        r"眼中闪过|嘴角勾起|眸光微微一闪|指节泛白|目光锐利|眼神锐利",
        r"心中涌起一股|心头一震|心中一动|心下了然|心中暗道|心中一凛",
        r"不容置疑|不容置喙|不易察觉|显而易见|毫无疑问|不可否认",
        r"声音不大[，,]?却带着|语气平静无波|平静无波|声音平直|听不出情绪",
        r"不知何时|唾手可得|无声翻涌|沉默(?:在[^。！？!?\n]{0,16})?蔓延|难以言说",
        r"散发着一股|冰冷的光|格外刺眼|深邃而冰冷",
    )
)
# 比喻标记（源 :130-131）
_SIMILE_RE = re.compile(r"好像|像是|仿佛|宛如|如同|犹如|(?<![不头图画影录摄肖])像(?![头像素])")
_SIMILE_LIKE_RE = re.compile(r"(?:死|水|冰|火|潮水|石头|木头|机器|纸|铁|鬼|死人|刀|针|网|墙)一样")
_SIMILE_PREFIX_RE = re.compile(r"好像|像是|像|仿佛|宛如|如同|犹如")
# 解释链（源 :137-142）
_REASONING = (
    (
        "mental",
        True,
        re.compile(r"(?<![不没未无])(?:他|她|我)?(?:知道|明白|意识到|清楚|判断|确认|分析)"),
    ),
    (
        "connector",
        True,
        re.compile(
            r"这意味着|也就是说|换句话说|真正的问题(?:在于)?|问题在于|关键在于|在这种情况下|按照这个逻辑|只有这样|想到这里"
        ),
    ),
    (
        "modal",
        True,
        re.compile(
            r"(?:(?<!不)(?:必须|需要|应该|只要|就会|可能|可以|能够|无法)|不能)[^。！？!?\n]{0,16}(?:判断|确认|承担|维持|稳住|控制|扩大|失控|带来|造成|理解|默认|回家|进门|核对|筛选|减少|建立|风险|结果|秩序|责任)"
        ),
    ),
    (
        "abstract",
        False,
        re.compile(r"(?:任务|条件|风险|来源|逻辑|局面|结果|责任|秩序|规则|信息不足|决策能力)"),
    ),
)
_REASONING_CORE = frozenset(k for k, core, _ in _REASONING if core)
# 动作清单（源 :93）
_ACTION_VERB_RE = re.compile(
    r"伸手|抬手|探手|拿起|拿过|取出|取过|掏出|摸出|抓起|攥住|握住|捏住|按住|推开|拉开|打开|关上|放下|递给|挑开|掀开|扯开|拧开|倒出|端起|转身|回头|抬头|低头|弯腰|俯身|走到|走向|坐下|站起|看向|看着|盯着|扫过"
)
_ACTION_SEP_RE = re.compile(r"[，、；;]")
# 低连接密度 / 过度精炼（源 :164、:173-174）
_PARTICLE_RE = re.compile(r"[的了就着过呢吧啊呀嘛]")
_LOW_CONN_FUNCTION = (
    "的",
    "了",
    "就",
    "在",
    "是",
    "也",
    "都",
    "还",
    "又",
    "把",
    "被",
    "给",
    "这个",
    "那个",
    "里面",
    "以后",
    "时候",
    "现在",
    "因为",
    "所以",
    "但是",
    "不过",
    "然后",
    "已经",
    "还是",
    "起来",
    "出来",
    "下去",
)
_LOW_CONN_PLAIN = (
    "的",
    "了",
    "就",
    "也",
    "还",
    "又",
    "这个",
    "那个",
    "东西",
    "事情",
    "时候",
    "里面",
    "以后",
    "一下",
    "一点",
    "有点",
    "还是",
)
_PANEL_LINE_RE = re.compile(r"^【[^】]+】$")


def _f_micro_action(doc: _Doc, th: dict) -> list[_M]:
    return _narr_matches(doc, (_MICRO_RE,))


def _f_negation_pair(doc: _Doc, th: dict) -> list[_M]:
    return _narr_matches(doc, (_NEG_PAIR_RE,))


def _f_stock_reaction(doc: _Doc, th: dict) -> list[_M]:
    return _narr_matches(doc, _STOCK_REACTION_RES)


def _f_abstract_summary(doc: _Doc, th: dict) -> list[_M]:
    return _narr_matches(doc, _ABSTRACT_RES)


def _f_stock_phrase(doc: _Doc, th: dict) -> list[_M]:
    return _narr_matches(doc, _CLICHE_RES)


def _f_simile(doc: _Doc, th: dict) -> list[_M]:
    out = _narr_matches(doc, (_SIMILE_RE,))
    for ln in doc.prose:
        for m in _SIMILE_LIKE_RE.finditer(ln.narr):
            if _SIMILE_PREFIX_RE.search(ln.narr[max(0, m.start() - 8) : m.start()]):
                continue  # 「像水一样」已经被标记词计过
            out.append((*ln.span(m.start(), m.end()), ""))
    return out


def _f_reasoning_chain(doc: _Doc, th: dict) -> list[_M]:
    out: list[_M] = []
    for key, _core, rx in _REASONING:
        out += _narr_matches(doc, (rx,), tag=key)
    return out


def _gate_reasoning_chain(matches: list[_M], doc: _Doc, th: dict) -> bool:
    core = sum(1 for m in matches if m[2] in _REASONING_CORE)
    return core >= th["core_min_hits"] and len({m[2] for m in matches}) >= th["min_buckets"]


def _f_action_list(doc: _Doc, th: dict) -> list[_M]:
    out: list[_M] = []
    for ln in doc.prose:
        verbs = list(_ACTION_VERB_RE.finditer(ln.narr))
        if (
            len(verbs) < th["min_verbs"]
            or len(_ACTION_SEP_RE.findall(ln.narr)) < th["min_separators"]
        ):
            continue
        out.append((*ln.span(verbs[0].start(), verbs[-1].end()), ""))
    return out


def _f_period_stutter(doc: _Doc, th: dict) -> list[_M]:
    """连续 min_run 个叙述短句（≤max_sentence 字）无呼吸；纯对话行打断计数。"""
    out: list[_M] = []
    run: list[tuple[int, int]] = []

    def flush() -> None:
        if len(run) >= th["min_run"]:
            out.append((run[0][0], run[-1][1], ""))
        run.clear()

    for ln in doc.lines:
        if not ln.trimmed:
            continue  # 空行是一句一段排版，不打断连贯
        if not ln.prose or _han_len(ln.narr) == 0:
            flush()
            continue
        for m in _SENTENCE_RE.finditer(ln.narr):
            s = m.group().strip()
            if not s:
                continue
            if _han_len(s) <= th["max_sentence"]:
                a = m.start() + (len(m.group()) - len(m.group().lstrip()))
                run.append(ln.span(a, a + len(s)))
            else:
                flush()
    flush()
    return out


def _overcompressed_stats(doc: _Doc, cap: float) -> tuple[int, int, int, int]:
    paras = chars = short = particles = 0
    for ln in doc.prose:
        if _PANEL_LINE_RE.match(ln.trimmed):
            continue
        narr = ln.narr.strip()
        n = _han_len(narr)
        if n == 0:
            continue
        paras += 1
        chars += n
        short += n <= cap
        particles += len(_PARTICLE_RE.findall(narr))
    return paras, chars, short, particles


def _f_overcompressed(doc: _Doc, th: dict) -> list[_M]:
    out: list[_M] = []
    for ln in doc.prose:
        if _PANEL_LINE_RE.match(ln.trimmed):
            continue
        narr = ln.narr.strip()
        if 0 < _han_len(narr) <= th["short_max_chars"]:
            a = ln.narr.index(narr) if narr else 0
            out.append((*ln.span(a, a + len(narr)), ""))
    return out


def _gate_overcompressed(matches: list[_M], doc: _Doc, th: dict) -> bool:
    paras, chars, short, particles = _overcompressed_stats(doc, th["short_max_chars"])
    if chars < th["min_chars"] or paras < th["min_paras"]:
        return False
    return short / paras >= th["short_ratio"] and particles / chars * 1000 < th["particle_per_k"]


def _count_terms(text: str, terms: Iterable[str]) -> int:
    return sum(text.count(t) for t in terms)


def _f_low_connective(doc: _Doc, th: dict) -> list[_M]:
    out: list[_M] = []
    for ln in doc.prose:
        for m in _SENTENCE_RE.finditer(ln.narr):
            s = m.group().strip()
            n = _han_len(s)
            if 0 < n <= th["short_sentence_chars"]:
                a = m.start() + (len(m.group()) - len(m.group().lstrip()))
                out.append((*ln.span(a, a + len(s)), ""))
    return out


def _gate_low_connective(matches: list[_M], doc: _Doc, th: dict) -> bool:
    body = func = plain = 0
    sentences: list[int] = []
    for ln in doc.prose:
        narr = ln.narr.strip()
        n = _han_len(narr)
        if n == 0:
            continue
        body += n
        func += _count_terms(narr, _LOW_CONN_FUNCTION)
        plain += _count_terms(narr, _LOW_CONN_PLAIN)
        sentences += [k for s in _SENTENCE_RE.findall(narr) if (k := _han_len(s.strip()))]
    if body < th["min_chars"] or not sentences:
        return False
    if func / body * 1000 >= th["function_per_k"] or plain / body * 1000 >= th["plain_per_k"]:
        return False
    long_ratio = sum(1 for k in sentences if k >= th["long_sentence_chars"]) / len(sentences)
    return long_ratio < th["long_sentence_ratio"]


# ── 规则表 ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Rule:
    id: str
    label: str
    kind: str  # "pattern" | "density"
    fix: str
    find: Callable[[_Doc, dict], list[_M]]
    gate: Callable[[list[_M], _Doc, dict], bool] | None = None
    # 分布类：matches 是全章的短段/短句（几百条），不是逐处腔调；counts 只记有无该指纹（0/1）
    distribution: bool = False


_RULES: tuple[_Rule, ...] = (
    _Rule(
        "zh.negation_flip",
        "否定翻转（不是A而是B）",
        "pattern",
        "直接写出 B 本身，去掉先否定 A 的外壳；不要换成另一种固定句式。",
        _f_negation_flip,
    ),
    _Rule(
        "zh.reverse_negation",
        "反序对比（是A不是B）",
        "pattern",
        "删掉后置的“不是 B”，只写 A 的具体表现，让读者自己对比；不要把否定挪到别的位置。",
        _f_reverse_negation,
    ),
    _Rule(
        "zh.negation_parade",
        "否定排比",
        "pattern",
        "删掉否定清单，直接写现场实际有什么，最多留一个信息量最大的否定；不要换成另一组并列。",
        _f_negation_parade,
    ),
    _Rule(
        "zh.voice_contrast",
        "音量反差腔",
        "pattern",
        "删掉音量铺垫，改写这句话在场中引起的具体变化；不要换成另一组先抑后扬的反差。",
        _f_voice_contrast,
    ),
    _Rule(
        "zh.trailer_ending",
        "章尾预告腔",
        "pattern",
        "让结尾停在一个具体的动作、画面或台词上，悬念交给事件本身，不要替读者预告后续走向。",
        _f_trailer_ending,
    ),
    _Rule(
        "zh.trailer_summary",
        "章尾总结盖章",
        "pattern",
        "把结尾设定落成最后一个具体的动作、画面或台词，不要用总结句替读者收章。",
        _f_trailer_summary,
    ),
    _Rule(
        "zh.repeat_loop",
        "复读打转",
        "pattern",
        "这段文字被原样重复了，保留一处，其余按剧情往前推进重写；不要只改几个字顶替。",
        _f_repeat_loop,
    ),
    _Rule(
        "zh.meta_leak",
        "元信息泄漏",
        "pattern",
        "删掉混进正文的对话式说明、拒绝语或占位符，让文字直接从故事内容开始或结束。",
        _f_meta_leak,
    ),
    _Rule(
        "zh.pipeline_term_leak",
        "工程词泄漏",
        "pattern",
        "把写作流程里的字段名改成角色或场景里能感知到的事件、时间或称呼，不要把提纲用语带进正文。",
        _f_pipeline_term_leak,
    ),
    _Rule(
        "zh.stock_phrase",
        "套词",
        "density",
        "只保留确有必要的少数几处，其余改成角色当下可见的动作、物件或对话；不要做同义词轮换。",
        _f_stock_phrase,
    ),
    _Rule(
        "zh.simile",
        "比喻堆叠",
        "density",
        "保留最有叙事功能的一两处，其余回到具体的动作、物件、声音或后果；不要换成新的比喻。",
        _f_simile,
    ),
    _Rule(
        "zh.stock_reaction",
        "套式反应",
        "density",
        "逐处做删除测试，不改变选择、关系或动作结果的身体反应直接删掉；不要换个部位或同义动作。",
        _f_stock_reaction,
    ),
    _Rule(
        "zh.abstract_summary",
        "抽象总结",
        "density",
        "回到角色当下可见的动作、物件、对话或后果，删掉替读者盖章的总结；不要改用另一个宏大的词。",
        _f_abstract_summary,
    ),
    _Rule(
        "zh.micro_action",
        "微动作复读",
        "density",
        "合并相邻的动作，只留承担信息的细节，别给每个动作都补一个轻反应；不要换成另一种补语。",
        _f_micro_action,
    ),
    _Rule(
        "zh.negation_pair",
        "否定对偶",
        "density",
        "改写成人物做了什么，只留一两处真正需要强调的否定；不要把“没 A 也没 B”换成别的并列。",
        _f_negation_pair,
    ),
    _Rule(
        "zh.reasoning_chain",
        "解释链",
        "density",
        "把判断落到角色当下可见的动作、物件、对话和现场反馈，删掉替读者推理的连接句；不要补新的解释。",
        _f_reasoning_chain,
        _gate_reasoning_chain,
    ),
    _Rule(
        "zh.action_list",
        "动作清单",
        "density",
        "合并琐碎步骤，只保留有情绪或情节功能的动作，必要时用环境反馈或人物的迟疑做缓冲。",
        _f_action_list,
    ),
    _Rule(
        "zh.period_stutter",
        "碎句号",
        "density",
        "把相邻的碎句按镜头合并成中长句，补回动作的对象和衔接；不要把整段全拆短或全拉长。",
        _f_period_stutter,
    ),
    _Rule(
        "zh.overcompressed",
        "过度精炼短段",
        "pattern",
        "通读后只在读起来断裂的地方补回动作的对象与衔接；不要为凑数全局加虚词。",
        _f_overcompressed,
        _gate_overcompressed,
        distribution=True,
    ),
    _Rule(
        "zh.low_connective",
        "低连接密度",
        "pattern",
        "通读后在断裂处恢复必要的衔接和中长句群；不要为凑数全局加虚词。",
        _f_low_connective,
        _gate_low_connective,
        distribution=True,
    ),
)


def _whitelist_spans(text: str, whitelist: Iterable[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for lit in whitelist:
        if not lit:
            continue
        at = text.find(lit)
        while at != -1:
            spans.append((at, at + len(lit)))
            at = text.find(lit, at + 1)
    return spans


def _whitelisted(m: _M, spans: list[tuple[int, int]]) -> bool:
    """命中片段包含白名单字面量，或整个落在某处白名单字面量之内。"""
    a, b = m[0], m[1]
    return any((a <= s and e <= b) or (s <= a and b <= e) for s, e in spans)


def scan(text: str, *, whitelist: Iterable[str] = ()) -> ToneReport:
    """扫描中文正文，返回逐规则原始命中数与越界规则（见模块说明）。"""
    doc = _Doc(text or "")
    units = max(_MIN_UNITS, doc.narration_han / 1000)
    wl = _whitelist_spans(doc.text, whitelist)
    counts: dict[str, int] = {}
    hits: list[ToneHit] = []
    for rule in _RULES:
        th = THRESHOLDS[rule.id]
        matches = [m for m in rule.find(doc, th) if not _whitelisted(m, wl)]
        per_k = len(matches) / units
        over = (
            len(matches) >= th["min_hits"]
            and per_k >= th["min_per_k"]
            and (rule.gate is None or rule.gate(matches, doc, th))
        )
        counts[rule.id] = int(over) if rule.distribution else len(matches)
        if not over:
            continue
        examples: list[str] = []
        for a, b, _tag in sorted(matches):
            ex = doc.example(a, b)
            if ex and ex not in examples:
                examples.append(ex)
                if len(examples) == _MAX_EXAMPLES:
                    break
        count, per_k = (1, 0.0) if rule.distribution else (len(matches), per_k)
        hits.append(
            ToneHit(
                rule.id, rule.label, rule.kind, count, round(per_k, 2), tuple(examples), rule.fix
            )
        )
    hits.sort(key=lambda h: (h.kind != "pattern", -h.per_k))
    return ToneReport(language="zh", units=round(units, 3), counts=counts, hits=tuple(hits))
