"""Shared low-level normalization helpers for planning, API, and craft modules.

This module is intentionally a stdlib-only leaf module so any package layer
(``planning``, ``app.api``, ``craft``) can import it without risk of circular
dependencies.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


def load_json_or_fallback(raw: str | None, fallback: Any) -> Any:
    """Parse a JSON string, returning ``fallback`` on falsy or invalid input."""
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def plan_context_to_dict(context: Any) -> dict[str, Any]:
    """Normalize ``None``, a ``Mapping``, or a ``to_dict()`` object into a dict."""
    if context is None:
        return {}
    if isinstance(context, Mapping):
        return dict(context)
    to_dict = getattr(context, "to_dict", None)
    if callable(to_dict):
        value = to_dict()
        return value if isinstance(value, dict) else {}
    return {}


def coerce_string_list(value: Any) -> list[str]:
    """Coerce a scalar, dict, or iterable of strings/dicts into non-empty strings."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if isinstance(value, dict):
        value = list(value.values())
    if not isinstance(value, (list, tuple, set)):
        value = [value]
    result: list[str] = []
    for item in value:
        if isinstance(item, dict):
            text = item.get("text") or item.get("title") or item.get("summary") or item.get("id")
        else:
            text = item
        text = str(text or "").strip()
        if text:
            result.append(text)
    return result
