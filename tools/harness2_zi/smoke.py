"""零成本端到端冒烟：Harness² core（schedule.run_domain / run_task）+ ZiAdapter(fake)
+ 脚本化改进器，全程不发任何模型请求。

ScriptedProposer 仿上游 demo.py 的 DemoProposer，但继承 CodexProposer、只换掉
``_opencode``：上游 Proposer.call 的 context 复制、内容寻址缓存、harvest
``context/harness`` 与审计都照常执行，channel 相等判定（schedule._selector_for）也与
真实 optimize 一致。每个编辑会话在 context/harness 里追加一行合法文字；select 返回
```choice 块；experience 返回 <edits> + <experience>。

验收：summary.json 状态 ok；每个模式选中一个 final，其 harness 通过 validate_tree 且
不同于 base；台账 R=4k、P=3k；选中 rollout 的 run.json 记录的 changed_pids 等于
harness 实际改动的文件；开启 library 时产出 EXPERIENCE.md 与 INDEX.md。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

from . import _h2  # noqa: F401  必须先于任何 harness2 导入

# isort: split
from harness2.core import ledger as h2_ledger
from harness2.core import library as library_store
from harness2.core import schedule
from harness2.core import tree as harness_tree

from . import sites
from .adapter import ZiAdapter
from .proposer import CodexProposer, make_channel, session_kind
from .surface import ZI_SURFACE

DEFAULT_TASK = "zh_xuanhuan"

# label 前缀 → 追加的行（pid → 文本）。inv 改起草、dom 改摘要；合成会话（agg/c）取并集。
_INV_EDITS = {
    "skills.chapter_draft_skill._SYSTEM": "章末最后一句落在本章契约的收尾钩子上。",
    "skills.chapter_draft_skill._SYSTEM_EN": "End the chapter on the contract's closing hook line.",
}
_DOM_EDITS = {
    "control_plane.orchestrator._SUMMARY_SYSTEM": "保留本章新埋下、尚未解决的伏笔。",
    "control_plane.orchestrator._SUMMARY_SYSTEM_EN": "Keep every planted clue that is still unresolved.",
}

_LOCAL = threading.local()


def edits_for(label: str) -> dict[str, str]:
    """编辑会话 label（inv1.a1 / dom1.a1 / agg1.a1 / c1.a1）对应的追加内容。"""
    head = label.split(".", 1)[0]
    if head.startswith("inv"):
        return dict(_INV_EDITS)
    if head.startswith("dom"):
        return dict(_DOM_EDITS)
    return {**_INV_EDITS, **_DOM_EDITS}


def _append_line(path: Path, line: str) -> bool:
    text = path.read_text(encoding="utf-8")
    if line in text:
        return False
    sep = "" if text.endswith("\n") else "\n"
    path.write_text(f"{text}{sep}{line}\n", encoding="utf-8")
    return True


class ScriptedProposer(CodexProposer):
    """确定性改进器（无模型调用）。labels 记录本实例实际执行过的会话 label。"""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.labels: list[str] = []

    def call(self, mission, context_dir, label, **kwargs):
        # _opencode 拿不到 label：同线程里经 thread-local 传过去
        _LOCAL.label = label
        try:
            return super().call(mission, context_dir, label, **kwargs)
        finally:
            _LOCAL.label = ""

    def _opencode(self, cwd: Path, mission: str, system: str, wall: int):
        label = getattr(_LOCAL, "label", "") or "edit"
        with self._lock:
            self.labels.append(label)
        ctx = Path(cwd) / "context"
        kind = session_kind(cwd)
        if kind == "select":
            return _select_reply(ctx), 0.0, None
        if kind == "experience":
            return _experience_reply(ctx, label), 0.0, None
        harness = ctx / "harness"
        if not harness.is_dir():
            return "", 0.0, "context/harness is missing"
        changed = []
        for pid, line in edits_for(label).items():
            path = harness / sites.prompt_file(pid)
            if path.is_file() and _append_line(path, line):
                changed.append(sites.prompt_file(pid))
        note = ", ".join(changed) or "no change (lines already present)"
        return (
            f"<notes>scripted {label}: appended one instruction line to {note}</notes>",
            0.0,
            None,
        )


def _select_reply(ctx: Path) -> str:
    ids = sorted(p.stem for p in (ctx / "candidates").glob("*.md"))
    if not ids:
        return ""
    return (
        f"<why>scripted selection: candidate {ids[0]} delivered every chapter</why>\n"
        f"```choice\n{ids[0]}\n```"
    )


def _experience_reply(ctx: Path, label: str) -> str:
    cur = harness_tree.read_tree(ZI_SURFACE, ctx / "harness")
    base = harness_tree.read_tree(ZI_SURFACE, ctx / "base_harness")
    changed = sorted(rel for rel in cur if cur.get(rel) != base.get(rel))
    if not changed:
        return "NO_ENTRY"
    rows = "\n".join(
        f"component: {rel}\ncandidates: {label.split('.', 1)[-1]}\n"
        f"change: appended one instruction line\n"
        f"observed: scripted smoke run, no model behaviour to compare\n"
        f"verdict: no observed effect"
        for rel in changed
    )
    return (
        f"<edits>\n{rows}\n</edits>\n\n<experience>\n"
        "cue: When a drafting or summary stage drops a contract item\n"
        "lesson: State the missing rule as one line in that stage's own prompt file.\n"
        f"evidence: scripted smoke -- {', '.join(changed)} differ from base_harness by one line.\n"
        "confidence: low (scripted smoke, no model output observed)\n</experience>"
    )


def _check(problems: list[str], cond: bool, msg: str) -> bool:
    if not cond:
        problems.append(msg)
    return cond


def run_smoke(
    root: Path | str,
    *,
    task_id: str = DEFAULT_TASK,
    k: int = 1,
    modes: Sequence[str] = ("agg",),
    chapters: int = 2,
    library: bool = True,
    log: Callable[[str], None] = print,
) -> dict:
    """在 root 下跑一次零成本的完整 Harness² 流程并核对产物，返回报告（report["ok"]）。"""
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    modes = tuple(schedule.mode_token(m) for m in modes)
    channel = make_channel()
    prop = ScriptedProposer(channel, audit_dir=root / "audit")
    ad = ZiAdapter(root=root, fake=True, chapters=chapters, channel=channel)
    runs_root = Path(ad.spec.runs_root)
    domain = ad.domain_of(task_id)
    library_root = root / "library"

    log(
        f"[smoke] task={task_id} domain={domain} k={k} modes={','.join(modes)} "
        f"chapters={chapters} library={'on' if library else 'off'} root={root}"
    )
    if library:
        out = schedule.run_domain(
            domain,
            [task_id],
            k,
            adapter=ad,
            prop=prop,
            runs_root=runs_root,
            library_root=library_root,
            modes=modes,
            selector_prop=prop,
        )
        status = (out["tasks"][0] if out["tasks"] else {}).get("status", "missing")
    else:
        res = schedule.run_task(
            task_id, k, adapter=ad, prop=prop, runs_root=runs_root, modes=modes, selector_prop=prop
        )
        status = res.status

    problems: list[str] = []
    base_ns = schedule.Namespace(ad.spec.name, ad.substrate.name, "agg", k)
    summary_path = base_ns.task_dir(runs_root, task_id) / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    _check(problems, status == "ok", f"task status {status!r} (want 'ok'): {summary.get('errors')}")
    base_tree = harness_tree.read_tree(ZI_SURFACE, ad.base_harness())

    report: dict = {
        "task": task_id,
        "domain": domain,
        "k": k,
        "modes": {},
        "root": str(root),
        "summary": str(summary_path),
        "labels": sorted(set(prop.labels)),
    }
    for mode in modes:
        n = schedule.Namespace(ad.spec.name, ad.substrate.name, mode, k)
        work = n.task_dir(runs_root, task_id)
        rec = (summary.get("modes") or {}).get(mode) or {}
        sel = (summary.get("selections") or {}).get(mode) or {}
        ledger = rec.get("ledger") or {}
        stages = rec.get("stages") or []
        label = str(sel.get("chosen_label") or "")
        hdir = work / "harnesses" / label if label else None
        info: dict = {
            "chosen_label": label,
            "harness_dir": str(hdir) if hdir else None,
            "stages": [s.get("label") for s in stages],
            "fell_back": rec.get("fell_back") or [],
            "ledger": {
                key: ledger.get(key)
                for key in ("R", "expected_R", "P", "expected_P", "rollouts", "sessions")
            },
        }
        report["modes"][mode] = info
        _check(problems, bool(rec.get("ok")), f"{mode}: mode record not ok: {rec.get('errors')}")
        _check(
            problems,
            bool(sel.get("ok")) and bool(label),
            f"{mode}: no selection ({sel.get('error')})",
        )
        _check(
            problems,
            not info["fell_back"],
            f"{mode}: stages fell back {info['fell_back']}: "
            + "; ".join(str(s.get("error")) for s in stages if s.get("fell_back")),
        )
        _check(
            problems,
            ledger.get("R") == h2_ledger.expected_rollouts(k)
            and ledger.get("P") == h2_ledger.expected_sessions(k),
            f"{mode}: ledger R={ledger.get('R')} P={ledger.get('P')} "
            f"(want {h2_ledger.expected_rollouts(k)}/{h2_ledger.expected_sessions(k)})",
        )
        if hdir is None or not _check(
            problems,
            harness_tree.is_tree(ZI_SURFACE, hdir),
            f"{mode}: selected harness missing at {hdir}",
        ):
            continue
        tree = harness_tree.read_tree(ZI_SURFACE, hdir)
        tree_errs = ad.tree_problems(tree)
        _check(problems, not tree_errs, f"{mode}: selected harness invalid: {tree_errs}")
        changed = sorted(
            pid
            for rel in tree
            if tree[rel] != base_tree.get(rel) and (pid := sites.pid_of_file(rel)) is not None
        )
        info["changed_pids"] = changed
        _check(problems, bool(changed), f"{mode}: selected harness equals base")
        run_dir = Path(sel.get("chosen_run_dir") or "")
        run = (
            json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            if (run_dir / "run.json").is_file()
            else {}
        )
        applied = sorted((run.get("harness") or {}).get("changed_pids") or [])
        info["run_dir"] = str(run_dir)
        info["rollout_changed_pids"] = applied
        _check(
            problems,
            applied == changed,
            f"{mode}: rollout applied {applied}, harness changed {changed}",
        )
        _check(problems, ad.delivered(run_dir), f"{mode}: selected rollout delivered nothing")
        if library:
            ldir = library_store.Library(
                root=library_root / mode, domain=domain, surface=ZI_SURFACE
            )
            exp = ldir.entry_dir(task_id) / "EXPERIENCE.md"
            info["experience"] = str(exp)
            info["library_index"] = str(ldir.index)
            _check(
                problems,
                exp.is_file() and "Transferable lesson" in exp.read_text(encoding="utf-8"),
                f"{mode}: EXPERIENCE.md missing or has no lesson ({exp})",
            )
            _check(problems, ldir.index.is_file(), f"{mode}: library INDEX.md missing")
            _check(
                problems,
                harness_tree.read_tree(ZI_SURFACE, ldir.entry_dir(task_id) / "harness") == tree,
                f"{mode}: library entry harness differs from the selected harness",
            )
            _check(
                problems,
                any(lbl.startswith("experience.") for lbl in prop.labels),
                f"{mode}: no experience session ran",
            )
        if k > 1:
            _check(
                problems,
                any(lbl.startswith("select.") for lbl in prop.labels),
                f"{mode}: no select session ran at k={k}",
            )

    report["problems"] = problems
    report["ok"] = not problems
    return report


def format_report(report: dict) -> str:
    """冒烟报告的人读版。"""
    lines = [
        f"[smoke] {'PASS' if report['ok'] else 'FAIL'}  task={report['task']} "
        f"domain={report['domain']} k={report['k']}",
        f"  sessions run: {', '.join(report['labels']) or '(none)'}",
        f"  summary: {report['summary']}",
    ]
    for mode, info in report["modes"].items():
        led = info.get("ledger") or {}
        lines += [
            f"  [{mode}] stages={info['stages']} selected={info['chosen_label'] or '-'}",
            f"    ledger R={led.get('R')}/{led.get('expected_R')} P={led.get('P')}/"
            f"{led.get('expected_P')} rollouts={led.get('rollouts')} sessions={led.get('sessions')}",
            f"    selected harness: {info.get('harness_dir')}",
            f"    changed pids: {info.get('changed_pids')}",
            f"    rollout applied: {info.get('rollout_changed_pids')}",
        ]
        if info.get("experience"):
            lines.append(f"    EXPERIENCE.md: {info['experience']}")
    for p in report["problems"]:
        lines.append(f"  PROBLEM: {p}")
    return "\n".join(lines)


__all__ = ["DEFAULT_TASK", "ScriptedProposer", "edits_for", "format_report", "run_smoke"]
