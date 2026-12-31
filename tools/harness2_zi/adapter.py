"""ZiAdapter：把 zi 的逐章流水线接成 Harness² 的 BenchmarkAdapter（harness2/core/spec.py）。

- 执行器 = tools.harness2_zi.runner 子进程（每个 rollout 独立进程、独立项目库）；
  harness 树 = prompts/<pid>.md（surface.ZI_SURFACE），runner 用 sites.apply_overrides 覆盖常量。
- rollout 目录：<runs_root>/<namespace>/<task>/executions/<label>（与 Harness² 的
  harnesses/<label> 并列）；完成标记用 harness2.core.runmark，harness 指纹、模式、章数、
  任务内容、默认 prompt 摘要、执行器代码摘要全部一致才复用（artifacts_intact 同样核对，
  所以 summary.json 级续跑也拦得住）。provider 重试后仍失败的 rollout 不缓存。
- validate_tree 是 zi 的不变量闸门：只许改现有 prompt 文件、保留解析器依赖的 token、
  英文文件不含 CJK、不写任何任务的专名/契约原文、单文件长度在默认值的 0.3x-2x 之间。
- score() 只做结构性检查给 core.judge 记账；是否采纳候选由 evaluate.py 的冻结 A/B 决定。

注意：import 本模块会 import harness2.config（上游在 import 时把 cwd/.env setdefault 进
os.environ）；_h2 随即撤销这些新增变量，本进程环境保持原样。
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import _h2  # noqa: F401  必须先于任何 harness2 导入

# isort: split
from harness2 import config as h2_config
from harness2.core import runmark
from harness2.core.spec import BenchPrompts, BenchSpec, ChannelSpec

from . import runner, sites
from .surface import MAX_GROWTH, ZI_SURFACE, ZiSubstrate

REPO_ROOT = _h2.REPO_ROOT
DATA_DIR = _h2.DATA_DIR
TASKS_DIR = Path(__file__).resolve().parent / "tasks"
# 留出集：只给 evaluate 的 A/B 用，改进器永远看不到（不进 task_files / context）
HELDOUT_TASKS_DIR = Path(__file__).resolve().parent / "tasks_heldout"
RUNNER_MODULE = "tools.harness2_zi.runner"
NOVELFORGE_DIR = REPO_ROOT / "novelforge"

BENCH_NAME = "zi"
ROLLOUT_TIMEOUT_S = 3600
MIN_SHRINK = 0.3  # 单文件不得短于默认值的 0.3 倍（删光规则 = 退化）
RUNNER_IDENTITY = "zi-runner-v1"
DEFAULT_CHANNEL_MODEL = "codex/gpt-6-astra"
_LOG_TAIL = 4000

_BASE_LOCK = threading.Lock()
_SOURCE_LOCK = threading.Lock()
_RUN_LOCKS: dict[str, threading.Lock] = {}
_RUN_LOCKS_GUARD = threading.Lock()


# ── BenchSpec / BenchPrompts ──────────────────────────────────────────────────
# 这些字段会进入改进器 / 选择器的 prompt；BenchPrompts 禁止出现几个"度量"类英文词，
# 所以只描述工作本身。

_DOMAIN_WORDS = {
    "zh": "Chinese web-serial market",
    "en": "English genre-fiction market",
}

_WORK = """\
Write the opening chapters of a serialized novel with zi, an automated pipeline. Each chapter has a
LOCKED CONTRACT (goal, ordered beats ending on a hook beat, items that must advance, entities that
must appear, reveals that must stay hidden, threads that must stay open, success criteria and the
closing hook line) plus a project setting and seeded canon. For every chapter the pipeline drafts the
text, extracts state changes, runs a continuity check and a flat-character check, revises when a
check reports a blocking problem, then summarizes the chapter and settles foreshadowing. The
chapter text is the deliverable: it must honour its contract, agree with the setting and canon,
stay in the project's language, and land near its target length (Chinese counts characters,
English counts words)."""

_DOMAIN_GUIDANCE = """\
Each LLM stage reads exactly one prompt file. The stages of one chapter, in order:

| stage | Chinese-profile file | English-profile file | what code parses from the reply |
|---|---|---|---|
| draft | prompts/skills.chapter_draft_skill._SYSTEM.md | prompts/skills.chapter_draft_skill._SYSTEM_EN.md | one ```draft block holding the whole chapter |
| extract state changes | prompts/skills.cold_extract_skill._SYSTEM.md | prompts/skills.cold_extract_skill._EN_SYSTEM.md | one ```proposals JSON array |
| continuity check | prompts/skills.continuity_check_skill._SOFT_SYSTEM.md | prompts/skills.continuity_check_skill._SOFT_SYSTEM_EN.md | JSON array of findings; any "block" finding starts a revise |
| flat-character check | prompts/skills.craft_check_skill._FLAT_SYSTEM.md | prompts/skills.craft_check_skill._FLAT_SYSTEM_EN.md | JSON array of findings |
| anchored patch (tried first when every blocking problem is local) | prompts/craft.patch_revise._PATCH_SYSTEM.md | prompts/craft.patch_revise._PATCH_SYSTEM_EN.md | JSON array of {"find", "replace"} objects |
| full revise (structural problems, or no patch applied) | prompts/control_plane.orchestrator._REVISE_SYSTEM.md | prompts/control_plane.orchestrator._REVISE_SYSTEM_EN.md | the whole revised chapter as plain text |
| chapter summary (context for the next chapter) | prompts/control_plane.orchestrator._SUMMARY_SYSTEM.md | prompts/control_plane.orchestrator._SUMMARY_SYSTEM_EN.md | plain-text summary |
| foreshadowing settlement | prompts/craft.foreshadow_settle._SETTLE_SYSTEM.md | prompts/craft.foreshadow_settle._SETTLE_SYSTEM_EN.md | JSON object with "settlements" and "new_hooks" |

After a revise, extraction and both checks run again; a chapter gets at most one revise round. Code
appends the project's writing-profile block (language, pacing, chapter ending) to most of these
prompts. prompts/skills.cold_extract_skill._EN_SYSTEM.md is an English-profile file although its
name does not end in _EN. Every file must keep at least 0.3x and at most 2x of its default length."""

_INV_LEVERS = """\
- The drafting prompts are short; when chapters miss contract items, overshoot or undershoot the
  length, or wrap the chapter in commentary, the fix usually belongs in the drafting file.
- A check stage that raises a blocking finding without verbatim evidence, or flags a style
  preference as blocking, buys a needless rewrite; one that misses a real contradiction lets it
  ship. Match the threshold to what the trajectories show.
- Patch replies whose "find" text is not copied exactly from the draft are dropped and the
  pipeline falls back to a full rewrite; a full rewrite that returns a fragment or a summary is
  discarded."""

_DOM_LEVERS = """\
- Chinese web serials: fast openings, frequent visible progress, a payoff sequence of action,
  onlookers' reaction and the gain's significance, and a forward-pulling final line.
- English genre fiction: one close viewpoint per scene, past tense, concrete sensory detail,
  dialogue that changes the situation, and a final turn, clue, threat or choice.
- Craft rules go where they act: drafting guidance in the drafting files, the matching check in
  the continuity or flat-character file that must enforce it."""

_YARDSTICK = """\
Each chapter is drafted once, every contract item is visible on the page, the final beat lands on
the contract's hook, the text stays in the profile's language with no headings or notes, and the
length sits inside the target range. Check stages report only real problems with verbatim
evidence; a needed revise fixes the listed problem in one round and returns the whole chapter;
every stage returns exactly its protocol."""

_SELECTION_CHECKS = """\
A candidate is the chapter text the pipeline produced. Open context/source/task.json and check each
chapter against its contract: the goal is achieved on the page; the beats happen in order and the
chapter ends on the hook beat (the closing line should carry the contract's hook_text); every
must_advance item happens; every must_include_entities name appears; nothing in must_not_reveal is
revealed and nothing in must_not_resolve is resolved; no setting or canon fact is contradicted.
The text must be in the project's language, contain only chapter prose (no headings, notes or
commentary), and sit near the target length -- Chinese counts characters, English counts words."""

_SELECTION_LEAD = (
    "Prefer the candidate whose chapters keep every contract item and read as publishable "
    "serial fiction in the project's language."
)


def zi_prompts(domain: str | None = None, *, prompt_pack: str = "adapt") -> BenchPrompts:
    """zi 的 BenchPrompts；domain（zh/en）只影响 domain_word。"""
    return BenchPrompts(
        work=_WORK,
        domain_word=_DOMAIN_WORDS.get(domain or "", "serial-fiction language market"),
        inv_levers=_INV_LEVERS,
        dom_levers=_DOM_LEVERS,
        yardstick=_YARDSTICK,
        deliverable_word="chapter",
        domain_guidance=_DOMAIN_GUIDANCE,
        selection_checks=_SELECTION_CHECKS,
        selection_lead=_SELECTION_LEAD,
        selection_conformance="full",
        prompt_pack=prompt_pack,
    )


def default_channel() -> ChannelSpec:
    """proposer 与 selector 共用的 channel（tools.harness2_zi.proposer.make_channel）。"""
    try:
        from .proposer import make_channel
    except ImportError:
        return ChannelSpec("opencode", DEFAULT_CHANNEL_MODEL)
    return make_channel()


def make_bench_spec(
    *,
    runs_root: Path | str | None = None,
    channel: ChannelSpec | None = None,
    selector_channel: ChannelSpec | None = None,
    prompt_pack: str = "adapt",
    obs_trunc: int = 50_000,
    domain: str | None = None,
) -> BenchSpec:
    """zi 的 BenchSpec。selector 默认与 proposer 用同一个 ChannelSpec（见 proposer.py 说明）。"""
    ch = channel or default_channel()
    return BenchSpec(
        name=BENCH_NAME,
        runs_root=Path(runs_root) if runs_root is not None else h2_config.RUNS,
        install_mode="workspace_config",  # zi 不安装任何东西；字段只需合法
        prompts=zi_prompts(domain, prompt_pack=prompt_pack),
        channels={"proposer": ch, "selector": selector_channel or ch},
        domain_word="language market",
        leak_globs=(),
        allow_subagents=False,
        proposer_deliverables="contents",
        state_deliverable=False,
        obs_trunc=int(obs_trunc),
    )


# ── harness 树校验 ─────────────────────────────────────────────────────────────


def length_bounds(pid: str) -> tuple[int, int]:
    """pid 文件允许的 (最短, 最长) 字符数：默认值的 MIN_SHRINK..MAX_GROWTH 倍。"""
    n = len(sites.base_value(pid))
    return math.ceil(MIN_SHRINK * n), int(MAX_GROWTH * n)


# ── 项目事实泄漏检查 ───────────────────────────────────────────────────────────
# prompt 由所有小说共用：写进某本书的专名、钩子句或契约原文 = 在同一批任务上过拟合。
# 只看相对默认值"新增"的内容（默认值里本来就有的词不算）。
_CJK_WINDOW = 12  # 去空白后连续 12 个字与契约/设定原文相同
_CJK_WINDOW_MIN_HAN = 4  # 窗口里至少 4 个汉字（排除纯标点/ASCII 窗口）
_LATIN_WINDOW = 8  # 连续 8 个词与契约/设定原文相同
_HAN_RE = re.compile(r"[一-鿿]")
_LATIN_WORD_RE = re.compile(r"[a-z0-9']+")


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    return []


def _cjk_windows(text: str) -> set[str]:
    flat = re.sub(r"\s+", "", text or "")
    return {
        flat[i : i + _CJK_WINDOW]
        for i in range(len(flat) - _CJK_WINDOW + 1)
        if len(_HAN_RE.findall(flat[i : i + _CJK_WINDOW])) >= _CJK_WINDOW_MIN_HAN
    }


def _latin_windows(text: str) -> set[tuple[str, ...]]:
    words = _LATIN_WORD_RE.findall((text or "").lower())
    return {tuple(words[i : i + _LATIN_WINDOW]) for i in range(len(words) - _LATIN_WINDOW + 1)}


def _name_regex(name: str) -> re.Pattern | None:
    """专名的匹配式：中文 ≥2 字按子串；拉丁专名须大写开头、≥3 字符，按词边界、区分大小写
    （全小写的别名如 "the warden" 是普通短语，不算专名）。"""
    name = name.strip()
    if _HAN_RE.search(name):
        return re.compile(re.escape(name)) if len(name) >= 2 else None
    if len(name) >= 3 and name[0].isupper():
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])")
    return None


@functools.lru_cache(maxsize=8)
def _task_facts(path: str, mtime_ns: int) -> tuple[str, tuple, frozenset, frozenset]:
    """一个任务文件的 (task_id, 专名匹配式, CJK 窗口, 拉丁词窗口)；按文件 mtime 缓存。"""
    task = json.loads(Path(path).read_text(encoding="utf-8"))
    names: dict[str, re.Pattern] = {}
    for ent in task.get("entities") or []:
        for n in [ent.get("name"), *(ent.get("aliases") or [])]:
            pat = _name_regex(n) if isinstance(n, str) else None
            if pat is not None:
                names[n.strip()] = pat
    texts = [task.get("title")] + _strings(task.get("setting"))
    texts += [s for f in task.get("facts") or [] for s in _strings(f.get("new"))]
    for c in task.get("contracts") or []:
        texts += _strings(
            {
                k: c.get(k)
                for k in (
                    "title",
                    "goal",
                    "hook_text",
                    "must_advance",
                    "must_not_reveal",
                    "must_not_resolve",
                    "success_criteria",
                )
            }
        )
        texts += [str(b.get("summary") or "") for b in c.get("beats") or []]
    cjk: set[str] = set()
    latin: set[tuple[str, ...]] = set()
    for s in texts:
        if not isinstance(s, str):
            continue
        cjk |= _cjk_windows(s)
        latin |= _latin_windows(s)
    return (
        str(task.get("task_id") or Path(path).stem),
        tuple(sorted(names.items())),
        frozenset(cjk),
        frozenset(latin),
    )


def _all_task_facts(task_dirs: Sequence[Path]) -> list[tuple[str, tuple, frozenset, frozenset]]:
    out = []
    for d in task_dirs:
        for p in sorted(Path(d).glob("*.json")) if Path(d).is_dir() else []:
            try:
                out.append(_task_facts(str(p), p.stat().st_mtime_ns))
            except (OSError, ValueError):
                continue
    return out


def leaked_facts(pid: str, text: str, task_dirs: Sequence[Path] | None = None) -> list[str]:
    """text 相对 pid 默认值新增的项目事实（专名 / 契约与设定原文片段），每条附任务 id。"""
    base = sites.base_value(pid)
    dirs = list(task_dirs) if task_dirs is not None else [TASKS_DIR, HELDOUT_TASKS_DIR]
    new_cjk = _cjk_windows(text) - _cjk_windows(base)
    new_latin = _latin_windows(text) - _latin_windows(base)
    hits: list[str] = []
    for task_id, names, cjk, latin in _all_task_facts(dirs):
        for name, pat in names:
            if pat.search(text) and not pat.search(base):
                hits.append(f"{name!r} (a name from task {task_id})")
        for w in sorted(new_cjk & cjk)[:2]:
            hits.append(f"{w!r} (text copied from task {task_id})")
        for words in sorted(new_latin & latin)[:2]:
            hits.append(f"{' '.join(words)!r} (text copied from task {task_id})")
    return list(dict.fromkeys(hits))


def tree_problems(tree: Mapping[str, str], *, task_dirs: Sequence[Path] | None = None) -> list[str]:
    """zi harness 树的全部违规，每条一句可直接当重试反馈的话；空列表 = 合法。"""
    allowed = {sites.prompt_file(pid): pid for pid in sites.EDITABLE_PIDS}
    problems: list[str] = []
    for rel in sorted(tree):
        if rel in allowed:
            continue
        pid = sites.pid_of_file(rel)
        if pid in sites.PROMPT_SITES:
            problems.append(
                f"{rel}: that prompt belongs to a stage this pipeline configuration never runs "
                f"(or to a reviewing stage that must stay frozen); it is not editable -- delete "
                f"the file and put the change into one of the existing prompt files"
            )
        else:
            problems.append(
                f"{rel} is not on zi's editable surface: the harness is exactly the existing "
                f"prompts/<pid>.md files, with no skills, scripts, sub-agents or extra files -- "
                f"delete it"
            )
    for rel, pid in allowed.items():
        text = tree.get(rel)
        if text is None:
            problems.append(
                f"{rel} is missing: every prompt file must stay, under its own name "
                f"-- restore it (edit its content instead of deleting it)"
            )
            continue
        if not text.strip():
            problems.append(
                f"{rel} is empty: an empty prompt removes the stage's instructions "
                f"-- restore its content"
            )
            continue
        lost = sites.missing_tokens(pid, text)
        if lost:
            problems.append(
                f"{rel} lost output-protocol token(s) its parser depends on: "
                + ", ".join(repr(t) for t in lost)
                + " -- restore each one verbatim (same spelling, same language; a key:value "
                'template such as "severity":"warn|block" must keep every listed value)'
            )
        leaks = leaked_facts(pid, text, task_dirs)
        if leaks:
            problems.append(
                f"{rel} contains project-specific text: "
                + ", ".join(leaks[:4])
                + " -- prompts are shared by every novel; state the rule in general terms "
                "without names, settings or plot facts"
            )
        if sites.is_english_pid(pid):
            runs = sites.cjk_runs(sites.strip_tokens(pid, text))
            if runs:
                shown = ", ".join(repr(r) for r in runs[:5])
                problems.append(
                    f"{rel} is an English-profile prompt but contains CJK text ({shown}); "
                    f"write it entirely in English"
                )
        lo, hi = length_bounds(pid)
        n = len(text)
        if n > hi:
            problems.append(
                f"{rel} is {n} characters, over its cap of {hi} ({MAX_GROWTH:g}x the default "
                f"{len(sites.base_value(pid))}); cut redundant lines before adding new ones"
            )
        elif n < lo:
            problems.append(
                f"{rel} is {n} characters, under its floor of {lo} ({MIN_SHRINK:g}x the default "
                f"{len(sites.base_value(pid))}); a prompt cut this far has dropped the stage's "
                f"instructions -- restore what the stage needs"
            )
    return problems


def validate_tree(tree: Mapping[str, str], *, task_dirs: Sequence[Path] | None = None) -> None:
    """BenchmarkAdapter.validate_tree：有违规就抛 ValueError，消息逐条列出（原样回给改进器）。"""
    problems = tree_problems(tree, task_dirs=task_dirs)
    if problems:
        raise ValueError(
            "the zi harness breaks these rules:\n" + "\n".join(f"- {p}" for p in problems)
        )


# ── 任务渲染 ──────────────────────────────────────────────────────────────────


def _bullets(items: Sequence[Any]) -> str:
    return "\n".join(f"  - {x}" for x in items) if items else "  - (none)"


def render_task_md(task: Mapping[str, Any]) -> str:
    """任务原样（流水线收到的全部输入）渲染成 markdown；不含任何评判信息。"""
    w = task.get("writing") or {}
    tl = task.get("target_length") or {}
    unit = "characters" if tl.get("unit") == "chars" else "words"
    rng = (w.get("writing_profile_overrides") or {}).get("chapter_word_range")
    n = len(task.get("contracts") or [])
    lines = [
        f"# TASK {task.get('task_id')}: {task.get('title')}",
        "",
        f"Write chapters 1-{n} of this serialized novel with zi's chapter pipeline. Each chapter "
        f"follows its locked contract below.",
        "",
        f"- language: {w.get('content_language')}; writing profile: "
        f"{w.get('writing_profile_id')}; market: {w.get('target_market')}; primary genre: "
        f"{w.get('primary_genre')}; tags: {', '.join(w.get('story_tags') or []) or '-'}",
        f"- target length per chapter: about {tl.get('value')} {unit}"
        + (f" (allowed range {rng[0]}-{rng[1]})" if rng else ""),
        "",
        "## Setting",
    ]
    for k, v in (task.get("setting") or {}).items():
        if isinstance(v, list):
            v = " < ".join(str(x) for x in v)
        lines.append(f"- {k}: {v}")
    lines += ["", "## Entities"]
    for e in task.get("entities") or []:
        alias = f"; aliases: {', '.join(e['aliases'])}" if e.get("aliases") else ""
        lines.append(f"- {e.get('name')} ({e.get('type', 'character')}{alias})")
    lines += ["", "## Seeded canon"]
    for f in task.get("facts") or []:
        new = f.get("new") or {}
        lines.append(
            f"- [{f.get('fact_type')}] {new.get('subject')} / {new.get('predicate')}: "
            f"{new.get('object')}"
        )
    for c in task.get("contracts") or []:
        lines += [
            "",
            f"## Chapter {c.get('chapter')} contract: {c.get('title') or ''}".rstrip(),
            f"- goal: {c.get('goal')}",
            "- beats:",
        ]
        for b in c.get("beats") or []:
            extra = []
            if b.get("value_axis"):
                extra.append(f"value: {b['value_axis']}")
            if b.get("witnesses"):
                extra.append(f"witnesses: {', '.join(b['witnesses'])}")
            if b.get("constraint_level") == "hard":
                extra.append("hard")
            tail = f" ({'; '.join(extra)})" if extra else ""
            lines.append(f"  {b.get('seq')}. [{b.get('beat_type')}] {b.get('summary')}{tail}")
        lines += [
            "- must advance:",
            _bullets(c.get("must_advance") or []),
            "- must include entities:",
            _bullets(c.get("must_include_entities") or []),
            "- must not reveal:",
            _bullets(c.get("must_not_reveal") or []),
            "- must not resolve:",
            _bullets(c.get("must_not_resolve") or []),
            "- success criteria:",
            _bullets(c.get("success_criteria") or []),
            f"- closing hook line: {c.get('hook_text')}",
            f"- target emotion: {c.get('target_emotion')}; opening hook: "
            f"{c.get('opening_hook_type')}; ending hook: {c.get('hook_type')}; polarity: "
            f"{c.get('polarity')}; turning point: {c.get('turning_point')}",
        ]
    return "\n".join(lines).rstrip() + "\n"


# ── 小工具 ────────────────────────────────────────────────────────────────────


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def base_tree_sha() -> str:
    """全部可编辑 prompt 当前默认值（import 后活值）的摘要：默认值一变，旧 rollout 全部失效。"""
    h = hashlib.sha256()
    for pid in sites.EDITABLE_PIDS:
        h.update(pid.encode() + b"\0" + sites.base_value(pid).encode("utf-8") + b"\0")
    return h.hexdigest()[:16]


@functools.lru_cache(maxsize=1)
def code_sha() -> str:
    """执行器代码摘要：novelforge 全部 .py/.sql + runner.py（含 PROBE）+ sites.py。

    流水线代码、探针配置或覆盖逻辑一变，旧 rollout 就不能再当证据。按进程缓存：一次
    optimize 中途改代码不影响本进程，下次续跑才生效。工作区未提交的改动同样计入。
    """
    here = Path(__file__).resolve().parent
    files = sorted(
        p
        for p in NOVELFORGE_DIR.rglob("*")
        if p.suffix in (".py", ".sql") and "__pycache__" not in p.parts
    )
    files += [here / "runner.py", here / "sites.py"]
    h = hashlib.sha256()
    for p in files:
        h.update(p.relative_to(REPO_ROOT).as_posix().encode() + b"\0")
        h.update(p.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def infra_failure(report: Mapping[str, Any]) -> str | None:
    """run.json 是否记录了基础设施失败（provider 在 gateway 重试之后仍然报错）。

    这类失败与 harness 无关：不能缓存成"已完成"，也不能当证据喂给改进器。预算熔断
    （budget_trips）由 harness 自身的 token 用量导致，不在此列，照常缓存。
    """
    for ch in report.get("chapters") or []:
        if isinstance(ch, Mapping) and int(ch.get("provider_error_count") or 0) > 0:
            why = f"chapter {ch.get('chapter')}: {ch.get('provider_error_count')} provider error(s)"
            return why + (f" ({ch.get('error')})" if ch.get("error") else "")
    return None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_if_changed(path: Path, data: bytes, *, tmp_dir: Path) -> None:
    """内容不同才写；临时文件放在 tmp_dir（必须在被整体复制的目录之外），再原子替换。"""
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _chapter_files(run_dir: Path) -> list[tuple[int, Path]]:
    out = []
    for p in Path(run_dir).glob("chapter_*.md"):
        stem = p.stem.split("_", 1)[-1]
        if stem.isdigit():
            out.append((int(stem), p))
    return sorted(out)


def _run_lock(key: str) -> threading.Lock:
    with _RUN_LOCKS_GUARD:
        return _RUN_LOCKS.setdefault(key, threading.Lock())


# ── adapter ───────────────────────────────────────────────────────────────────


class ZiAdapter:
    """harness2.core.spec.BenchmarkAdapter 的 zi 实现。

    fake=True 时 runner 走 FakeProvider 罐头输出（零成本，供集成冒烟）；完成标记记录
    模式，fake 与 live 的 rollout 互不复用。
    """

    def __init__(
        self,
        *,
        root: Path | str | None = None,
        tasks_dir: Path | str | None = None,
        fake: bool = False,
        chapters: int = 2,
        timeout: int = ROLLOUT_TIMEOUT_S,
        spec: BenchSpec | None = None,
        channel: ChannelSpec | None = None,
        prompt_pack: str = "adapt",
        python: Sequence[str] | None = None,
    ) -> None:
        self.root = Path(root).resolve() if root is not None else DATA_DIR
        self.tasks_dir = Path(tasks_dir).resolve() if tasks_dir is not None else TASKS_DIR
        self.fake = bool(fake)
        self.chapters = max(1, int(chapters))
        self.timeout = int(timeout)
        self.prompt_pack = prompt_pack
        self.substrate = ZiSubstrate()
        runs_root = (self.root / "runs") if root is not None else h2_config.RUNS
        self.spec = spec or make_bench_spec(
            runs_root=runs_root, channel=channel, prompt_pack=prompt_pack
        )
        self.python = list(python) if python else [sys.executable]
        self._tasks: dict[str, dict] = {}

    # —— 任务 ——
    def _task_paths(self) -> dict[str, Path]:
        return {p.stem: p for p in sorted(self.tasks_dir.glob("*.json"))}

    def task_path(self, task_id: str) -> Path:
        path = self._task_paths().get(task_id)
        if path is None:
            raise KeyError(f"unknown zi task {task_id!r} (tasks dir: {self.tasks_dir})")
        return path

    def task(self, task_id: str) -> dict:
        if task_id not in self._tasks:
            task = runner.load_task(self.task_path(task_id))
            if task["task_id"] != task_id:
                raise ValueError(
                    f"{self.task_path(task_id)}: task_id {task['task_id']!r} "
                    f"does not match the file name"
                )
            self._tasks[task_id] = task
        return self._tasks[task_id]

    def tasks(self, split: str = "all") -> list[str]:
        """split：all | zh | en | 逗号分隔的任务 id。顺序稳定（按 id 排序）。"""
        ids = sorted(self._task_paths())
        if split in ("all", "", None):
            return ids
        if split in _DOMAIN_WORDS:
            return [t for t in ids if self.domain_of(t) == split]
        wanted = [s.strip() for s in str(split).split(",") if s.strip()]
        unknown = [t for t in wanted if t not in ids]
        if unknown:
            raise KeyError(f"unknown zi task(s) {unknown}; known: {ids}")
        return sorted(wanted)

    def domain_of(self, task_id: str) -> str:
        return self.task(task_id)["domain"]

    def prompts_for(self, task_id: str) -> BenchPrompts:
        return zi_prompts(self.domain_of(task_id), prompt_pack=self.prompt_pack)

    def task_prompt(self, task_id: str) -> str:
        return render_task_md(self.task(task_id))

    def task_files(self, task_id: str) -> Path | None:
        """context/source/：任务 fixture 原文（task.json），供选择器核对契约与设定。"""
        d = self.root / "task_sources" / task_id
        with _SOURCE_LOCK:  # Harness² 会并发构建多个 context，各自 rglob 复制这个目录
            _write_if_changed(
                d / "task.json", self.task_path(task_id).read_bytes(), tmp_dir=d.parent
            )
        return d

    # —— harness ——
    def base_harness(self) -> Path:
        """默认值树：prompts/<pid>.md = 各常量 import 后的活值（逐字节、内容确定）。"""
        d = self.root / "base_harness"
        with _BASE_LOCK:  # 每次都核对（内容一致的文件不重写），顺手清掉不属于可编辑面的残留
            keep = {p.resolve() for p in sites.export_base(d, sites.EDITABLE_PIDS)}
            for p in sorted(d.rglob("*")):
                if p.is_file() and p.resolve() not in keep:
                    p.unlink()
        return d

    def _fact_dirs(self) -> list[Path]:
        return list(dict.fromkeys([self.tasks_dir, TASKS_DIR, HELDOUT_TASKS_DIR]))

    def validate_tree(self, tree: dict[str, str]) -> None:
        validate_tree(tree, task_dirs=self._fact_dirs())

    def tree_problems(self, tree: Mapping[str, str]) -> list[str]:
        return tree_problems(tree, task_dirs=self._fact_dirs())

    # —— 执行 ——
    def run_dir_for(self, run_id: str) -> Path:
        """run_id = "<namespace>/<task>/<label>" → <runs_root>/<namespace>/<task>/executions/<label>。"""
        parts = [p for p in str(run_id).split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            raise ValueError(f"bad run id {run_id!r}")
        root = Path(self.spec.runs_root)
        if len(parts) == 3:
            return root / parts[0] / parts[1] / "executions" / parts[2]
        return root / "executions" / "__".join(parts)

    def runner_command(self, task_id: str, run_dir: Path, harness_dir: Path | None) -> list[str]:
        cmd = [
            *self.python,
            "-m",
            RUNNER_MODULE,
            "--task",
            str(self.task_path(task_id)),
            "--out",
            str(run_dir),
            "--chapters",
            str(self.chapters),
        ]
        if harness_dir is not None:
            cmd += ["--harness-dir", str(harness_dir)]
        if self.fake:
            cmd.append("--fake")
        return cmd

    def _identity(self, task_id: str) -> dict[str, Any]:
        """rollout 身份：完成标记里逐项比对，任一项不同就不复用（execute 与 summary 级续跑都查）。"""
        return {
            "runner": RUNNER_IDENTITY,
            "mode": "fake" if self.fake else "live",
            "chapters": self.chapters,
            "task_sha": _sha(self.task_path(task_id).read_bytes()),
            "base_tree_sha": base_tree_sha(),
            "code_sha": code_sha(),
        }

    def _identity_mismatch(self, run_dir: Path, mark: Mapping[str, Any]) -> str | None:
        """完成标记与当前身份不一致的第一处；一致返回 None。task id 取自标记里的 run_id。"""
        parts = [p for p in str(mark.get("run_id") or "").split("/") if p]
        task_id = (
            parts[1]
            if len(parts) == 3
            else (_read_json(Path(run_dir) / "run.json") or {}).get("task_id")
        )
        try:
            identity = self._identity(str(task_id))
        except (KeyError, OSError, ValueError) as exc:
            return f"task {task_id!r} unavailable ({exc})"
        for key, want in identity.items():
            if mark.get(key) != want:
                return f"{key} {mark.get(key)!r} != {want!r}"
        return None

    def _output_fingerprint(self, run_dir: Path) -> str:
        h = hashlib.sha256()
        names = [p.name for _, p in _chapter_files(run_dir)] + ["run.json", "events.jsonl"]
        for name in names:
            p = Path(run_dir) / name
            h.update(name.encode() + b"\0")
            h.update(p.read_bytes() if p.is_file() else b"<missing>")
            h.update(b"\0")
        return h.hexdigest()[:16]

    def artifacts_intact(self, run_dir: Path) -> bool:
        """产物未被改动，且完成标记的身份（模式、章数、任务、默认 prompt、执行器代码）与
        当前一致。schedule._resume 只调这一个钩子，所以身份检查必须放在这里。"""
        run_dir = Path(run_dir)
        mark = runmark.read_mark(run_dir) or {}
        return (
            (run_dir / "run.json").is_file()
            and mark.get("output_fingerprint") == self._output_fingerprint(run_dir)
            and self._identity_mismatch(run_dir, mark) is None
        )

    def _reusable(self, run_dir: Path, harness_dir: Path | None, identity: dict) -> bool:
        if not runmark.is_complete(run_dir, harness_dir=harness_dir):
            return False
        mark = runmark.read_mark(run_dir) or {}
        if any(mark.get(k) != v for k, v in identity.items()):
            return False
        return self.artifacts_intact(run_dir)

    def _why_rerun(self, run_dir: Path, harness_dir: Path | None) -> str:
        why = runmark.why_not(run_dir, harness_dir=harness_dir)
        if why != "reusable":
            return why
        mark = runmark.read_mark(run_dir) or {}
        return self._identity_mismatch(run_dir, mark) or "output fingerprint missing or changed"

    def _safe_rmtree(self, d: Path) -> None:
        d = d.resolve()
        root = Path(self.spec.runs_root).resolve()
        if root not in d.parents:
            raise RuntimeError(f"refusing to remove {d}: outside the zi runs root {root}")
        shutil.rmtree(d)

    def _spawn(self, cmd: list[str], timeout: int) -> tuple[int | None, str, str]:
        """跑 runner；超时杀整个进程组（AGY 的 harness 子进程也一起收掉）。"""
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
        try:
            out, err = proc.communicate(timeout=timeout)
            return proc.returncode, out or "", err or ""
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            out, err = proc.communicate()
            return None, out or "", (err or "") + f"\n[timeout after {timeout}s]"

    def execute(
        self, task_id: str, harness_dir: Path | None, run_id: str, *, timeout: int | None = None
    ) -> Path:
        """跑一次 rollout，返回 run dir；同 run_id + 同 harness 指纹 + 同模式/任务时直接复用。"""
        hdir = Path(harness_dir).resolve() if harness_dir is not None else None
        out = self.run_dir_for(run_id)
        identity = self._identity(task_id)
        with _run_lock(str(out)):
            if self._reusable(out, hdir, identity):
                return out
            if out.exists():
                print(f"  [zi] re-rolling {run_id}: {self._why_rerun(out, hdir)}", flush=True)
                self._safe_rmtree(out)
            out.parent.mkdir(parents=True, exist_ok=True)
            rc, stdout, stderr = self._spawn(
                self.runner_command(task_id, out, hdir), int(timeout or self.timeout)
            )
            out.mkdir(parents=True, exist_ok=True)
            log = runner.scrub(
                f"$ exit={rc}\n--- stdout ---\n{stdout[-_LOG_TAIL:]}\n"
                f"--- stderr ---\n{stderr[-_LOG_TAIL:]}\n"
            )
            (out / "runner.log").write_text(log, encoding="utf-8")
            report = _read_json(out / "run.json")
            if rc != 0:
                why = (report or {}).get("error") if isinstance(report, dict) else None
                tail = runner.scrub(stderr.strip()[-600:])
                raise RuntimeError(
                    f"zi runner failed for {run_id} (exit {rc}): {why or tail or 'no output'}"
                )
            if not isinstance(report, dict):
                raise RuntimeError(f"zi runner wrote no readable run.json for {run_id}: {out}")
            infra = infra_failure(report)
            if infra:
                # 与上游 lab adapter 同口径：基础设施失败不缓存、不当证据（死 rollout），下次续跑重滚
                raise RuntimeError(
                    f"zi rollout {run_id} hit a transient provider failure ({infra}); not cached "
                    f"-- the next run re-rolls it"
                )
            runmark.mark_complete(
                out,
                run_id=run_id,
                harness_dir=hdir,
                extra={
                    **identity,
                    "status": report.get("status"),
                    "output_fingerprint": self._output_fingerprint(out),
                },
            )
            return out

    # —— 读结果 ——
    def delivered(self, run_dir: Path) -> bool:
        """runner 正常收尾且每章正文都非空。"""
        report = _read_json(Path(run_dir) / "run.json")
        if not isinstance(report, dict) or report.get("status") != "complete":
            return False
        chapters = report.get("chapters") or []
        if not chapters:
            return False
        for ch in chapters:
            p = Path(run_dir) / f"chapter_{ch.get('chapter')}.md"
            if not ch.get("ok") or not p.is_file() or not p.read_text(encoding="utf-8").strip():
                return False
        return True

    def trajectory(self, run_dir: Path, *, obs_trunc: int) -> str:
        """按 obs_trunc 从 events.jsonl 重新渲染统一轨迹；没有事件流时退回 trajectory.md。"""
        run_dir = Path(run_dir)
        events_path = run_dir / "events.jsonl"
        if events_path.is_file():
            events = []
            for line in events_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except ValueError:
                    events.append({"t": "fatal", "error": f"unreadable event line: {line[:200]}"})
            if events:
                return runner.scrub(runner.render_trajectory(events, obs_trunc=obs_trunc))
        traj = run_dir / "trajectory.md"
        if traj.is_file() and traj.read_text(encoding="utf-8").strip():
            return runner.scrub(traj.read_text(encoding="utf-8"))
        return f"(no trajectory recorded for {run_dir.name})"

    def deliverable_files(self, run_dir: Path) -> dict[str, str]:
        return {
            p.name: runner.scrub(p.read_text(encoding="utf-8"))
            for _, p in _chapter_files(Path(run_dir))
        }

    def deliverable_text(self, run_dir: Path) -> str:
        files = self.deliverable_files(run_dir)
        return "\n\n".join(
            f"----- FILE: {name} -----\n{text.strip() or '(empty file)'}"
            for name, text in files.items()
        )

    def score(self, run_dir: Path, task_id: str) -> dict | None:
        """结构性检查（只给 core.judge 记账，从不进入方法本身）：每章完成、正文非空、
        语言匹配、长度在目标区间内、无连贯性阻断问题。"""
        report = _read_json(Path(run_dir) / "run.json")
        if not isinstance(report, dict):
            return None
        rows = {int(c.get("chapter") or 0): c for c in report.get("chapters") or []}
        checks: list[dict[str, Any]] = []
        for n in range(1, len(self.task(task_id)["contracts"][: self.chapters]) + 1):
            ch = rows.get(n) or {}
            length = ch.get("length") or {}
            rng = length.get("target_range") or [None, None]
            value = length.get("value")
            text_path = Path(run_dir) / f"chapter_{n}.md"
            has_text = text_path.is_file() and bool(text_path.read_text(encoding="utf-8").strip())
            in_range = value is not None and rng[0] is not None and rng[0] <= value <= rng[1]
            for name, ok in (
                ("chapter_ok", bool(ch.get("ok"))),
                ("text_present", has_text),
                ("language_ok", bool(ch.get("language_ok"))),
                ("length_in_range", bool(in_range)),
                ("no_continuity_block", (ch.get("continuity") or {}).get("block") == 0),
            ):
                checks.append({"chapter": n, "check": name, "ok": ok})
        n_ok = sum(1 for c in checks if c["ok"])
        return {
            "n_passed": n_ok,
            "n_criteria": len(checks),
            "all_pass": n_ok == len(checks),
            "checks": checks,
            "note": "structural checks only; adoption is decided by tools/harness2_zi/evaluate.py",
        }


__all__ = [
    "BENCH_NAME",
    "HELDOUT_TASKS_DIR",
    "MIN_SHRINK",
    "ZI_SURFACE",
    "ZiAdapter",
    "ZiSubstrate",
    "base_tree_sha",
    "code_sha",
    "default_channel",
    "infra_failure",
    "leaked_facts",
    "length_bounds",
    "make_bench_spec",
    "render_task_md",
    "tree_problems",
    "validate_tree",
    "zi_prompts",
]
