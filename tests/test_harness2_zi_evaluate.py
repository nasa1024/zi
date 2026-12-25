"""tools/harness2_zi/evaluate.py：统计、采纳规则、两序评委（mock codex）、无效 rollout 排除、评审缓存。

全部离线：codex 与 runner 子进程都被替换，产物只写 tmp_path。
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from tools.harness2_zi import evaluate as ev

CONTRACT = {
    "chapter": 1,
    "title": "第1章",
    "goal": "叶凡完成第1个试炼",
    "success_criteria": ["叶凡通过第1关"],
    "must_not_reveal": ["反派真实身份"],
    "hook_text": "山门异动",
    "opening_hook_type": "suspense",
    "hook_type": "cliffhanger",
    "beats": [
        {
            "seq": 1,
            "beat_type": "setup",
            "summary": "叶凡抵达试炼场",
            "value_axis": "希望",
            "constraint_level": "hard",
        },
        {
            "seq": 2,
            "beat_type": "hook",
            "summary": "山门异动",
            "value_axis": "悬念",
            "constraint_level": "soft",
        },
    ],
}
BASE_TEXT = "叶凡抵达试炼场。他完成第1个试炼，通过第1关。忽然山门异动。" * 10


def _task(task_id: str = "t1") -> dict:
    return {
        "id": task_id,
        "language": "zh-CN",
        "target_chars": 300,
        "setting": {"premise": "废柴少年叶凡获得上古传承", "power_ranks": ["炼气", "筑基"]},
        "chapters": [CONTRACT],
    }


# ---------------------------------------------------------------------------
# mock codex：按 <<<A_START>>> / <<<B_START>>> 找出两份成稿，用 policy 决定胜者
# ---------------------------------------------------------------------------
def _texts(prompt: str) -> tuple[str, str]:
    a = re.search(r"<<<A_START>>>\n(.*)\n<<<A_END>>>", prompt, re.S).group(1)
    b = re.search(r"<<<B_START>>>\n(.*)\n<<<B_END>>>", prompt, re.S).group(1)
    return a, b


def prefers_good(a: str, b: str) -> str:
    if ("GOOD" in a) == ("GOOD" in b):
        return "tie"
    return "A" if "GOOD" in a else "B"


class FakeCodex:
    """替换 subprocess.run：codex 调用按 policy 出结论；fake-runner 调用写 rollout。"""

    def __init__(self, policy=prefers_good, fail_first: int = 0, raw: str | None = None):
        self.policy = policy
        self.fail_first = fail_first
        self.raw = raw
        self.codex_calls: list[dict] = []
        self.runner_calls: list[list[str]] = []

    def __call__(
        self, cmd, input=None, text=None, capture_output=None, timeout=None, env=None, cwd=None
    ):
        if cmd[0] == "fake-runner":
            self.runner_calls.append(cmd)
            return _fake_runner(cmd)
        assert cmd[1] == "exec"
        self.codex_calls.append({"cmd": cmd, "env": env, "prompt": input, "cwd": cwd})
        if len(self.codex_calls) <= self.fail_first:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="stream error: 503")
        a, b = _texts(input)
        winner = self.policy(a, b)
        body = (
            self.raw
            if self.raw is not None
            else json.dumps(
                {
                    "dimensions": {
                        d: {"winner": winner, "reason": "r"} for d in ev.JUDGE_DIMENSIONS
                    },
                    "winner": winner,
                    "reasons": "总体理由",
                },
                ensure_ascii=False,
            )
        )
        Path(cmd[cmd.index("-o") + 1]).write_text(body, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


DRAFT_ZH = "skills.chapter_draft_skill._SYSTEM"


def _fake_runner(cmd):
    """fake-runner <task.json> <out> <harness|->：候选 harness 写带 GOOD 的正文。

    候选目录里的 fake.json 可覆盖 run.json 字段（changed_pids / sites / chapter 字段），
    默认候选改了中文起草 prompt 且每章都调用过它。
    """
    task = json.loads(Path(cmd[1]).read_text(encoding="utf-8"))
    out = Path(cmd[2])
    out.mkdir(parents=True, exist_ok=True)
    cand = cmd[3] != "-"
    cfg_path = Path(cmd[3]) / "fake.json" if cand else None
    cfg = (
        json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path and cfg_path.is_file() else {}
    )
    text = BASE_TEXT if not cand else BASE_TEXT[:-4] + "GOOD"
    (out / "chapter_1.md").write_text(text, encoding="utf-8")
    run = {
        "task_id": task["id"],
        "provider_error_count": 0,
        "harness": {"changed_pids": cfg.get("changed_pids", [DRAFT_ZH] if cand else [])},
        "chapters": [
            {
                "chapter": 1,
                "ok": True,
                "chars": len(text),
                "target": 300,
                "language_ok": True,
                "continuity_block": 0,
                "continuity_warn": 0,
                "craft_block": 0,
                "craft_warn": 1,
                "dod": [
                    {
                        "skill": "chapter_draft",
                        "ok": True,
                        "outcomes": [{"name": "min_length", "passed": True}],
                    }
                ],
                "state_degraded": False,
                "revise_stopped_early": False,
                "full_rewrite_skipped": False,
                "tokens": 1000,
                "usd": 0.01,
                "wall_s": 3.0,
                "sites": cfg.get("sites", {DRAFT_ZH: 1}),
                **(cfg.get("chapter") or {}),
            }
        ],
    }
    (out / "run.json").write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


def _fake_runner_cmd(task_path, out, hdir):
    return ["fake-runner", str(task_path), str(out), str(hdir) if hdir else "-"]


@pytest.fixture
def fake(monkeypatch):
    f = FakeCodex()
    monkeypatch.setattr(ev.subprocess, "run", f)
    monkeypatch.setattr(ev, "_sleep", lambda s: None)

    def run_runner(cmd, *, timeout):  # runner 子进程走 ev._run_runner（Popen + 进程组）
        proc = f(cmd)
        return proc.returncode, proc.stderr, None

    monkeypatch.setattr(ev, "_run_runner", run_runner)
    return f


# ---------------------------------------------------------------------------
# 统计
# ---------------------------------------------------------------------------
def test_sign_test_and_wilson_known_values():
    assert ev.sign_test_p(8, 2) == pytest.approx(0.109375)
    assert ev.sign_test_p(10, 0) == pytest.approx(2 / 1024)
    assert ev.sign_test_p(5, 5) == 1.0
    assert ev.sign_test_p(0, 0) == 1.0
    lo, hi = ev.wilson_ci(8, 10)
    assert lo == pytest.approx(0.4902, abs=1e-4) and hi == pytest.approx(0.9433, abs=1e-4)
    assert ev.wilson_ci(0, 0) == (0.0, 1.0)
    lo, hi = ev.wilson_ci(0, 5)
    assert lo == 0.0 and 0 < hi < 0.6


def test_bootstrap_ci_deterministic_and_degenerate():
    vals = [0.1, -0.2, 0.3, 0.0, 0.25, -0.05, 0.4]
    a, b = ev.bootstrap_ci(vals), ev.bootstrap_ci(vals)
    assert a == b
    mean = sum(vals) / len(vals)
    assert a[0] <= mean <= a[1]
    assert ev.bootstrap_ci([]) == (None, None)
    assert ev.bootstrap_ci([2.0, 2.0]) == (2.0, 2.0)
    assert ev.mean_ci([])["n"] == 0


def test_pairwise_stats_counts_from_candidate_view():
    st = ev.pairwise_stats(["right"] * 7 + ["left"] * 2 + ["tie"] * 3 + ["error"])
    assert (st["wins"], st["losses"], st["ties"], st["errors"], st["net"]) == (7, 2, 3, 1, 5)
    assert st["win_rate"] == pytest.approx(7 / 9, abs=1e-6)
    assert st["sign_p"] == pytest.approx(ev.sign_test_p(7, 2), abs=1e-6)
    assert ev.pairwise_stats([])["win_rate"] is None


def test_metric_deltas_pairs_right_minus_left():
    pairs = [
        {
            "left": {"alignment": 0.5, "language_ok": True},
            "right": {"alignment": 0.7, "language_ok": False},
        },
        {
            "left": {"alignment": 0.6, "language_ok": True},
            "right": {"alignment": None, "language_ok": True},
        },
    ]
    d = ev.metric_deltas(pairs)
    assert d["alignment"]["n"] == 1 and d["alignment"]["mean"] == pytest.approx(0.2)
    assert d["language_ok"]["n"] == 2 and d["language_ok"]["mean"] == pytest.approx(-0.5)
    assert d["tokens"]["n"] == 0


# ---------------------------------------------------------------------------
# 采纳规则
# ---------------------------------------------------------------------------
def _pw(wins, losses, ties=0):
    """每个配对来自不同任务（任务级与逐章一致，便于按已知数值断言）。"""
    outcomes = ["right"] * wins + ["left"] * losses + ["tie"] * ties
    return ev.pairwise_stats(outcomes, tasks=[f"t{i}" for i in range(len(outcomes))])


def _deltas(**means):
    return {m: {"n": 10, "mean": v, "lo": v, "hi": v} for m, v in means.items()}


BAND = {"alignment": 0.03, "language_ok": 0.0, "continuity_block": 0.1, "craft_block": 0.1}


def _decide(pw, deltas=None, band=BAND, base_rate=0.0, cand_rate=0.0, **kw):
    return ev.adoption_decision(
        pw,
        deltas or {},
        band=band,
        invalid_rate_base=base_rate,
        invalid_rate_candidate=cand_rate,
        **kw,
    )


def test_adoption_accepts_clear_win_without_regression():
    d = _decide(_pw(9, 1, 2), _deltas(alignment=-0.01, length_dev=0.02, language_ok=0.0))
    assert d["adopted"], d["reasons"]
    assert all(d["checks"].values())


def test_adoption_requires_positive_net_and_significance():
    assert not _decide(_pw(3, 3, 10))["checks"]["net_positive"]
    weak = _decide(_pw(4, 3))  # 净胜为正但 p 大
    assert (
        weak["checks"]["net_positive"] and not weak["checks"]["significant"] and not weak["adopted"]
    )
    # 逐章 Wilson / 符号检验不再是显著性依据；没有任务级统计 = 不显著
    pw = {"net": 5, "wins": 5, "losses": 0, "sign_p": 0.06, "wilson_lo": 0.55}
    assert not _decide(pw)["checks"]["significant"]
    # 任务显著地更差（负多胜少）不算显著
    assert not _decide(_pw(0, 9))["checks"]["significant"]


def test_significance_is_task_level_not_per_chapter():
    # 12 对全胜集中在 2 个任务（3 次重复 × 2 章），其余 4 个任务打平：逐章 p 极小，任务级 2:0
    outcomes = ["right"] * 12 + ["tie"] * 12
    tasks = ["a"] * 6 + ["b"] * 6 + [t for t in "cdef" for _ in range(3)]
    pw = ev.pairwise_stats(outcomes, tasks=tasks)
    assert pw["sign_p"] < 0.001
    bt = pw["by_task"]
    assert (bt["n_tasks"], bt["task_wins"], bt["task_losses"], bt["task_ties"]) == (6, 2, 0, 4)
    d = _decide(pw)
    assert not d["checks"]["significant"] and not d["adopted"]
    assert bt["per_task"]["a"] == {"wins": 6, "losses": 0, "ties": 0, "errors": 0, "net": 6}
    # 5 个任务净胜、1 个净负：任务级 p=0.22，不显著；6:0 才过
    mixed = ev.pairwise_stats(["right"] * 5 + ["left"], tasks=list("abcdef"))
    assert not _decide(mixed)["checks"]["significant"]
    assert _decide(ev.pairwise_stats(["right"] * 6, tasks=list("abcdef")))["adopted"]


def test_bonferroni_and_min_tasks():
    five = _pw(5, 0)  # 任务级 p = 0.0625
    assert _decide(five)["adopted"]
    two = _decide(five, comparisons=2)  # 阈值 0.05
    assert not two["adopted"] and two["alpha"] == pytest.approx(0.05)
    assert not _decide(five, min_tasks=6)["checks"]["enough_tasks"]


def test_adoption_blocks_regression_beyond_aa_band_only():
    within = _decide(_pw(9, 1), _deltas(alignment=-0.02, continuity_block=0.05))
    assert within["adopted"]
    beyond = _decide(_pw(9, 1), _deltas(alignment=-0.05))
    assert not beyond["adopted"] and beyond["regressions"][0]["metric"] == "alignment"
    lang = _decide(_pw(9, 1), _deltas(language_ok=-0.1))
    assert not lang["checks"]["no_regression"]
    # 篇幅不是质量标准：再长也只报告、不拦采纳
    longer = _decide(_pw(9, 1), _deltas(length_dev=0.2))
    assert longer["checks"]["no_regression"]
    # 改善方向再大也不算退化；非闸门指标不参与
    better = _decide(_pw(9, 1), _deltas(alignment=0.5, craft_block=-3.0, tokens=1e6))
    assert better["adopted"]


def test_adoption_invalid_rate_and_aa_requirement():
    assert not _decide(_pw(9, 1), base_rate=0.0, cand_rate=0.1)["checks"]["invalid_rate_ok"]
    assert _decide(_pw(9, 1), base_rate=0.2, cand_rate=0.1)["checks"]["invalid_rate_ok"]
    # 容差内（一次瞬时故障）不定生死
    assert _decide(_pw(9, 1), base_rate=0.0, cand_rate=0.04)["checks"]["invalid_rate_ok"]
    assert _decide(_pw(9, 1), base_rate=0.0, cand_rate=1 / 18, invalid_tolerance=1 / 18)["checks"][
        "invalid_rate_ok"
    ]
    assert not _decide(_pw(9, 1), base_rate=None, cand_rate=0.0)["adopted"]
    small = _pw(4, 0)  # 任务级 p=0.125：不显著（以前 Wilson 下界 0.51 会放行）
    assert not _decide(small)["adopted"]
    tight = _decide(_pw(6, 0), min_decided=8)
    assert not tight["adopted"] and tight["checks"]["enough_pairs"] is False
    no_aa = _decide(_pw(9, 1), band=None)
    assert not no_aa["adopted"] and no_aa["checks"]["aa_calibrated"] is False
    assert _decide(_pw(9, 1), band=None, require_aa=False)["adopted"]


def test_noise_band_uses_aa_extent_and_floors():
    aa = {
        "alignment": {"mean": 0.01, "lo": -0.04, "hi": 0.05},
        "language_ok": {"mean": 0.0, "lo": 0.0, "hi": 0.0},
    }
    band = ev.noise_band(aa)
    assert band["alignment"] == pytest.approx(0.05)
    assert band["language_ok"] == 0.0
    assert band["craft_block"] == ev.NOISE_FLOORS["craft_block"]
    assert ev.noise_band(None) is None


# ---------------------------------------------------------------------------
# 评委解析与两序合并
# ---------------------------------------------------------------------------
def test_parse_verdict_variants():
    v = ev.parse_verdict(
        '{"winner": "B", "reasons": "x", "dimensions": {"hooks": {"winner": "a", "reason": "y"}}}'
    )
    assert v["winner"] == "B" and v["dimensions"]["hooks"]["winner"] == "A"
    fenced = '说明文字\n```json\n{"winner": "Tie", "reasons": ["a", "b"], "dimensions": {"prose_quality": "平局"}}\n```'
    v = ev.parse_verdict(fenced)
    assert (
        v["winner"] == "tie"
        and v["reasons"] == "a；b"
        and v["dimensions"]["prose_quality"]["winner"] == "tie"
    )
    assert ev.parse_verdict('prefix {"winner": "A"} suffix')["winner"] == "A"
    assert ev.parse_verdict('{"winner": "C"}') is None
    assert ev.parse_verdict("not json") is None
    assert ev.parse_verdict("") is None


def test_combine_orders_requires_both_orders_to_agree():
    def v(w, **dims):
        return {"winner": w, "dimensions": {k: {"winner": x} for k, x in dims.items()}}

    # 右侧真胜：左先时判 B、右先时判 A
    r = ev.combine_orders(v("B", hooks="B"), v("A", hooks="A"))
    assert (
        r["outcome"] == "right"
        and r["dimensions"]["hooks"] == "right"
        and not r["order_disagreement"]
    )
    # 位置偏置：两次都判 A -> 平且标记冲突
    r = ev.combine_orders(
        v("A", hooks="A", prose_quality="A"), v("A", hooks="A", prose_quality="B")
    )
    assert r["outcome"] == "tie" and r["order_disagreement"] and r["dimensions"]["hooks"] == "tie"
    assert r["dimensions"]["prose_quality"] == "left"  # A 然后 B（对调后）= 两次都选左稿
    # 一次平一次胜 -> 平，但不算冲突
    r = ev.combine_orders(v("A"), v("tie"))
    assert r["outcome"] == "tie" and not r["order_disagreement"]
    assert ev.combine_orders(v("A"), v("B"))["outcome"] == "left"


def test_judge_pair_runs_both_orders_with_readonly_codex(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "should-not-leak-123")
    monkeypatch.setenv("NOVELFORGE_PROVIDER", "agy")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    long_right = "很长的正文。" * 3000 + "GOOD"
    res = ev.judge_pair(
        BASE_TEXT, long_right, contract=CONTRACT, setting="设定：叶凡", cache_dir=tmp_path / "cache"
    )
    assert res["outcome"] == "right"
    assert res["dimensions"]["contract_adherence"] == "right"
    assert [o["order"] for o in res["orders"]] == ["left_first", "right_first"]
    assert len(fake.codex_calls) == 2
    first, second = fake.codex_calls
    cmd = first["cmd"]
    for flag in (
        "-s",
        "read-only",
        "--skip-git-repo-check",
        "--ephemeral",
        "--ignore-user-config",
        "--output-schema",
        "-o",
    ):
        assert flag in cmd
    assert cmd[cmd.index("-m") + 1] == ev.JUDGE_MODEL
    assert 'model_reasoning_effort="medium"' in cmd
    assert cmd[-1] == "-" and cmd[cmd.index("-C") + 1] == first["cwd"]
    env = first["env"]
    assert (
        "GEMINI_API_KEY" not in env
        and "NOVELFORGE_PROVIDER" not in env
        and "OPENAI_API_KEY" not in env
    )
    assert "PATH" in env
    # 全文不截断，契约与设定都在 prompt 里；第二序 A/B 对调
    assert (
        long_right in first["prompt"]
        and "叶凡完成第1个试炼" in first["prompt"]
        and "设定：叶凡" in first["prompt"]
    )
    assert _texts(first["prompt"]) == (BASE_TEXT, long_right)
    assert _texts(second["prompt"]) == (long_right, BASE_TEXT)


def test_judge_pair_position_bias_becomes_tie(monkeypatch, tmp_path):
    f = FakeCodex(policy=lambda a, b: "A")
    monkeypatch.setattr(ev.subprocess, "run", f)
    res = ev.judge_pair("甲稿正文。" * 50, "乙稿正文。" * 50, cache_dir=tmp_path)
    assert res["outcome"] == "tie" and res["order_disagreement"]


def test_judge_retries_transient_failure_then_succeeds(monkeypatch, tmp_path):
    f = FakeCodex(fail_first=1)
    monkeypatch.setattr(ev.subprocess, "run", f)
    sleeps = []
    monkeypatch.setattr(ev, "_sleep", sleeps.append)
    verdict, cached = ev.judge_once(
        ev.build_judge_prompt("GOOD 稿", "普通稿"), retries=2, cache_dir=tmp_path
    )
    assert verdict["winner"] == "A" and not cached
    assert len(f.codex_calls) == 2 and len(sleeps) == 1


def test_judge_error_after_retries_and_unparseable_output(monkeypatch, tmp_path):
    f = FakeCodex(raw="I think A is better.")  # 无 JSON：解析失败也走重试
    monkeypatch.setattr(ev.subprocess, "run", f)
    monkeypatch.setattr(ev, "_sleep", lambda s: None)
    res = ev.judge_pair("甲" * 100, "乙" * 100, retries=1, cache_dir=tmp_path)
    assert res["outcome"] == "error" and "无法解析" in res["error"]
    assert len(f.codex_calls) == 2
    assert not list(tmp_path.rglob("*.json"))  # 失败不入缓存


def test_verdict_cache_makes_reruns_free(fake, tmp_path):
    cache = tmp_path / "cache"
    first = ev.judge_pair(BASE_TEXT, BASE_TEXT + "GOOD", cache_dir=cache)
    assert len(fake.codex_calls) == 2 and not any(o["cached"] for o in first["orders"])
    again = ev.judge_pair(BASE_TEXT, BASE_TEXT + "GOOD", cache_dir=cache)
    assert len(fake.codex_calls) == 2 and all(o["cached"] for o in again["orders"])
    assert again["outcome"] == first["outcome"] == "right"
    assert len(list(cache.rglob("*.json"))) == 2
    ev.judge_pair(BASE_TEXT, BASE_TEXT + "GOOD!", cache_dir=cache)  # 内容变了 -> 重新评
    assert len(fake.codex_calls) == 4
    ev.judge_pair(
        BASE_TEXT, BASE_TEXT + "GOOD", cache_dir=cache, effort="high"
    )  # 配置变了 -> 重新评
    assert len(fake.codex_calls) == 6


# ---------------------------------------------------------------------------
# rollout 读取、无效排除、确定性复算
# ---------------------------------------------------------------------------
def _write_rollout(
    root: Path, arm: str, task: str, rep: int, *, text=BASE_TEXT, run=None, meta=True
):
    d = root / "exp" / arm / task / f"r{rep}"
    d.mkdir(parents=True)
    if text is not None:
        (d / "chapter_1.md").write_text(text, encoding="utf-8")
    if run is not False:
        body = (
            run
            if run is not None
            else {
                "provider_error_count": 0,
                "chapters": [{"chapter": 1, "ok": True, "continuity_block": 0, "craft_block": 0}],
            }
        )
        (d / "run.json").write_text(json.dumps(body), encoding="utf-8")
    if meta:
        (d / ev.EVAL_META).write_text(
            json.dumps(
                {
                    "arm": arm,
                    "task_id": task,
                    "repeat": rep,
                    "task": _task(task),
                    "returncode": 0,
                }
            ),
            encoding="utf-8",
        )
    return d


def test_invalid_rollouts_are_excluded_from_pairs(tmp_path):
    for rep in range(5):
        _write_rollout(tmp_path, "base", "t1", rep)
    _write_rollout(tmp_path, "candidate", "t1", 0)
    _write_rollout(
        tmp_path,
        "candidate",
        "t1",
        1,
        run={"provider_error_count": 2, "chapters": [{"chapter": 1, "ok": True}]},
    )
    _write_rollout(
        tmp_path,
        "candidate",
        "t1",
        2,
        run={"provider_error_count": 0, "chapters": [{"chapter": 1, "ok": False}]},
    )
    _write_rollout(tmp_path, "candidate", "t1", 3, run=False)
    _write_rollout(tmp_path, "candidate", "t1", 4, run={"chapters": [{"chapter": 1, "ok": True}]})

    cand = ev.collect_arm("exp", "candidate", eval_root=tmp_path)
    by_rep = {r["repeat"]: r for r in cand}
    assert by_rep[0]["valid"]
    assert any("provider 错误" in x for x in by_rep[1]["invalid_reasons"])
    assert any("ok=false" in x for x in by_rep[2]["invalid_reasons"])
    assert any("run.json" in x for x in by_rep[3]["invalid_reasons"])
    assert any("provider_error_count" in x for x in by_rep[4]["invalid_reasons"])

    base = ev.collect_arm("exp", "base", eval_root=tmp_path)
    pairs = ev.pair_rollouts(base, cand)
    assert [p["key"] for p in pairs] == ["t1|r0|ch1"]
    v = ev.rollout_validity(cand)
    assert (v["total"], v["invalid"], v["invalid_rate"]) == (5, 4, 0.8)
    assert ev.rollout_validity(base)["invalid_rate"] == 0.0


def test_runner_failure_and_missing_text_are_invalid(tmp_path):
    d = _write_rollout(tmp_path, "base", "t1", 0, text="  ")
    assert any("正文缺失" in x for x in ev.read_rollout(d)["invalid_reasons"])
    d = _write_rollout(tmp_path, "base", "t1", 1)
    meta = json.loads((d / ev.EVAL_META).read_text())
    meta["returncode"] = 2
    (d / ev.EVAL_META).write_text(json.dumps(meta))
    assert any("退出码 2" in x for x in ev.read_rollout(d)["invalid_reasons"])


def test_read_rollout_recomputes_baseline_metrics_and_flat_run_json(tmp_path):
    d = _write_rollout(
        tmp_path,
        "base",
        "t1",
        0,
        run={
            "ok": True,
            "provider_error_count": 0,
            "chars": len(BASE_TEXT),
            "target": 300,
            "continuity_block": 1,
            "craft_warn": 2,
            "tokens": 5000,
            "dod": [
                {
                    "skill": "planner",
                    "ok": True,
                    "dt": 0.1,
                    "outcomes": [
                        {"name": "has_beats", "passed": True},
                        {"name": "has_hook", "passed": False},
                    ],
                }
            ],
        },
    )
    r = ev.read_rollout(d)
    assert r["valid"], r["invalid_reasons"]
    ch = r["chapters"][0]
    assert ch["continuity_block"] == 1 and ch["craft_warn"] == 2 and ch["tokens"] == 5000
    assert (ch["dod_total"], ch["dod_failed"]) == (2, 1)
    assert ch["units"] == len(BASE_TEXT) and ch["language_ok"] is True
    assert ch["length_dev"] == pytest.approx(abs(len(BASE_TEXT) - 300) / 300, abs=1e-4)
    assert 0.0 <= ch["alignment"] <= 1.0 and ch["plan_blocks"] == 0
    assert ch["text_sha"] and Path(ch["text_path"]).name == "chapter_1.md"


def test_budget_trips_and_unparseable_checks_invalidate_rollout(tmp_path):
    def ch(**kw):
        return {"provider_error_count": 0, "chapters": [{"chapter": 1, "ok": True, **kw}]}

    ok = ev.read_rollout(
        _write_rollout(
            tmp_path,
            "base",
            "t1",
            0,
            run=ch(budget_trips=0, check_unparseable=0, provider_retry_count=2),
        )
    )
    assert ok["valid"], ok["invalid_reasons"]  # 重试成功的瞬时错误不作废
    trip = ev.read_rollout(_write_rollout(tmp_path, "base", "t1", 1, run=ch(budget_trips=1)))
    assert not trip["valid"] and any("预算熔断" in x for x in trip["invalid_reasons"])
    bad = ev.read_rollout(_write_rollout(tmp_path, "base", "t1", 2, run=ch(check_unparseable=2)))
    assert not bad["valid"] and any("无法解析" in x for x in bad["invalid_reasons"])


def test_extraction_empty_reads_the_final_extraction():
    dod = [
        {"skill": "cold_extract", "name": "has_proposals", "ok": True, "detail": "proposals=3"},
        {"skill": "cold_extract", "name": "has_proposals", "ok": False, "detail": "proposals=0"},
    ]
    assert ev.extraction_empty(dod) == 1.0
    assert ev.extraction_empty(dod[:1]) == 0.0
    assert ev.extraction_empty([{"name": "min_length", "ok": False}]) is None
    assert "extraction_empty" in ev.GATED_METRICS and "state_degraded" in ev.GATED_METRICS
    worse = _decide(_pw(9, 1), _deltas(extraction_empty=0.5))
    assert not worse["checks"]["no_regression"]


def test_chapter_metrics_language_length_and_plan_reveal():
    m = ev.chapter_metrics(BASE_TEXT, language="zh-CN", target=(200, 400), contract=CONTRACT)
    assert m["length_dev"] == 0.0 and m["language_ok"]
    leak = ev.chapter_metrics(
        BASE_TEXT + "他终于知道了反派真实身份。", language="zh-CN", contract=CONTRACT
    )
    assert (
        leak["plan_blocks"] == 1
        and leak["reveal_score"] == 0.0
        and leak["alignment"] < m["alignment"]
    )
    en = ev.chapter_metrics(BASE_TEXT, language="en-US", target=1000)
    assert en["language_ok"] is False and en["alignment"] is None
    assert ev.length_deviation(1500, (900, 1300)) == pytest.approx(200 / 1300, abs=1e-4)
    assert ev.length_deviation(450, 500) == pytest.approx(0.1)
    assert ev.length_deviation(10, None) is None


def test_count_dod_shapes():
    assert ev.count_dod(None) == (None, None)
    assert ev.count_dod([{"name": "a", "passed": True}, {"name": "b", "passed": False}]) == (2, 1)
    assert ev.count_dod({"has_beats": True, "has_hook": False}) == (2, 1)
    assert ev.count_dod(
        [{"skill": "x", "ok": False, "dt": 1.0, "dod": [{"name": "a", "passed": True}]}]
    ) == (1, 0)


# ---------------------------------------------------------------------------
# 编排：run_arm 目录与幂等，aa/ab/summarize 端到端（fake runner + fake codex）
# ---------------------------------------------------------------------------
def test_run_arm_layout_and_idempotent(fake, tmp_path):
    metas = ev.run_arm(
        "exp1",
        "base",
        tasks=[_task("t1"), _task("t2")],
        repeats=2,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
    )
    assert len(metas) == 4 and len(fake.runner_calls) == 4
    for task in ("t1", "t2"):
        for rep in (0, 1):
            d = tmp_path / "exp1" / "base" / task / f"r{rep}"
            assert (d / "run.json").is_file() and (d / "chapter_1.md").is_file()
            meta = json.loads((d / ev.EVAL_META).read_text())
            assert (
                meta["returncode"] == 0
                and meta["harness_hash"] == "base"
                and meta["task"]["id"] == task
            )
    assert not list(tmp_path.rglob(".r*.task.json"))  # 临时任务文件已清理
    again = ev.run_arm(
        "exp1",
        "base",
        tasks=[_task("t1"), _task("t2")],
        repeats=2,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
    )
    assert len(fake.runner_calls) == 4 and all(m.get("skipped") for m in again)
    hdir = tmp_path / "h"
    (hdir / "prompts").mkdir(parents=True)
    (hdir / "prompts" / "x.md").write_text("改过的 prompt")
    with pytest.raises(ValueError):  # 同名 arm 换 harness 必须显式 force
        ev.run_arm(
            "exp1",
            "base",
            harness_dir=hdir,
            tasks=[_task("t1")],
            repeats=1,
            eval_root=tmp_path,
            runner_cmd=_fake_runner_cmd,
        )


SIX = [_task(f"t{i}") for i in range(1, 7)]


def _cand(tmp_path, name="cand", **fake_cfg):
    hdir = tmp_path / name
    (hdir / "prompts").mkdir(parents=True)
    (hdir / "prompts" / f"{DRAFT_ZH}.md").write_text("候选 prompt")
    if fake_cfg:
        (hdir / "fake.json").write_text(json.dumps(fake_cfg), encoding="utf-8")
    return hdir


def test_aa_then_ab_end_to_end_reports(fake, tmp_path):
    aa = ev.aa(
        "aa1",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    assert aa["kind"] == "aa" and aa["n_pairs"] == 6
    assert aa["pairwise"]["ties"] == 6 and aa["judge_false_positive"] is False
    assert aa["noise_band"]["alignment"] >= ev.NOISE_FLOORS["alignment"]
    assert set(aa["tasks"]) == {f"t{i}" for i in range(1, 7)}

    hdir = _cand(tmp_path)
    rep = ev.ab(
        "ab1",
        hdir,
        aa_experiment="aa1",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    assert rep["pairwise"]["wins"] == 6 and rep["pairwise"]["losses"] == 0
    assert rep["pairwise"]["by_task"]["task_wins"] == 6
    assert rep["adoption"]["adopted"], rep["adoption"]["reasons"]
    assert (
        rep["adoption"]["calibrated"]
        and rep["aa"]["experiment"] == "aa1"
        and not rep["aa"]["problems"]
    )
    assert rep["coverage"]["changed"] == [DRAFT_ZH] and rep["coverage"]["unverified"] == []
    assert rep["in_sample_tasks"] == [] and rep["comparison_family"] == ["ab1"]
    exp = tmp_path / "ab1"
    assert (exp / "report.json").is_file() and "采纳" in (exp / "report.md").read_text()
    assert "任务级" in (exp / "report.md").read_text()
    assert (exp / "judge" / "base__candidate.json").is_file()
    assert (exp / "candidate" / "t1" / "r0" / "chapter_1.md").read_text().endswith("GOOD")

    # 重新汇总不再调用评委；评审缓存让 judge_pairs 重跑免费
    n_calls = len(fake.codex_calls)
    ev.summarize("ab1", eval_root=tmp_path)
    ev.judge_pairs("ab1", "base", "candidate", eval_root=tmp_path, cache_dir=tmp_path / "cache")
    assert len(fake.codex_calls) == n_calls

    # 一份候选 rollout 有 provider 错误：被排除，但在无效率容差内（max(1 份, 5%)）
    def poison(task):
        bad = exp / "candidate" / task / "r0" / "run.json"
        data = json.loads(bad.read_text())
        data["provider_error_count"] = 1
        bad.write_text(json.dumps(data))

    poison("t6")
    rep2 = ev.summarize("ab1", eval_root=tmp_path)
    assert rep2["n_pairs"] == 5 and rep2["rollouts"]["candidate"]["invalid"] == 1
    assert rep2["adoption"]["checks"]["invalid_rate_ok"]
    # 两份就超出容差 -> 不采纳
    poison("t5")
    rep3 = ev.summarize("ab1", eval_root=tmp_path)
    assert not rep3["adoption"]["adopted"] and not rep3["adoption"]["checks"]["invalid_rate_ok"]

    # 第二个候选参照同一 A/A：两个实验都按 2 次比较校正（6:0 的 p=0.031 < 0.05 仍过）
    rep4 = ev.ab(
        "ab2",
        _cand(tmp_path, "cand2"),
        aa_experiment="aa1",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    assert rep4["adoption"]["comparisons"] == 2 and rep4["adoption"]["adopted"]
    assert ev.summarize("ab1", eval_root=tmp_path)["adoption"]["comparisons"] == 2


def test_aa_calibration_requires_judged_matching_live_aa(fake, tmp_path):
    hdir = _cand(tmp_path)
    # 1) A/A 没跑评委：judge_false_positive=None，A/B 视为未校准
    nj = ev.aa(
        "aa_nj", tasks=SIX, repeats=1, judge=False, eval_root=tmp_path, runner_cmd=_fake_runner_cmd
    )
    assert nj["judge_false_positive"] is None
    rep = ev.ab(
        "ab_nj",
        hdir,
        aa_experiment="aa_nj",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    assert not rep["adoption"]["adopted"] and not rep["adoption"]["checks"]["aa_calibrated"]
    assert any("评委" in p for p in rep["aa"]["problems"])
    # 2) A/A 任务集合不同（只跑了 3 个任务）
    ev.aa(
        "aa_sub",
        tasks=SIX[:3],
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    rep = ev.ab(
        "ab_sub",
        hdir,
        aa_experiment="aa_sub",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    assert not rep["adoption"]["checks"]["aa_calibrated"]
    assert any("任务" in p for p in rep["aa"]["problems"])
    # 3) A/A 是 fake：真实 A/B 不认
    manifest = tmp_path / "aa_sub" / ev.MANIFEST
    ev.aa(
        "aa_fake",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
        fake=True,
    )
    rep = ev.ab(
        "ab_fk",
        hdir,
        aa_experiment="aa_fake",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    assert any("fake" in p for p in rep["aa"]["problems"]) and manifest.is_file()
    # 4) A/A 评委假阳性 -> 不采纳
    report = json.loads((tmp_path / "aa_sub" / "report.json").read_text())
    report.update(judge_false_positive=True, tasks=rep["tasks"])
    report["manifest"]["repeats"] = 1
    (tmp_path / "aa_sub" / "report.json").write_text(json.dumps(report))
    rep = ev.summarize("ab_sub", eval_root=tmp_path)
    assert (
        rep["adoption"]["checks"]["aa_calibrated"] and not rep["adoption"]["checks"]["aa_judge_ok"]
    )


def test_self_measured_block_metrics_leave_the_gate(fake, tmp_path):
    soft = "skills.continuity_check_skill._SOFT_SYSTEM"
    ev.aa(
        "aa1",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    # 候选只改了起草 prompt：continuity_block 变多 = 真退化，闸门拦下
    worse = {"chapter": {"continuity_block": 2}}
    rep = ev.ab(
        "ab_draft",
        _cand(tmp_path, "c1", **worse),
        aa_experiment="aa1",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    assert not rep["adoption"]["checks"]["no_regression"]
    assert rep["adoption"]["regressions"][0]["metric"] == "continuity_block"
    # 候选改了软检查 prompt：continuity_block 是它自己量的，移出闸门、只作报告
    cfg = {**worse, "changed_pids": [DRAFT_ZH, soft], "sites": {DRAFT_ZH: 1, soft: 1}}
    rep = ev.ab(
        "ab_soft",
        _cand(tmp_path, "c2", **cfg),
        aa_experiment="aa1",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    assert "continuity_block" in rep["adoption"]["ungated"]
    assert rep["adoption"]["checks"]["no_regression"]
    assert any("continuity_block 不进闸门" in w for w in rep["warnings"])
    assert "报告（自测）" in (tmp_path / "ab_soft" / "report.md").read_text()


def test_unexercised_changed_prompt_blocks_adoption(fake, tmp_path):
    revise_en = "control_plane.orchestrator._REVISE_SYSTEM_EN"
    settle = "craft.foreshadow_settle._SETTLE_SYSTEM_EN"
    ev.aa(
        "aa1",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    # 改了英文修订 prompt 与英文伏笔结算 prompt，但中文任务里只调用过结算
    cfg = {"changed_pids": [DRAFT_ZH, revise_en, settle], "sites": {DRAFT_ZH: 1, settle: 1}}
    rep = ev.ab(
        "ab_cov",
        _cand(tmp_path, "c", **cfg),
        aa_experiment="aa1",
        tasks=SIX,
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    cov = rep["coverage"]
    assert sorted(cov["unverified"]) == [revise_en, settle]
    assert cov["exercised"][settle]["languages"] == ["zh"] and cov["exercised"][settle][
        "required"
    ] == ["en"]
    assert (
        not rep["adoption"]["adopted"] and not rep["adoption"]["checks"]["changed_pids_exercised"]
    )
    assert "改动的 prompt 覆盖" in (tmp_path / "ab_cov" / "report.md").read_text()


def test_in_sample_tasks_are_refused_unless_allowed(fake, tmp_path):
    train = ev.list_tasks()[0]  # 优化集里的真实任务
    data = json.loads(train.read_text(encoding="utf-8"))
    assert ev.in_sample_tasks({data["task_id"]: "x"}) == [data["task_id"]]
    copy = {**data, "task_id": "renamed"}  # 改名不改内容也算样本内
    assert ev.in_sample_tasks({"renamed": ev.task_sha(copy | {"task_id": data["task_id"]})}) == [
        "renamed"
    ]
    assert ev.in_sample_tasks({"t1": ev.task_sha(_task("t1"))}) == []


def test_summarize_flags_stale_judgments(fake, tmp_path):
    ev.aa(
        "aa2",
        tasks=[_task("t1")],
        repeats=1,
        eval_root=tmp_path,
        runner_cmd=_fake_runner_cmd,
        cache_dir=tmp_path / "cache",
    )
    (tmp_path / "aa2" / "base_b" / "t1" / "r0" / "chapter_1.md").write_text(
        BASE_TEXT + "改", encoding="utf-8"
    )
    rep = ev.summarize("aa2", eval_root=tmp_path)
    assert rep["pairwise"]["stale"] == 1 and rep["pairwise"]["n_pairs"] == 0
    assert any("过期" in w for w in rep["warnings"])


def test_slug_validation_blocks_path_escape(tmp_path):
    with pytest.raises(ValueError):
        ev.collect_arm("../x", "base", eval_root=tmp_path)
    with pytest.raises(ValueError):
        ev.collect_arm("exp", "a/b", eval_root=tmp_path)
