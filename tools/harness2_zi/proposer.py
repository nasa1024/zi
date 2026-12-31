"""Harness² 改进器后端：用本机 codex CLI（ChatGPT 登录态，无 API key）跑 INV/DOM/agg/
compose、select 与 experience 会话。

只重写 ``Proposer._opencode``：上游 ``Proposer.call`` 负责把 context 复制进临时目录、
内容寻址缓存、传输重试、harvest ``context/harness`` 与写审计；ChannelSpec.kind 只要不是
``claude_cli`` 就会分派到 ``self._opencode``。这里不调用 ``_opencode_dir()``（没有 OpenCode
checkout 会抛错），也不调用 ``self.env()``（会写入空的 GOOGLE_VERTEX_* 变量）。

用法::

    from tools.harness2_zi.proposer import CodexProposer, make_channel

    channel = make_channel()                      # ChannelSpec("opencode", "codex/gpt-6-astra")
    prop = CodexProposer(channel, audit_dir=run_root / "audit")
    # BenchSpec.channels 的 "proposer" 与 "selector" 必须是同一个 channel（ChannelSpec 相等），
    # 或者给 schedule.run_task/run_domain/run_sweep 显式传 selector_prop=prop；否则
    # schedule._selector_for 会新建基类 Proposer，退回 bun+OpenCode 路线而失败。

思考档位：``_opencode`` 拿不到会话 label，按会话工作区布局判断 label 类别——
select.* 的 context 有 ``candidates/``，experience.* 有 ``base_harness/`` 或
``adoption.json``，其余（inv1.a1 / dom1.a1 / agg1.a1 / c1.a1 等编辑与合成会话）都是编辑。
编辑会话用 ChannelSpec.effort（make_channel 默认 high），select/experience 用 medium；
环境变量 ZI_H2_CODEX_EFFORT 统一覆盖。模型取 ChannelSpec.model 的 ``codex/`` 之后部分，
make_channel 默认 gpt-6-astra，可由 ZI_H2_CODEX_MODEL 覆盖。
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from . import _h2  # noqa: F401  必须先于任何 harness2 导入

# isort: split
from harness2.core.proposer import Proposer
from harness2.core.spec import ChannelSpec

DEFAULT_MODEL = "gpt-6-astra"
MODEL_ENV = "ZI_H2_CODEX_MODEL"
EFFORT_ENV = "ZI_H2_CODEX_EFFORT"
MODEL_PREFIX = "codex/"
EDIT_EFFORT = "high"
LIGHT_EFFORT = "medium"
DEFAULT_WALL = 1800  # 秒；Proposer.call 传入的 wall 为空或非正数时使用
_TAIL_LINES = 12
_TAIL_CHARS = 800

# codex 子进程不需要、也不该看到的变量（_h2 已撤销 harness2.config 读入的 .env，这里再兜底）
_DROP_EXACT = frozenset({"GEMINI_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "CLOUD_ML_REGION"})
_DROP_PREFIXES = (
    "GOOGLE_",
    "ANTHROPIC_",
    "NOVELFORGE_",
    "ANTIGRAVITY_",
    "HARNESS2_",
    "VERTEX",
    "CLAUDE_CODE_",
)
_SECRETISH = re.compile(r"API_KEY|ACCESS_KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL", re.I)
_KEEP = frozenset({"PATH", "HOME", "CODEX_HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "USER"})
_PROXY = frozenset({"http_proxy", "https_proxy", "all_proxy", "no_proxy"})
# 常见密钥形状：Google API key、sk- 前缀、Bearer token
_KEY_SHAPES = re.compile(
    r"AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{16,}|(?i:bearer)\s+[A-Za-z0-9._\-]{16,}"
)
_TOKENS_USED = re.compile(r"tokens used\s*[:\n]?\s*([\d,]+)", re.I)
_ERE_META = re.compile(r"([.\[\]()*+?{}|^$\\])")


def make_channel(
    model: str | None = None,
    *,
    effort: str = EDIT_EFFORT,
    timeout: int = DEFAULT_WALL,
    steps: int = 120,
) -> ChannelSpec:
    """CodexProposer 用的 ChannelSpec：kind="opencode"，model 形如 "codex/gpt-6-astra"。

    带 provider 前缀以通过 spec.resolve_channel_model 对 opencode 的 "/" 校验；proposer 与
    selector 请共用这一个返回值（见模块说明）。
    """
    m = (model or os.environ.get(MODEL_ENV) or DEFAULT_MODEL).strip()
    if "/" not in m:
        m = MODEL_PREFIX + m
    return ChannelSpec("opencode", m, effort=effort, steps=steps, timeout=timeout)


def codex_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """codex 子进程环境：从 os.environ 起步，去掉各类密钥与项目变量，保留 PATH/HOME/代理等。"""
    src = os.environ if base is None else base
    out: dict[str, str] = {}
    for k, v in src.items():
        if k in _KEEP or k.lower() in _PROXY:
            out[k] = v
        elif k in _DROP_EXACT or k.startswith(_DROP_PREFIXES) or _SECRETISH.search(k):
            continue
        else:
            out[k] = v
    return out


def session_kind(cwd: Path | str) -> str:
    """按 Proposer.call 复制出的 context 布局判断会话类别：select / experience / edit。"""
    ctx = Path(cwd) / "context"
    if (ctx / "candidates").is_dir():
        return "select"
    if (ctx / "base_harness").is_dir() or (ctx / "adoption.json").is_file():
        return "experience"
    return "edit"


def model_id(spec_model: str) -> str:
    """ChannelSpec.model → codex -m 参数："codex/gpt-6-astra" → "gpt-6-astra"。"""
    m = spec_model.strip()
    return m.split("/", 1)[1] if "/" in m else m


@dataclass
class CodexProposer(Proposer):
    """经 ``codex exec`` 运行改进器会话；其余行为（缓存/重试/harvest/审计）全部沿用 Proposer。"""

    tokens_used: int = 0  # 本实例累计的 codex "tokens used"（尽力解析，仅供观测）

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.spec.kind != "opencode":
            raise ValueError(
                f"CodexProposer 需要 kind='opencode' 的 ChannelSpec（用 make_channel()），"
                f"got {self.spec.kind!r}"
            )
        self._lock = threading.Lock()

    def effort_for(self, kind: str) -> str:
        override = (os.environ.get(EFFORT_ENV) or "").strip()
        if override:
            return override
        if kind in ("select", "experience"):
            return LIGHT_EFFORT
        return self.spec.effort or EDIT_EFFORT

    def build_cmd(self, cwd_real: str, effort: str, out_file: str) -> list[str]:
        return [
            shutil.which("codex") or "codex",
            "exec",
            "-C",
            cwd_real,
            "-s",
            "workspace-write",
            "--skip-git-repo-check",
            "--ephemeral",
            "--ignore-user-config",
            "-m",
            model_id(self.spec.model),
            "-c",
            f'model_reasoning_effort="{effort}"',
            "-o",
            out_file,
            "-",
        ]

    def _opencode(
        self, cwd: Path, mission: str, system: str, wall: int
    ) -> tuple[str, float, str | None]:
        # macOS mkdtemp 在 /var（→ /private/var）下，codex 的 workspace 判定用真实路径
        cwd_real = os.path.realpath(cwd)
        effort = self.effort_for(session_kind(cwd_real))
        stdin = (f"{system}\n\n---\n\n" if system else "") + mission
        limit = int(wall) if wall and int(wall) > 0 else DEFAULT_WALL
        # -o 落在 cwd 之外：不进 harvest 的目录，也不被改进器当成证据
        fd, out_file = tempfile.mkstemp(prefix="zi-h2-codex-", suffix=".md")
        os.close(fd)
        try:
            try:
                p = subprocess.run(
                    self.build_cmd(cwd_real, effort, out_file),
                    input=stdin,
                    cwd=cwd_real,
                    env=codex_env(),
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=limit,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                _reap(cwd_real)
                return "", 0.0, f"timeout after {limit}s{_tail_suffix(_as_text(exc.stderr))}"
            except OSError as exc:
                return "", 0.0, f"codex not runnable: {type(exc).__name__}: {exc}"

            tokens = self._note_tokens(p.stderr or "")
            if p.returncode != 0:
                return (
                    "",
                    0.0,
                    (f"rc={p.returncode}{_tokens_part(tokens)}{_tail_suffix(p.stderr or '')}"),
                )
            text = Path(out_file).read_text(encoding="utf-8", errors="replace")
            if not text.strip():
                text = p.stdout or ""  # -o 未写出时，codex 也会把最终回复打到 stdout
            if not text.strip():
                return (
                    "",
                    0.0,
                    (f"rc=0: empty reply{_tokens_part(tokens)}{_tail_suffix(p.stderr or '')}"),
                )
            return text, 0.0, None
        finally:
            with contextlib.suppress(OSError):
                os.unlink(out_file)

    def _note_tokens(self, stderr: str) -> int | None:
        hits = _TOKENS_USED.findall(stderr)
        if not hits:
            return None
        try:
            n = int(hits[-1].replace(",", ""))
        except ValueError:
            return None
        with self._lock:
            self.tokens_used += n
        return n


def _as_text(v: str | bytes | None) -> str:
    if v is None:
        return ""
    return v.decode("utf-8", errors="replace") if isinstance(v, bytes) else v


def _tokens_part(tokens: int | None) -> str:
    return f" tokens={tokens}" if tokens is not None else ""


def _tail_suffix(stderr: str) -> str:
    tail = _redact("\n".join(stderr.strip().splitlines()[-_TAIL_LINES:]))[-_TAIL_CHARS:]
    return f": {tail}" if tail else ""


def _redact(text: str) -> str:
    """错误串可能进日志/审计：抹掉被剔除变量的取值与常见密钥形状。"""
    for k, v in os.environ.items():
        if (
            len(v) >= 8
            and v in text
            and (k in _DROP_EXACT or k.startswith(_DROP_PREFIXES) or _SECRETISH.search(k))
        ):
            text = text.replace(v, "***")
    return _KEY_SHAPES.sub("***", text)


def _reap(cwd_real: str) -> None:
    """超时后清理：subprocess.run 只 SIGKILL 了 node 包装进程，原生 codex 会成孤儿继续跑。

    会话目录是 mkdtemp 生成的唯一路径，且在原生进程 argv（-C）里，按它 pkill 只会命中本会话。
    """
    pkill = shutil.which("pkill")
    if not pkill:
        return
    with contextlib.suppress(Exception):
        subprocess.run(
            [pkill, "-TERM", "-f", _ERE_META.sub(r"\\\1", cwd_real)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )


__all__ = [
    "CodexProposer",
    "DEFAULT_MODEL",
    "EFFORT_ENV",
    "MODEL_ENV",
    "codex_env",
    "make_channel",
    "model_id",
    "session_kind",
]
