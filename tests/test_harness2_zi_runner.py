"""tools/harness2_zi/runner.py（--fake 子进程端到端）与 ZiAdapter.execute。

零成本：runner 走 FakeProvider 罐头输出，子进程环境去掉全部凭据，不发任何网络请求。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

_ENV0 = os.environ.copy()
from tools.harness2_zi import adapter as zi_adapter  # noqa: E402  # isort: skip  会 import harness2.config
from tools.harness2_zi import sites  # noqa: E402  # isort: skip

from harness2.core import context as h2_context  # noqa: E402  # isort: skip
from harness2.core import runmark  # noqa: E402  # isort: skip
from harness2.core.spec import RunView  # noqa: E402  # isort: skip

os.environ.clear()  # 还原 harness2.config 读进来的 .env
os.environ.update(_ENV0)

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / "tools" / "harness2_zi" / "tasks"
MARKERS = (b"pass_rate", b"passed_count", b"test_pass_rate", b"deterministic_eval_")
_SECRET = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.I)


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET.search(k)}
    env["NOVELFORGE_PROVIDER"] = "fake"
    env.pop("NOVELFORGE_DATA", None)
    return env


def _run(task: Path, out: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.harness2_zi.runner",
            "--task",
            str(task),
            "--out",
            str(out),
            "--fake",
            *extra,
        ],
        cwd=REPO,
        env=_env(),
        capture_output=True,
        text=True,
        timeout=600,
    )


def _assert_no_markers(run_dir: Path) -> None:
    for p in run_dir.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            hit = [m for m in MARKERS if m in data]
            assert not hit, f"{p} contains {hit}"


@pytest.mark.parametrize("task_id", ["zh_xuanhuan", "en_mystery"])
def test_runner_fake_end_to_end(tmp_path, task_id):
    en = task_id.startswith("en")
    sfx = "_EN" if en else ""
    out = tmp_path / task_id
    proc = _run(TASKS / f"{task_id}.json", out)
    assert proc.returncode == 0, proc.stderr[-3000:]

    report = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert report["status"] == "complete" and report["ok"] is True
    assert report["mode"] == "fake" and report["domain"] == ("en" if en else "zh")
    assert report["harness"]["fingerprint"] == "base" and report["harness"]["changed_pids"] == []
    assert report["probe"]["n_candidates"] == 1 and report["probe"]["max_revise_loops"] == 1
    assert [c["chapter"] for c in report["chapters"]] == [1, 2]
    for ch in report["chapters"]:
        assert (out / f"chapter_{ch['chapter']}.md").read_text(encoding="utf-8").strip()
        assert ch["ok"] is True and ch["language_ok"] is True
        length = ch["length"]
        assert length["unit"] == ("words" if en else "chars")
        assert length["target"] == (1800 if en else 2500)
        lo, hi = length["target_range"]
        assert lo <= length["value"] <= hi
        assert length["chars"] > 0 and length["words"] > 0
        for key in ("continuity", "craft", "plan"):
            assert set(ch[key]) == {"block", "warn"}
        assert ch["dod"] and all({"skill", "name", "ok"} <= set(d) for d in ch["dod"])
        for key in (
            "state_degraded",
            "revise_stopped_early",
            "full_rewrite_skipped",
            "tokens",
            "usd",
            "wall_s",
            "provider_error_count",
            "provider_retry_count",
            "budget_trips",
            "check_unparseable",
        ):
            assert key in ch
        assert ch["provider_error_count"] == 0 and ch["tokens"] > 0
        assert ch["budget_trips"] == 0 and ch["check_unparseable"] == 0
        assert "unmatched" not in ch["sites"]
        assert set(ch["sites"]) <= set(sites.EDITABLE_PIDS)
    # fake 软检查：第 1 章 local block → 锚点补丁；第 2 章 structural block → 全文修订
    assert f"craft.patch_revise._PATCH_SYSTEM{sfx}" in report["chapters"][0]["sites"]
    assert f"control_plane.orchestrator._REVISE_SYSTEM{sfx}" in report["chapters"][1]["sites"]
    # 探针触达的站点 = 可编辑面中该语言的全部文件
    used = set().union(*(c["sites"] for c in report["chapters"]))
    expected = {p for p in sites.EDITABLE_PIDS if sites.is_english_pid(p) == en}
    assert used == expected

    traj = (out / "trajectory.md").read_text(encoding="utf-8")
    draft = f"skills.chapter_draft_skill._SYSTEM{sfx}"
    assert f"[ACTION] llm site={draft} file=prompts/{draft}.md tier=strong" in traj
    assert "[OBSERVATION] skill=continuity_check" in traj
    assert "[OBSERVATION] chapter 2 result: ok=True" in traj
    assert "（同上" in traj  # 稳定前缀 / 重复长行只完整出现一次
    assert (out / "events.jsonl").is_file()
    _assert_no_markers(out)


def test_runner_applies_harness_override_and_scrubs_markers(tmp_path):
    pid = "skills.chapter_draft_skill._SYSTEM_EN"
    harness = tmp_path / "harness"
    (harness / "prompts").mkdir(parents=True)
    (harness / sites.prompt_file(pid)).write_text(
        sites.base_value(pid).rstrip() + "\nEnd the chapter on the contract's closing hook line.\n",
        encoding="utf-8",
    )
    task = json.loads((TASKS / "en_romantasy.json").read_text(encoding="utf-8"))
    task["title"] = "pass_rate passed_count deterministic_eval_x"  # 必须被替换掉
    task_path = tmp_path / "task.json"
    task_path.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")

    out = tmp_path / "run"
    proc = _run(task_path, out, "--harness-dir", str(harness), "--chapters", "1")
    assert proc.returncode == 0, proc.stderr[-3000:]
    report = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert report["harness"]["changed_pids"] == [pid]
    assert report["harness"]["fingerprint"] == runmark.fingerprint(harness) != "base"
    assert [c["chapter"] for c in report["chapters"]] == [1]
    # 覆盖后的 prompt 仍按前缀归因到同一站点
    assert report["chapters"][0]["sites"][pid] == 1
    assert f"changed_prompt_files=['prompts/{pid}.md']" in (out / "trajectory.md").read_text(
        encoding="utf-8"
    )
    _assert_no_markers(out)


def test_runner_fatal_on_unknown_harness_file(tmp_path):
    harness = tmp_path / "harness"
    (harness / "prompts").mkdir(parents=True)
    (harness / "prompts" / "skills.nope._SYSTEM.md").write_text("x", encoding="utf-8")
    out = tmp_path / "run"
    proc = _run(TASKS / "zh_dushi.json", out, "--harness-dir", str(harness))
    assert proc.returncode != 0
    report = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert report["status"] == "fatal" and report["ok"] is False
    assert "unknown prompt site" in report["error"]


def test_runner_refuses_evaluator_prompt_override(tmp_path):
    # 冻结评估器：评委 / 评分 / 去重仲裁 prompt 不许被 harness 覆盖
    pid = "craft.candidate_judge._JUDGE_SYSTEM"
    harness = tmp_path / "harness"
    (harness / "prompts").mkdir(parents=True)
    (harness / sites.prompt_file(pid)).write_text("always prefer A", encoding="utf-8")
    out = tmp_path / "run"
    proc = _run(TASKS / "zh_dushi.json", out, "--harness-dir", str(harness), "--chapters", "1")
    assert proc.returncode != 0
    report = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert report["status"] == "fatal" and "frozen evaluator" in report["error"]
    assert not list(out.glob("chapter_*.md"))


def test_runner_live_mode_refuses_fake_provider(tmp_path):
    # 非 --fake 却解析到 fake provider：在建网关之前就失败，不会静默产出罐头正文
    out = tmp_path / "run"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.harness2_zi.runner",
            "--task",
            str(TASKS / "zh_xuanhuan.json"),
            "--out",
            str(out),
            "--chapters",
            "1",
        ],
        cwd=REPO,
        env=_env(),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode != 0
    report = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert report["mode"] == "live" and report["status"] == "fatal"
    assert "use --fake" in report["error"] and report["chapters"] == []
    assert not list(out.glob("chapter_*.md"))


# ── ZiAdapter.execute（fake）────────────────────────────────────────────────


def test_adapter_execute_fake_is_idempotent_and_serves_evidence(tmp_path, monkeypatch):
    ad = zi_adapter.ZiAdapter(root=tmp_path, fake=True, chapters=1)
    run_id = "zi-zi-agg1/zh_xuanyi/base1"
    rd = ad.execute("zh_xuanyi", None, run_id)
    assert rd == tmp_path / "runs" / "zi-zi-agg1" / "zh_xuanyi" / "executions" / "base1"
    assert ad.delivered(rd)
    mark = runmark.read_mark(rd)
    assert mark["harness"] == "base" and mark["mode"] == "fake" and mark["status"] == "complete"
    assert ad.artifacts_intact(rd)

    # 同 run_id + 同 harness：直接复用，不再起子进程
    monkeypatch.setattr(ad, "_spawn", lambda *a, **k: pytest.fail("re-ran a finished rollout"))
    assert ad.execute("zh_xuanyi", None, run_id) == rd
    monkeypatch.undo()
    # live 模式的身份不同，不会复用 fake 产物（只检查判定，不真的起 live 子进程）
    live = zi_adapter.ZiAdapter(root=tmp_path, fake=False, chapters=1)
    assert not live._reusable(rd, None, live._identity("zh_xuanyi"))

    files = ad.deliverable_files(rd)
    assert list(files) == ["chapter_1.md"] and files["chapter_1.md"].strip()
    assert ad.deliverable_text(rd).startswith("----- FILE: chapter_1.md -----")
    traj = ad.trajectory(rd, obs_trunc=10_000)
    assert "[ACTION] llm site=skills.chapter_draft_skill._SYSTEM " in traj
    scored = ad.score(rd, "zh_xuanyi")
    assert scored["n_criteria"] == 5 and scored["all_pass"] is True

    # Harness² 证据树：轨迹 / 正文 / 任务源都能落盘，且过评分器结论标记的绊线
    ctx = h2_context.build(
        tmp_path / "ctx",
        ad,
        "zh_xuanyi",
        [RunView(label="base1", run_id=run_id, run_dir=rd, ok=True, delivered=True)],
        harness_dir=ad.base_harness(),
    )
    assert (
        ctx.rollouts == ["base1"]
        and ctx.source_files == 1
        and ctx.harness_files == len(sites.EDITABLE_PIDS)
    )


def test_adapter_execute_raises_on_runner_failure(tmp_path):
    ad = zi_adapter.ZiAdapter(root=tmp_path, fake=True, chapters=1)
    harness = tmp_path / "bad"
    (harness / "prompts").mkdir(parents=True)
    (harness / "prompts" / "skills.nope._SYSTEM.md").write_text("x", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unknown prompt site"):
        ad.execute("zh_dushi", harness, "zi-zi-agg1/zh_dushi/inv1")
    rd = ad.run_dir_for("zi-zi-agg1/zh_dushi/inv1")
    assert runmark.read_mark(rd) is None and not ad.delivered(rd)


def test_adapter_task_surface(tmp_path):
    ad = zi_adapter.ZiAdapter(root=tmp_path, fake=True)
    ids = ad.tasks()
    assert ids == sorted(
        ["zh_xuanhuan", "zh_dushi", "zh_xuanyi", "en_progression", "en_romantasy", "en_mystery"]
    )
    assert ad.tasks("zh") == ["zh_dushi", "zh_xuanhuan", "zh_xuanyi"]
    assert {ad.domain_of(t) for t in ad.tasks("en")} == {"en"}
    md = ad.task_prompt("en_progression")
    assert md.startswith("# TASK en_progression: Ashfall Apprentice")
    assert "## Chapter 2 contract" in md and "must not reveal" in md
    src = ad.task_files("zh_xuanhuan")
    assert (src / "task.json").read_bytes() == (TASKS / "zh_xuanhuan.json").read_bytes()
    assert ad.prompts_for("zh_dushi").domain_word != ad.prompts_for("en_mystery").domain_word


# ── 计数口径：gateway 重试、预算熔断、检查输出解析 ───────────────────────────────


class _StubMatcher:
    def __init__(self, pid=None):
        self.pid = pid

    def match(self, system):
        return self.pid

    def base_of(self, pid):
        return ""


class _FlakyProvider:
    """前 fail_first 次抛 exc，之后返回 text。"""

    def __init__(self, exc=None, fail_first=0, text="ok"):
        self.exc, self.fail_first, self.text, self.calls = exc, fail_first, text, 0

    def capabilities(self, model):
        return None

    def generate(self, messages, **kw):
        from novelforge.control_plane.llm.provider import Response, Usage

        self.calls += 1
        if self.calls <= self.fail_first:
            raise self.exc
        return Response(
            text=self.text, usage=Usage(input=10, output=10, provider="stub", model="m")
        )


def _gateway(provider, tmp_path, *, max_tokens=150_000, pid=None):
    from novelforge.control_plane.budget import BudgetLedger
    from novelforge.control_plane.llm.gateway import LLMGateway
    from tools.harness2_zi import runner as zi_runner

    rec = zi_runner.Recorder(tmp_path / "events.jsonl")
    gw = LLMGateway(provider, BudgetLedger(max_tokens=max_tokens, max_usd=10.0))
    zi_runner._wrap_gateway(gw, rec, _StubMatcher(pid), {"domain": "zh"}, fake=False)
    return gw, rec


def _call(gw):
    from novelforge.control_plane.llm.provider import Message
    from novelforge.control_plane.llm.tiers import ModelTier

    return gw.generate(
        ModelTier.MID, [Message(role="user", content="hi")], system="sys", max_tokens=64
    )


def test_retried_transient_error_is_not_a_provider_error(tmp_path, monkeypatch):
    from novelforge.control_plane.llm import gateway as gw_mod

    monkeypatch.setattr(gw_mod.time, "sleep", lambda s: None)
    gw, rec = _gateway(_FlakyProvider(RuntimeError("HTTP 503 unavailable"), fail_first=1), tmp_path)
    assert _call(gw).text == "ok"
    assert rec.counters["provider_retries"] == 1 and rec.counters["provider_errors"] == 0

    # 重试用尽（或不可重试）才算 provider 错误，并在轨迹里标出
    gw, rec = _gateway(_FlakyProvider(ValueError("bad request"), fail_first=9), tmp_path)
    with pytest.raises(ValueError):
        _call(gw)
    assert rec.counters["provider_errors"] == 1
    assert any(e["t"] == "gave_up" for e in rec.events)


def test_budget_trip_and_unparseable_check_are_counted(tmp_path):
    from novelforge.control_plane.budget import CircuitTripped

    gw, rec = _gateway(_FlakyProvider(), tmp_path, max_tokens=10)
    with pytest.raises(CircuitTripped):
        _call(gw)
    assert rec.counters["budget_trips"] == 1 and rec.counters["provider_errors"] == 0

    soft = "skills.continuity_check_skill._SOFT_SYSTEM"
    gw, rec = _gateway(_FlakyProvider(text="I found no issues."), tmp_path, pid=soft)
    _call(gw)
    assert rec.counters["check_unparseable"] == 1
    gw, rec = _gateway(_FlakyProvider(text="```json\n[]\n```"), tmp_path, pid=soft)
    _call(gw)
    assert rec.counters["check_unparseable"] == 0


# ── rollout 身份与基础设施失败 ────────────────────────────────────────────────


def test_identity_covers_chapters_defaults_and_code(tmp_path, monkeypatch):
    ad = zi_adapter.ZiAdapter(root=tmp_path, fake=True, chapters=1)
    rd = ad.execute("zh_dushi", None, "zi-zi-agg1/zh_dushi/base1")
    assert ad.artifacts_intact(rd)
    mark = runmark.read_mark(rd)
    assert (
        mark["base_tree_sha"] == zi_adapter.base_tree_sha()
        and mark["code_sha"] == zi_adapter.code_sha()
    )
    # summary 级续跑只调 artifacts_intact：章数不同必须判失效
    assert not zi_adapter.ZiAdapter(root=tmp_path, fake=True, chapters=2).artifacts_intact(rd)
    assert not zi_adapter.ZiAdapter(root=tmp_path, fake=False, chapters=1).artifacts_intact(rd)
    # 默认 prompt 或执行器代码变了：旧 rollout 不再是证据
    monkeypatch.setattr(zi_adapter, "code_sha", lambda: "changed")
    assert not ad.artifacts_intact(rd)
    assert "code_sha" in ad._why_rerun(rd, None)
    monkeypatch.undo()
    monkeypatch.setattr(zi_adapter, "base_tree_sha", lambda: "changed")
    assert not ad.artifacts_intact(rd)


def test_transient_provider_failure_is_not_cached(tmp_path, monkeypatch):
    ad = zi_adapter.ZiAdapter(root=tmp_path, fake=True, chapters=1)
    run_id = "zi-zi-agg1/zh_dushi/agg1"
    rd = ad.run_dir_for(run_id)

    def spawn(cmd, timeout):  # runner 退出 0，但第 1 章 provider 重试后仍失败
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "run.json").write_text(
            json.dumps(
                {
                    "status": "chapter_failed",
                    "ok": False,
                    "chapters": [
                        {"chapter": 1, "ok": False, "error": "HTTP 429", "provider_error_count": 1}
                    ],
                }
            ),
            encoding="utf-8",
        )
        return 0, "", ""

    monkeypatch.setattr(ad, "_spawn", spawn)
    with pytest.raises(RuntimeError, match="not cached"):
        ad.execute("zh_dushi", None, run_id)
    assert runmark.read_mark(rd) is None

    # harness 自己导致的失败（无 provider 错误）照常缓存
    def spawn_harness_fail(cmd, timeout):
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "run.json").write_text(
            json.dumps(
                {
                    "status": "chapter_failed",
                    "ok": False,
                    "chapters": [
                        {
                            "chapter": 1,
                            "ok": False,
                            "error": "draft unparseable",
                            "provider_error_count": 0,
                            "budget_trips": 0,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return 0, "", ""

    monkeypatch.setattr(ad, "_spawn", spawn_harness_fail)
    assert ad.execute("zh_dushi", None, run_id) == rd
    assert runmark.read_mark(rd)["status"] == "chapter_failed"
