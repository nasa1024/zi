"""AgyProvider：AGY 配置锁定 / prompt 压平 / 用量与停止原因映射 / 同步桥接。

注入假 agent_factory，只构造 SDK 的 pydantic 配置对象，不启动真实 Agent / localharness。
"""

from __future__ import annotations

import asyncio
import os
import threading

import pytest
from google.antigravity import (
    CustomSystemInstructions,
    GeminiAPIEndpoint,
    ModelType,
    ThinkingLevel,
    UsageMetadata,
)
from google.antigravity.connections.connection import resolve_active_tools
from google.antigravity.hooks.policy import Decision
from google.antigravity.models import DEFAULT_IMAGE_GENERATION_MODEL
from google.antigravity.types import AntigravityExecutionError, StopReason, Text

from novelforge.control_plane.budget import BudgetLedger
from novelforge.control_plane.llm import agy_provider as ap
from novelforge.control_plane.llm.agy_provider import AgyAPIError, AgyProvider
from novelforge.control_plane.llm.gateway import LLMGateway
from novelforge.control_plane.llm.provider import Message, Tool
from novelforge.control_plane.llm.tiers import ModelTier


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("GEMINI_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


class _Reply:
    def __init__(
        self,
        text="ok",
        usage=None,
        stop=StopReason.UNSPECIFIED,
        *,
        error=None,
        stream_error=None,
        delay=0.0,
    ):
        self.text = text
        self.usage = usage
        self.stop = stop
        self.error = error  # chat() 本身失败
        self.stream_error = stream_error  # 正文流出之后回合以错误结束
        self.delay = delay


class _FakeResponse:
    def __init__(self, reply: _Reply) -> None:
        self._reply = reply
        self.usage_metadata = reply.usage
        self.stop_reason = reply.stop

    @property
    def chunks(self):
        async def gen():
            if self._reply.text:
                yield Text(step_index=1, text=self._reply.text)
            if self._reply.stream_error is not None:
                raise self._reply.stream_error

        return gen()


class _FakeAgent:
    def __init__(self, factory: _Factory, config) -> None:
        self._factory = factory
        self._config = config
        self.conversation_id = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def chat(self, prompt):
        f = self._factory
        f.prompts.append(prompt)
        f.threads.append(threading.get_ident())
        f.workdir_alive.append(os.path.isdir(self._config.save_dir))
        reply = f.replies.pop(0) if f.replies else _Reply()
        if reply.delay:
            await asyncio.sleep(reply.delay)
        if reply.error is not None:
            raise reply.error
        self.conversation_id = f"conv-{len(f.prompts)}"
        return _FakeResponse(reply)


class _Factory:
    """记录 LocalAgentConfig 与 prompt；按顺序返回预置回复。"""

    def __init__(self, *replies: _Reply) -> None:
        self.replies = list(replies)
        self.configs: list = []
        self.prompts: list = []
        self.threads: list[int] = []
        self.workdir_alive: list[bool] = []

    def __call__(self, config):
        self.configs.append(config)
        return _FakeAgent(self, config)


def _provider(factory: _Factory, **kw) -> AgyProvider:
    return AgyProvider(api_key=kw.pop("api_key", "k"), agent_factory=factory, **kw)


def _text_target(config):
    return next(m for m in config.models if ModelType.TEXT in m.types)


# ── 配置锁定 ───────────────────────────────────────────────────────────────────


def test_single_user_message_builds_locked_down_pure_chat_config():
    f = _Factory(_Reply("第一章正文"))
    p = _provider(f, base_url="https://proxy.example/gemini")
    resp = p.generate(
        [Message("user", "写第一章")],
        model="gemini-4-argon@low",
        max_tokens=1000,
        system="你是小说作者",
    )

    assert resp.text == "第一章正文"
    assert resp.stop_reason == "end_turn"
    assert resp.raw == {"conversation_id": "conv-1", "stop_reason": "UNSPECIFIED"}
    assert f.prompts == ["写第一章"]

    (cfg,) = f.configs
    assert isinstance(cfg.system_instructions, CustomSystemInstructions)
    assert cfg.system_instructions.text == "你是小说作者"

    target = _text_target(cfg)
    assert target.name == "gemini-4-argon"
    assert isinstance(target.endpoint, GeminiAPIEndpoint)
    assert target.endpoint.api_key == "k"
    assert target.endpoint.base_url == "https://proxy.example/gemini"
    assert target.endpoint.options.thinking_level is ThinkingLevel.LOW
    assert target.endpoint.options.max_output_tokens == 1000 + 4_096
    assert cfg.api_key == "k"

    (image,) = [m for m in cfg.models if ModelType.IMAGE in m.types]
    assert image.name == DEFAULT_IMAGE_GENERATION_MODEL
    assert image.endpoint.base_url == "https://proxy.example/gemini"

    assert cfg.capabilities.enabled_tools == []
    assert cfg.capabilities.enable_subagents is False
    assert resolve_active_tools(cfg.capabilities) == set()
    assert len(cfg.policies) == 1
    assert cfg.policies[0].name == "deny_all"
    assert cfg.policies[0].decision is Decision.DENY

    # 一次 generate 一次模型请求：harness 不重试、不自动重提示
    assert cfg.retry_config.api_retry.max_retries == 0
    assert cfg.retry_config.model_output_retry.max_retries == 0
    assert cfg.budget_config.max_model_calls == 1

    # harness 数据与 HOME 都不落在用户的 ~/.gemini
    assert cfg.workspaces == [cfg.save_dir]
    assert cfg.app_data_dir == cfg.save_dir
    assert cfg.env == {"HOME": ap._HARNESS_HOME, "USERPROFILE": ap._HARNESS_HOME}
    assert os.path.basename(cfg.save_dir).startswith("novelforge_agy_")
    assert f.workdir_alive == [True]
    assert not os.path.exists(cfg.save_dir)


def test_output_budget_adds_thinking_headroom_and_caps_at_65k():
    f = _Factory(_Reply(), _Reply())
    p = _provider(f)
    p.generate([Message("user", "hi")], model="gemini-3.8-flash", max_tokens=4096)
    p.generate([Message("user", "hi")], model="gemini-4-argon@high", max_tokens=100_000)
    plain, high = (_text_target(c).endpoint.options for c in f.configs)
    assert plain.thinking_level is None
    assert plain.max_output_tokens == 4096 + 16_384  # 无后缀按 medium 余量
    assert high.thinking_level is ThinkingLevel.HIGH
    assert high.max_output_tokens == 65_536
    assert _text_target(f.configs[0]).endpoint.base_url is None


def test_explicit_key_wins_over_environment(clean_env):
    clean_env.setenv("GEMINI_API_KEY", "env-key")
    clean_env.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    f = _Factory(_Reply())
    _provider(f, api_key="explicit").generate([Message("user", "hi")], model="gemini-4-argon")
    (cfg,) = f.configs
    assert cfg.api_key == "explicit"
    for target in cfg.models:  # 含 SDK 自动追加的默认图像模型
        assert isinstance(target.endpoint, GeminiAPIEndpoint)
        assert target.endpoint.api_key == "explicit"


def test_inline_system_messages_join_and_default_persona_replaces_harness():
    f = _Factory(_Reply(), _Reply())
    p = _provider(f)
    p.generate(
        [Message("system", "规则B"), Message("user", "hi")], model="gemini-4-argon", system="规则A"
    )
    p.generate([Message("user", "hi")], model="gemini-4-argon")
    assert f.configs[0].system_instructions.text == "规则A\n\n规则B"
    assert f.configs[1].system_instructions.text == ap._DEFAULT_SYSTEM


# ── prompt 压平 ────────────────────────────────────────────────────────────────


def test_multi_turn_messages_render_role_labelled_transcript():
    f = _Factory(_Reply(), _Reply())
    p = _provider(f)
    p.generate(
        [
            Message("user", "大纲？"),
            Message("assistant", [{"type": "text", "text": "三幕"}]),
            Message("user", "展开第二幕"),
            Message("user", "要有反转"),
        ],
        model="gemini-4-argon",
    )
    p.generate([Message("user", [{"type": "text", "text": "块"}, "文本"])], model="gemini-4-argon")
    assert f.prompts[0] == ("[user]\n大纲？\n\n[assistant]\n三幕\n\n[user]\n展开第二幕\n\n要有反转")
    assert f.prompts[1] == "块文本"


@pytest.mark.parametrize(
    "messages, match",
    [
        ([Message("user", "hi"), Message("assistant", "好的，")], "assistant"),
        ([Message("system", "only system")], "user"),
        ([], "user"),
    ],
)
def test_prefill_or_missing_user_message_rejected(messages, match):
    f = _Factory()
    with pytest.raises(ValueError, match=match):
        _provider(f).generate(messages, model="gemini-4-argon")
    assert f.configs == []


# ── 用量 / 停止原因 ────────────────────────────────────────────────────────────


def test_usage_metadata_maps_to_usage():
    meta = UsageMetadata(
        prompt_token_count=1200,
        cached_content_token_count=800,
        candidates_token_count=300,
        thoughts_token_count=500,
    )
    f = _Factory(_Reply(usage=meta), _Reply(usage=None))
    p = _provider(f)
    u = p.generate([Message("user", "hi")], model="gemini-4-argon@high").usage
    assert (u.input, u.output, u.cache_read) == (1200, 800, 800)
    assert (u.provider, u.model) == ("agy", "gemini-4-argon@high")

    empty = p.generate([Message("user", "hi")], model="gemini-4-argon").usage
    assert (empty.input, empty.output, empty.cache_read) == (0, 0, 0)


@pytest.mark.parametrize(
    "stop",
    [
        StopReason.UNSPECIFIED,
        None,
        StopReason.MAX_MODEL_CALLS_EXCEEDED,  # max_model_calls=1 下的正常结束
    ],
)
def test_completed_turn_maps_to_end_turn(stop):
    f = _Factory(_Reply("正文", stop=stop))
    assert (
        _provider(f).generate([Message("user", "hi")], model="gemini-4-argon").stop_reason
        == "end_turn"
    )


def test_truncated_turn_returns_partial_text_as_max_tokens():
    meta = UsageMetadata(prompt_token_count=100, candidates_token_count=50)
    f = _Factory(
        _Reply(
            "半截正文",
            usage=meta,
            stream_error=AntigravityExecutionError(
                "model output error: max tokens limit reached. Retries remaining: 0"
            ),
        )
    )
    resp = _provider(f).generate([Message("user", "hi")], model="gemini-4-argon")
    assert (resp.text, resp.stop_reason) == ("半截正文", "max_tokens")
    assert (resp.usage.input, resp.usage.output) == (100, 50)


def test_empty_output_raises_non_retryable_error():
    import novelforge.control_plane.llm.gateway as gateway_mod

    f = _Factory(_Reply("", stop=StopReason.MAX_MODEL_CALLS_EXCEEDED))
    with pytest.raises(AgyAPIError, match="未返回正文") as exc:
        _provider(f).generate([Message("user", "hi")], model="gemini-4-argon")
    assert not any(sig in str(exc.value) for sig in gateway_mod._RETRYABLE)


def test_quota_exhausted_raises_retryable_error_and_cleans_workdir():
    f = _Factory(_Reply(stop=StopReason.QUOTA_EXHAUSTED))
    with pytest.raises(AgyAPIError) as exc:
        _provider(f).generate([Message("user", "hi")], model="gemini-4-argon")
    msg = str(exc.value).lower()
    assert "429" in msg and "rate_limit" in msg
    assert not os.path.exists(f.configs[0].save_dir)


def test_gateway_retries_quota_exhausted_and_charges_ledger(monkeypatch):
    import novelforge.control_plane.llm.gateway as gateway_mod

    monkeypatch.setattr(gateway_mod.time, "sleep", lambda s: None)
    meta = UsageMetadata(prompt_token_count=100, candidates_token_count=20, thoughts_token_count=10)
    f = _Factory(_Reply(stop=StopReason.QUOTA_EXHAUSTED), _Reply("ok", usage=meta))
    ledger = BudgetLedger(max_tokens=10**7, max_usd=100.0)
    gw = LLMGateway(
        _provider(f),
        ledger,
        model_map={
            "fast": "gemini-3.8-flash",
            "mid": "gemini-4-argon@medium",
            "strong": "gemini-4-argon@high",
        },
    )
    resp = gw.generate(ModelTier.FAST, [Message("user", "hi")])
    assert resp.text == "ok"
    assert len(f.configs) == 2
    assert ledger.tokens_spent == 130
    assert ledger.usd_spent > 0
    assert not any(os.path.exists(c.save_dir) for c in f.configs)


def test_gateway_retries_transient_network_eof(monkeypatch):
    # 实测：AGY harness 偶发连接中断，一次 EOF 曾让整个检查阶段 fail-open
    import novelforge.control_plane.llm.gateway as gateway_mod

    monkeypatch.setattr(gateway_mod.time, "sleep", lambda s: None)
    eof = RuntimeError(
        'model unreachable: doRequest: error sending request: Post "https://'
        'generativelanguage.googleapis.com/v1beta/models/x:streamGenerateContent": EOF'
    )
    f = _Factory(_Reply(error=eof), _Reply("ok"))
    gw = LLMGateway(
        _provider(f),
        BudgetLedger(max_tokens=10**7, max_usd=100.0),
        model_map={
            "fast": "gemini-3.8-flash",
            "mid": "gemini-4-argon@medium",
            "strong": "gemini-4-argon@high",
        },
    )
    assert gw.generate(ModelTier.FAST, [Message("user", "hi")]).text == "ok"
    assert len(f.configs) == 2


def test_agent_error_propagates_to_caller_and_cleans_workdir():
    f = _Factory(_Reply(error=RuntimeError("harness 503 unavailable")))
    with pytest.raises(RuntimeError, match="503"):
        _provider(f).generate([Message("user", "hi")], model="gemini-4-argon")
    assert not os.path.exists(f.configs[0].save_dir)


def test_harness_http_error_reaches_gateway_retry(monkeypatch):
    import novelforge.control_plane.llm.gateway as gateway_mod

    monkeypatch.setattr(gateway_mod.time, "sleep", lambda s: None)
    f = _Factory(
        _Reply(
            "",
            stream_error=AntigravityExecutionError(
                "model unreachable: Error 429, Message: RESOURCE_EXHAUSTED"
            ),
        ),
        _Reply("ok"),
    )
    gw = LLMGateway(
        _provider(f),
        BudgetLedger(max_tokens=10**7, max_usd=100.0),
        model_map={
            "fast": "gemini-3.8-flash",
            "mid": "gemini-3.8-flash",
            "strong": "gemini-3.8-flash",
        },
    )
    assert gw.generate(ModelTier.FAST, [Message("user", "hi")]).text == "ok"
    assert len(f.configs) == 2


def test_socks_proxy_detected_before_spawning_harness(monkeypatch):
    import sys

    import websockets.proxy

    proxy = {"url": "socks5h://127.0.0.1:7891"}
    monkeypatch.setattr(websockets.proxy, "get_proxy", lambda uri: proxy["url"])
    monkeypatch.setitem(sys.modules, "python_socks", None)  # 未安装
    assert ap._socks_proxy_blocks_harness() is True
    with pytest.raises(AgyAPIError, match="NO_PROXY=localhost,127.0.0.1"):
        AgyProvider(api_key="k").generate([Message("user", "hi")], model="gemini-4-argon")

    proxy["url"] = "http://127.0.0.1:7890"  # HTTP CONNECT 可以走通
    assert ap._socks_proxy_blocks_harness() is False


def test_chat_timeout_raises_timeout_error():
    f = _Factory(_Reply(delay=5.0))
    with pytest.raises(TimeoutError, match="超时"):
        _provider(f, timeout=0.05).generate([Message("user", "hi")], model="gemini-4-argon")


# ── 能力 / 参数校验 / 同步桥接 ─────────────────────────────────────────────────


def test_tools_rejected_before_starting_agent():
    f = _Factory()
    tool = Tool(name="lookup", description="d", input_schema={"type": "object"})
    with pytest.raises(ValueError, match="NOVELFORGE_PROVIDER=gemini"):
        _provider(f).generate([Message("user", "hi")], model="gemini-4-argon", tools=[tool])
    assert f.configs == []


def test_capabilities_are_fixed_for_every_model():
    p = AgyProvider(api_key="k")
    for model in ("gemini-4-argon@high", "gemini-3.8-flash", ap.AGY_DEFAULT_MODEL):
        caps = p.capabilities(model)
        assert caps.supports_tools is False
        assert caps.supports_cache is True
        assert caps.max_tokens_out == 65_536
        assert caps.context_window == 1_048_576
        assert caps.long_output is False


@pytest.mark.parametrize("key", [None, ""])
def test_missing_api_key_rejected(key):
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        AgyProvider(api_key=key)


def test_unknown_thinking_suffix_rejected():
    f = _Factory()
    with pytest.raises(ValueError, match="未知思考强度"):
        _provider(f).generate([Message("user", "hi")], model="gemini-4-argon@ultra")
    assert f.configs == []


def test_generate_works_inside_running_event_loop():
    f = _Factory(_Reply("loop ok"))
    p = _provider(f)

    async def caller():
        asyncio.get_running_loop()
        return p.generate([Message("user", "hi")], model="gemini-4-argon"), threading.get_ident()

    resp, caller_thread = asyncio.run(caller())
    assert resp.text == "loop ok"
    assert f.threads and f.threads[0] != caller_thread
