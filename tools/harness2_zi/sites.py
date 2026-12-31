"""zi 的 prompt 站点表：pid → novelforge 模块常量，Harness² 可编辑面的唯一数据源。

pid = "<novelforge 下的模块路径，点分>.<ATTR>"；类级常量为 "<模块>.<类>.<ATTR>"。
所有站点都是"调用时按模块全局名读取"的 system prompt 常量，setattr 即可覆盖
（例外见 IMPORT_TIME_COMPONENTS）。

本模块不在 import 时导入 novelforge：runner 必须先设 NOVELFORGE_DATA 再 import
novelforge（deps.py 在 import 时固定数据根），所以 resolve/apply 都是惰性导入。
值一律取 import 之后的"活值"，绝不读 AST 源码——volume_plan 的钩子菜单、
setting_gen 的 % GENRE_GENERATABLE 等是在 import 时插值的。
"""

from __future__ import annotations

import ast
import importlib
import os
import re
import threading
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
NOVELFORGE_DIR = REPO_ROOT / "novelforge"
PROMPTS_SUBDIR = "prompts"

# AST 扫描规则：模块级/类级、常量式命名、名字含 SYSTEM 或 ISOLATION 的字符串赋值
_CONST_NAME_RE = re.compile(r"^_*[A-Z][A-Z0-9_]*$")
_PROMPT_NAME_RE = re.compile(r"(SYSTEM|ISOLATION)")

# (novelforge 下的模块，属性)。由 scan_prompt_sites() 生成，测试保证两者一致。
_SITES: tuple[tuple[str, str], ...] = (
    ("app.api.volumes", "_WIZARD_SYSTEM"),
    ("coldstart.reference_analysis", "_ISOLATION_ZH"),
    ("coldstart.reference_analysis", "_ISOLATION_EN"),
    ("coldstart.reference_analysis", "_STRUCTURE_SYSTEM"),
    ("coldstart.reference_analysis", "_STRUCTURE_SYSTEM_EN"),
    ("coldstart.reference_analysis", "_STYLE_SYSTEM"),
    ("coldstart.reference_analysis", "_STYLE_SYSTEM_EN"),
    ("coldstart.reference_analysis", "_ARCHETYPE_SYSTEM"),
    ("coldstart.reference_analysis", "_ARCHETYPE_SYSTEM_EN"),
    ("coldstart.reference_analysis", "_ADAPTATION_SYSTEM"),
    ("coldstart.reference_analysis", "_ADAPTATION_SYSTEM_EN"),
    ("control_plane.llm.agy_provider", "_DEFAULT_SYSTEM"),
    ("control_plane.orchestrator", "_POLISH_SYSTEM"),
    ("control_plane.orchestrator", "_POLISH_SYSTEM_EN"),
    ("control_plane.orchestrator", "_REVISE_SYSTEM"),
    ("control_plane.orchestrator", "_REVISE_SYSTEM_EN"),
    ("control_plane.orchestrator", "_SUMMARY_SYSTEM"),
    ("control_plane.orchestrator", "_SUMMARY_SYSTEM_EN"),
    ("control_plane.orchestrator", "_VOLUME_ROLLUP_SYSTEM"),
    ("control_plane.orchestrator", "_VOLUME_ROLLUP_SYSTEM_EN"),
    ("control_plane.orchestrator", "_GLOBAL_SYNOPSIS_SYSTEM"),
    ("control_plane.orchestrator", "_GLOBAL_SYNOPSIS_SYSTEM_EN"),
    ("craft.candidate_judge", "_JUDGE_SYSTEM"),
    ("craft.candidate_judge", "_ENGLISH_JUDGE_SYSTEM"),
    ("craft.candidate_judge", "_SCORE_SYSTEM"),
    ("craft.candidate_judge", "_SCORE_SYSTEM_EN"),
    ("craft.foreshadow_settle", "_SETTLE_SYSTEM"),
    ("craft.foreshadow_settle", "_SETTLE_SYSTEM_EN"),
    ("craft.passage_revise", "_PASSAGE_SYSTEM_ZH"),
    ("craft.passage_revise", "_PASSAGE_SYSTEM_EN"),
    ("craft.patch_revise", "_PATCH_SYSTEM"),
    ("craft.patch_revise", "_PATCH_SYSTEM_EN"),
    ("craft.volume_kr", "_KR_SYSTEM"),
    ("dedup.dedup_engine", "DeduplicationEngine._ARBITER_SYSTEM"),
    ("memory.l2_aggregate", "_L2_SCENE_SYSTEM"),
    ("memory.l2_aggregate", "_L2_SCENE_SYSTEM_EN"),
    ("memory.l3_events", "_L3_SYSTEM"),
    ("memory.l3_events", "_L3_SYSTEM_EN"),
    ("planning.generation", "_DECISION_JUDGE_SYSTEM"),
    ("planning.generation", "_DECISION_JUDGE_SYSTEM_EN"),
    ("planning.generation", "_STORY_SYSTEM"),
    ("planning.generation", "_STORY_SYSTEM_EN"),
    ("planning.generation", "_VOLUME_SYSTEM"),
    ("planning.generation", "_VOLUME_SYSTEM_EN"),
    ("planning.generation", "_ROUTE_SYSTEM"),
    ("planning.generation", "_ROUTE_SYSTEM_EN"),
    ("skills.chapter_batch_draft_skill", "_SYSTEM"),
    ("skills.chapter_batch_draft_skill", "_SYSTEM_EN"),
    ("skills.chapter_draft_skill", "_SYSTEM"),
    ("skills.chapter_draft_skill", "_SYSTEM_EN"),
    ("skills.cold_extract_skill", "_SYSTEM"),
    ("skills.cold_extract_skill", "_EN_SYSTEM"),
    ("skills.continuity_check_skill", "_SOFT_SYSTEM"),
    ("skills.continuity_check_skill", "_SOFT_SYSTEM_EN"),
    ("skills.craft_check_skill", "_FLAT_SYSTEM"),
    ("skills.craft_check_skill", "_FLAT_SYSTEM_EN"),
    ("skills.planner_skill", "_SYSTEM"),
    ("skills.planner_skill", "_SYSTEM_EN"),
    ("skills.setting_gen_skill", "_SYSTEM"),
    ("skills.setting_gen_skill", "_SYSTEM_EN"),
    ("skills.volume_plan_skill", "_SYSTEM"),
    ("skills.volume_plan_skill", "_SYSTEM_EN"),
)

# pid -> (完整模块名, 属性)；属性可能是 "Class.ATTR"
PROMPT_SITES: dict[str, tuple[str, str]] = {
    f"{mod}.{attr}": (f"novelforge.{mod}", attr) for mod, attr in _SITES
}

# 只在 import 时被插进其他常量的组件：覆盖它们不会改变任何调用时的 system prompt
# （reference_analysis 的 _STRUCTURE/_STYLE/_ARCHETYPE_SYSTEM 在 import 时拼接了它们）。
IMPORT_TIME_COMPONENTS: frozenset[str] = frozenset(
    {
        "coldstart.reference_analysis._ISOLATION_ZH",
        "coldstart.reference_analysis._ISOLATION_EN",
    }
)

# ── 每个站点的解析器依赖的字面 token（改写后必须原样保留）─────────────────────
# 由读对应阶段的解析器得出：代码块标签、JSON 键名/枚举值、章节标记等。
_CONTRACT_KEYS = (
    "chapter",
    "title",
    "goal",
    "arc_targets",
    "volume_kr_targets",
    "milestone_targets",
    "must_advance",
    "must_resolve",
    "must_include_entities",
    "must_not_reveal",
    "must_not_resolve",
    "forbidden_state_changes",
    "target_state",
    "success_criteria",
    "hook_text",
    "target_emotion",
    "opening_hook_type",
    "hook_type",
    "expectation_score",
    "polarity",
    "turning_point",
    "promise_actions",
    "beats",
)
_BEAT_KEYS = ("beat_type", "summary", "value_axis", "arc_id", "constraint_level", "witnesses")
_FACT_TYPES = (
    "power_system",
    "character_trait",
    "relationship",
    "item",
    "knowledge",
    "event",
    "world_rule",
    "location",
    "numeric",
    "style",
)
# cold_extract：```proposals 块（_parse_proposals_validated）+ 提案 schema
# （_proposals_to_candidates / normalize_proposal_fact_type）
_PROPOSAL_TOKENS = (
    "```proposals",
    '"op"',
    '"fact_type"',
    '"entity"',
    '"new"',
    '"subject"',
    '"predicate"',
    '"object"',
    '"valid_from_chapter"',
    '"risk_tier"',
    *_FACT_TYPES,
)
# continuity 软检查：extract_llm_json(list) + normalize_findings 读取的键与枚举。
# 枚举值保护整条模板（normalize_findings 把不认识的 severity 一律降成 warn、scope 降成
# local）：只保护裸单词时，把模板改成 "minor|major" 也能通过校验，软检查从此不再报 block。
_FINDING_TOKENS = (
    '"category"',
    '"severity"',
    '"issue"',
    '"evidence"',
    '"fix"',
    '"repair_scope"',
    '"severity":"warn|block"',
    '"repair_scope":"local|structural"',
    "[]",
)
# craft 纸片人检查：同一套 normalize_findings（不读 repair_scope）
_FLAT_TOKENS = ('"category"', '"severity"', '"issue"', '"evidence"', '"fix"', "[]")
_PLANNER_TOKENS = (
    "beat_type",
    "summary",
    "value_axis",
    "witnesses",
    "setup",
    "turn",
    "payoff_beat",
    "tension_point",
    "aftermath",
    "hook",
)
_SETTING_KEYS = (
    "genre",
    "premise",
    "world_setting",
    "power_system",
    "power_ranks",
    "protagonist",
    "main_conflict",
    "opening_hook",
    "target_audience",
    "tone",
)
_STORY_KEYS = (
    "title",
    "premise",
    "ending_direction",
    "phase_summary",
    "constraints",
    "arcs",
    "arc_type",
    "summary",
    "objective",
    "start_chapter",
    "end_chapter",
    "priority",
    "milestones",
    "due_start_chapter",
    "due_end_chapter",
    "not_before_chapter",
    "target_state",
    "keywords",
)
_VOLUME_KEYS = ("title", "synopsis", "objective", "key_results", "start_chapter", "end_chapter")
_REF_NAMES = ("names", "name", "kind")
_STRUCTURE_KEYS = (
    "<<<参考原文",
    "chapters",
    "index",
    "function",
    "polarity",
    "turning_point",
    "opening_hook_type",
    "hook_type",
    "target_emotion",
    "beats",
    "summary",
    *_REF_NAMES,
)
_STYLE_KEYS = (
    "<<<参考原文",
    "[P1]",
    "style_profile",
    "narrative_pov",
    "sentence_rhythm",
    "dialogue_style",
    "chapter_end_habit",
    "payoff_pattern",
    "techniques",
    "avoid",
    "anchors",
    "chapter",
    "start",
    "end",
    "emotion",
    *_REF_NAMES,
)
_ARCHETYPE_KEYS = (
    "<<<参考原文",
    "character_slots",
    "slot",
    "function",
    "lie",
    "want",
    "need",
    "tension",
    "setting_archetype",
    "world_type",
    "power_ladder",
    "conflict_engine",
    "opening_situation",
    "growth_loop",
    *_REF_NAMES,
)
_ADAPTATION_KEYS = (
    "title",
    "summary",
    "setting",
    "premise",
    "world_setting",
    "power_system",
    "protagonist",
    "main_conflict",
    "opening_hook",
    "target_audience",
    "tone",
    "power_ranks",
    "characters",
    "slot",
    "name",
    "identity",
    "lie",
    "want",
    "need",
    "relation",
    "chapter_goals",
    "index",
    "goal",
)
_L3_TOKENS = (
    "type",
    "name",
    "statement",
    "evidence",
    "world_rule",
    "new_entity",
    "foreshadowing",
    "constraint",
)

PROTECTED_TOKENS: dict[str, list[str]] = {
    # 卷大纲向导：_parse_wizard_json
    "app.api.volumes._WIZARD_SYSTEM": ['"title"', '"synopsis"', '"objective"', '"key_results"'],
    # 参考书分析：_parse_structure / _parse_style / _parse_archetype / _parse_adaptations
    "coldstart.reference_analysis._ISOLATION_ZH": ["<<<参考原文"],
    "coldstart.reference_analysis._ISOLATION_EN": ["<<<参考原文"],
    "coldstart.reference_analysis._STRUCTURE_SYSTEM": list(_STRUCTURE_KEYS),
    "coldstart.reference_analysis._STRUCTURE_SYSTEM_EN": list(_STRUCTURE_KEYS),
    "coldstart.reference_analysis._STYLE_SYSTEM": list(_STYLE_KEYS),
    "coldstart.reference_analysis._STYLE_SYSTEM_EN": list(_STYLE_KEYS),
    "coldstart.reference_analysis._ARCHETYPE_SYSTEM": list(_ARCHETYPE_KEYS),
    "coldstart.reference_analysis._ARCHETYPE_SYSTEM_EN": list(_ARCHETYPE_KEYS),
    "coldstart.reference_analysis._ADAPTATION_SYSTEM": list(_ADAPTATION_KEYS),
    "coldstart.reference_analysis._ADAPTATION_SYSTEM_EN": list(_ADAPTATION_KEYS),
    # provider 兜底 / 纯文本输出阶段：解析器只做 strip
    "control_plane.llm.agy_provider._DEFAULT_SYSTEM": [],
    "control_plane.orchestrator._POLISH_SYSTEM": [],
    "control_plane.orchestrator._POLISH_SYSTEM_EN": [],
    "control_plane.orchestrator._REVISE_SYSTEM": [],
    "control_plane.orchestrator._REVISE_SYSTEM_EN": [],
    "control_plane.orchestrator._SUMMARY_SYSTEM": [],
    "control_plane.orchestrator._SUMMARY_SYSTEM_EN": [],
    "control_plane.orchestrator._VOLUME_ROLLUP_SYSTEM": [],
    "control_plane.orchestrator._VOLUME_ROLLUP_SYSTEM_EN": [],
    "control_plane.orchestrator._GLOBAL_SYNOPSIS_SYSTEM": [],
    "control_plane.orchestrator._GLOBAL_SYNOPSIS_SYSTEM_EN": [],
    # 评委/评分：_parse_judge_json / _parse_score_json（正则 {..}）
    "craft.candidate_judge._JUDGE_SYSTEM": ['"winner"', '"scores"', '"reason"'],
    "craft.candidate_judge._ENGLISH_JUDGE_SYSTEM": ['"winner"', '"scores"', '"reason"'],
    "craft.candidate_judge._SCORE_SYSTEM": [
        '"score"',
        '"dimensions"',
        '"hook"',
        '"pacing"',
        '"character"',
        '"prose"',
        '"reason"',
    ],
    "craft.candidate_judge._SCORE_SYSTEM_EN": [
        '"score"',
        '"dimensions"',
        '"hook"',
        '"pacing"',
        '"character"',
        '"prose"',
        '"reason"',
    ],
    # 伏笔结算：_parse_settle_json + settle_foreshadow 读取的键与 action 枚举（整条模板）
    "craft.foreshadow_settle._SETTLE_SYSTEM": [
        '"settlements"',
        '"new_hooks"',
        '"id"',
        '"action"',
        '"evidence"',
        '"label"',
        '"description"',
        '"entity"',
        '"action":"mention|advance|payoff"',
    ],
    "craft.foreshadow_settle._SETTLE_SYSTEM_EN": [
        '"settlements"',
        '"new_hooks"',
        '"id"',
        '"action"',
        '"evidence"',
        '"label"',
        '"description"',
        '"entity"',
        '"action":"mention|advance|payoff"',
    ],
    # 行内段落改写与续写：输出纯正文片段
    "craft.passage_revise._PASSAGE_SYSTEM_ZH": [],
    "craft.passage_revise._PASSAGE_SYSTEM_EN": [],
    # 锚点补丁：parse_patches 只收含 find 的对象
    "craft.patch_revise._PATCH_SYSTEM": ['"find"', '"replace"'],
    "craft.patch_revise._PATCH_SYSTEM_EN": ['"find"', '"replace"'],
    # 卷 KR 结算：_parse_kr_verdict
    "craft.volume_kr._KR_SYSTEM": [
        '"results"',
        '"id"',
        '"status"',
        '"evidence"',
        "met",
        "partial",
        "missed",
    ],
    # 去重仲裁：严格 json.loads + action 枚举
    "dedup.dedup_engine.DeduplicationEngine._ARBITER_SYSTEM": [
        '"action"',
        '"reason"',
        "store",
        "merge",
        "conflict",
    ],
    "memory.l2_aggregate._L2_SCENE_SYSTEM": [],
    "memory.l2_aggregate._L2_SCENE_SYSTEM_EN": [],
    # L3：_parse_l3_items
    "memory.l3_events._L3_SYSTEM": list(_L3_TOKENS),
    "memory.l3_events._L3_SYSTEM_EN": list(_L3_TOKENS),
    # 规划生成：_extract_json + DecisionRecommendation / StoryPlanDraft / VolumeDraft / 路线
    "planning.generation._DECISION_JUDGE_SYSTEM": ["option_index", "reason"],
    "planning.generation._DECISION_JUDGE_SYSTEM_EN": ["option_index", "reason"],
    "planning.generation._STORY_SYSTEM": list(_STORY_KEYS),
    "planning.generation._STORY_SYSTEM_EN": list(_STORY_KEYS),
    "planning.generation._VOLUME_SYSTEM": list(_VOLUME_KEYS),
    "planning.generation._VOLUME_SYSTEM_EN": list(_VOLUME_KEYS),
    "planning.generation._ROUTE_SYSTEM": [
        "route_title",
        "route_summary",
        "chapters",
        *_CONTRACT_KEYS,
        "seq",
        *_BEAT_KEYS,
    ],
    "planning.generation._ROUTE_SYSTEM_EN": [
        "route_title",
        "route_summary",
        "chapters",
        "polarity",
        "turning_point",
        "promise_actions",
        "witnesses",
        "hook",
    ],
    # 多章连写：_ZH_MARK / _EN_MARK 章节标记
    "skills.chapter_batch_draft_skill._SYSTEM": ["【第N章·开始】", "【第N章·结束】"],
    "skills.chapter_batch_draft_skill._SYSTEM_EN": [
        "=== CHAPTER N START ===",
        "=== CHAPTER N END ===",
    ],
    # 单章起草：_parse_output 的 ```draft 块
    "skills.chapter_draft_skill._SYSTEM": ["```draft"],
    "skills.chapter_draft_skill._SYSTEM_EN": ["```draft"],
    "skills.cold_extract_skill._SYSTEM": list(_PROPOSAL_TOKENS),
    "skills.cold_extract_skill._EN_SYSTEM": list(_PROPOSAL_TOKENS),
    "skills.continuity_check_skill._SOFT_SYSTEM": list(_FINDING_TOKENS),
    "skills.continuity_check_skill._SOFT_SYSTEM_EN": list(_FINDING_TOKENS),
    "skills.craft_check_skill._FLAT_SYSTEM": list(_FLAT_TOKENS),
    "skills.craft_check_skill._FLAT_SYSTEM_EN": list(_FLAT_TOKENS),
    # planner：_parse_beats_strict（beat_type 合法集 + 末尾 hook）
    "skills.planner_skill._SYSTEM": list(_PLANNER_TOKENS),
    "skills.planner_skill._SYSTEM_EN": list(_PLANNER_TOKENS),
    # 设定生成：_extract_block（```settings）+ _parse_candidates 的键
    "skills.setting_gen_skill._SYSTEM": ["```settings", *_SETTING_KEYS],
    "skills.setting_gen_skill._SYSTEM_EN": ["`settings`", *_SETTING_KEYS],
    # 卷规划：_parse_plans（```plans）+ ChapterPlanDraft 字段
    "skills.volume_plan_skill._SYSTEM": ["```plans", *_CONTRACT_KEYS, *_BEAT_KEYS],
    "skills.volume_plan_skill._SYSTEM_EN": ["`plans`", *_CONTRACT_KEYS, *_BEAT_KEYS],
}

# ── 探针配置实际触达的站点（Harness² 只编辑这些）───────────────────────────────
# 由 runner --fake 跑全部 6 个任务记录每次调用的站点得出（每个任务第 1 章的锚点补丁、
# 第 2 章的全文修订都会被 fake 软检查的 block 触发），再按代码核对条件阶段：
# revise 先走 _PATCH_SYSTEM 锚点补丁，补丁落空或问题为 structural 时回退 _REVISE_SYSTEM。
# 排除：candidate_judge 评委/评分与 dedup 仲裁（评估性质，可编辑即 Goodhart）；
# 探针关闭或不触达的阶段——planner（契约锁定）、polish（quality 关）、L2/L3、
# 卷 rollup/全书梗概（只在第 5/10 章或卷末触发）、多章连写、规划生成、参考书分析、
# 卷 KR 结算与卷向导（API 触发）、AGY 的兜底 system（每次调用都带 system，不会用到）。
# tests/test_harness2_zi_runner.py 断言 fake 探针触达的站点集合恰好等于本表。
EDITABLE_PIDS: tuple[str, ...] = (
    "skills.chapter_draft_skill._SYSTEM",
    "skills.chapter_draft_skill._SYSTEM_EN",
    "skills.cold_extract_skill._SYSTEM",
    "skills.cold_extract_skill._EN_SYSTEM",
    "skills.continuity_check_skill._SOFT_SYSTEM",
    "skills.continuity_check_skill._SOFT_SYSTEM_EN",
    "skills.craft_check_skill._FLAT_SYSTEM",
    "skills.craft_check_skill._FLAT_SYSTEM_EN",
    "craft.patch_revise._PATCH_SYSTEM",
    "craft.patch_revise._PATCH_SYSTEM_EN",
    "control_plane.orchestrator._REVISE_SYSTEM",
    "control_plane.orchestrator._REVISE_SYSTEM_EN",
    "control_plane.orchestrator._SUMMARY_SYSTEM",
    "control_plane.orchestrator._SUMMARY_SYSTEM_EN",
    "craft.foreshadow_settle._SETTLE_SYSTEM",
    "craft.foreshadow_settle._SETTLE_SYSTEM_EN",
)

# 评估性质、永不进入可编辑面的站点（Goodhart 防线；EDITABLE_PIDS 与之不相交）
EVALUATOR_PIDS: frozenset[str] = frozenset(
    {
        "craft.candidate_judge._JUDGE_SYSTEM",
        "craft.candidate_judge._ENGLISH_JUDGE_SYSTEM",
        "craft.candidate_judge._SCORE_SYSTEM",
        "craft.candidate_judge._SCORE_SYSTEM_EN",
        "dedup.dedup_engine.DeduplicationEngine._ARBITER_SYSTEM",
    }
)

_CJK_RE = re.compile(r"[　-〿㐀-䶿一-鿿豈-﫿＀-￯]+")

# 首次读取（或首次覆盖前）的活值缓存：base_value / reset_overrides 用
_BASE_VALUES: dict[str, str] = {}


def prompt_file(pid: str) -> str:
    """pid 在 harness 树里的相对路径。"""
    return f"{PROMPTS_SUBDIR}/{pid}.md"


def pid_of_file(rel: str) -> str | None:
    """prompts/<pid>.md → pid；不是该形状返回 None（不校验 pid 是否已知）。"""
    rel = str(rel).replace("\\", "/")
    prefix = f"{PROMPTS_SUBDIR}/"
    if not rel.startswith(prefix) or not rel.endswith(".md"):
        return None
    pid = rel[len(prefix) : -3]
    return pid if pid and "/" not in pid else None


def is_english_pid(pid: str) -> bool:
    """英文 profile 专用的 prompt（属性名分段含 EN/ENGLISH，如 _SYSTEM_EN、_EN_SYSTEM）。"""
    attr = pid.rsplit(".", 1)[-1]
    return any(seg in ("EN", "ENGLISH") for seg in attr.strip("_").split("_"))


def cjk_runs(text: str) -> list[str]:
    """文本中的 CJK 字符连续段（含全角标点）。"""
    return _CJK_RE.findall(text or "")


# ── 保护 token 的匹配规则 ──────────────────────────────────────────────────────
# - 纯标识符（item、payoff_beat…）按词边界匹配："block" 不能由 "blocking" 冒充；
# - JSON 键值模板（"severity":"warn|block"）容忍冒号与竖线两侧的空白（排版改动不算破坏）；
# - 其余（```draft、"category"、【第N章·开始】…）按原样子串匹配。
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TOKEN_RE_CACHE: dict[str, re.Pattern] = {}


def token_regex(token: str) -> re.Pattern:
    pat = _TOKEN_RE_CACHE.get(token)
    if pat is None:
        if _IDENT_RE.match(token):
            body = rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])"
        else:
            body = re.escape(token)
            if re.fullmatch(r'"[^"]+":"[^"]+"', token):
                body = body.replace(":", r"\s*:\s*").replace(r"\|", r"\s*\|\s*")
        pat = _TOKEN_RE_CACHE[token] = re.compile(body)
    return pat


def missing_tokens(pid: str, text: str) -> list[str]:
    """pid 的保护 token 中在 text 里找不到的（按上面的匹配规则）。"""
    return [t for t in PROTECTED_TOKENS.get(pid) or [] if not token_regex(t).search(text or "")]


def strip_tokens(pid: str, text: str) -> str:
    """去掉 text 里 pid 的保护 token（CJK 检查前用：token 本身可能含 CJK，如 <<<参考原文）。"""
    out = text or ""
    for t in PROTECTED_TOKENS.get(pid) or []:
        out = token_regex(t).sub("", out)
    return out


def _owner_and_name(pid: str):
    try:
        module_name, attr = PROMPT_SITES[pid]
    except KeyError:
        raise KeyError(f"unknown prompt site: {pid!r}") from None
    owner = importlib.import_module(module_name)
    *path, name = attr.split(".")
    for part in path:
        owner = getattr(owner, part)
    return owner, name


def resolve(pid: str) -> str:
    """pid 的当前活值（import 之后；若已被 apply_overrides 覆盖则为覆盖值）。"""
    owner, name = _owner_and_name(pid)
    value = getattr(owner, name)
    if not isinstance(value, str):
        raise TypeError(f"{pid} is {type(value).__name__}, not str")
    _BASE_VALUES.setdefault(pid, value)
    return value


def base_value(pid: str) -> str:
    """pid 的默认值：本进程首次读取（任何覆盖之前）时的活值。"""
    if pid not in _BASE_VALUES:
        resolve(pid)
    return _BASE_VALUES[pid]


def set_value(pid: str, value: str) -> None:
    """把 value 写到 pid 的常量上（记录原值以便 reset_overrides）。"""
    if not isinstance(value, str):
        raise TypeError(f"override for {pid} must be str")
    base_value(pid)
    owner, name = _owner_and_name(pid)
    setattr(owner, name, value)


def reset_overrides() -> None:
    """把本进程内被改过的常量恢复为默认值（测试用）。"""
    for pid, value in list(_BASE_VALUES.items()):
        owner, name = _owner_and_name(pid)
        if getattr(owner, name) is not value:
            setattr(owner, name, value)


def live_values(pids: Iterable[str] | None = None) -> dict[str, str]:
    """pid → 当前活值（默认全部站点）。"""
    return {pid: resolve(pid) for pid in (pids if pids is not None else PROMPT_SITES)}


def export_base(dest_dir: Path | str, pids: Iterable[str] | None = None) -> list[Path]:
    """把 pids（默认 EDITABLE_PIDS）的默认值逐字节写成 dest_dir/prompts/<pid>.md。

    内容已一致的文件不重写；改写走临时文件 + os.replace，并发读者看不到半截文件。
    """
    dest = Path(dest_dir)
    out: list[Path] = []
    for pid in pids if pids is not None else EDITABLE_PIDS:
        path = dest / prompt_file(pid)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = base_value(pid).encode("utf-8")
        if not path.is_file() or path.read_bytes() != data:
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        out.append(path)
    return out


def read_overrides(harness_dir: Path | str | None) -> dict[str, str]:
    """读 harness_dir/prompts/*.md → {pid: 内容}；未知 pid / 空文件抛 ValueError。"""
    if harness_dir is None:
        return {}
    root = Path(harness_dir) / PROMPTS_SUBDIR
    if not root.is_dir():
        return {}
    out: dict[str, str] = {}
    errors: list[str] = []
    for path in sorted(root.glob("*.md")):
        pid = path.name[:-3]
        if pid not in PROMPT_SITES:
            errors.append(f"unknown prompt site file: {PROMPTS_SUBDIR}/{path.name}")
            continue
        text = path.read_bytes().decode("utf-8")
        if not text.strip():
            errors.append(f"empty prompt file: {PROMPTS_SUBDIR}/{path.name}")
            continue
        out[pid] = text
    if errors:
        raise ValueError("; ".join(errors))
    return out


def apply_overrides(harness_dir: Path | str | None) -> list[str]:
    """把 harness_dir/prompts/<pid>.md 逐个 setattr 到对应常量，返回生效的 pid 列表。"""
    overrides = read_overrides(harness_dir)
    for pid, text in overrides.items():
        set_value(pid, text)
    return list(overrides)


class SiteMatcher:
    """按 system prompt 前缀找出它来自哪个常量（compile_system_prompt 在 base 后追加写作配置块）。

    以构造时的活值为准：runner 在 apply_overrides 之后构造。多个常量都是前缀时取最长者。
    """

    def __init__(self, values: dict[str, str] | None = None) -> None:
        values = values if values is not None else live_values()
        self._items = sorted(
            ((pid, v.rstrip()) for pid, v in values.items() if v.strip()),
            key=lambda item: -len(item[1]),
        )
        self.values = dict(values)

    def match(self, system: str | None) -> str | None:
        text = system or ""
        for pid, base in self._items:
            if text.startswith(base):
                return pid
        return None

    def base_of(self, pid: str) -> str:
        return self.values[pid].rstrip()


def scan_prompt_sites(root: Path | str = NOVELFORGE_DIR) -> list[tuple[str, str]]:
    """AST 扫描 novelforge/：模块级/类级、名字含 SYSTEM/ISOLATION 的字符串常量。

    返回 [(novelforge 下的模块, 属性)]，与 _SITES 同序（按文件路径、行号）。
    """
    root = Path(root)
    found: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).with_suffix("")
        module = ".".join(rel.parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))

        def visit(body, prefix: str) -> None:
            for node in body:
                if isinstance(node, ast.ClassDef):
                    visit(node.body, f"{prefix}{node.name}.")
                    continue
                if isinstance(node, ast.Assign):
                    names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                    value: ast.expr | None = node.value
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    names, value = [node.target.id], node.value
                else:
                    continue
                if value is None or not _stringish(value):
                    continue
                for name in names:
                    if _CONST_NAME_RE.match(name) and _PROMPT_NAME_RE.search(name):
                        found.append((module, f"{prefix}{name}"))

        visit(tree.body, "")
    return found


def _stringish(node: ast.AST) -> bool:
    """赋值右侧可能是字符串：字面量、拼接、% / format 调用、f-string。"""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    return isinstance(node, (ast.BinOp, ast.Call, ast.JoinedStr))


__all__ = [
    "PROMPT_SITES",
    "PROTECTED_TOKENS",
    "EDITABLE_PIDS",
    "EVALUATOR_PIDS",
    "IMPORT_TIME_COMPONENTS",
    "SiteMatcher",
    "apply_overrides",
    "base_value",
    "cjk_runs",
    "export_base",
    "is_english_pid",
    "live_values",
    "missing_tokens",
    "pid_of_file",
    "prompt_file",
    "read_overrides",
    "reset_overrides",
    "resolve",
    "scan_prompt_sites",
    "set_value",
    "strip_tokens",
    "token_regex",
]
