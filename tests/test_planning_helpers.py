"""Unit tests for shared leaf helpers in ``novelforge.planning.helpers``."""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from novelforge.planning.context import PlanContext
from novelforge.planning.helpers import (
    coerce_string_list,
    load_json_or_fallback,
    plan_context_to_dict,
)


class _CustomMapping(Mapping[str, Any]):
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


class _DictWrapper:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def to_dict(self) -> Any:
        return self._payload


class _NonCallableToDict:
    to_dict = {"not": "callable"}


def test_helpers_module_is_stdlib_only_leaf() -> None:
    helpers_path = Path(__file__).resolve().parents[1] / "novelforge" / "planning" / "helpers.py"
    tree = ast.parse(helpers_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("novelforge")
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            assert not (node.module or "").startswith("novelforge")


def test_load_json_or_fallback_valid_inputs() -> None:
    assert load_json_or_fallback('{"a": 1}', {}) == {"a": 1}
    assert load_json_or_fallback('["x", "y"]', []) == ["x", "y"]
    assert load_json_or_fallback("0", 99) == 0
    assert load_json_or_fallback("false", True) is False
    assert load_json_or_fallback("null", {"default": True}) is None


def test_load_json_or_fallback_falsy_and_invalid_inputs() -> None:
    sentinel: dict[str, Any] = {"fallback": True}
    assert load_json_or_fallback(None, sentinel) is sentinel
    assert load_json_or_fallback("", sentinel) is sentinel
    assert load_json_or_fallback("{invalid json", sentinel) is sentinel
    assert load_json_or_fallback(123, sentinel) is sentinel  # type: ignore[arg-type]
    assert load_json_or_fallback({"already": "dict"}, sentinel) is sentinel  # type: ignore[arg-type]


def test_plan_context_to_dict_edge_cases() -> None:
    assert plan_context_to_dict(None) == {}

    original = {"current_contract": {"goal": "win"}}
    copied = plan_context_to_dict(original)
    assert copied == original
    assert copied is not original

    assert plan_context_to_dict(_CustomMapping({"k": "v"})) == {"k": "v"}
    assert plan_context_to_dict(_DictWrapper({"chapter": 3})) == {"chapter": 3}
    assert plan_context_to_dict(_DictWrapper(["not-a-dict"])) == {}
    assert plan_context_to_dict(_NonCallableToDict()) == {}
    assert plan_context_to_dict(42) == {}
    assert plan_context_to_dict(["a", "b"]) == {}

    ctx = PlanContext(target_chapter=5, current_contract={"goal": "escape"})
    result = plan_context_to_dict(ctx)
    assert result["target_chapter"] == 5
    assert result["current_contract"] == {"goal": "escape"}


def test_coerce_string_list_edge_cases() -> None:
    assert coerce_string_list(None) == []
    assert coerce_string_list("") == []
    assert coerce_string_list("   ") == []
    assert coerce_string_list("  hello  ") == ["hello"]
    assert coerce_string_list(42) == ["42"]
    assert coerce_string_list(False) == []
    assert coerce_string_list(0) == []

    # Dict coerces its values
    assert coerce_string_list({"a": "first", "b": "  second ", "c": ""}) == ["first", "second"]

    # Iterables with mixed types and nested dict key priority: text > title > summary > id
    nested = [
        {"text": "from-text", "title": "ignored"},
        {"text": "", "title": "from-title", "summary": "ignored"},
        {"summary": "from-summary", "id": "ignored"},
        {"id": "from-id"},
        {"other": "ignored"},
        "  plain  ",
        None,
        "",
        7,
    ]
    assert coerce_string_list(nested) == [
        "from-text",
        "from-title",
        "from-summary",
        "from-id",
        "plain",
        "7",
    ]
    assert coerce_string_list(("a", "b")) == ["a", "b"]
    assert sorted(coerce_string_list({"x", "y"})) == ["x", "y"]
