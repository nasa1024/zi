"""LLMGateway：tier→model 映射 + 重试 + 预算充电（§14.4）。

调用方只感知 ModelTier，不感知具体 model ID 或 SDK 细节。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from ..budget import BudgetLedger, CircuitBreaker, CircuitTripped
from .provider import CacheHint, LLMProvider, Message, Response, Tool
from .tiers import ModelTier

_TIER_ORDER = (ModelTier.FAST, ModelTier.MID, ModelTier.STRONG)


@dataclass
class ValidatedResult[T]:
    """generate_validated 产物：parse 成功值 + 实际档位 + 是否升级过。"""

    value: T | None  # parse 成功的产物；全档失败为 None
    response: Response  # 最后一次调用的原始响应（成本已计入 ledger）
    tier_used: str  # 实际产出档位
    escalated: bool  # 是否发生过升级


_DEFAULT_MODEL_MAP: dict[str, str] = {
    "fast": "claude-haiku-4-5-20251001",
    "mid": "claude-sonnet-4-6",
    "strong": "claude-opus-4-8",
}

# HTTP 状态码前缀 / 瞬时网络故障 → 可重试（按小写子串匹配）。网络段对应 AGY harness 的
# "model unreachable: doRequest: error sending request ... EOF" 与 SDK 的连接类错误。
_RETRYABLE = (
    "429",
    "500",
    "502",
    "503",
    "504",
    "529",
    "overloaded",
    "rate_limit",
    "model unreachable",
    "error sending request",
    "network issue",
    "connection error",
    "connection reset",
    "server disconnected",
)


class LLMGateway:
    def __init__(
        self,
        provider: LLMProvider,
        ledger: BudgetLedger,
        *,
        model_map: dict[str, str] | None = None,
        max_retries: int = 3,
    ) -> None:
        self._provider = provider
        self._ledger = ledger
        self._model_map = {**_DEFAULT_MODEL_MAP, **(model_map or {})}
        self._cb = CircuitBreaker(ledger)
        self._max_retries = max_retries

    def generate(
        self,
        tier: ModelTier,
        messages: list[Message],
        *,
        system: str | None = None,
        tools: list[Tool] | None = None,
        max_tokens: int = 4096,
        temperature: float = 1.0,
        cache_hint: CacheHint | None = None,
    ) -> Response:
        model = self._model_map[tier.value]
        # 粗估输入 token 数（4 bytes/token）
        est_in = sum(len(str(m.content)) for m in messages) // 4
        self._cb.guard(tokens_in=est_in, tokens_out_est=max_tokens // 2, model=model)

        resp = self._call_with_retry(
            model,
            messages,
            system=system,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            cache_hint=cache_hint,
        )
        self._ledger.charge(resp.usage)
        return resp

    def _call_with_retry(self, model: str, messages: list[Message], **kw) -> Response:
        last_err: Exception = RuntimeError("no attempts")
        for attempt in range(self._max_retries):
            try:
                return self._provider.generate(messages, model=model, **kw)
            except CircuitTripped:
                raise
            except Exception as e:
                msg = str(e).lower()
                if any(sig in msg for sig in _RETRYABLE):
                    wait = 2**attempt
                    time.sleep(wait)
                    last_err = e
                    continue
                raise
        raise last_err

    def generate_validated[T](
        self,
        tier: ModelTier,
        messages: list[Message],
        *,
        parse: Callable[[str], T | None],
        system: str | None = None,
        tools: list[Tool] | None = None,
        max_tokens: int = 4096,
        temperature: float = 1.0,
        cache_hint: CacheHint | None = None,
        max_tier: ModelTier = ModelTier.STRONG,
        attempts_per_tier: int = 1,
    ) -> ValidatedResult[T]:
        """P2#14：弱模型分层 + 失败升级。

        从 tier 起逐档调用，每档跑 parse(text)；返回非 None 即成功，
        否则升一档（fast→mid→strong）重试，封顶 max_tier。parse 抛异常视同 None。
        全档失败返回 value=None。每次调用都计入 ledger（升级即多花，成本看板可见）。
        max_tier=tier 时退化为单档（等价旧行为，关闭升级）。

        attempts_per_tier（POST-v15 P0#2）：同档重采样次数——已在最高档（如
        chapter_draft 的 STRONG）无档可升时，畸形输出用一次新采样抢救而非直接失败。
        """
        start = _TIER_ORDER.index(tier)
        end = _TIER_ORDER.index(max_tier)
        last_resp: Response | None = None
        used = tier
        attempts = max(1, attempts_per_tier)
        for t in _TIER_ORDER[start : end + 1]:
            used = t
            for _ in range(attempts):
                resp = self.generate(
                    t,
                    messages,
                    system=system,
                    tools=tools,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    cache_hint=cache_hint,
                )
                last_resp = resp
                try:
                    value = parse(resp.text)
                except Exception:
                    value = None
                if value is not None:
                    return ValidatedResult(
                        value=value, response=resp, tier_used=t.value, escalated=(t != tier)
                    )
        if last_resp is None:
            raise ValueError(f"Invalid tier range: {tier.value}..{max_tier.value}")
        return ValidatedResult(
            value=None, response=last_resp, tier_used=used.value, escalated=(used != tier)
        )

    @property
    def ledger(self) -> BudgetLedger:
        return self._ledger

    def model_for(self, tier: ModelTier) -> str:
        return self._model_map[tier.value]
