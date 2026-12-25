"""tools/harness2_zi 端到端集成：Harness² core + ZiAdapter(fake) + 脚本化改进器，以及
runner → evaluate 的组合与 run.py 的花钱闸门。

全部零成本：rollout 走 FakeProvider，改进器是 smoke.ScriptedProposer（不调 codex），
评委关闭；产物只写 tmp_path。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_ENV0 = os.environ.copy()
from tools.harness2_zi import run as zi_run  # noqa: E402
from tools.harness2_zi import sites, smoke  # noqa: E402  会 import harness2.config

os.environ.clear()  # 双保险：_h2 已撤销 .env 带进来的变量
os.environ.update(_ENV0)

REPO = Path(__file__).resolve().parents[1]


def _files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")} if root.exists() else set()


def test_smoke_k1_agg_with_library(tmp_path):
    root = tmp_path / "smoke"
    report = smoke.run_smoke(root, task_id="zh_xuanhuan", chapters=1, log=lambda _m: None)
    assert report["ok"], report["problems"]
    # k=1：inv/dom/agg 三个编辑会话 + experience；单个 final 不开 select 会话
    assert report["labels"] == ["agg1.a1", "dom1.a1", "experience.agg1", "inv1.a1"]
    info = report["modes"]["agg"]
    assert info["chosen_label"] == "agg1" and info["stages"] == ["inv1", "dom1", "agg1"]
    assert info["ledger"]["R"] == 4 and info["ledger"]["P"] == 3
    assert info["changed_pids"] == sorted(smoke.edits_for("agg1.a1"))
    assert info["rollout_changed_pids"] == info["changed_pids"]

    work = root / "runs" / "zi-zi-agg1" / "zh_xuanhuan"
    summary = json.loads((work / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "ok" and summary["selections"]["agg"]["trivial"] is True
    hdir = work / "harnesses" / "agg1"
    assert {p.name for p in (hdir / "prompts").glob("*.md")} == {
        Path(sites.prompt_file(pid)).name for pid in sites.EDITABLE_PIDS
    }
    exp = root / "library" / "agg" / "zh" / "harnesses" / "zh_xuanhuan" / "EXPERIENCE.md"
    assert "## Transferable lesson" in exp.read_text(encoding="utf-8")
    assert (root / "library" / "agg" / "zh" / "INDEX.md").is_file()
    assert list((root / "audit").glob("agg1.a1.*.response.md"))


def test_smoke_cli_k2_both_modes_runs_selector(tmp_path, capsys):
    root = tmp_path / "smoke"
    rc = zi_run.main(
        [
            "smoke",
            "--task",
            "en_mystery",
            "--k",
            "2",
            "--modes",
            "agg,seq",
            "--chapters",
            "1",
            "--root",
            str(root),
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "select.agg2" in out and "select.seq2" in out and "[smoke] PASS" in out
    summary = json.loads(
        (root / "runs" / "zi-zi-agg2" / "en_mystery" / "summary.json").read_text(encoding="utf-8")
    )
    for mode in ("agg", "seq"):
        sel = summary["selections"][mode]
        assert sel["ok"] and not sel["trivial"] and not sel["fallback"]
        assert summary["modes"][mode]["ledger"]["R"] == 8
    # 显式 --root 不会被删除；再跑同一目录会被拒绝（续跑会跳过全部工作）
    assert root.is_dir()
    try:
        zi_run.main(["smoke", "--root", str(root)])
    except SystemExit as exc:
        assert "fresh --root" in str(exc)
    else:
        raise AssertionError("smoke must refuse a used root")


def test_task_resume_checks_rollout_identity_and_improver(tmp_path):
    from harness2.core import schedule

    from tools.harness2_zi.adapter import ZiAdapter
    from tools.harness2_zi.proposer import make_channel

    root = tmp_path / "resume"
    assert smoke.run_smoke(
        root, task_id="zh_dushi", chapters=1, library=False, log=lambda _m: None
    )["ok"]
    channel = make_channel()

    def rerun(chapters):
        ad = ZiAdapter(root=root, fake=True, chapters=chapters, channel=channel)
        prop = smoke.ScriptedProposer(channel, audit_dir=root / "audit")
        res = schedule.run_task(
            "zh_dushi",
            1,
            adapter=ad,
            prop=prop,
            runs_root=Path(ad.spec.runs_root),
            modes=("agg",),
            selector_prop=prop,
        )
        return ad, res

    # 换章数：summary 级续跑不能拿 1 章的旧 rollout 当结果
    ad2, res = rerun(2)
    assert res.status == "ok", res.errors
    chosen = Path(res.selections["agg"]["chosen_run_dir"])
    assert len(json.loads((chosen / "run.json").read_text(encoding="utf-8"))["chapters"]) == 2
    assert rerun(2)[1].status == "skipped"  # 身份一致时照常续跑

    # optimize 的改进器身份：一致才算已完成；换模型 / 档位时挪开 summary 重跑
    ident = {"improver": "gpt-a-high", "chapters": 2}
    kw = dict(k=1, seed=None, tag="")
    zi_run._identity_path(ad2, "zh_dushi", **kw).write_text(json.dumps(ident), encoding="utf-8")
    assert zi_run._cached_tasks(ad2, ["zh_dushi"], modes=("agg",), identity=ident, **kw) == [
        "zh_dushi"
    ]
    other = {"improver": "gpt-b-high", "chapters": 2}
    assert zi_run._cached_tasks(ad2, ["zh_dushi"], modes=("agg",), identity=other, **kw) == []
    ad1 = ZiAdapter(root=root, fake=True, chapters=1, channel=channel)
    assert zi_run._cached_tasks(ad1, ["zh_dushi"], modes=("agg",), identity=ident, **kw) == []
    assert zi_run._retire_stale_summaries(ad2, ["zh_dushi"], identity=ident, **kw) == []
    assert zi_run._retire_stale_summaries(ad2, ["zh_dushi"], identity=other, **kw) == ["zh_dushi"]
    summary = zi_run._summary_path(ad2, "zh_dushi", **kw)
    assert not summary.exists() and list(summary.parent.glob("summary.stale-*.json"))
    assert rerun(2)[1].status == "ok"  # 重跑（rollout 按完成标记复用）
    assert zi_run._cached_tasks(ad2, ["zh_dushi"], modes=("agg",), identity=other, **kw) == [
        "zh_dushi"
    ]


def test_spend_guards_and_adopt_preview_write_nothing(tmp_path, capsys):
    root = tmp_path / "opt"
    assert zi_run.main(["optimize", "--root", str(root), "--dry-run"]) == 0
    assert zi_run.main(["optimize", "--root", str(root), "--tasks", "zh", "--k", "2"]) == 2
    assert zi_run.main(["eval-aa", "--eval-root", str(tmp_path / "ev"), "--tasks", "zh"]) == 2
    out = capsys.readouterr().out
    assert "rollouts 24" in out and "--yes" in out
    assert not root.exists() and not (tmp_path / "ev").exists()

    cand = tmp_path / "cand"
    assert zi_run.main(["export-base", "--out", str(cand)]) == 0
    pid = "skills.chapter_draft_skill._SYSTEM_EN"
    path = cand / sites.prompt_file(pid)
    path.write_text(
        path.read_text(encoding="utf-8") + "End on the closing hook line.\n", encoding="utf-8"
    )
    before = _files(cand)
    capsys.readouterr()
    assert zi_run.main(["adopt-preview", "--candidate", str(cand)]) == 0
    out = capsys.readouterr().out
    assert f"=== {pid}" in out and "+End on the closing hook line." in out
    assert "1 of 16 prompts differ" in out
    assert _files(cand) == before

    # 不合法的候选（多余文件 + 英文文件混入中文）在花钱之前就被拒绝
    (cand / "prompts" / "extra.md").write_text("x", encoding="utf-8")
    path.write_text(path.read_text(encoding="utf-8") + "结尾\n", encoding="utf-8")
    assert (
        zi_run.main(
            ["eval-ab", "--candidate", str(cand), "--eval-root", str(tmp_path / "ev"), "--yes"]
        )
        == 1
    )
    out = capsys.readouterr().out
    assert "extra.md" in out and "CJK" in out
    assert not (tmp_path / "ev").exists()


def test_fake_eval_composes_runner_and_evaluator(tmp_path, capsys):
    ev_root = tmp_path / "ev"
    # 默认任务集 = 留出集（改进器看不到）
    args = [
        "--fake",
        "--no-judge",
        "--tasks",
        "en_heist,zh_lishi",
        "--repeats",
        "1",
        "--chapters",
        "1",
        "--eval-root",
        str(ev_root),
    ]
    assert zi_run.main(["eval-aa", *args]) == 0
    aa = json.loads((ev_root / "aa" / "report.json").read_text(encoding="utf-8"))
    assert aa["n_pairs"] == 2 and set(aa["tasks"]) == {"en_heist", "zh_lishi"}
    assert all(v["invalid"] == 0 for v in aa["rollouts"].values()), aa["rollouts"]
    assert aa["judge_false_positive"] is None  # 没跑评委 ≠ 没有假阳性
    # 英文任务按词计数、语言判定为英文（任务的 writing.content_language）
    for arm in ("base_a", "base_b"):
        assert aa["arm_means"][arm]["language_ok"] == 1.0
        assert aa["arm_means"][arm]["length_dev"] < 0.2
    meta = json.loads(
        (ev_root / "aa" / "base_a" / "en_heist" / "r0" / "_eval_meta.json").read_text(
            encoding="utf-8"
        )
    )
    assert meta["chapters"] == 1 and meta["fake"] is True and meta["returncode"] == 0

    cand = tmp_path / "cand"
    zi_run.main(["export-base", "--out", str(cand)])
    pid = "control_plane.orchestrator._SUMMARY_SYSTEM"
    path = cand / sites.prompt_file(pid)
    path.write_text(path.read_text(encoding="utf-8") + "\n保留未解决的伏笔。\n", encoding="utf-8")
    assert zi_run.main(["eval-ab", "--candidate", str(cand), "--experiment", "ab1", *args]) == 0
    ab = json.loads((ev_root / "ab1" / "report.json").read_text(encoding="utf-8"))
    assert ab["n_pairs"] == 2 and not ab["adoption"]["adopted"]
    assert any("fake" in r for r in ab["adoption"]["reasons"])
    assert ab["in_sample_tasks"] == [] and ab["coverage"]["unverified"] == []
    assert ab["aa"]["problems"]  # A/A 没跑评委：不算校准
    run = json.loads(
        (ev_root / "ab1" / "candidate" / "zh_lishi" / "r0" / "run.json").read_text(encoding="utf-8")
    )
    assert run["harness"]["changed_pids"] == [pid]

    # 显式用优化集：报告标出样本内评估
    train = [
        "--fake",
        "--no-judge",
        "--task-set",
        "train",
        "--tasks",
        "zh_dushi",
        "--repeats",
        "1",
        "--chapters",
        "1",
        "--eval-root",
        str(ev_root),
    ]
    assert zi_run.main(["eval-ab", "--candidate", str(cand), "--experiment", "ab_in", *train]) == 0
    ab_in = json.loads((ev_root / "ab_in" / "report.json").read_text(encoding="utf-8"))
    assert ab_in["in_sample_tasks"] == ["zh_dushi"] and not ab_in["adoption"]["checks"]["held_out"]

    # 候选改了英文文件、却只选中文任务：花钱之前就拒绝
    en = cand / sites.prompt_file("skills.chapter_draft_skill._SYSTEM_EN")
    en.write_text(
        en.read_text(encoding="utf-8") + "End on the closing hook line.\n", encoding="utf-8"
    )
    capsys.readouterr()
    assert (
        zi_run.main(
            [
                "eval-ab",
                "--candidate",
                str(cand),
                "--experiment",
                "ab_lang",
                "--tasks",
                "zh",
                "--eval-root",
                str(ev_root),
                "--fake",
                "--no-judge",
            ]
        )
        == 1
    )
    assert "skills.chapter_draft_skill._SYSTEM_EN: 需要 en" in capsys.readouterr().out
    assert not (ev_root / "ab_lang").exists()


def test_h2_import_does_not_leak_dotenv(tmp_path):
    (tmp_path / ".env").write_text("ZI_H2_LEAK_PROBE=1\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "ZI_H2_LEAK_PROBE"}
    env["PYTHONPATH"] = str(REPO)
    code = (
        "import os, tools.harness2_zi._h2, harness2.config as c; "
        "print(os.environ.get('ZI_H2_LEAK_PROBE'), c.ROOT)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    leaked, cfg_root = proc.stdout.split()
    assert leaked == "None" and Path(cfg_root).resolve() == tmp_path.resolve()
