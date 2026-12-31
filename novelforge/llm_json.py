"""Tolerant JSON extraction helpers for LLM responses.

Zero-dependency utility module shared across novelforge subpackages (no DB,
network, or file I/O).
"""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE_OPEN_RE = re.compile(r"^```[\w-]*[ \t]*\n?")
_FENCE_CLOSE_RE = re.compile(r"\n?[ \t]*```\s*$")


def _match_tagged_fence(
    source: str, fence_tags: tuple[str, ...], *, allow_unclosed: bool
) -> str | None:
    for tag in fence_tags:
        m = re.search(rf"```{re.escape(tag)}(?![\w-])\s*(.*?)\s*```", source, re.DOTALL)
        if m:
            return m.group(1).strip()
    if allow_unclosed:
        for tag in fence_tags:
            m = re.search(rf"```{re.escape(tag)}(?![\w-])\s*(.*)", source, re.DOTALL)
            if m:
                return m.group(1).strip()
    return None


def extract_llm_json(
    text: str,
    expect: type | tuple[type, ...] = list,
    *,
    fence_tags: tuple[str, ...] = (),
    scan_prose: bool = True,
) -> Any:
    """Extract a JSON value of type ``expect`` from LLM output, or return ``None``.

    Order: optional named ``fence_tags`` blocks -> strip outer markdown code fence
    and ``json.loads`` -> (when ``scan_prose=True``) scan for the first balanced
    top-level JSON value matching ``expect`` via ``JSONDecoder.raw_decode``.
    """
    source = (text or "").strip()
    if not source:
        return None
    if fence_tags:
        tagged = _match_tagged_fence(source, fence_tags, allow_unclosed=False)
        if tagged is not None:
            try:
                value = json.loads(tagged)
            except ValueError:
                return None
            return value if isinstance(value, expect) else None
    body = _FENCE_CLOSE_RE.sub("", _FENCE_OPEN_RE.sub("", source)).strip()
    try:
        value = json.loads(body)
    except ValueError:
        pass
    else:
        if isinstance(value, expect):
            return value
    if not scan_prose:
        return None
    decoder = json.JSONDecoder()
    i = 0
    n = len(source)
    while i < n:
        if source[i] not in "[{":
            i += 1
            continue
        try:
            value, end = decoder.raw_decode(source, i)
        except ValueError:
            i += 1
            continue
        if isinstance(value, expect):
            return value
        i = end
    return None


def _parse_array_with_suffixes(
    raw: str,
    suffixes: tuple[str, ...],
    allow_single_dict: bool,
) -> list[Any] | None:
    if not raw:
        return None
    for suffix in suffixes:
        try:
            parsed = json.loads(raw + suffix)
        except ValueError:
            continue
        if isinstance(parsed, list):
            return parsed
        if allow_single_dict and suffix == "" and isinstance(parsed, dict):
            return [parsed]
    return None


def extract_llm_json_array_tolerant(
    text: str,
    *,
    fence_tags: tuple[str, ...] = (),
    allow_unclosed_fence: bool = True,
    allow_unclosed_bracket: bool = False,
    suffixes: tuple[str, ...] = ("", "]", "}]", '"}]', '"}}]'),
    allow_single_dict: bool = False,
) -> list[Any] | None:
    """Extract a JSON array from LLM output, rescuing truncated tails via ``suffixes``."""
    source = (text or "").strip()
    if not source:
        return None
    if fence_tags:
        tagged = _match_tagged_fence(source, fence_tags, allow_unclosed=allow_unclosed_fence)
        if tagged is not None:
            return _parse_array_with_suffixes(tagged, suffixes, allow_single_dict)
    m = re.search(r"\[.*\]", source, re.DOTALL)
    if m:
        parsed = _parse_array_with_suffixes(m.group(0).strip(), suffixes, allow_single_dict)
        if parsed is not None:
            return parsed
    if allow_unclosed_bracket:
        m2 = re.search(r"\[.*", source, re.DOTALL)
        if m2:
            parsed = _parse_array_with_suffixes(m2.group(0).strip(), suffixes, allow_single_dict)
            if parsed is not None:
                return parsed
    if allow_single_dict and not fence_tags:
        return _parse_array_with_suffixes(source, suffixes, allow_single_dict=True)
    return None
