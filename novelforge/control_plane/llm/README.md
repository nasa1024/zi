# control_plane/llm

## Overview

The LLM access layer. `provider.py` defines the provider-neutral `LLMProvider` protocol and its message/usage dataclasses. Concrete providers adapt vendor SDKs or HTTP APIs to that protocol. `LLMGateway` sits on top: it maps a `ModelTier` to a concrete model id, retries transient failures, enforces the budget circuit breaker, and charges usage to a `BudgetLedger`. `factory.py` and `runtime.py` turn `NovelForgeConfig` plus environment variables into a provider and a gateway. Callers (the orchestrator and skills) talk to the gateway, never to a provider directly.

Providers: `AnthropicProvider` (also used for the DeepSeek Anthropic endpoint), `OpenAICompatProvider` (DeepSeek and other OpenAI-style APIs), `GeminiProvider` (stdlib `urllib` SSE), `AgyProvider` (Google Antigravity SDK harness), and `FakeProvider` (in-memory, for tests). `__init__.py` has only a docstring and exports nothing; import from the submodules.

## Interface

| Module | Public symbols |
| --- | --- |
| `provider.py` | `LLMProvider` (runtime-checkable `Protocol`): `generate(messages, *, model, max_tokens=4096, system=None, tools=None, temperature=1.0, cache_hint=None) -> Response` and `capabilities(model) -> CapabilitySet`. Dataclasses `Message`, `CacheHint`, `Tool`, `ToolCall`, `Usage` (with `total`), `Response`, `CapabilitySet`. |
| `tiers.py` | `ModelTier` enum with `FAST="fast"`, `MID="mid"`, `STRONG="strong"`; aliases `HAIKU`, `SONNET`, `OPUS`. |
| `gateway.py` | `LLMGateway(provider, ledger, *, model_map=None, max_retries=3)` with `generate(tier, messages, ...)`, `generate_validated(tier, messages, *, parse, ..., max_tier=ModelTier.STRONG, attempts_per_tier=1) -> ValidatedResult`, `model_for(tier)`, and the `ledger` property. `ValidatedResult(value, response, tier_used, escalated)`. |
| `factory.py` | `build_provider(pc: ProviderConfig)`, `build_gateway(cfg, ledger=None)`, plus model tables `DEEPSEEK_MODELS`, `GEMINI_MODELS`, `AGY_MODELS` and the DeepSeek base URLs. `_model_map(pc)` is private but imported by `runtime.py`. |
| `runtime.py` | `build_configured_gateway(cfg, ledger=None)`, `resolve_provider_env()`, `apply_provider_env(cfg, *, api_key=None)`, `build_project_config(project_id, db_path, conn=None)`, `max_planning_horizon(cfg)`, `build_project_gateway(project_id, db_path, conn=None, *, ledger=None, allow_missing=False)`. Constants `DEFAULT_PLANNING_HORIZON=10`, `LONG_OUTPUT_PLANNING_HORIZON=30`. |
| `anthropic_provider.py` | `AnthropicProvider(api_key=None, base_url=None, **kwargs)` |
| `openai_compat_provider.py` | `OpenAICompatProvider(api_key=None, base_url=None, **kwargs)` |
| `gemini_provider.py` | `GeminiProvider(api_key=None, base_url=None, *, safety_threshold=None, timeout=1200, transport=None)`, `GeminiAPIError(code, status, message)`, `split_model_id(model)` |
| `agy_provider.py` | `AgyProvider(api_key=None, base_url=None, *, agent_factory=None, timeout=1200)`, `AgyAPIError`, `AGY_DEFAULT_MODEL` (`gemini-3.8-flash`) |
| `fake_provider.py` | `FakeProvider(responses=None, factory=None)` with a `calls` property |

Provider names accepted by `build_provider` (case-insensitive): `anthropic`, `deepseek_anthropic`, `deepseek`, `openai_compat`, `gemini`, `agy`, `fake`. Any other value raises `ValueError`.

Environment variables read by `runtime.py`: `NOVELFORGE_PROVIDER`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `NOVELFORGE_OPENAI_BASE_URL`, `GEMINI_BASE_URL`, `NOVELFORGE_GEMINI_BASE_URL`, `NOVELFORGE_GEMINI_SAFETY_THRESHOLD`, `NOVELFORGE_FAST_MODEL`, `NOVELFORGE_MID_MODEL`, `NOVELFORGE_STRONG_MODEL`.

## Invariants

- Tier values are exactly `fast`, `mid`, `strong`. The gateway model map is `{**_DEFAULT_MODEL_MAP, **model_map}`; defaults are `claude-haiku-4-5-20251001`, `claude-sonnet-4-6`, `claude-opus-4-8`.
- Gateway call order is fixed: estimate input tokens, `CircuitBreaker.guard(...)`, call with retry, then `ledger.charge(resp.usage)`. Usage is charged only after a successful call.
- Retry: up to `max_retries` attempts. An exception is retryable only if its lowercased message contains one of `429`, `500`, `502`, `503`, `504`, `529`, `overloaded`, `rate_limit`, or a transient network marker (`model unreachable`, `error sending request`, `network issue`, `connection error`, `connection reset`, `server disconnected`; the AGY harness reports a dropped connection as `model unreachable: doRequest: error sending request ... EOF`); backoff is `time.sleep(2 ** attempt)`. `CircuitTripped` and non-retryable errors are re-raised immediately. Providers that want gateway retries must put these tokens in their error message (`AgyProvider` does this for quota exhaustion).
- `generate_validated` escalates `fast -> mid -> strong` up to `max_tier`, with `attempts_per_tier` calls per tier. A `parse` that returns `None` or raises counts as a failure. Every attempt goes through `generate`, so every attempt is charged. If all tiers fail it returns `value=None`.
- Provider selection: with an explicit `NOVELFORGE_PROVIDER`, only that provider's key is used. Without it, inference order is `GEMINI_API_KEY` (gemini), `DEEPSEEK_API_KEY` (deepseek), `ANTHROPIC_API_KEY` (anthropic), `OPENAI_API_KEY` (openai_compat). Inference never selects `agy` and never uses `GOOGLE_API_KEY`; `agy` must be chosen explicitly.
- Provider SDKs are imported lazily in `build_provider`, so only the selected provider's dependencies must be installed.
- `build_project_gateway` returns `None` when the provider is not `fake` and no API key resolves, unless `allow_missing=True` (then any build error also yields `None`).
- `max_planning_horizon` is 30 only when the strong model reports `long_output` (Gemini 4 base models); otherwise 10, including on any exception.
- `AgyProvider`: an API key is required; `tools` is rejected with `ValueError` (use the `gemini` provider for tool calls); messages must contain a user turn and must not end with an assistant turn. One `generate()` is exactly one model request (`max_model_calls=1`, harness retries 0); retry policy belongs to the gateway. Harness tools, sub-agents and the default persona are disabled. A "max tokens limit reached" harness error maps to `stop_reason="max_tokens"` with partial text kept; an empty response raises non-retryable `AgyAPIError`.
- `AgyProvider` capabilities: no tools, cache supported, 65,536 output tokens, 1,048,576 context, `long_output=False`.
- `GeminiProvider`: an API key is required; the model id may carry a thinking suffix `@low|@medium|@high` (parsed by `split_model_id`, unknown level raises `ValueError`); requests are bounded by 64 continuation hops and one output-budget doubling. Gemini 4 rejects a conversation ending in an assistant turn.
- `FakeProvider` is thread-safe (internal lock) and makes no network calls; without canned text it echoes `[fake:<model>] <last message>`.

## Side Effects

- Network: `AnthropicProvider` and `OpenAICompatProvider` call vendor SDK endpoints. `GeminiProvider` POSTs to `{base_url}/v1beta/models/{model}:streamGenerateContent?alt=sse` using `urllib` with the `x-goog-api-key` header.
- Subprocess: each `AgyProvider.generate()` imports `google.antigravity` lazily and starts a local `localharness` subprocess, driven by `asyncio.run` in a daemon thread named `novelforge-agy` that is joined synchronously. The timeout is 1200 s (`TimeoutError` on expiry). A preflight raises `AgyAPIError` if a SOCKS proxy would block the local websocket and `python_socks` is missing (set `NO_PROXY=localhost,127.0.0.1`).
- Filesystem (AGY): creates `~/.cache/novelforge/agy_home` (used as the harness `HOME`) and a per-call temporary directory `novelforge_agy_*` that is removed afterwards.
- Blocking: gateway retries call `time.sleep`, blocking the calling thread.
- State: the gateway charges the shared `BudgetLedger`; `apply_provider_env` mutates the passed `cfg.provider` in place and does not write `os.environ`. `build_project_config` reads project memory settings from the DB when a connection is supplied. `max_planning_horizon` instantiates a provider (and so may import an SDK or require a key) and swallows errors.

## Verification

- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_runtime_gateway.py tests/test_agy_provider.py tests/test_gemini_provider.py`
