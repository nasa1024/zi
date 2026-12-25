"""Project-scoped LLM runtime assembly must never cross-wire credentials."""

from __future__ import annotations

import pytest

from novelforge.control_plane.llm.factory import AGY_MODELS, _model_map, build_provider
from novelforge.control_plane.llm.runtime import (
    DEFAULT_PLANNING_HORIZON,
    build_project_config,
    max_planning_horizon,
)

_ENV_KEYS = (
    "NOVELFORGE_PROVIDER",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "DEEPSEEK_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "NOVELFORGE_OPENAI_BASE_URL",
    "GEMINI_BASE_URL",
    "NOVELFORGE_GEMINI_BASE_URL",
    "NOVELFORGE_GEMINI_SAFETY_THRESHOLD",
    "NOVELFORGE_FAST_MODEL",
    "NOVELFORGE_MID_MODEL",
    "NOVELFORGE_STRONG_MODEL",
)


def _clear(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_KEYS:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    ("requested", "key_name", "expected_provider"),
    [
        ("gemini", "GEMINI_API_KEY", "gemini"),
        ("agy", "GEMINI_API_KEY", "agy"),
        ("deepseek", "DEEPSEEK_API_KEY", "deepseek"),
        ("deepseek_anthropic", "DEEPSEEK_API_KEY", "deepseek_anthropic"),
        ("anthropic", "ANTHROPIC_API_KEY", "anthropic"),
        ("openai", "OPENAI_API_KEY", "openai_compat"),
        ("openai_compat", "OPENAI_API_KEY", "openai_compat"),
    ],
)
def test_explicit_provider_uses_only_its_matching_key(
    monkeypatch: pytest.MonkeyPatch,
    requested: str,
    key_name: str,
    expected_provider: str,
) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("NOVELFORGE_PROVIDER", requested)
    monkeypatch.setenv(key_name, "matching-key")
    # A higher-precedence unrelated key must not be paired with the request.
    monkeypatch.setenv(
        "GEMINI_API_KEY", "matching-key" if key_name == "GEMINI_API_KEY" else "wrong-key"
    )
    monkeypatch.setenv(
        "DEEPSEEK_API_KEY", "matching-key" if key_name == "DEEPSEEK_API_KEY" else "wrong-key"
    )
    monkeypatch.setenv(
        "ANTHROPIC_API_KEY", "matching-key" if key_name == "ANTHROPIC_API_KEY" else "wrong-key"
    )
    monkeypatch.setenv(
        "OPENAI_API_KEY", "matching-key" if key_name == "OPENAI_API_KEY" else "wrong-key"
    )

    cfg = build_project_config("project", "novel.db")

    assert cfg.provider.provider == expected_provider
    assert cfg.provider.api_key == "matching-key"


def test_explicit_provider_does_not_borrow_an_unrelated_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "anthropic")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-only")

    cfg = build_project_config("project", "novel.db")

    assert cfg.provider.provider == "anthropic"
    assert cfg.provider.api_key is None


def test_provider_is_inferred_from_the_available_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")

    cfg = build_project_config("project", "novel.db")

    assert cfg.provider.provider == "openai_compat"
    assert cfg.provider.api_key == "openai-only"


def test_explicit_agy_accepts_google_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "agy")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key")

    cfg = build_project_config("project", "novel.db")

    assert cfg.provider.provider == "agy"
    assert cfg.provider.api_key == "google-key"


def test_explicit_agy_does_not_borrow_an_unrelated_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "agy")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-only")

    cfg = build_project_config("project", "novel.db")

    assert cfg.provider.provider == "agy"
    assert cfg.provider.api_key is None


def test_gemini_key_alone_still_infers_gemini_not_agy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")

    cfg = build_project_config("project", "novel.db")

    assert cfg.provider.provider == "gemini"
    assert cfg.provider.api_key == "gemini-key"


def test_agy_tiers_default_to_flash_and_env_overrides_one_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "agy")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("GEMINI_BASE_URL", "https://gemini-proxy.example")

    cfg = build_project_config("project", "novel.db")

    assert _model_map(cfg.provider) == AGY_MODELS
    assert set(AGY_MODELS.values()) == {"gemini-3.8-flash"}
    assert cfg.provider.base_url == "https://gemini-proxy.example"
    # AGY 不暴露安全过滤设置
    assert cfg.provider.safety_threshold is None

    monkeypatch.setenv("NOVELFORGE_STRONG_MODEL", "gemini-4-argon@high")
    models = _model_map(build_project_config("project", "novel.db").provider)
    assert models == {
        "fast": "gemini-3.8-flash",
        "mid": "gemini-3.8-flash",
        "strong": "gemini-4-argon@high",
    }


def test_build_provider_returns_agy_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from novelforge.control_plane.llm.agy_provider import AgyProvider

    _clear(monkeypatch)
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "agy")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")

    provider = build_provider(build_project_config("project", "novel.db").provider)

    assert isinstance(provider, AgyProvider)


def test_agy_planning_horizon_stays_default_even_for_argon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "agy")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("NOVELFORGE_STRONG_MODEL", "gemini-4-argon@high")

    cfg = build_project_config("project", "novel.db")

    # max_planning_horizon 吞掉构造异常，先直接确认 AGY 报告无 long_output
    strong = _model_map(cfg.provider)["strong"]
    assert build_provider(cfg.provider).capabilities(strong).long_output is False
    assert max_planning_horizon(cfg) == DEFAULT_PLANNING_HORIZON
