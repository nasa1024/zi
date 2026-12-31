"""Harness² × zi 驱动 CLI。

    uv run python -m tools.harness2_zi.run export-base [--out DIR]
    uv run python -m tools.harness2_zi.run smoke [--task ID] [--k 1] [--modes agg] [--chapters 2]
                                                 [--root DIR] [--keep] [--no-library] [--json]
    uv run python -m tools.harness2_zi.run optimize [--tasks all] [--domains zh,en] [--k 1]
                                                    [--modes agg] [--library on|off] [--dry-run] [--yes]
    uv run python -m tools.harness2_zi.run eval-aa [--experiment aa] [--repeats 3] [--task-set auto]
                                                   [--dry-run] [--yes]
    uv run python -m tools.harness2_zi.run eval-ab --candidate DIR [--aa-experiment aa] [--min-tasks 3]
                                                   [--comparisons 1] [--allow-in-sample] [--dry-run] [--yes]
    uv run python -m tools.harness2_zi.run adopt-preview --candidate DIR

花钱的命令（optimize、eval-aa、eval-ab）不带 --yes 只打印计划与成本估算，退出码 2。
smoke、export-base、adopt-preview 零成本；adopt-preview 只打印 diff，不写任何文件。
重模块（harness2、novelforge）在各命令内部惰性导入。
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import _h2, runner

REPO_ROOT = _h2.REPO_ROOT
DATA_DIR = _h2.DATA_DIR
TASKS_DIR = Path(__file__).resolve().parent / "tasks"  # 优化集
HELDOUT_TASKS_DIR = Path(__file__).resolve().parent / "tasks_heldout"  # 留出集（eval 默认）

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_NEED_YES = 2

# 成本估算口径（dry-run 用）：fake 探针实测每章 10 次 LLM 调用；USD 典型值是没有 live
# 实测时的粗估，一旦 data/harness2 下有 live run.json 就改用实测均值；上限 = runner 探针
# 的单章熔断（PROBE["max_usd_per_chapter"]）。
EST_LLM_CALLS_PER_CHAPTER = 10
EST_USD_PER_CHAPTER = 0.15
STAGE_ATTEMPTS = 2  # harness2.core.recursion.STAGE_ATTEMPTS
TRANSPORT_ATTEMPTS = 2  # harness2.config.TRANSPORT_ATTEMPTS / Proposer.attempts


# ── 任务选择 ──────────────────────────────────────────────────────────────────


def _task_domains(tasks_dir: Path = TASKS_DIR) -> dict[str, str]:
    return {p.stem: runner.load_task(p)["domain"] for p in sorted(Path(tasks_dir).glob("*.json"))}


def _csv(value: str | None) -> list[str]:
    return [s.strip() for s in str(value or "").split(",") if s.strip()]


def resolve_tasks(
    tasks: str = "all", domains: str | None = None, tasks_dir: Path = TASKS_DIR
) -> list[str]:
    """--tasks all|zh|en|id1,id2 加 --domains zh,en 过滤 → 排好序的任务 id。"""
    known = _task_domains(tasks_dir)
    sel = _csv(tasks) or ["all"]
    if sel == ["all"]:
        ids = sorted(known)
    elif all(s in ("zh", "en") for s in sel):
        ids = sorted(t for t, d in known.items() if d in sel)
    else:
        unknown = [t for t in sel if t not in known]
        if unknown:
            raise SystemExit(f"unknown task(s) {unknown} in {tasks_dir}; known: {sorted(known)}")
        ids = sorted(set(sel))
    keep = _csv(domains)
    if keep:
        bad = [d for d in keep if d not in ("zh", "en")]
        if bad:
            raise SystemExit(f"unknown domain(s) {bad}; expected zh / en")
        ids = [t for t in ids if known[t] in keep]
    if not ids:
        raise SystemExit("no task selected")
    return ids


def _modes(value: str) -> tuple[str, ...]:
    from harness2.core import schedule

    out = tuple(dict.fromkeys(schedule.mode_token(m) for m in _csv(value)))
    if not out:
        raise SystemExit("--modes is empty")
    return out


# ── 成本估算 ──────────────────────────────────────────────────────────────────


def observed_usd_per_chapter(root: Path = DATA_DIR) -> tuple[float | None, int]:
    """data/harness2 下全部 live、complete 的 run.json 的每章 USD 均值与样本章数。"""
    total, n = 0.0, 0
    if not root.is_dir():
        return None, 0
    for path in root.rglob("run.json"):
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            not isinstance(run, dict)
            or run.get("mode") != "live"
            or run.get("status") != "complete"
        ):
            continue
        for ch in run.get("chapters") or []:
            if isinstance(ch, dict) and isinstance(ch.get("usd"), (int, float)):
                total += float(ch["usd"])
                n += 1
    return (total / n if n else None), n


def _usd_lines(chapter_runs: int) -> list[str]:
    cap = float(runner.PROBE["max_usd_per_chapter"])
    obs, n = observed_usd_per_chapter()
    per = obs if obs is not None else EST_USD_PER_CHAPTER
    basis = (
        f"live 实测均值 {obs:.4f} USD/章（{n} 章样本）"
        if obs is not None
        else f"粗估 {EST_USD_PER_CHAPTER:.2f} USD/章（尚无 live 实测）"
    )
    return [
        f"  zi 章节生成：{chapter_runs} 章 × 约 {EST_LLM_CALLS_PER_CHAPTER} 次 LLM 调用 ≈ "
        f"{chapter_runs * EST_LLM_CALLS_PER_CHAPTER} 次",
        f"  估算 USD：≈ {chapter_runs * per:.2f}（{basis}）；硬上限 {chapter_runs * cap:.2f}"
        f"（单章熔断 {cap:g} USD）",
    ]


def plan_optimize(
    n_tasks: int, *, k: int, modes: Sequence[str], library: bool, chapters: int
) -> dict[str, int]:
    """每任务：k 个共享 base + 每模式 3k rollout；每模式 3k 编辑会话，k>1 时 +1 select，
    开 library 时 +1 experience（schedule.run_task / recursion / selection 的实际调度）。"""
    m = len(modes)
    rollouts = n_tasks * (k + 3 * k * m)
    edit = n_tasks * 3 * k * m
    select = n_tasks * m if k > 1 else 0
    experience = n_tasks * m if library else 0
    return {
        "tasks": n_tasks,
        "rollouts": rollouts,
        "chapter_runs": rollouts * chapters,
        "edit_sessions": edit,
        "select_sessions": select,
        "experience_sessions": experience,
        "sessions": edit + select + experience,
        "max_codex_calls": edit * STAGE_ATTEMPTS * TRANSPORT_ATTEMPTS
        + (select + experience) * TRANSPORT_ATTEMPTS,
    }


def plan_eval(
    n_tasks: int, *, repeats: int, chapters: int, judge: bool, fake: bool, retries: int
) -> dict[str, int]:
    rollouts = 2 * n_tasks * repeats
    pairs = n_tasks * repeats * chapters
    return {
        "tasks": n_tasks,
        "rollouts": rollouts,
        "chapter_runs": 0 if fake else rollouts * chapters,
        "pairs": pairs,
        "judge_calls": 2 * pairs if judge else 0,
        "max_judge_calls": 2 * pairs * (retries + 1) if judge else 0,
    }


def _need_yes(args: argparse.Namespace, spends: bool) -> int | None:
    if args.dry_run:
        print("dry-run：未执行。")
        return EXIT_OK
    if spends and not args.yes:
        print("会产生真实费用 / 配额消耗；确认后加 --yes 重跑（或 --dry-run 只看计划）。")
        return EXIT_NEED_YES
    return None


def _preflight_codex() -> None:
    if not shutil.which("codex"):
        raise SystemExit("codex CLI not found on PATH (needed for improver / judge sessions)")


# ── export-base ───────────────────────────────────────────────────────────────


def cmd_export_base(args: argparse.Namespace) -> int:
    from . import sites

    out = Path(args.out).resolve()
    paths = sites.export_base(out, sites.EDITABLE_PIDS)
    for p in paths:
        print(p.relative_to(out))
    print(f"{len(paths)} prompt files -> {out}")
    return EXIT_OK


# ── smoke ─────────────────────────────────────────────────────────────────────


def cmd_smoke(args: argparse.Namespace) -> int:
    from .smoke import format_report, run_smoke

    explicit = args.root is not None
    root = Path(args.root).resolve() if explicit else Path(tempfile.mkdtemp(prefix="zi-h2-smoke-"))
    if (root / "runs").exists():
        raise SystemExit(
            f"{root} already holds a run; pass a fresh --root (resume would skip work)"
        )
    try:
        report = run_smoke(
            root,
            task_id=args.task,
            k=args.k,
            modes=_modes(args.modes),
            chapters=args.chapters,
            library=not args.no_library,
        )
        print(
            json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_report(report)
        )
    finally:
        if not explicit and not args.keep:
            shutil.rmtree(root, ignore_errors=True)
            print(f"[smoke] removed {root} (use --keep or --root to inspect)")
    return EXIT_OK if report["ok"] else EXIT_FAIL


# ── optimize ──────────────────────────────────────────────────────────────────

OPTIMIZE_IDENTITY = "zi_optimize.json"


def _summary_path(ad, task_id: str, k: int, seed, tag: str) -> Path:
    from harness2.core import schedule

    ns = schedule.Namespace(ad.spec.name, ad.substrate.name, "agg", k, seed, tag)
    return ns.task_dir(Path(ad.spec.runs_root), task_id) / "summary.json"


def _identity_path(ad, task_id: str, k: int, seed, tag: str) -> Path:
    return _summary_path(ad, task_id, k, seed, tag).with_name(OPTIMIZE_IDENTITY)


def _read_identity(path: Path) -> dict | None:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _cached_tasks(ad, task_ids, *, k, modes, seed, tag, identity: dict) -> list[str]:
    """续跑时真会被 schedule._resume 跳过的任务：summary 完整、改进器身份一致，且每个模式
    选中的 rollout 通过 artifacts_intact（模式 / 章数 / 默认 prompt / 代码摘要都一致）。"""
    out = []
    for tid in task_ids:
        try:
            got = json.loads(_summary_path(ad, tid, k, seed, tag).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if _read_identity(_identity_path(ad, tid, k, seed, tag)) != identity:
            continue
        sels = got.get("selections") or {}
        if got.get("status") != "ok":
            continue
        if all(
            (sels.get(m) or {}).get("chosen_label")
            and (sels.get(m) or {}).get("chosen_run_dir")
            and ad.artifacts_intact(Path(sels[m]["chosen_run_dir"]))
            for m in modes
        ):
            out.append(tid)
    return out


def _retire_stale_summaries(ad, task_ids, *, k, seed, tag, identity: dict) -> list[str]:
    """改进器身份（模型 / 档位 / 章数）变了的任务：summary.json 改名留档，让 schedule 重跑。

    _resume 只看 rollout 身份，看不到改进器换了；不挪开就会直接沿用旧模型选出的 harness。
    base rollout 与身份未变的候选 rollout 仍按完成标记复用，不重复花钱。
    """
    import time

    moved = []
    for tid in task_ids:
        summary = _summary_path(ad, tid, k, seed, tag)
        ident = _identity_path(ad, tid, k, seed, tag)
        prev = _read_identity(ident)
        if summary.is_file() and prev != identity:
            summary.rename(
                summary.with_name(f"summary.stale-{time.strftime('%Y%m%d-%H%M%S')}.json")
            )
            moved.append(tid)
        ident.parent.mkdir(parents=True, exist_ok=True)
        ident.write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
    return moved


def cmd_optimize(args: argparse.Namespace) -> int:
    from harness2.core import library as library_store
    from harness2.core import schedule

    from .adapter import ZiAdapter
    from .proposer import EFFORT_ENV, CodexProposer, make_channel, model_id

    task_ids = resolve_tasks(args.tasks, args.domains)
    modes = _modes(args.modes)
    library = args.library == "on"
    if args.tag:
        schedule.validate_tag(args.tag)
    root = Path(args.root).resolve()
    channel = make_channel(args.model, effort=args.effort)
    ad = ZiAdapter(
        root=root, fake=False, chapters=args.chapters, channel=channel, timeout=args.rollout_timeout
    )
    plan = plan_optimize(
        len(task_ids), k=args.k, modes=modes, library=library, chapters=args.chapters
    )
    variant = "-".join(modes) + (f"-s{args.seed}" if args.seed is not None else "")
    lib_root = library_store.root_for(
        root / "library", benchmark="zi", k=args.k, variant=variant, tag=args.tag
    )
    # Proposer 缓存键不含模型 / 档位：按两者分目录，换模型不会命中旧回复
    effort = (os.environ.get(EFFORT_ENV) or "").strip() or channel.effort
    improver = f"{model_id(channel.model)}-{effort}"
    audit = root / "audit" / improver
    identity = {"improver": improver, "chapters": args.chapters}
    cached = _cached_tasks(
        ad, task_ids, k=args.k, modes=modes, seed=args.seed, tag=args.tag, identity=identity
    )

    by_dom: dict[str, list[str]] = {}
    for t in task_ids:
        by_dom.setdefault(ad.domain_of(t), []).append(t)
    print(
        f"optimize：{len(task_ids)} 任务 {dict(by_dom)}；k={args.k} modes={','.join(modes)} "
        f"library={'on' if library else 'off'} chapters={args.chapters}"
    )
    print(
        f"  runs: {ad.spec.runs_root}\n  library: {lib_root if library else '-'}\n  audit: {audit}"
    )
    print(
        f"  rollouts {plan['rollouts']}（每任务 {args.k} base + {3 * args.k * len(modes)}），"
        f"zi 章节 {plan['chapter_runs']}"
    )
    print(
        f"  改进器会话 {plan['sessions']}（编辑 {plan['edit_sessions']} / select "
        f"{plan['select_sessions']} / experience {plan['experience_sessions']}），codex "
        f"{channel.model} effort={channel.effort}；含重试最多 {plan['max_codex_calls']} 次 codex 调用"
        f"（ChatGPT 登录额度，无 USD 计费）"
    )
    print("\n".join(_usd_lines(plan["chapter_runs"])))
    if cached:
        print(f"  已完成、续跑时直接跳过（不再花费）：{cached}")
    stop = _need_yes(args, spends=True)
    if stop is not None:
        return stop
    _preflight_codex()

    stale = _retire_stale_summaries(
        ad, task_ids, k=args.k, seed=args.seed, tag=args.tag, identity=identity
    )
    if stale:
        print(f"  改进器身份变了（{improver}，chapters={args.chapters}），重跑：{stale}")
    prop = CodexProposer(channel, audit_dir=audit)
    runs_root = Path(ad.spec.runs_root)
    if library:
        out = schedule.run_sweep(
            args.k,
            adapter=ad,
            prop=prop,
            runs_root=runs_root,
            library_root=lib_root,
            modes=modes,
            seed=args.seed,
            tag=args.tag,
            only_domains=sorted(by_dom),
            only_tasks=task_ids,
            selector_prop=prop,
        )
        rows = [row for d in out.get("domains") or [] for row in d.get("tasks") or []]
    else:
        rows = []
        for tid in task_ids:
            r = schedule.run_task(
                tid,
                args.k,
                adapter=ad,
                prop=prop,
                runs_root=runs_root,
                modes=modes,
                seed=args.seed,
                tag=args.tag,
                selector_prop=prop,
            )
            rows.append({"task": tid, "status": r.status, "error": "; ".join(r.errors)})

    ok = True
    print("\n结果：")
    for row in rows:
        tid = row.get("task")
        ok &= row.get("status") in ("ok", "skipped")
        print(f"  {tid}: {row.get('status')}" + (f"  {row['error']}" if row.get("error") else ""))
        try:
            got = json.loads(
                _summary_path(ad, tid, args.k, args.seed, args.tag).read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
        for mode, sel in (got.get("selections") or {}).items():
            label = sel.get("chosen_label")
            if not label:
                continue
            ns = schedule.Namespace(
                ad.spec.name, ad.substrate.name, mode, args.k, args.seed, args.tag
            )
            hdir = ns.task_dir(runs_root, tid) / "harnesses" / label
            print(f"    [{mode}] selected {label}: {hdir}")
    print(f"codex tokens used (this process): {prop.tokens_used}")
    print(
        "下一步：adopt-preview --candidate <harness dir> 看 diff；eval-ab --candidate <dir> 做冻结 A/B。"
    )
    return EXIT_OK if ok else EXIT_FAIL


# ── eval-aa / eval-ab ─────────────────────────────────────────────────────────


def _candidate_tree(path: str) -> tuple[Path, dict[str, str], list[str]]:
    from harness2.core import tree as harness_tree

    from .adapter import tree_problems
    from .surface import ZI_SURFACE

    cand = Path(path).resolve()
    if not cand.is_dir():
        raise SystemExit(f"candidate harness dir not found: {cand}")
    rejected: list[str] = []
    tree = harness_tree.read_tree(ZI_SURFACE, cand, rejected=rejected)
    problems = [f"{rel}: not on zi's editable surface" for rel in sorted(rejected)]
    problems += tree_problems(tree)
    return cand, tree, problems


def eval_tasks_dir(task_set: str) -> Path:
    """auto：留出集有任务就用留出集（改进器看不到），否则退回优化集（样本内，A/B 不采纳）。"""
    if task_set == "train":
        return TASKS_DIR
    if task_set == "heldout" or any(HELDOUT_TASKS_DIR.glob("*.json")):
        return HELDOUT_TASKS_DIR
    return TASKS_DIR


def _eval_common(args: argparse.Namespace, kind: str) -> tuple[list[Path], dict[str, int]]:
    tasks_dir = eval_tasks_dir(args.task_set)
    task_ids = resolve_tasks(args.tasks, args.domains, tasks_dir)
    judge = not args.no_judge
    plan = plan_eval(
        len(task_ids),
        repeats=args.repeats,
        chapters=args.chapters,
        judge=judge,
        fake=args.fake,
        retries=args.judge_retries,
    )
    which = "留出集" if tasks_dir == HELDOUT_TASKS_DIR else "优化集（样本内）"
    print(
        f"{kind}：实验 {args.experiment}；{which} {len(task_ids)} 任务 {task_ids} × "
        f"{args.repeats} 次 × 2 arm = {plan['rollouts']} rollouts（chapters={args.chapters}"
        + ("，fake 罐头输出，零成本" if args.fake else "")
        + "）"
    )
    if not args.fake:
        print("\n".join(_usd_lines(plan["chapter_runs"])))
    if judge:
        print(
            f"  评委：最多 {plan['pairs']} 对 × 2 序 = {plan['judge_calls']} 次 codex "
            f"（{args.judge_model} / {args.judge_effort}，含重试最多 {plan['max_judge_calls']} 次；"
            f"内容哈希缓存命中不计）"
        )
    else:
        print("  评委：关闭（--no-judge）")
    return [tasks_dir / f"{t}.json" for t in task_ids], plan


def _judge_kw(args: argparse.Namespace) -> dict[str, Any]:
    return {"model": args.judge_model, "effort": args.judge_effort, "retries": args.judge_retries}


def _print_report(report: dict, exp_dir: Path) -> None:
    pw = report.get("pairwise") or {}
    print(
        f"配对 {report.get('n_pairs')}：胜 {pw.get('wins')} / 负 {pw.get('losses')} / 平 "
        f"{pw.get('ties')} / 失败 {pw.get('errors')}；逐章 sign p={pw.get('sign_p')}"
    )
    bt = pw.get("by_task") or {}
    if bt:
        print(
            f"任务级：胜 {bt.get('task_wins')} / 负 {bt.get('task_losses')} / 平 "
            f"{bt.get('task_ties')}；sign p={bt.get('sign_p')}"
        )
    if "adoption" in report:
        ad = report["adoption"]
        print(
            f"采纳：{'是' if ad.get('adopted') else '否'}"
            + (f"（{'；'.join(ad.get('reasons') or [])}）" if ad.get("reasons") else "")
        )
    if "judge_false_positive" in report:
        print(
            f"A/A 评委假阳性：{report['judge_false_positive']}；噪声带：{report.get('noise_band')}"
        )
    for w in report.get("warnings") or []:
        print(f"注意：{w}")
    print(f"报告：{exp_dir / 'report.md'}")


def cmd_eval_aa(args: argparse.Namespace) -> int:
    from . import evaluate as ev

    task_paths, _plan = _eval_common(args, "eval-aa")
    stop = _need_yes(args, spends=(not args.fake) or not args.no_judge)
    if stop is not None:
        return stop
    if not args.no_judge:
        _preflight_codex()
    root = Path(args.eval_root).resolve() if args.eval_root else ev.EVAL_ROOT
    report = ev.aa(
        args.experiment,
        tasks=task_paths,
        repeats=args.repeats,
        judge=not args.no_judge,
        run_concurrency=args.concurrency,
        judge_concurrency=args.judge_concurrency,
        timeout=args.rollout_timeout,
        force=args.force,
        chapters=args.chapters,
        fake=args.fake,
        eval_root=root,
        **(_judge_kw(args) if not args.no_judge else {}),
    )
    _print_report(report, root / args.experiment)
    return EXIT_OK


def cmd_eval_ab(args: argparse.Namespace) -> int:
    from . import evaluate as ev

    cand, tree, problems = _candidate_tree(args.candidate)
    if problems:
        print("候选 harness 不合法，拒绝评估：\n" + "\n".join(f"  - {p}" for p in problems))
        return EXIT_FAIL
    args.experiment = args.experiment or f"ab-{ev.tree_hash(cand)[:10]}"
    task_paths, _plan = _eval_common(args, "eval-ab")
    print(
        f"  候选：{cand}；A/A 参照：{args.aa_experiment or '无'}；min_decided={args.min_decided} "
        f"min_tasks={args.min_tasks} comparisons≥{args.comparisons}"
    )
    # harness 整棵采纳：改动文件的语言必须被所选任务覆盖，否则那部分改动根本测不到
    missing = uncovered_languages(tree, {runner.load_task(p)["domain"] for p in task_paths})
    if missing:
        print(
            "所选任务测不到候选的这些改动，拒绝评估（换 --tasks / --domains 或撤回改动）：\n"
            + "\n".join(f"  - {pid}: 需要 {','.join(need)} 任务" for pid, need in missing.items())
        )
        return EXIT_FAIL
    root = Path(args.eval_root).resolve() if args.eval_root else ev.EVAL_ROOT
    aa_report = root / (args.aa_experiment or "") / "report.json"
    if args.aa_experiment and not aa_report.is_file():
        print(f"  注意：{aa_report} 不存在，先跑 eval-aa（否则 require_aa 会直接判不采纳）")
    family = sorted(set(ev.ab_family(args.aa_experiment, root)) - {args.experiment})
    if family and not args.fake:
        print(
            f"  注意：已有 {len(family)} 个 A/B 参照同一 A/A（{family}），显著性阈值会按 "
            f"{len(family) + 1} 次比较做 Bonferroni 校正"
        )
    stop = _need_yes(args, spends=(not args.fake) or not args.no_judge)
    if stop is not None:
        return stop
    if not args.no_judge:
        _preflight_codex()
    report = ev.ab(
        args.experiment,
        cand,
        aa_experiment=args.aa_experiment,
        tasks=task_paths,
        repeats=args.repeats,
        judge=not args.no_judge,
        run_concurrency=args.concurrency,
        judge_concurrency=args.judge_concurrency,
        timeout=args.rollout_timeout,
        force=args.force,
        require_aa=not args.no_require_aa,
        min_decided=args.min_decided,
        min_tasks=args.min_tasks,
        comparisons=args.comparisons,
        allow_in_sample=args.allow_in_sample,
        chapters=args.chapters,
        fake=args.fake,
        eval_root=root,
        **(_judge_kw(args) if not args.no_judge else {}),
    )
    _print_report(report, root / args.experiment)
    return EXIT_OK


def uncovered_languages(tree: dict[str, str], task_domains: set[str]) -> dict[str, list[str]]:
    """候选改动的 pid -> 所选任务缺少的语言（与 evaluate.changed_pid_coverage 同一规则）。"""
    from . import evaluate as ev
    from . import sites

    out = {}
    for pid in sites.EDITABLE_PIDS:
        new = tree.get(sites.prompt_file(pid))
        if new is None or new == sites.base_value(pid):
            continue
        need = (
            {"zh", "en"}
            if pid in ev.SHARED_LANGUAGE_PIDS
            else {"en"}
            if sites.is_english_pid(pid)
            else {"zh"}
        )
        if not need <= task_domains:
            out[pid] = sorted(need - task_domains)
    return out


# ── adopt-preview ─────────────────────────────────────────────────────────────


def cmd_adopt_preview(args: argparse.Namespace) -> int:
    from . import sites

    cand, tree, problems = _candidate_tree(args.candidate)
    changed = 0
    for pid in sites.EDITABLE_PIDS:
        rel = sites.prompt_file(pid)
        new = tree.get(rel)
        old = sites.base_value(pid)
        if new is None or new == old:
            continue
        changed += 1
        module, attr = sites.PROMPT_SITES[pid]
        src = module.replace(".", "/") + ".py"
        print(f"=== {pid}  ({src} :: {attr}; {len(old)} -> {len(new)} chars)")
        for line in difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"live/{rel}",
            tofile=f"candidate/{rel}",
        ):
            if line.endswith("\n"):
                sys.stdout.write(line)
            else:  # 与 diff(1) 一致地标出无结尾换行
                sys.stdout.write(line + "\n\\ No newline at end of file\n")
    print(f"{changed} of {len(sites.EDITABLE_PIDS)} prompts differ from the live defaults ({cand})")
    if problems:
        print("candidate breaks the zi harness rules:\n" + "\n".join(f"  - {p}" for p in problems))
        return EXIT_FAIL
    return EXIT_OK


# ── argparse ──────────────────────────────────────────────────────────────────


def _add_spend_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--dry-run", action="store_true", help="print the plan and cost estimate only")
    p.add_argument("--yes", action="store_true", help="confirm real spending")


def _add_eval_flags(p: argparse.ArgumentParser) -> None:
    from .evaluate import JUDGE_EFFORT, JUDGE_MODEL, JUDGE_RETRIES

    p.add_argument(
        "--task-set",
        choices=("auto", "heldout", "train"),
        default="auto",
        help="heldout = tasks_heldout/ (never shown to the improver); train = the "
        "optimisation tasks (in-sample); auto = heldout when it has tasks",
    )
    p.add_argument("--tasks", default="all", help="all | zh | en | id1,id2")
    p.add_argument("--domains", default=None, help="zh,en filter")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--chapters", type=int, default=2)
    p.add_argument("--concurrency", type=int, default=2, help="parallel rollouts")
    p.add_argument("--judge-concurrency", type=int, default=3)
    p.add_argument("--judge-model", default=JUDGE_MODEL)
    p.add_argument("--judge-effort", default=JUDGE_EFFORT)
    p.add_argument("--judge-retries", type=int, default=JUDGE_RETRIES)
    p.add_argument("--no-judge", action="store_true", help="rollouts + deterministic metrics only")
    p.add_argument(
        "--fake", action="store_true", help="FakeProvider rollouts (plumbing check, never adopts)"
    )
    p.add_argument("--rollout-timeout", type=int, default=3600)
    p.add_argument(
        "--force", action="store_true", help="re-run existing rollouts of this experiment"
    )
    p.add_argument("--eval-root", default=None, help="default data/harness2/eval")
    _add_spend_flags(p)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tools.harness2_zi.run", description="Harness² prompt optimisation for zi (offline)."
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("export-base", help="write the live default prompts as a harness tree")
    s.add_argument("--out", default=str(DATA_DIR / "base_harness"))
    s.set_defaults(func=cmd_export_base)

    s = sub.add_parser("smoke", help="zero-cost end-to-end run through Harness² core")
    s.add_argument("--task", default="zh_xuanhuan")
    s.add_argument("--k", type=int, default=1)
    s.add_argument("--modes", default="agg")
    s.add_argument("--chapters", type=int, default=2)
    s.add_argument(
        "--root", default=None, help="work dir (default: a temp dir, removed afterwards)"
    )
    s.add_argument("--keep", action="store_true", help="keep the temp work dir")
    s.add_argument("--no-library", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_smoke)

    s = sub.add_parser("optimize", help="real Harness² run: codex improver + live zi rollouts")
    s.add_argument("--tasks", default="all", help="all | zh | en | id1,id2")
    s.add_argument("--domains", default=None, help="zh,en filter")
    s.add_argument("--k", type=int, default=1)
    s.add_argument("--modes", default="agg", help="agg,seq")
    s.add_argument("--library", choices=("on", "off"), default="on")
    s.add_argument("--chapters", type=int, default=2)
    s.add_argument("--seed", type=int, default=None)
    s.add_argument("--tag", default="")
    s.add_argument(
        "--model", default=None, help="codex model (default $ZI_H2_CODEX_MODEL or gpt-6-astra)"
    )
    s.add_argument("--effort", default="high", help="edit-session reasoning effort")
    s.add_argument("--root", default=str(DATA_DIR))
    s.add_argument("--rollout-timeout", type=int, default=3600)
    _add_spend_flags(s)
    s.set_defaults(func=cmd_optimize)

    s = sub.add_parser("eval-aa", help="A/A noise calibration of the frozen evaluator")
    s.add_argument("--experiment", default="aa")
    _add_eval_flags(s)
    s.set_defaults(func=cmd_eval_aa)

    s = sub.add_parser("eval-ab", help="frozen A/B: live defaults vs a candidate harness")
    s.add_argument("--candidate", required=True, help="harness dir with prompts/<pid>.md")
    s.add_argument("--experiment", default=None, help="default ab-<candidate tree hash>")
    s.add_argument("--aa-experiment", default="aa")
    s.add_argument("--no-require-aa", action="store_true")
    s.add_argument(
        "--min-decided", type=int, default=8, help="minimum decided chapter pairs before adoption"
    )
    s.add_argument(
        "--min-tasks",
        type=int,
        default=3,
        help="minimum number of tasks the candidate must win (net) before adoption",
    )
    s.add_argument(
        "--comparisons",
        type=int,
        default=1,
        help="Bonferroni factor floor; the effective factor is at least the number "
        "of real A/B experiments that reference the same A/A",
    )
    s.add_argument(
        "--allow-in-sample",
        action="store_true",
        help="let tasks the improver saw count towards adoption (overstates gains)",
    )
    _add_eval_flags(s)
    s.set_defaults(func=cmd_eval_ab)

    s = sub.add_parser("adopt-preview", help="diff a candidate harness against the live defaults")
    s.add_argument("--candidate", required=True)
    s.set_defaults(func=cmd_adopt_preview)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "k", 1) < 1:
        raise SystemExit("--k must be >= 1")
    if getattr(args, "chapters", 1) < 1:
        raise SystemExit("--chapters must be >= 1")
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
