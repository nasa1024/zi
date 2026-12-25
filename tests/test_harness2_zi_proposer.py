"""Harness² 改进器后端（CodexProposer）与 zi prompt surface。

subprocess.run 全部 mock，不起真实 codex；真实冒烟测试需 ZI_H2_CODEX_SMOKE=1 显式开启。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_ENV0 = os.environ.copy()
import tools.harness2_zi._h2  # noqa: E402,F401  # isort: skip  必须先于 harness2 导入
from tools.harness2_zi import proposer as mod  # noqa: E402  # isort: skip
from tools.harness2_zi.proposer import CodexProposer, make_channel  # noqa: E402  # isort: skip

from harness2.core import prompts as P  # noqa: E402  # isort: skip
from harness2.core.proposer import ProposerError  # noqa: E402  # isort: skip
from harness2.core.spec import BenchPrompts, ChannelSpec, resolve_channel_model  # noqa: E402  # isort: skip

# harness2.config 在 import 时把 cwd/.env（GEMINI_API_KEY、NOVELFORGE_PROVIDER 等）写进
# os.environ；还原，避免污染同一 pytest 进程里的其它测试（provider 被切到 agy 会触发真实调用）
os.environ.clear()
os.environ.update(_ENV0)

_REAL_WHICH = shutil.which  # autouse fixture 会替换它；真实冒烟要用原值
NOTES = "<notes>prompts/a.md: 加了一条长度规则</notes>"
FAKE_KEY = "AIzaFAKE0123456789abcdefghijklmnop"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in (mod.MODEL_ENV, mod.EFFORT_ENV):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/opt/bin/{name}")


def _flag(cmd: list[str], name: str) -> str:
    return cmd[cmd.index(name) + 1]


class FakeRun:
    """记录调用；对 codex 调用执行 on_codex(cmd, kwargs) 并写 -o 文件。"""

    def __init__(
        self,
        reply=NOTES,
        rc=0,
        stdout="",
        stderr="tokens used\n1,234\n",
        on_codex=None,
        raise_exc=None,
    ):
        self.calls: list[tuple[list[str], dict]] = []
        self.reply, self.rc, self.stdout, self.stderr = reply, rc, stdout, stderr
        self.on_codex, self.raise_exc = on_codex, raise_exc

    def __call__(self, cmd, **kw):
        self.calls.append((list(cmd), kw))
        if Path(cmd[0]).name != "codex":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if self.raise_exc is not None:
            raise self.raise_exc
        if self.on_codex:
            self.on_codex(cmd, kw)
        Path(_flag(cmd, "-o")).write_text(self.reply, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, self.rc, self.stdout, self.stderr)

    @property
    def codex_calls(self):
        return [c for c in self.calls if Path(c[0][0]).name == "codex"]


def _prop(tmp_path: Path | None = None) -> CodexProposer:
    return CodexProposer(make_channel(), audit_dir=tmp_path)


# ── channel ──────────────────────────────────────────────────────────────────


def test_make_channel_valid_for_proposer(monkeypatch):
    ch = make_channel()
    assert (ch.kind, ch.model, ch.effort) == ("opencode", "codex/gpt-6-astra", "high")
    # 与 spec.resolve_channel_model 的 opencode 校验一致（需 provider 前缀）
    assert resolve_channel_model("opencode", ch.model, timeout=ch.timeout) == ch
    monkeypatch.setenv(mod.MODEL_ENV, "gpt-x")
    assert make_channel().model == "codex/gpt-x"
    with pytest.raises(ValueError):
        CodexProposer(ChannelSpec("claude_cli", "claude-x"))


# ── _opencode：命令行 / cwd / stdin / env ─────────────────────────────────────


def test_command_line_cwd_and_stdin(tmp_path, monkeypatch):
    real = tmp_path / "real"
    (real / "context").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    fake = FakeRun()
    monkeypatch.setattr(mod.subprocess, "run", fake)

    text, cost, err = _prop()._opencode(link, "MISSION", "SYSTEM", 77)

    assert (text, cost, err) == (NOTES, 0.0, None)
    cmd, kw = fake.codex_calls[0]
    real_s = os.path.realpath(real)
    assert cmd[:2] == ["/opt/bin/codex", "exec"]
    assert _flag(cmd, "-C") == real_s and kw["cwd"] == real_s
    assert _flag(cmd, "-s") == "workspace-write"
    for f in ("--skip-git-repo-check", "--ephemeral", "--ignore-user-config"):
        assert f in cmd
    assert _flag(cmd, "-m") == "gpt-6-astra"
    assert _flag(cmd, "-c") == 'model_reasoning_effort="high"'
    assert cmd[-1] == "-"
    out = _flag(cmd, "-o")
    assert not os.path.realpath(out).startswith(real_s + os.sep)
    assert not Path(out).exists()  # 临时 -o 文件已清理
    assert kw["input"] == "SYSTEM\n\n---\n\nMISSION"
    assert kw["timeout"] == 77

    _prop()._opencode(real, "ONLY", "", 0)
    _, kw2 = fake.codex_calls[1]
    assert kw2["input"] == "ONLY"
    assert kw2["timeout"] == mod.DEFAULT_WALL


def test_env_scrubbed(tmp_path, monkeypatch):
    drop = {
        "GEMINI_API_KEY": FAKE_KEY,
        "GOOGLE_CLOUD_PROJECT": "p",
        "ANTHROPIC_API_KEY": "a",
        "OPENAI_API_KEY": "o",
        "NOVELFORGE_PROVIDER": "agy",
        "ANTIGRAVITY_HARNESS_PATH": "/x",
    }
    keep = {
        "PATH": "/usr/bin",
        "HOME": "/Users/u",
        "CODEX_HOME": "/Users/u/.codex",
        "LANG": "zh_CN.UTF-8",
        "HTTPS_PROXY": "http://127.0.0.1:7890",
        "https_proxy": "http://127.0.0.1:7890",
        "NO_PROXY": "localhost",
    }
    for k, v in {**drop, **keep}.items():
        monkeypatch.setenv(k, v)
    fake = FakeRun()
    monkeypatch.setattr(mod.subprocess, "run", fake)

    _prop()._opencode(tmp_path, "m", "", 10)

    env = fake.codex_calls[0][1]["env"]
    assert not set(drop) & set(env)
    assert all(env[k] == v for k, v in keep.items())


@pytest.mark.parametrize(
    "layout, effort",
    [
        ("candidates", "medium"),  # select.*
        ("base_harness", "medium"),  # experience.*
        ("harness", "high"),  # inv/dom/agg/c 编辑会话
    ],
)
def test_effort_by_session_layout(tmp_path, monkeypatch, layout, effort):
    (tmp_path / "context" / layout).mkdir(parents=True)
    fake = FakeRun()
    monkeypatch.setattr(mod.subprocess, "run", fake)
    _prop()._opencode(tmp_path, "m", "", 10)
    assert _flag(fake.codex_calls[0][0], "-c") == f'model_reasoning_effort="{effort}"'

    monkeypatch.setenv(mod.EFFORT_ENV, "low")
    _prop()._opencode(tmp_path, "m", "", 10)
    assert _flag(fake.codex_calls[1][0], "-c") == 'model_reasoning_effort="low"'


# ── _opencode：失败路径 ───────────────────────────────────────────────────────


def test_timeout_returns_error_and_reaps_orphan(tmp_path, monkeypatch):
    fake = FakeRun(raise_exc=subprocess.TimeoutExpired(["codex"], 7, stderr=b"still thinking"))
    monkeypatch.setattr(mod.subprocess, "run", fake)

    text, cost, err = _prop()._opencode(tmp_path, "m", "", 7)

    assert (text, cost) == ("", 0.0)
    assert err.startswith("timeout after 7s") and "still thinking" in err
    pk = [c for c, _ in fake.calls if Path(c[0]).name == "pkill"]
    assert pk and pk[0][:3] == ["/opt/bin/pkill", "-TERM", "-f"]
    assert re.search(pk[0][3], os.path.realpath(tmp_path))  # ERE 转义后仍匹配会话路径


def test_nonzero_exit_returns_redacted_error(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    stderr = "user\nmission echo\n" + f"error: auth failed key={FAKE_KEY}\ntokens used\n2,048\n"
    fake = FakeRun(rc=3, stderr=stderr)
    monkeypatch.setattr(mod.subprocess, "run", fake)
    p = _prop()

    text, cost, err = p._opencode(tmp_path, "m", "", 10)

    assert (text, cost) == ("", 0.0)
    assert err.startswith("rc=3 tokens=2048") and "auth failed" in err
    assert FAKE_KEY not in err and "***" in err
    assert p.tokens_used == 2048


def test_empty_output_falls_back_to_stdout_then_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(mod.subprocess, "run", FakeRun(reply="", stdout=NOTES))
    assert _prop()._opencode(tmp_path, "m", "", 10) == (NOTES, 0.0, None)

    monkeypatch.setattr(mod.subprocess, "run", FakeRun(reply="", stdout="  "))
    text, _, err = _prop()._opencode(tmp_path, "m", "", 10)
    assert text == "" and err.startswith("rc=0: empty reply")


# ── 完整 Proposer.call 往返：harvest / 审计 / 缓存 ────────────────────────────


def _context(tmp_path: Path) -> Path:
    ctx = tmp_path / "evidence"
    (ctx / "harness" / "prompts").mkdir(parents=True)
    (ctx / "harness" / "prompts" / "a.md").write_text("你是网文写手。\n", encoding="utf-8")
    (ctx / "harness" / "prompts" / "b_EN.md").write_text("You are a writer.\n", encoding="utf-8")
    (ctx / "task.md").write_text("写第 1 章。", encoding="utf-8")
    return ctx


def test_call_roundtrip_harvests_edited_harness(tmp_path, monkeypatch):
    ctx = _context(tmp_path)

    def edit(cmd, kw):
        target = Path(_flag(cmd, "-C")) / "context" / "harness" / "prompts" / "a.md"
        target.write_text(
            target.read_text(encoding="utf-8") + "正文控制在目标字数±10%。\n", encoding="utf-8"
        )

    fake = FakeRun(on_codex=edit)
    monkeypatch.setattr(mod.subprocess, "run", fake)
    audit = tmp_path / "audit"
    prop = _prop(audit)

    r = prop.call("改 prompt", ctx, "inv1.a1", harvest="context/harness", max_attempts=1)

    assert r.ok and r.text == NOTES and r.cost_usd == 0.0 and not r.cached
    assert "目标字数" in (r.workspace / "prompts" / "a.md").read_text(encoding="utf-8")
    assert (r.workspace / "prompts" / "b_EN.md").read_text(
        encoding="utf-8"
    ) == "You are a writer.\n"
    assert r.workspace.is_relative_to(audit) and r.audit.is_file()
    assert "目标字数" not in (ctx / "harness" / "prompts" / "a.md").read_text(encoding="utf-8")
    assert prop.tokens_used == 1234

    again = prop.call("改 prompt", ctx, "inv1.a1", harvest="context/harness", max_attempts=1)
    assert again.cached and len(fake.codex_calls) == 1


def test_call_failure_raises_proposer_error(tmp_path, monkeypatch):
    monkeypatch.setattr(mod.subprocess, "run", FakeRun(rc=1, stderr="boom\n"))
    with pytest.raises(ProposerError, match="rc=1: boom"):
        _prop(tmp_path / "audit").call(
            "m", _context(tmp_path), "agg1.a1", harvest="context/harness", max_attempts=1
        )


# ── zi prompt surface ────────────────────────────────────────────────────────

_BANNED = re.compile(r"benchmark|evaluation|grader|rubric|score", re.I)
_TOOLISH = (
    "SKILL.md",
    "plugin/",
    "trigger line",
    "always-on",
    "Delete a file to remove",
    "autonomous agent",
    "skill was never loaded",
    "WRITE THE FACT ITSELF",
)


@pytest.mark.parametrize("pack", ["adapt", "tts"])
def test_zi_surface_prompts(pack):
    bp = BenchPrompts(
        work="Write the next chapter from its contract.",
        domain_word="genre",
        deliverable_word="chapter",
        inv_levers="X-INV",
        dom_levers="X-DOM",
        prompt_pack=pack,
    )
    rendered = [
        P.propose(bp, "INV", "zi"),
        P.propose(bp, "DOM", "zi", k=2, index=2),
        P.propose(bp, "INV", "zi", k=2, index=2, round_t=2),
        P.aggregate(bp, "zi", k=2),
        P.compose_round(bp, "zi", t=1, k=2),
    ]
    for text in rendered:
        body = text.replace(P.ANSWER_FREE, "")  # 上游共享段，刻意声明“没有 rubric”
        assert not _BANNED.search(body)
        assert not [t for t in _TOOLISH if t in body]
        for must in (
            "NO PROJECT FACTS",
            "PRESERVE THE OUTPUT PROTOCOL VERBATIM",
            "```draft",
            "=== CHAPTER N START ===",
            "_EN",
            "never create one",
        ):
            assert must in text
    assert "X-INV" in rendered[0] and "X-DOM" in rendered[1]
    # 上游 surface 仍用上游固定文案
    upstream = P.propose(bp, "INV", "opencode")
    assert (
        "You are adapting an autonomous agent's harness." if pack == "adapt" else P._TTS_HOW
    ) in upstream
    assert "NO PROJECT FACTS" not in upstream


# ── 真实冒烟（显式开启）──────────────────────────────────────────────────────


@pytest.mark.skipif(
    os.environ.get("ZI_H2_CODEX_SMOKE") != "1",
    reason="真实 codex 调用：设置 ZI_H2_CODEX_SMOKE=1 开启",
)
def test_real_codex_smoke(tmp_path, monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", _REAL_WHICH)
    ctx = _context(tmp_path)
    mission = (
        "Edit context/harness/prompts/a.md in place: append one Chinese line asking the writer "
        "to end the chapter on an open question. Do not touch any other file. Reply with one "
        "<notes>...</notes> block."
    )
    r = CodexProposer(make_channel(), audit_dir=tmp_path / "audit").call(
        mission, ctx, "inv1.a1", harvest="context/harness", timeout=600, max_attempts=1
    )
    assert r.ok and "<notes>" in r.text
    edited = (r.workspace / "prompts" / "a.md").read_text(encoding="utf-8")
    assert edited.startswith("你是网文写手。") and len(edited) > len("你是网文写手。\n")
    assert (r.workspace / "prompts" / "b_EN.md").read_text(
        encoding="utf-8"
    ) == "You are a writer.\n"
