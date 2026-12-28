"""单次 rollout 执行器：独立子进程里用 zi 流水线按锁定契约写 1-N 章，产出 Harness² 证据。

    uv run python -m tools.harness2_zi.runner --task <task.json> --out <run_dir> \
        [--harness-dir <dir>] [--chapters 2] [--fake]

产出（run_dir 下）：
    chapter_<n>.md   终稿正文
    events.jsonl     结构化事件流（adapter 按 obs_trunc 重新渲染轨迹）
    trajectory.md    统一轨迹语法渲染：[ASSISTANT] 阶段事件 / [ACTION] llm 调用 /
                     [OBSERVATION] 模型输出、findings、DoD / [OBSERVATION ERROR] 异常
    run.json         每章信号（长度、语言、block/warn、DoD、token/USD/耗时…）+ harness 指纹
    zi_data/         本次 rollout 的独立项目库（NOVELFORGE_DATA）

模块顶层只用标准库：adapter 会 import 本模块的渲染函数，不能因此提前 import novelforge
（deps.py 在 import 时固定 NOVELFORGE_DATA）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = REPO_ROOT / ".env"

EXIT_OK = 0
EXIT_FATAL = 2

# Harness² 拒收含评分器结论标记的证据（core/context.py GRADER_VERDICT_MARKERS）；
# run_dir 里任何文本都不得出现这些子串，写盘前统一替换。
FORBIDDEN_MARKERS: tuple[str, ...] = (
    "test_pass_rate",
    "pass_rate",
    "passed_count",
    "deterministic_eval_",
)
_MARKER_SUBS = tuple((m, m.replace("_", "-")) for m in FORBIDDEN_MARKERS)
_SECRET_NAME_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)", re.I)

# 探针配置：控制成本、去掉评估性质与噪声大的阶段，只保留章节主链路
PROBE: dict[str, Any] = {
    "n_candidates": 1,
    "quality_enabled": False,
    "enable_l2": False,
    "enable_l3": False,
    "enable_vector": False,
    "dedup_llm_arbiter": False,
    "max_revise_loops": 1,
    "midpoint_boost": False,
    "max_tokens_per_chapter": 150_000,
    "max_usd_per_chapter": 0.5,
    "governance_mode": "auto_promote",
    "interaction_mode": "autonomous",
}
# fake 模式的 tier→model：沿用真实 AGY 档位名，让 USD 估算与真实运行同口径
FAKE_MODELS = {
    "fast": "gemini-3.8-flash@low",
    "mid": "gemini-3.8-flash@medium",
    "strong": "gemini-3.8-flash@high",
}

# 检查类阶段（输出 JSON 数组、解析失败时 fail-open 当"无问题"）：runner 用 zi 自己的
# extract_llm_json 复核每次回复，解析不出就记 check_unparseable
CHECK_PIDS = frozenset(
    {
        "skills.continuity_check_skill._SOFT_SYSTEM",
        "skills.continuity_check_skill._SOFT_SYSTEM_EN",
        "skills.craft_check_skill._FLAT_SYSTEM",
        "skills.craft_check_skill._FLAT_SYSTEM_EN",
    }
)

_TRUNC_FMT = "…(+{n} chars — render truncation)"  # 与 Harness² substrate 渲染器同款
_DEDUP_MIN_LINE = 40  # 证据去重：≥ 此长度且出现过的行折叠为"同上"


# ── 小工具 ────────────────────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _secret_values() -> list[str]:
    return sorted(
        {v for k, v in os.environ.items() if _SECRET_NAME_RE.search(k) and len(v or "") >= 8},
        key=len,
        reverse=True,
    )


def scrub(text: str, secrets: list[str] | None = None) -> str:
    """去掉评分器结论标记与密钥值（写入 run_dir 的一切文本都过这一道）。"""
    out = str(text)
    for value in secrets if secrets is not None else _secret_values():
        if value in out:
            out = out.replace(value, "***")
    for old, new in _MARKER_SUBS:
        out = out.replace(old, new)
    return out


def _clip(text: Any, n: int) -> str:
    s = "" if text is None else str(text)
    s = s.replace("\x00", "")
    if n <= 0 or len(s) <= n:
        return s
    return s[:n] + _TRUNC_FMT.format(n=len(s) - n)


def _compact(obj: Any, limit: int = 1500) -> str:
    try:
        s = json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":"))
    except Exception:
        s = str(obj)
    return _clip(s, limit)


def load_dotenv(path: Path = ENV_FILE) -> None:
    """KEY=VALUE → os.environ.setdefault（zi 自身从不读 .env；值绝不打印）。"""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not key or not all(c.isalnum() or c == "_" for c in key):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, value)


# ── 任务 ──────────────────────────────────────────────────────────────────────

_TASK_KEYS = (
    "task_id",
    "domain",
    "title",
    "writing",
    "target_length",
    "setting",
    "entities",
    "facts",
    "contracts",
)
# schema.sql entities.entity_type 的 CHECK 约束
_ENTITY_TYPES = frozenset({"character", "location", "item", "faction", "concept"})
# 种子 canon 走 /seed 同一路径能直接落库的事实类型（event 需 story_time_start，
# power_system 需已注册境界，都不适合做种子）
_SEED_FACT_TYPES = frozenset(
    {
        "character_trait",
        "relationship",
        "item",
        "knowledge",
        "world_rule",
        "location",
        "style",
    }
)


def load_task(path: Path | str) -> dict:
    """读并做结构校验（不 import novelforge；语义校验在 build_project 里由 zi 完成）。"""
    task = json.loads(Path(path).read_text(encoding="utf-8"))
    missing = [k for k in _TASK_KEYS if k not in task]
    if missing:
        raise ValueError(f"task {path}: missing keys {missing}")
    if task["domain"] not in ("zh", "en"):
        raise ValueError(f"task {path}: domain must be 'zh' or 'en'")
    chapters = [int(c.get("chapter", 0)) for c in task["contracts"]]
    if not chapters or chapters != list(range(1, len(chapters) + 1)):
        raise ValueError(f"task {path}: contracts must cover chapters 1..N, got {chapters}")
    unit = task["target_length"].get("unit")
    if unit not in ("chars", "words"):
        raise ValueError(f"task {path}: target_length.unit must be chars|words")
    if (unit == "words") != (task["domain"] == "en"):
        raise ValueError(f"task {path}: zh counts chars, en counts words")
    names = {e.get("name") for e in task["entities"]}
    problems = [
        f"entity {e.get('name')!r} type {e.get('type')!r}"
        for e in task["entities"]
        if e.get("type", "character") not in _ENTITY_TYPES
    ]
    problems += [
        f"fact_type {f.get('fact_type')!r}"
        for f in task["facts"]
        if f.get("fact_type") not in _SEED_FACT_TYPES
    ]
    for c in task["contracts"]:
        beats = c.get("beats") or []
        if not beats or beats[-1].get("beat_type") != "hook":
            problems.append(f"chapter {c.get('chapter')} must end with a hook beat")
        refs = list(c.get("must_include_entities") or [])
        refs += [w for b in beats for w in (b.get("witnesses") or [])]
        problems += [
            f"chapter {c.get('chapter')} names unknown entity {n!r}" for n in refs if n not in names
        ]
    if problems:
        raise ValueError(f"task {path}: " + "; ".join(problems))
    return task


def _characters(task: dict) -> list[str]:
    names = [e["name"] for e in task["entities"] if e.get("type") == "character"]
    return names or [e["name"] for e in task["entities"]][:1] or ["X"]


# ── 事件记录 ──────────────────────────────────────────────────────────────────


class Recorder:
    """按时间序收集事件，增量写 events.jsonl（崩溃也留得下证据）。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.events: list[dict] = []
        self._lock = threading.Lock()
        self._secrets = _secret_values()
        self._prefixes: dict[str, str] = {}
        self._suffixes: dict[str, str] = {}
        self._seen_lines: set[str] = set()
        self.call_no = 0
        self.chapter: int | None = None
        self.counters: dict[str, Any] = {}
        self.reset_counters()
        path.write_text("", encoding="utf-8")

    def reset_counters(self) -> None:
        # provider_errors：gateway 重试之后仍逃出 gw.generate 的异常（真正的失败）；
        # provider_retries：单次 provider 调用失败（含随后重试成功的 429/503），仅供参考；
        # budget_trips：预算熔断次数（熔断后各阶段 fail-open）；
        # check_unparseable：检查类阶段输出解析不出 JSON 数组的次数（同样 fail-open）
        self.counters = {
            "llm_calls": 0,
            "provider_errors": 0,
            "provider_retries": 0,
            "budget_trips": 0,
            "check_unparseable": 0,
            "sites": {},
        }

    def add(self, event: dict) -> dict:
        with self._lock:
            event = {"chapter": self.chapter, **event}
            line = scrub(json.dumps(event, ensure_ascii=False, default=str), self._secrets)
            event = json.loads(line)
            self.events.append(event)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            return event

    def next_call(self) -> int:
        with self._lock:
            self.call_no += 1
            return self.call_no

    # 证据压缩：稳定前缀只完整出现一次；出现过的长行折叠为"（同上，N 字）"
    def abbreviate_user(self, text: str, prefix_chars: int) -> str:
        parts: list[str] = []
        rest = text
        if prefix_chars and prefix_chars > 0:
            prefix, rest = text[:prefix_chars], text[prefix_chars:]
            key = hashlib.sha1(prefix.encode("utf-8")).hexdigest()
            label = self._prefixes.get(key)
            if label:
                parts.append(f"（同上：稳定前缀 {label}，{len(prefix)} 字）")
            else:
                label = f"S{len(self._prefixes) + 1}"
                self._prefixes[key] = label
                parts.append(
                    f"〔稳定前缀 {label}，{len(prefix)} 字，首次出现，之后只写编号〕\n{prefix}"
                )
                self.remember(prefix)
        parts.append(self._dedup_lines(rest))
        return "".join(p for p in parts if p)

    def describe_suffix(self, suffix: str) -> str:
        if not suffix.strip():
            return ""
        key = hashlib.sha1(suffix.encode("utf-8")).hexdigest()
        label = self._suffixes.get(key)
        if label:
            return f" + 追加块 {label}（同上，{len(suffix)} 字）"
        label = f"P{len(self._suffixes) + 1}"
        self._suffixes[key] = label
        return f" + 追加块 {label}（{len(suffix)} 字，首次出现）：\n{suffix.strip()}"

    def remember(self, text: str) -> None:
        for line in str(text).split("\n"):
            if len(line.strip()) >= _DEDUP_MIN_LINE:
                self._seen_lines.add(line)

    def _dedup_lines(self, text: str) -> str:
        out: list[str] = []
        run_n = run_chars = 0

        def flush() -> None:
            nonlocal run_n, run_chars
            if run_n:
                out.append(f"（同上，{run_n} 行 {run_chars} 字）")
            run_n = run_chars = 0

        for line in text.split("\n"):
            if len(line.strip()) >= _DEDUP_MIN_LINE and line in self._seen_lines:
                run_n += 1
                run_chars += len(line)
                continue
            if run_n and not line.strip():
                continue
            flush()
            out.append(line)
        flush()
        self.remember(text)
        return "\n".join(out)


def _detail_jsonable(detail: Any) -> Any:
    try:
        json.dumps(detail, ensure_ascii=False, default=str)
        return json.loads(json.dumps(detail, ensure_ascii=False, default=str))
    except Exception:
        return str(detail)


# ── 轨迹渲染（adapter 复用）───────────────────────────────────────────────────


def render_trajectory(events: list[dict], *, obs_trunc: int = 50_000) -> str:
    """events → Harness² 统一轨迹语法；obs_trunc 只截单条观测，事件一条不丢。"""
    lines: list[str] = []
    for ev in events:
        t = ev.get("t")
        if t == "run_start":
            lines += [
                f"# zi chapter-pipeline rollout · task={ev.get('task_id')} · "
                f"domain={ev.get('domain')} · mode={ev.get('mode')}",
                f"[ASSISTANT] run start: harness={ev.get('harness_fingerprint')} "
                f"changed_prompt_files={ev.get('changed_files') or []} probe={_compact(ev.get('probe'))}",
                "说明：每次 LLM 调用标出所用 prompt 文件（file=prompts/<pid>.md）；user 消息里"
                "已出现过的稳定前缀和长行折叠为“（同上，N 字）”。",
            ]
        elif t == "chapter_start":
            lines += [
                "",
                f"## Chapter {ev.get('chapter')}",
                f"[ASSISTANT] chapter {ev.get('chapter')} start · chapter_goal "
                f"(sources={ev.get('goal_sources')}):\n{_clip(ev.get('goal'), obs_trunc)}",
            ]
        elif t == "stage":
            lines.append(
                f"[ASSISTANT] stage={ev.get('stage')} status={ev.get('status')} "
                f"{_compact(ev.get('detail'), 2000)}"
            )
        elif t == "llm":
            lines.append(
                f"[ACTION] llm site={ev.get('pid') or 'unmatched'} file={ev.get('file')} "
                f"tier={ev.get('tier')} model={ev.get('model')} "
                f"max_tokens={ev.get('max_tokens')} call=#{ev.get('call')}"
            )
            lines.append(f"system: {_clip(ev.get('system_desc'), obs_trunc)}")
            lines.append(f"user（{ev.get('user_chars')} 字）：\n{_clip(ev.get('user'), obs_trunc)}")
            if ev.get("error"):
                lines.append(
                    f"[OBSERVATION ERROR] {_clip(ev.get('error'), obs_trunc)} "
                    f"(latency={ev.get('latency_s')}s)"
                )
            else:
                usage = ev.get("usage") or {}
                lines.append(
                    f"[OBSERVATION] stop={ev.get('stop')} tokens_in={usage.get('input')} "
                    f"tokens_out={usage.get('output')} cache_read={usage.get('cache_read')} "
                    f"latency={ev.get('latency_s')}s\n{_clip(ev.get('output'), obs_trunc)}"
                )
        elif t == "guard":
            lines.append(
                f"[OBSERVATION ERROR] budget guard refused an llm call "
                f"(tier={ev.get('tier')}): {_clip(ev.get('error'), 1000)}"
            )
        elif t == "gave_up":
            lines.append(
                f"[OBSERVATION ERROR] llm call failed after the gateway's retries "
                f"(tier={ev.get('tier')}): {_clip(ev.get('error'), 1000)}"
            )
        elif t == "skill":
            dod = "; ".join(
                f"{d.get('name')}={'PASS' if d.get('ok') else 'FAIL'}"
                + (f"（{d.get('detail')}）" if d.get("detail") else "")
                for d in ev.get("dod") or []
            )
            head = f"[OBSERVATION] skill={ev.get('skill')} ok={ev.get('ok')}"
            if dod:
                head += f" DoD: {dod}"
            if ev.get("error"):
                head += f" error={ev.get('error')}"
            body = _render_findings(ev.get("findings"))
            lines.append(_clip(head + (("\n" + body) if body else ""), obs_trunc))
        elif t == "chapter_end":
            s = ev.get("summary") or {}
            length = s.get("length") or {}
            lines.append(
                f"[OBSERVATION] chapter {ev.get('chapter')} result: ok={s.get('ok')} "
                f"length={length.get('value')}/{length.get('target')} {length.get('unit')} "
                f"(range {length.get('target_range')}) language_ok={s.get('language_ok')} "
                f"continuity={s.get('continuity')} craft={s.get('craft')} plan={s.get('plan')} "
                f"revise_rounds={s.get('revise_rounds')} "
                f"revise_stopped_early={s.get('revise_stopped_early')} "
                f"full_rewrite_skipped={s.get('full_rewrite_skipped')} "
                f"state_degraded={s.get('state_degraded')} tokens={s.get('tokens')} "
                f"usd={s.get('usd')} wall_s={s.get('wall_s')} "
                f"provider_errors={s.get('provider_error_count')} "
                f"budget_trips={s.get('budget_trips')} "
                f"unparseable_check_replies={s.get('check_unparseable')}"
                + (f" error={s.get('error')}" if s.get("error") else "")
            )
            body = _render_findings(ev.get("issues"), title="final issues")
            if body:
                lines.append(_clip(body, obs_trunc))
        elif t == "fatal":
            lines.append(f"[OBSERVATION ERROR] fatal: {_clip(ev.get('error'), obs_trunc)}")
        elif t == "run_end":
            lines.append(f"[ASSISTANT] run end: status={ev.get('status')}")
    rendered = "\n".join(lines).strip()
    return rendered or "(no trajectory events)"


def _render_findings(items: Any, *, title: str = "findings") -> str:
    if not items:
        return ""
    rows = [f"{title} ({len(items)}):"]
    for f in items:
        if not isinstance(f, dict):
            rows.append(f"  - {f}")
            continue
        sev = f.get("severity") or "?"
        cat = f.get("category") or f.get("code") or f.get("check") or "?"
        src = f.get("source") or ""
        scope = f.get("repair_scope") or ""
        issue = f.get("issue") or f.get("message") or f.get("detail") or ""
        ev = f.get("evidence")
        if isinstance(ev, list):
            ev = "; ".join(str(e.get("text") if isinstance(e, dict) else e) for e in ev)
        line = f"  - {sev} {cat} [{src}{'/' + scope if scope else ''}] {issue}"
        if ev:
            line += f" 「{_clip(ev, 300)}」"
        if f.get("fix"):
            line += f" fix: {f.get('fix')}"
        rows.append(line)
    return "\n".join(rows)


# ── fake 模式：按站点给出阶段合理的罐头输出 ─────────────────────────────────────

# 每章插入一句与前文矛盾的句子，让 fake 软检查报 block：
# 第 1 章 local → 走锚点补丁（_PATCH_SYSTEM），第 2 章 structural → 走全文修订（_REVISE_SYSTEM）。
_FLAW = {
    "zh": {
        "local": "{a}掏出那枚早在上一幕就已遗失的铜钥匙，随手打开了门。",
        "structural": "{a}忽然想起这一切早在三年前就已发生过，眼前的每个人都只是他记忆里的影子。",
    },
    "en": {
        "local": "{a} pulled out the brass key that had been lost an hour earlier and opened the door with it.",
        "structural": "{a} suddenly realized that every event of the day had already happened three years ago, and everyone present was only a memory.",
    },
}
_ZH_FILLER = (
    "{a}没有立刻开口，只是把眼前的一切默默记在心里。",
    "风从廊下穿过，{b}的声音压得很低，却句句清楚。",
    "{a}知道，这一步一旦迈出去，就再也没有回头的余地。",
    "{b}看了{a}一眼，眼神里有担忧，也有一丝说不清的期待。",
    "四周的嘈杂渐渐远去，{a}只听得见自己的心跳。",
    "{a}把前因后果又在心里过了一遍，越想越觉得哪里不对劲。",
    "{b}抬手示意众人安静，紧绷的局面这才缓了下来。",
    "这一夜格外漫长，{a}几次想要放弃，又几次咬牙撑了下来。",
    "{a}握紧了拳，指节因为用力而微微发白。",
    "远处传来一阵脚步声，{b}下意识地挡在了{a}身前。",
)
_EN_FILLER = (
    "{a} did not answer at once, filing every detail away for later.",
    "The wind slid through the corridor, and {b} kept every word low but clear.",
    "{a} knew that once this step was taken there would be no way back.",
    "{b} glanced at {a}, worry and a stubborn kind of hope mixed together.",
    "The noise around them faded until {a} could hear nothing but a racing heartbeat.",
    "{a} ran through the chain of events again, and the more it was examined the less it made sense.",
    "{b} raised a hand for quiet, and the tension in the room finally eased.",
    "The night stretched on, and twice {a} almost gave up before pushing forward again.",
    "{a} closed a fist so tightly that the knuckles turned white.",
    "Footsteps echoed somewhere ahead, and {b} moved to stand beside {a} without a word.",
)


def _units(text: str, lang: str) -> int:
    return len(text.split()) if lang == "en" else len(re.sub(r"\s", "", text))


def fake_draft(task: dict, chapter: int) -> str:
    """一章罐头正文：覆盖节拍/必须推进项/必须出场实体，章末落在契约钩子上，长度达标。"""
    lang = task["domain"]
    contract = task["contracts"][chapter - 1]
    names = _characters(task)
    a = names[0]
    others = names[1:] or names
    target = int(task["target_length"]["value"])
    filler = _EN_FILLER if lang == "en" else _ZH_FILLER
    k = 0

    def fill(n: int) -> str:
        nonlocal k
        out = []
        for _ in range(n):
            out.append(filler[k % len(filler)].format(a=a, b=others[k % len(others)]))
            k += 1
        return (" " if lang == "en" else "").join(out)

    sep = " " if lang == "en" else ""
    paragraphs: list[str] = []
    for i, beat in enumerate(contract.get("beats") or []):
        if beat.get("beat_type") == "hook":
            continue
        summary = str(beat.get("summary") or "").rstrip("。.")
        paragraphs.append(sep.join([summary + ("." if lang == "en" else "。"), fill(3)]))
        if i == 0 and chapter in (1, 2):
            flaw = _FLAW[lang]["local" if chapter == 1 else "structural"].format(a=a)
            paragraphs.append(sep.join([fill(1), flaw, fill(1)]))
    for item in contract.get("must_advance") or []:
        item = str(item).rstrip("。.")
        paragraphs.append(sep.join([item + ("." if lang == "en" else "。"), fill(2)]))
    for ent in contract.get("must_include_entities") or []:
        line = (
            f"Everything about {ent} suddenly felt close and real."
            if lang == "en"
            else f"关于{ent}的一切，在这一刻都变得具体起来。"
        )
        paragraphs.append(sep.join([line, fill(2)]))
    hook = str(contract.get("hook_text") or "").strip()
    while _units("\n\n".join(paragraphs) + hook, lang) < target:
        paragraphs.append(fill(4))
    paragraphs.append(sep.join([fill(1), hook]))
    return "\n\n".join(paragraphs)


def _draft_from_user(user: str, markers: tuple[str, ...]) -> str:
    for marker in markers:
        idx = user.rfind(marker)
        if idx >= 0:
            return user[idx + len(marker) :].strip()
    return ""


def fake_reply(pid: str | None, user: str, task: dict) -> str:
    """站点 → 罐头输出。只依赖 system 来源与 user 内容，确定性。"""
    lang = task["domain"]
    a = _characters(task)[0]
    flaws = {kind: tpl.format(a=a) for kind, tpl in _FLAW[lang].items()}
    attr = (pid or "").rsplit(".", 1)[-1]
    module = (pid or "").rsplit(".", 1)[0]
    if module == "skills.chapter_draft_skill":
        m = re.search(r"## 本章任务\n第 (\d+) 章|## Chapter Task\nChapter (\d+)", user)
        chapter = int(next(g for g in m.groups() if g)) if m else 1
        chapter = max(1, min(chapter, len(task["contracts"])))
        return f"```draft\n{fake_draft(task, chapter)}\n```"
    if module == "skills.cold_extract_skill":
        return "```proposals\n[]\n```"
    if module == "skills.continuity_check_skill":
        out = []
        for kind, sentence in flaws.items():
            if sentence in user:
                out.append(
                    {
                        "category": "2.1-memory_conflict" if lang == "en" else "2.1-记忆矛盾",
                        "severity": "block",
                        "issue": (
                            "The character uses or recalls something the earlier text rules out."
                            if lang == "en"
                            else "人物使用或回忆了前文已排除的事物。"
                        ),
                        "evidence": sentence,
                        "fix": (
                            "Remove the contradictory sentence."
                            if lang == "en"
                            else "删去这句矛盾的描写。"
                        ),
                        "repair_scope": kind,
                    }
                )
        return json.dumps(out, ensure_ascii=False)
    if module == "craft.patch_revise":
        draft = _draft_from_user(user, ("草稿全文：\n", "Full draft:\n"))
        patches = [{"find": s, "replace": ""} for s in flaws.values() if s in draft]
        return json.dumps(patches, ensure_ascii=False)
    if module == "control_plane.orchestrator" and attr.startswith(("_REVISE", "_POLISH")):
        draft = _draft_from_user(user, ("当前草稿：\n", "Current draft:\n"))
        for sentence in flaws.values():
            draft = draft.replace(sentence, "")
        return draft
    if module == "control_plane.orchestrator":
        return (
            f"In this chapter, {a} faces the chapter's central pressure, makes a costly "
            f"choice, and ends on an unresolved question."
            if lang == "en"
            else f"本章中，{a}直面核心冲突，做出代价不小的选择，章末留下新的悬念。"
        )
    if module == "craft.foreshadow_settle":
        return json.dumps({"settlements": [], "new_hooks": []})
    if attr in ("_JUDGE_SYSTEM", "_ENGLISH_JUDGE_SYSTEM"):
        return json.dumps({"winner": 0, "scores": [7.0], "reason": "ok"})
    if attr.startswith("_SCORE_SYSTEM"):
        return json.dumps(
            {
                "score": 7.0,
                "dimensions": {"hook": 7.0, "pacing": 7.0, "character": 7.0, "prose": 7.0},
                "reason": "ok",
            }
        )
    if module == "dedup.dedup_engine":
        return json.dumps({"action": "store", "reason": "independent"})
    if module == "skills.planner_skill":
        beats = task["contracts"][0].get("beats") or []
        return json.dumps(
            [{k: b.get(k) for k in ("beat_type", "summary", "value_axis")} for b in beats],
            ensure_ascii=False,
        )
    if module == "memory.l2_aggregate":
        return "A short scene summary." if lang == "en" else "场景摘要。"
    return "[]"


# ── 主流程 ────────────────────────────────────────────────────────────────────


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="tools.harness2_zi.runner", description=__doc__.splitlines()[0]
    )
    p.add_argument("--task", required=True, help="task JSON (tools/harness2_zi/tasks/*.json)")
    p.add_argument("--out", required=True, help="run directory (created)")
    p.add_argument("--harness-dir", default=None, help="harness tree with prompts/<pid>.md")
    p.add_argument("--chapters", type=int, default=2)
    p.add_argument("--fake", action="store_true", help="FakeProvider canned outputs, zero cost")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    run_dir = Path(args.out).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    # deps.py 在 import 时固定数据根：必须先于任何 novelforge import
    os.environ["NOVELFORGE_DATA"] = str(run_dir / "zi_data")
    if args.fake:
        # fake 绝不碰真实 provider：清掉凭据与 provider 选择
        for key in list(os.environ):
            if _SECRET_NAME_RE.search(key):
                os.environ.pop(key, None)
        os.environ["NOVELFORGE_PROVIDER"] = "fake"
    else:
        load_dotenv(ENV_FILE)

    recorder = Recorder(run_dir / "events.jsonl")
    report: dict[str, Any] = {
        "task_id": None,
        "domain": None,
        "mode": "fake" if args.fake else "live",
        "status": "fatal",
        "started_at": _now(),
        "chapters": [],
    }
    try:
        task = load_task(args.task)
        report.update(task_id=task["task_id"], domain=task["domain"], title=task["title"])
        chapters = max(1, min(int(args.chapters), len(task["contracts"])))
        report["status"] = _run(task, run_dir, args, chapters, recorder, report)
        code = EXIT_OK
    except Exception as exc:
        recorder.add(
            {
                "t": "fatal",
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc()[-3000:],
            }
        )
        report["status"] = "fatal"
        report["error"] = scrub(f"{type(exc).__name__}: {exc}")
        code = EXIT_FATAL
    recorder.chapter = None
    recorder.add({"t": "run_end", "status": report["status"]})
    report["ok"] = report["status"] == "complete"
    report["finished_at"] = _now()
    report["totals"] = _totals(report["chapters"])
    _write_text(run_dir / "run.json", json.dumps(report, ensure_ascii=False, indent=2, default=str))
    _write_text(run_dir / "trajectory.md", render_trajectory(recorder.events) + "\n")
    return code


def _write_text(path: Path, text: str) -> None:
    path.write_text(scrub(text), encoding="utf-8")


def _totals(chapters: list[dict]) -> dict:
    keys = (
        "tokens",
        "usd",
        "wall_s",
        "llm_calls",
        "provider_error_count",
        "provider_retry_count",
        "budget_trips",
        "check_unparseable",
    )
    out = {k: 0 for k in keys}
    for ch in chapters:
        for k in keys:
            out[k] += ch.get(k) or 0
    out["usd"] = round(out["usd"], 6)
    out["wall_s"] = round(out["wall_s"], 3)
    return out


def _harness_fingerprint(harness_dir: Path | None) -> str:
    from . import _h2  # noqa: F401  （把 vendored harness2 放上 sys.path；.env 不会留在环境里）

    # isort: split
    from harness2.core import runmark  # 只依赖标准库

    return runmark.fingerprint(harness_dir)


def _run(
    task: dict,
    run_dir: Path,
    args: argparse.Namespace,
    chapters: int,
    recorder: Recorder,
    report: dict,
) -> str:
    from . import sites

    harness_dir = Path(args.harness_dir).resolve() if args.harness_dir else None
    sites.live_values()  # 先缓存默认值，再覆盖
    # Goodhart 防线：评委 / 评分 / 去重仲裁 prompt 永远是基线值
    frozen = sorted(set(sites.read_overrides(harness_dir)) & sites.EVALUATOR_PIDS)
    if frozen:
        raise ValueError(f"harness overrides frozen evaluator prompt(s): {frozen}")
    applied = sites.apply_overrides(harness_dir)
    changed = [pid for pid in applied if sites.resolve(pid) != sites.base_value(pid)]
    fingerprint = _harness_fingerprint(harness_dir)
    report["harness"] = {
        "dir": str(harness_dir) if harness_dir else None,
        "fingerprint": fingerprint,
        "applied_pids": applied,
        "changed_pids": changed,
    }
    report["probe"] = dict(PROBE)
    recorder.add(
        {
            "t": "run_start",
            "task_id": task["task_id"],
            "domain": task["domain"],
            "mode": report["mode"],
            "harness_fingerprint": fingerprint,
            "changed_files": [sites.prompt_file(p) for p in changed],
            "probe": PROBE,
        }
    )
    matcher = sites.SiteMatcher()
    conn, db_path, project_id = build_project(task, run_dir)
    try:
        cfg = _probe_config(task, project_id, db_path, conn, fake=args.fake)
        report["models"] = {
            "provider": cfg.provider.provider,
            "fast": cfg.provider.fast_model,
            "mid": cfg.provider.mid_model,
            "strong": cfg.provider.strong_model,
        }
        status = "complete"
        for chapter in range(1, chapters + 1):
            summary = _run_chapter(
                task, chapter, conn, cfg, matcher, recorder, run_dir, fake=args.fake
            )
            report["chapters"].append(summary)
            if not summary["ok"]:
                status = "chapter_failed"
                break
        return status
    finally:
        conn.close()


def build_project(task: dict, run_dir: Path):
    """独立项目库：写作配置 → 设定 → 实体 → canon 事实 → 锁定前 N 章契约。"""
    from novelforge.app.deps import ProjectRegistry
    from novelforge.contracts import FactCandidate, normalize_proposal_fact_type
    from novelforge.db.connection import init_db
    from novelforge.governance.commit import commit_canon
    from novelforge.ids import new_id
    from novelforge.planning.models import DecisionOptionDraft
    from novelforge.planning.service import GeneratedPlanWindow, PlanningService
    from novelforge.writing_profiles import initialize_project_writing_profile

    project_id = "prj_" + re.sub(r"[^a-zA-Z0-9_]", "_", task["task_id"])
    db_path = run_dir / "zi_data" / project_id / "novel.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        raise RuntimeError(f"project db already exists (run dir reused?): {db_path}")
    conn = init_db(db_path)
    try:
        initialize_project_writing_profile(conn, task["writing"])
        ProjectRegistry._write_setting(conn, task["setting"])
        for ent in task["entities"]:
            eid = new_id("ent")
            conn.execute(
                "INSERT INTO entities(id, canonical_name, entity_type, detail_json)"
                " VALUES(?,?,?,?)",
                (
                    eid,
                    ent["name"],
                    ent.get("type", "character"),
                    json.dumps(ent.get("detail") or {}, ensure_ascii=False),
                ),
            )
            for alias in ent.get("aliases") or []:
                conn.execute(
                    "INSERT INTO entity_aliases(id, entity_id, alias, alias_type) VALUES(?,?,?,?)",
                    (new_id("als"), eid, alias, "nickname"),
                )
        conn.commit()
        # canon 事实：与 /seed + 自动批准同一路径（fact_candidates → commit_canon）
        for fact in task["facts"]:
            prop = {
                "op": fact.get("op", "add"),
                "fact_type": fact["fact_type"],
                "new": fact.get("new") or {},
                "valid_from_chapter": int(fact.get("valid_from_chapter", 0)),
            }
            if fact.get("entity"):
                prop["entity"] = fact["entity"]
            prop = normalize_proposal_fact_type(prop)
            cid = new_id("cand")
            risk = fact.get("risk_tier", "low")
            conn.execute(
                "INSERT INTO fact_candidates(candidate_id, op, entity_id, fact_type,"
                " proposal_json, status, risk_tier, source_chapter) VALUES(?,?,?,?,?,?,?,?)",
                (
                    cid,
                    prop["op"],
                    None,
                    prop["fact_type"],
                    json.dumps(prop, ensure_ascii=False),
                    "proposed",
                    risk,
                    prop["valid_from_chapter"],
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM fact_candidates WHERE candidate_id=?", (cid,)
            ).fetchone()
            cand = FactCandidate(
                candidate_id=row["candidate_id"],
                entity_id=row["entity_id"],
                fact_type=row["fact_type"],
                proposal_json=row["proposal_json"],
                status=row["status"],
                risk_tier=row["risk_tier"],
                source_chapter=row["source_chapter"] or 0,
                target_fact_id=row["target_fact_id"],
                evidence_refs=row["evidence_refs"],
            )
            commit_canon(cand, conn, policy_mode="human_gate", actor="seed")
        conn.commit()
        window = GeneratedPlanWindow(
            project_id=project_id,
            start_chapter=1,
            horizon=len(task["contracts"]),
            source="harness2_zi",
            options=[
                DecisionOptionDraft(
                    title="locked contracts",
                    summary="task fixture",
                    payload={"chapters": task["contracts"]},
                )
            ],
        )
        applied = PlanningService(db_path=str(db_path)).apply_window(
            conn,
            window=window,
            decision_id=None,
            lock=True,
            replace_policy="preserve_locked",
        )
        want = [int(c["chapter"]) for c in task["contracts"]]
        if sorted(applied.planned) != want:
            raise RuntimeError(
                f"locked plan window applied chapters {applied.planned}, skipped "
                f"{applied.skipped}; expected {want}"
            )
    except Exception:
        conn.close()
        raise
    return conn, db_path, project_id


def _probe_config(task: dict, project_id: str, db_path: Path, conn, *, fake: bool):
    from novelforge.control_plane.llm.runtime import build_project_config

    cfg = build_project_config(project_id, str(db_path), conn)
    if fake:
        cfg.provider.provider = "fake"
        cfg.provider.api_key = None
        cfg.provider.fast_model = FAKE_MODELS["fast"]
        cfg.provider.mid_model = FAKE_MODELS["mid"]
        cfg.provider.strong_model = FAKE_MODELS["strong"]
    elif cfg.provider.provider == "fake":
        raise RuntimeError(
            "live run resolved provider 'fake' (NOVELFORGE_PROVIDER=fake?); "
            "use --fake for zero-cost runs"
        )
    elif not cfg.provider.api_key:
        raise RuntimeError(
            f"no credentials for provider {cfg.provider.provider!r}; expected them in {ENV_FILE}"
        )
    cfg.candidates.n_candidates = PROBE["n_candidates"]
    cfg.quality.enabled = PROBE["quality_enabled"]
    cfg.memory.enable_l2 = PROBE["enable_l2"]
    cfg.memory.enable_l3 = PROBE["enable_l3"]
    cfg.recall.enable_vector = PROBE["enable_vector"]
    cfg.dedup.enable_llm_arbiter = PROBE["dedup_llm_arbiter"]
    cfg.max_revise_loops = PROBE["max_revise_loops"]
    cfg.midpoint_boost = PROBE["midpoint_boost"]
    cfg.budget.max_tokens_per_chapter = PROBE["max_tokens_per_chapter"]
    cfg.budget.max_usd_per_chapter = PROBE["max_usd_per_chapter"]
    cfg.governance.mode = PROBE["governance_mode"]
    target = int(task["target_length"]["value"])
    if task["target_length"]["unit"] == "chars":
        cfg.draft_target_chars = target
    else:
        # 英文起草目标 = 写作配置 chapter_word_range 的中点（chapter_draft_skill），须与任务一致
        from novelforge.writing_profiles import get_project_writing_profile

        lo, hi = get_project_writing_profile(conn, chapter=1)["quality_rules"]["chapter_word_range"]
        if int((lo + hi) / 2) != target:
            raise ValueError(
                f"target_length {target} words != midpoint of chapter_word_range [{lo}, {hi}]; "
                f"set writing.writing_profile_overrides.chapter_word_range accordingly"
            )
    return cfg


def _make_recording_registry(inner, recorder: Recorder):
    from novelforge.control_plane.skill_registry import SkillRegistry

    class _RecordingRegistry(SkillRegistry):
        """包一层 SkillRegistry：记录每次 skill 调用的 DoD 与 findings。"""

        def __init__(self) -> None:
            super().__init__()
            self._inner = inner
            self._rec = recorder
            self.log: list[dict] = []

        def register(self, skill) -> None:
            self._inner.register(skill)

        def get(self, name: str):
            return self._inner.get(name)

        def names(self) -> list[str]:
            return self._inner.names()

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def invoke(self, name: str, ctx):
            try:
                result = self._inner.invoke(name, ctx)
            except Exception as exc:
                self._rec.add(
                    {
                        "t": "skill",
                        "skill": name,
                        "ok": False,
                        "dod": [],
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
                raise
            dod = [
                {"name": d.name, "ok": bool(d.passed), "detail": d.detail}
                for d in result.dod_outcomes
            ]
            findings = None
            if name == "continuity_check":
                findings = list(ctx.workspace.get("continuity_issues") or [])
            elif name == "craft_check":
                findings = list(ctx.workspace.get("craft_issues") or [])
            entry = {"skill": name, "ok": bool(result.ok), "dod": dod, "error": result.error}
            self.log.append(entry)
            self._rec.add(
                {
                    "t": "skill",
                    **entry,
                    "findings": _detail_jsonable(findings) if findings else None,
                }
            )
            return result

    return _RecordingRegistry()


class _RecordingProvider:
    """包住真实/假 provider：记录每次调用的站点、档位、输入摘要、输出、用量与异常。"""

    def __init__(self, inner, recorder: Recorder, matcher, state: threading.local) -> None:
        self._inner = inner
        self._rec = recorder
        self._matcher = matcher
        self._state = state

    def capabilities(self, model: str):
        return self._inner.capabilities(model)

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def generate(self, messages, **kw):
        from . import sites

        system = kw.get("system") or ""
        pid = self._matcher.match(system)
        call = self._rec.next_call()
        if pid:
            base = self._matcher.base_of(pid)
            file = (
                sites.prompt_file(pid)
                if pid in sites.EDITABLE_PIDS
                else "(frozen: not on the editable surface)"
            )
            system_desc = f"{file}（{len(base)} 字）" + self._rec.describe_suffix(
                system[len(base) :]
            )
        else:
            file = "-"
            system_desc = f"(no known prompt constant matched; head) {system[:300]}"
        user = str(messages[-1].content) if messages else ""
        hint = kw.get("cache_hint")
        prefix_chars = int(getattr(hint, "user_prefix_chars", 0) or 0)
        event: dict[str, Any] = {
            "t": "llm",
            "call": call,
            "pid": pid,
            "file": file,
            "tier": getattr(self._state, "tier", None),
            "model": kw.get("model"),
            "max_tokens": kw.get("max_tokens"),
            "system_desc": system_desc,
            "user_chars": len(user),
            "user": self._rec.abbreviate_user(user, prefix_chars),
        }
        counters = self._rec.counters
        counters["llm_calls"] += 1
        counters["sites"][pid or "unmatched"] = counters["sites"].get(pid or "unmatched", 0) + 1
        t0 = time.monotonic()
        try:
            resp = self._inner.generate(messages, **kw)
        except Exception as exc:
            # 这里在 gateway 的重试循环之内：一次 429/503 之后重试成功并不算失败，
            # 真正的失败由 _wrap_gateway 在 gw.generate 外层计数
            counters["provider_retries"] += 1
            event.update(
                error=f"{type(exc).__name__}: {exc}", latency_s=round(time.monotonic() - t0, 3)
            )
            self._rec.add(event)
            raise
        usage = resp.usage
        event.update(
            output=resp.text,
            stop=resp.stop_reason,
            usage={"input": usage.input, "output": usage.output, "cache_read": usage.cache_read},
            latency_s=round(time.monotonic() - t0, 3),
        )
        if pid in CHECK_PIDS and _extract_list(resp.text) is None:
            # 检查阶段解析不出 JSON 数组时 zi 按 fail-open 当"无问题"处理：记下来
            counters["check_unparseable"] += 1
            event["unparseable"] = True
        self._rec.remember(resp.text)
        self._rec.add(event)
        return resp


def _extract_list(text: str):
    """与软检查 / 纸片人检查同一个宽容解析器（基线代码，不受 harness 影响）。"""
    from novelforge.skills.continuity_check_skill import extract_llm_json

    return extract_llm_json((text or "").strip(), list)


def _make_fake_provider(task: dict, matcher):
    from novelforge.control_plane.llm.fake_provider import FakeProvider
    from novelforge.control_plane.llm.provider import Response, Usage

    class StageFakeProvider(FakeProvider):
        """FakeProvider + 按 system 来源站点出罐头输出（基类 factory 拿不到 system）。"""

        def generate(
            self,
            messages,
            *,
            model,
            max_tokens=4096,
            system=None,
            tools=None,
            temperature=1.0,
            cache_hint=None,
        ):
            with self._lock:
                self._calls.append(
                    dict(
                        messages=messages,
                        model=model,
                        system=system,
                        temperature=temperature,
                        cache_hint=cache_hint,
                    )
                )
            user = str(messages[-1].content) if messages else ""
            text = fake_reply(matcher.match(system), user, task)
            usage = Usage(
                input=max(1, len(user) // 2),
                output=len(text) // 2 + 1,
                provider="fake",
                model=model,
            )
            return Response(text=text, usage=usage)

    return StageFakeProvider()


def _wrap_gateway(gw, recorder: Recorder, matcher, task: dict, *, fake: bool) -> None:
    from novelforge.control_plane.budget import CircuitTripped

    state = threading.local()
    inner = _make_fake_provider(task, matcher) if fake else gw._provider
    gw._provider = _RecordingProvider(inner, recorder, matcher, state)
    original = gw.generate

    def generate(tier, messages, **kw):
        state.tier = getattr(tier, "value", str(tier))
        try:
            return original(tier, messages, **kw)
        except CircuitTripped as exc:
            recorder.counters["budget_trips"] += 1
            recorder.add({"t": "guard", "tier": state.tier, "error": str(exc)})
            raise
        except Exception as exc:
            # 逃出 gw.generate 的异常 = gateway 重试用尽（或不可重试）的 provider 失败
            recorder.counters["provider_errors"] += 1
            recorder.add(
                {"t": "gave_up", "tier": state.tier, "error": f"{type(exc).__name__}: {exc}"}
            )
            raise
        finally:
            state.tier = None

    gw.generate = generate  # generate_validated 走 self.generate，同样被记录


def _classify(issues: list[dict]) -> dict[str, dict[str, int]]:
    out = {k: {"block": 0, "warn": 0} for k in ("continuity", "craft", "plan")}
    for issue in issues or []:
        src = str(issue.get("source") or "")
        bucket = (
            "continuity"
            if src in ("validator", "llm_soft")
            else "plan"
            if src.startswith("plan")
            else "craft"
        )
        sev = "block" if issue.get("severity") == "block" else "warn"
        out[bucket][sev] += 1
    return out


def _run_chapter(
    task: dict, chapter: int, conn, cfg, matcher, recorder: Recorder, run_dir: Path, *, fake: bool
) -> dict:
    from novelforge.app.chapter_suggest import assemble_chapter_goal
    from novelforge.control_plane.llm.runtime import build_configured_gateway
    from novelforge.control_plane.orchestrator import Orchestrator
    from novelforge.control_plane.skill_registry import SkillRegistry
    from novelforge.skills import register_default_skills
    from novelforge.text_metrics import (
        count_characters,
        count_content_units,
        count_words,
        language_matches,
    )
    from novelforge.writing_profiles import get_project_writing_profile

    recorder.chapter = chapter
    recorder.reset_counters()
    gw = build_configured_gateway(cfg)  # 每章新账本（cfg.budget 的单章上限）
    _wrap_gateway(gw, recorder, matcher, task, fake=fake)
    inner_reg = SkillRegistry()
    register_default_skills(inner_reg)
    registry = _make_recording_registry(inner_reg, recorder)
    orch = Orchestrator(gw, registry, cfg)

    goal, sources = assemble_chapter_goal(conn, chapter)
    recorder.add({"t": "chapter_start", "goal": goal, "goal_sources": sources})

    def on_stage(stage, status, detail):
        recorder.add(
            {"t": "stage", "stage": stage, "status": status, "detail": _detail_jsonable(detail)}
        )

    t0 = time.monotonic()
    outcome = orch.generate_chapter(
        chapter,
        conn,
        chapter_goal=goal,
        interaction_mode=PROBE["interaction_mode"],
        progress_cb=on_stage,
    )
    wall = round(time.monotonic() - t0, 3)

    profile = get_project_writing_profile(conn, chapter=chapter)
    language = profile["content_language"]
    text = outcome.draft_text or ""
    if text.strip():
        _write_text(run_dir / f"chapter_{chapter}.md", text)
    unit = task["target_length"]["unit"]
    value = count_content_units(text, language) if text else 0
    target = int(task["target_length"]["value"])
    detail: dict = {}
    row = conn.execute(
        "SELECT detail_json FROM pipeline_run WHERE run_id=?", (outcome.run_id,)
    ).fetchone()
    if row is not None and row["detail_json"]:
        try:
            detail = json.loads(row["detail_json"])
        except ValueError:
            detail = {}
    issues = _detail_jsonable(outcome.issues or [])
    counts = _classify(issues)
    summary = {
        "chapter": chapter,
        "ok": bool(outcome.ok),
        "error": outcome.error,
        "length": {
            # value 按 zi 的计数口径（zh 字符 / en 词）；chars、words 两种都给
            "unit": unit,
            "value": value,
            "target": target,
            "chars": count_characters(text),
            "words": count_words(text),
            "target_range": (profile.get("quality_rules") or {}).get("chapter_word_range"),
            "ratio": round(value / target, 3) if target else None,
        },
        "language_ok": bool(text) and language_matches(text, language),
        "continuity": counts["continuity"],
        "craft": counts["craft"],
        "plan": counts["plan"],
        "dod": [{"skill": e["skill"], **d} for e in registry.log for d in e["dod"]],
        "state_degraded": bool(outcome.state_degraded),
        "revise_rounds": getattr(gw.ledger, "revise_rounds", None),
        "revise_stopped_early": detail.get("revise_stopped_early"),
        "full_rewrite_skipped": detail.get("full_rewrite_skipped"),
        "patch_stats": detail.get("patch_stats"),
        "tokens": int(outcome.usage_tokens or 0),
        "usd": round(float(outcome.usage_usd or 0.0), 6),
        "wall_s": wall,
        "llm_calls": recorder.counters["llm_calls"],
        "provider_error_count": recorder.counters["provider_errors"],
        "provider_retry_count": recorder.counters["provider_retries"],
        "budget_trips": recorder.counters["budget_trips"],
        "check_unparseable": recorder.counters["check_unparseable"],
        "sites": dict(recorder.counters["sites"]),
    }
    recorder.add({"t": "chapter_end", "summary": summary, "issues": issues})
    return summary


if __name__ == "__main__":
    sys.exit(main())
