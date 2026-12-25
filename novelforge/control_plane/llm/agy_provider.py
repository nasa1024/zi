"""AgyProvider：经 Google Antigravity SDK（AGY，``google-antigravity``）调用 Gemini。

AGY 在本地拉起 localharness 子进程作为 agent harness，由它代为请求 Gemini API。
本 provider 只把它当作纯对话通道使用：

- 每次 ``generate()`` 新建一个 AGY Agent，调用结束即关闭；不跨调用保留会话，与
  gateway 的无状态调用语义一致（system 提示是 Agent 配置期参数，也只能逐次构造）。
  每次调用使用独立临时目录作为 save_dir、app_data_dir 与唯一 workspace，调用结束后
  删除，prompt transcript 不会留在用户的 ``~/.gemini/antigravity``。harness 的 HOME
  指向 NovelForge 自有目录（``_HARNESS_HOME``），它安装的辅助二进制也不碰
  Antigravity IDE 的数据。
- 一次 ``generate()`` 只发一次模型请求：关闭 harness 的 API 重试与输出重试，并以
  ``max_model_calls=1`` 截断它的自动重提示（候选为空或被拦截时它会无限重发）。
  429/5xx 以带状态码的异常抛出，由 LLMGateway 统一重试与退避。
- 输出截断（MAX_TOKENS）时返回已生成的部分正文与 ``stop_reason="max_tokens"``；
  模型没有给出正文（安全过滤、RECITATION、只有思考）时抛不可重试的 AgyAPIError。
  AGY 不能设置安全阈值，被拦截的请求因此直接失败。
- 工具全部关闭：``enabled_tools=[]``、禁用子 agent，并以 ``deny_all`` 策略兜底拒绝
  任何工具调用。AGY 的工具在其 harness 内部执行，无法交回调用方，故传入 ``tools``
  直接报错（需要工具调用请用 ``NOVELFORGE_PROVIDER=gemini``）。
- system 提示以 ``CustomSystemInstructions`` 整体替换 harness 自带的编码 agent 人设。
- 思考强度沿用 GeminiProvider 的模型 ID 后缀：``gemini-4-argon@low|medium|high``。
- 不支持 long decode 续接：单次输出上限 65,536 token，``long_output=False``，
  因此 ``max_planning_horizon`` 维持 10（需要长输出续接请用 GeminiProvider）。
- 多轮消息由 AGY 自行维护历史，这里压平为带角色标签的单条 prompt；
  不支持以 assistant 回合结尾的预填充对话。
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
from collections.abc import Callable
from typing import Any

from .gemini_provider import _THINKING_HEADROOM, _plain_text, split_model_id
from .provider import CacheHint, CapabilitySet, Message, Response, Tool, Usage

AGY_DEFAULT_MODEL = "gemini-3.8-flash"  # google.antigravity.models.DEFAULT_MODEL

_REQUEST_TIMEOUT_S = 20 * 60
_MAX_OUTPUT_TOKENS = 65_536  # 无续接：单次请求的输出上限
_DEFAULT_SYSTEM = "You are a writing assistant. Reply with the requested content only."
_HARNESS_HOME = os.path.join(os.path.expanduser("~"), ".cache", "novelforge", "agy_home")
_TRUNCATED_MARK = "max tokens limit reached"  # harness 的 MAX_TOKENS 输出错误

_AGY_CAPS = CapabilitySet(
    supports_tools=False,
    supports_cache=True,
    max_tokens_out=_MAX_OUTPUT_TOKENS,
    context_window=1_048_576,
    long_output=False,
)


class AgyAPIError(RuntimeError):
    """AGY 调用错误。

    HTTP 429/5xx 由 harness 以 AntigravityExecutionError 原样抛出（消息带状态码，gateway
    按此重试）；这里只承接 harness 正常结束但结果不可用的情况。消息不得含 gateway 的
    可重试特征串，配额耗尽除外。
    """


def _flatten_prompt(messages: list[Message]) -> tuple[str, list[str]]:
    """返回 (prompt, 内联 system 文本)。同角色相邻消息合并为一个回合。"""
    turns: list[list] = []  # [[role, [text, ...]], ...]
    inline_system: list[str] = []
    for m in messages:
        text = _plain_text(m.content)
        if m.role == "system":
            if text:
                inline_system.append(text)
            continue
        if not text:
            continue
        role = "assistant" if m.role == "assistant" else "user"
        if turns and turns[-1][0] == role:
            turns[-1][1].append(text)
        else:
            turns.append([role, [text]])
    if not any(role == "user" for role, _ in turns):
        raise ValueError("AGY 请求至少需要一条 user 消息")
    if turns[-1][0] == "assistant":
        raise ValueError("AGY 不支持以 assistant 回合结尾的预填充对话")
    if len(turns) == 1:
        return "\n\n".join(turns[0][1]), inline_system
    transcript = "\n\n".join(f"[{role}]\n" + "\n\n".join(texts) for role, texts in turns)
    return transcript, inline_system


def _map_stop(value: Any, *, text: str, truncated: bool) -> str:
    """AGY 停止原因 → Response.stop_reason。

    ``max_model_calls=1`` 下正常结束也会报 MAX_MODEL_CALLS_EXCEEDED，停止原因区分不出
    截断；截断由 ``_chat`` 捕获 harness 的 MAX_TOKENS 错误识别。
    """
    if value == "QUOTA_EXHAUSTED":
        raise AgyAPIError("agy QUOTA_EXHAUSTED (429 rate_limit): 模型 API 配额耗尽")
    if truncated:
        return "max_tokens"
    if not text.strip():
        raise AgyAPIError("agy 模型未返回正文：候选被安全过滤或 RECITATION 拦截，或只有思考内容")
    return "end_turn"


def _socks_proxy_blocks_harness() -> bool:
    """SDK 用 websockets 连接 ws://localhost:<port> 上的 harness。

    macOS 系统 SOCKS 代理下，websockets 判断不出带端口的 localhost 属于代理例外，
    没装 python-socks 时 SDK 抛 ImportError，并留下未回收的 harness 进程。
    """
    try:
        from websockets.proxy import get_proxy
        from websockets.uri import parse_uri

        proxy = get_proxy(parse_uri("ws://localhost:1/"))
    except Exception:  # noqa: BLE001 — 探测失败时照常启动，由 SDK 报错
        return False
    if not proxy or not proxy.startswith("socks"):
        return False
    try:
        import python_socks  # noqa: F401
    except ImportError:
        return True
    return False


class AgyProvider:
    """Google Antigravity SDK provider（每次调用一个纯对话 AGY Agent）。"""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        *,
        agent_factory: Callable | None = None,
        timeout: float = _REQUEST_TIMEOUT_S,
        **kwargs,
    ) -> None:
        if not api_key:
            raise ValueError("缺少 Gemini API key：请设置 GEMINI_API_KEY")
        self._api_key = api_key
        self._base_url = base_url or None
        self._agent_factory = agent_factory
        self._timeout = timeout

    def _build_config(
        self,
        *,
        base_model: str,
        level: str | None,
        max_tokens: int,
        system_text: str,
        workdir: str,
    ) -> Any:
        # 延迟导入：未选用 AGY 时不加载 SDK（及其 harness 二进制）
        from google.antigravity import (
            CapabilitiesConfig,
            CustomSystemInstructions,
            GeminiAPIEndpoint,
            GeminiModelOptions,
            LocalAgentConfig,
            ModelAPIRetryConfig,
            ModelOutputRetryConfig,
            ModelTarget,
            ModelType,
            RetryConfig,
            ThinkingLevel,
            policy,
        )
        from google.antigravity.models import DEFAULT_IMAGE_GENERATION_MODEL
        from google.antigravity.types import BudgetConfig

        endpoint = GeminiAPIEndpoint(
            # 显式下发 key，SDK 不再回退读取 GEMINI_API_KEY 环境变量
            api_key=self._api_key,
            base_url=self._base_url,
            options=GeminiModelOptions(
                thinking_level=ThinkingLevel(level) if level else None,
                max_output_tokens=min(
                    _MAX_OUTPUT_TOKENS,
                    max(1, max_tokens) + _THINKING_HEADROOM[level or "medium"],
                ),
            ),
        )
        return LocalAgentConfig(
            # 图像模型也显式给出并共用 endpoint，否则 SDK 补的默认图像模型不带 base_url
            models=[
                ModelTarget(name=base_model, types=[ModelType.TEXT], endpoint=endpoint),
                ModelTarget(
                    name=DEFAULT_IMAGE_GENERATION_MODEL, types=[ModelType.IMAGE], endpoint=endpoint
                ),
            ],
            api_key=self._api_key,
            vertex=False,  # 不随 GOOGLE_GENAI_USE_VERTEXAI 环境变量切到 Vertex
            system_instructions=CustomSystemInstructions(text=system_text or _DEFAULT_SYSTEM),
            capabilities=CapabilitiesConfig(enabled_tools=[], enable_subagents=False),
            policies=[policy.deny_all()],
            workspaces=[workdir],
            save_dir=workdir,
            app_data_dir=workdir,  # 须在构造时给出：事后赋值会重跑 shorthand 合并
            env={"HOME": _HARNESS_HOME, "USERPROFILE": _HARNESS_HOME},
            retry_config=RetryConfig(
                api_retry=ModelAPIRetryConfig(max_retries=0),
                model_output_retry=ModelOutputRetryConfig(max_retries=0),
            ),
            budget_config=BudgetConfig(max_model_calls=1),
        )

    async def _chat(self, config: Any, prompt: str) -> tuple[str, Any, Any, bool, str | None]:
        from google.antigravity.types import AntigravityExecutionError, Text

        factory = self._agent_factory
        if factory is None:
            from google.antigravity import Agent

            factory = Agent
        async with factory(config) as agent:

            async def _turn():
                resp = await agent.chat(prompt)
                parts: list[str] = []
                truncated = False
                try:
                    async for chunk in resp.chunks:
                        if isinstance(chunk, Text):
                            parts.append(chunk.text)
                except AntigravityExecutionError as e:
                    # 输出重试关闭后，MAX_TOKENS 以错误结束回合；已流出的部分正文保留
                    if _TRUNCATED_MARK not in str(e):
                        raise
                    truncated = True
                return "".join(parts), resp.usage_metadata, resp.stop_reason, truncated

            try:
                text, usage, stop, truncated = await asyncio.wait_for(_turn(), self._timeout)
            except TimeoutError:
                raise TimeoutError(f"AGY 调用超时（>{self._timeout:g}s）") from None
            return text, usage, stop, truncated, agent.conversation_id

    def _run(self, config: Any, prompt: str) -> tuple[str, Any, Any, bool, str | None]:
        """在独立线程里 asyncio.run，调用方线程已有事件循环时也能同步调用。"""
        outcome: dict[str, Any] = {}

        def worker() -> None:
            try:
                outcome["value"] = asyncio.run(self._chat(config, prompt))
            except BaseException as e:  # noqa: BLE001 — 原样转交调用方线程
                outcome["error"] = e

        thread = threading.Thread(target=worker, name="novelforge-agy", daemon=True)
        thread.start()
        thread.join()
        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]

    def generate(
        self,
        messages: list[Message],
        *,
        model: str,
        max_tokens: int = 4096,
        system: str | None = None,
        tools: list[Tool] | None = None,
        temperature: float = 1.0,  # Gemini 3+/4 忽略采样参数，不下发
        cache_hint: CacheHint | None = None,  # 隐式缓存自动生效，无需切块
    ) -> Response:
        if tools:
            raise ValueError(
                "AgyProvider 不支持调用方执行的工具调用：AGY 在自身 harness 内执行工具；"
                "需要工具调用请设置 NOVELFORGE_PROVIDER=gemini"
            )
        base_model, level = split_model_id(model)
        prompt, inline_system = _flatten_prompt(messages)
        system_text = "\n\n".join(s for s in [system or "", *inline_system] if s)
        if self._agent_factory is None:
            if _socks_proxy_blocks_harness():
                raise AgyAPIError(
                    "AGY harness 的本地 WebSocket 连接会被 SOCKS 代理拦截：请设置 "
                    "NO_PROXY=localhost,127.0.0.1；macOS 使用系统代理时再显式设置 "
                    "HTTPS_PROXY 指向 HTTP 代理，否则其他 HTTP 客户端会失去系统代理"
                )
            os.makedirs(_HARNESS_HOME, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="novelforge_agy_") as tmp:
            workdir = os.path.realpath(tmp)  # workspaces 会被 SDK 解析为真实路径，save_dir 保持一致
            config = self._build_config(
                base_model=base_model,
                level=level,
                max_tokens=max_tokens,
                system_text=system_text,
                workdir=workdir,
            )
            text, meta, stop, truncated, conversation_id = self._run(config, prompt)

        raw_stop = getattr(stop, "value", stop)
        stop_reason = _map_stop(raw_stop, text=text, truncated=truncated)
        usage = Usage(provider="agy", model=model)
        if meta is not None:
            usage.input = meta.prompt_token_count or 0
            usage.output = (meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0)
            usage.cache_read = meta.cached_content_token_count or 0
        return Response(
            text=text,
            usage=usage,
            stop_reason=stop_reason,
            raw={
                "conversation_id": conversation_id,
                "stop_reason": None if raw_stop is None else str(raw_stop),
            },
        )

    def capabilities(self, model: str) -> CapabilitySet:
        return _AGY_CAPS
