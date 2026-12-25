"""参考书蓝图（Reference Blueprint）：存储、应用、消费方读取与起草提示钩子。

数据流（详见 docs/NovelForge/24-参考书拆解与换皮改写.md）：

- ``coldstart.reference_analysis`` 拆解 1–3 本参考书，结果存懒建表
  ``reference_blueprints``（不升 SCHEMA_VERSION，仿 agent_checkpoints）；原书全文
  只在分析线程内存里，从不落库。
- ``apply_blueprint`` 把选中的换皮方案写进项目设定（meta_kv 8 键）、等级、
  人物实体与卡片、（确认权利时）文风锚点，并把"已应用蓝图"写进
  ``meta_kv["reference_blueprint_json"]``——规划与起草只读这一个 key。
- ``story_context`` / ``render_volume_block`` / ``render_route_block`` /
  ``fallback_route_chapters`` 供 ``planning.generation`` 懒加载（本模块不得反向
  import generation）。
- ``draft_brief`` 是 craft 扩展钩子：纯 DB 读、确定性、不调 LLM，每章会被调用多次。
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator

from ..db.connection import get_meta, project_content_language, set_meta
from ..ids import new_id
from ..planning.contract_fields import normalize_polarity, normalize_turning_point
from ..text_metrics import language_matches
from .hooks import ENDING_HOOK_TYPES, OPENING_HOOK_TYPES, hook_label, normalize_hook_type

# ── 常量 ─────────────────────────────────────────────────────────────────────

APPLIED_META_KEY = "reference_blueprint_json"
STATUSES: tuple[str, ...] = ("analyzing", "analyzed", "failed", "applied")
SETTING_KEYS: tuple[str, ...] = (
    "premise",
    "world_setting",
    "power_system",
    "protagonist",
    "main_conflict",
    "opening_hook",
    "target_audience",
    "tone",
)
SLOT_TYPES: tuple[str, ...] = (
    "protagonist",
    "rival",
    "ally",
    "mentor",
    "love_interest",
    "antagonist",
    "other",
)
INTERRUPTED_ERROR = "分析被中断，请重新上传参考书"
# analyzing 行刚创建/刚更新的这段时间内不判中断：API 先提交新行、再登记分析线程，
# 窗口里到达的读取不能把它标成失败（分析线程每个阶段都会刷新 updated_at）。
STALE_GRACE_SECONDS = 30
RIGHTS_SKIPPED = "未确认摘录使用权利，未写入文风锚点"
SOURCE_NOTE_TAG = "[reference:{id}]"

# 与 FakeProvider 路由冲突的提示词标记：brief / 规划块里一律剔除。
ROUTING_MARKERS: tuple[str, ...] = (
    "规划任务",
    "## Planning Task",
    "本章任务",
    "## Chapter Task",
    "草稿：",
    "### 候选",
    "本章目标：",
    "Chapter goal: ",
    "一致性问题",
    "修订补丁任务",
    "润色补丁任务",
    "工艺问题",
    "未解伏笔",
    "章正文：",
    "各章摘要",
    "卷《",
    "章正文如下：",
    "场景原文",
)

# 汉字（判断"摘录是否中文"）；英文输出过滤还要连同全角标点一起拦。
_CJK_CHARS = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_CJK_ANY = re.compile(r"[　-〿㐀-䶿一-鿿豈-﫿＀-￯]")
# 旧版兜底结构 function 自带"第k章："前缀，拼改写目标时去掉以免重复
_CHAPTER_PREFIX = re.compile(r"^(?:第\s*\d+\s*章[：:]\s*|Chapter\s+\d+:\s*)")
# 脱敏占位（见 coldstart.reference_analysis.Desensitizer）：判断摘录语言前先去掉
_PLACEHOLDER = re.compile(
    r"【(?:人物|地点|势力|功法|物品|名词)[A-Z]+】"
    r"|\[(?:Character|Place|Faction|Technique|Item|Name) [A-Z]+\]"
)

_DDL = """
CREATE TABLE IF NOT EXISTS reference_blueprints (
    id          TEXT PRIMARY KEY,
    status      TEXT NOT NULL CHECK(status IN ('analyzing','analyzed','failed','applied')),
    data_json   TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(data_json)),
    error       TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
)
"""

_SLOT_ALIASES = {
    "主角": "protagonist",
    "男主": "protagonist",
    "女主": "protagonist",
    "hero": "protagonist",
    "对手": "rival",
    "宿敌": "rival",
    "竞争者": "rival",
    "盟友": "ally",
    "伙伴": "ally",
    "同伴": "ally",
    "friend": "ally",
    "companion": "ally",
    "导师": "mentor",
    "师父": "mentor",
    "师傅": "mentor",
    "teacher": "mentor",
    "情感线": "love_interest",
    "恋人": "love_interest",
    "爱人": "love_interest",
    "love": "love_interest",
    "romance": "love_interest",
    "love interest": "love_interest",
    "反派": "antagonist",
    "大反派": "antagonist",
    "villain": "antagonist",
}


class BlueprintStateError(ValueError):
    """蓝图当前状态不允许该操作（API 映射 409）。"""


class BlueprintNotFoundError(LookupError):
    """蓝图不存在（API 映射 404）。"""


# ── 小工具 ───────────────────────────────────────────────────────────────────


def _is_english(language: Any) -> bool:
    return str(language or "").lower().replace("_", "-").startswith("en")


def has_cjk(text: Any) -> bool:
    """是否含汉字（用于摘录语言过滤）。"""
    return bool(_CJK_CHARS.search(str(text or "")))


def has_cjk_text(text: Any) -> bool:
    return bool(_CJK_ANY.search(str(text or "")))


def clip(value: Any, limit: int, *, ellipsis: bool = True) -> str:
    """压缩空白并截断；非标量（dict/list）视为空。"""
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return ""
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    if not ellipsis or limit < 2:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def _strip_markers(text: str) -> str:
    # 删一个标记可能拼出另一个（"本章本章任务任务"），删到稳定为止
    while True:
        cleaned = text
        for marker in ROUTING_MARKERS:
            cleaned = cleaned.replace(marker, "")
        if cleaned == text:
            return text.strip()
        text = cleaned


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _string_list(value: Any, *, item_limit: int, max_items: int) -> list[str]:
    if isinstance(value, str):
        value = [part for part in re.split(r"[\n;；、,，|/]+", value)]
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        text = clip(item, item_limit)
        if text and text not in out:
            out.append(text)
        if len(out) >= max_items:
            break
    return out


def normalize_slot(raw: Any) -> str:
    text = str(raw or "").strip().lower().replace("-", "_")
    if text in SLOT_TYPES:
        return text
    if text.replace("_", " ") in _SLOT_ALIASES:
        return _SLOT_ALIASES[text.replace("_", " ")]
    # 先认规范槽名（"main antagonist" 不能被别名 hero/love 抢走），再认别名
    for slot in SLOT_TYPES:
        if slot != "other" and slot in text:
            return slot
    for alias, slot in _SLOT_ALIASES.items():
        if alias in text:
            return slot
    return "other"


def normalize_hook(raw: Any, kind: str) -> str:
    """钩子类型归一：枚举 key / 中文名 / 关键词 → key，否则 'other'。"""
    text = str(raw or "").strip()
    if not text:
        return "other"
    key = text.lower().replace("-", "_").replace(" ", "_")
    enum = OPENING_HOOK_TYPES if kind == "opening" else ENDING_HOOK_TYPES
    if key in enum:
        return key
    return normalize_hook_type(text, kind)


def _hook_text(key: str, english: bool) -> str:
    """钩子展示名：中文用 craft.hooks 的中文名，英文用 key（hook_label 只有中文）。"""
    if not key or key == "other":
        return ""
    return key.replace("_", " ") if english else hook_label(key)


def _hook_menu_text(key: str, english: bool) -> str:
    """路由块里给规划模型看的钩子：英文只给 key，中文给 ``key(中文名)``。"""
    if not key or key == "other" or english:
        return key or "other"
    return f"{key}({hook_label(key)})"


# ── 宽容模型（分析解析器与 apply 共用；不合法字段降级而不是整体失败）──────────


Text20 = Annotated[str, BeforeValidator(lambda v: clip(v, 20, ellipsis=False))]
Text40 = Annotated[str, BeforeValidator(lambda v: clip(v, 40, ellipsis=False))]
Text120 = Annotated[str, BeforeValidator(lambda v: clip(v, 120))]
Text200 = Annotated[str, BeforeValidator(lambda v: clip(v, 200))]
Text300 = Annotated[str, BeforeValidator(lambda v: clip(v, 300))]
Text600 = Annotated[str, BeforeValidator(lambda v: clip(v, 600))]
Text2000 = Annotated[str, BeforeValidator(lambda v: clip(v, 2000, ellipsis=False))]


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


class AdaptationSetting(_Lenient):
    premise: Text2000 = ""
    world_setting: Text2000 = ""
    power_system: Text2000 = ""
    protagonist: Text2000 = ""
    main_conflict: Text2000 = ""
    opening_hook: Text2000 = ""
    target_audience: Text2000 = ""
    tone: Text2000 = ""
    power_ranks: list[str] = Field(default_factory=list)

    @field_validator("power_ranks", mode="before")
    @classmethod
    def _ranks(cls, value):
        return _string_list(value, item_limit=40, max_items=30)


class AdaptationCharacter(_Lenient):
    slot: str = "other"
    name: Text40 = ""
    identity: Text300 = ""
    lie: Text300 = ""
    want: Text300 = ""
    need: Text300 = ""
    relation: Text300 = ""

    @field_validator("slot", mode="before")
    @classmethod
    def _slot(cls, value):
        return normalize_slot(value)


class ChapterGoal(_Lenient):
    index: int = Field(ge=1)
    goal: Text300 = ""
    beats: list[str] = Field(default_factory=list)

    @field_validator("beats", mode="before")
    @classmethod
    def _beats(cls, value):
        return _string_list(value, item_limit=120, max_items=6)


def _lenient_items(model: type[BaseModel], value: Any, *, limit: int) -> list[dict]:
    if not isinstance(value, list):
        return []
    out: list[dict] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        try:
            out.append(model.model_validate(dict(item)).model_dump())
        except (ValidationError, TypeError, ValueError):
            continue
        if len(out) >= limit:
            break
    return out


class Adaptation(_Lenient):
    title: Text120 = ""
    summary: Text600 = ""
    setting: AdaptationSetting = Field(default_factory=AdaptationSetting)
    characters: list[dict] = Field(default_factory=list)
    chapter_goals: list[dict] = Field(default_factory=list)

    @field_validator("setting", mode="before")
    @classmethod
    def _setting(cls, value):
        return value if isinstance(value, Mapping) else {}

    @field_validator("characters", mode="before")
    @classmethod
    def _characters(cls, value):
        return _lenient_items(AdaptationCharacter, value, limit=12)

    @field_validator("chapter_goals", mode="before")
    @classmethod
    def _goals(cls, value):
        seen: set[int] = set()
        out = []
        for item in _lenient_items(ChapterGoal, value, limit=60):
            if item["index"] in seen or not item["goal"]:
                continue
            seen.add(item["index"])
            out.append(item)
        return sorted(out, key=lambda g: g["index"])


def function_goal(chapter: Mapping[str, Any], language: str) -> str:
    """蓝图章 function → 兜底改写目标（按语言）。"""
    function = _CHAPTER_PREFIX.sub("", clip(chapter.get("function"), 280))
    index = chapter.get("index") or "?"
    if _is_english(language):
        if function and not has_cjk_text(function):
            return f"Rebuild reference beat {index} in this story's own terms: {function}"
        return f"Rebuild reference beat {index} with this story's own characters and setting."
    if function:
        return f"按新故事改写参考第{index}章的结构功能：{function}"
    return f"按新故事改写参考第{index}章的结构功能"


def normalize_adaptation(
    raw: Any,
    *,
    chapters: Sequence[Mapping[str, Any]] | None = None,
    language: str = "zh-CN",
) -> dict:
    """宽容校验一套改写方案；chapter_goals 补齐到覆盖蓝图每一章 index。

    不是对象或没有任何可用内容时抛 ``ValueError``（中文原因）。
    """
    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if not isinstance(raw, Mapping):
        raise ValueError("改写方案格式不正确")
    try:
        value = Adaptation.model_validate(dict(raw)).model_dump()
    except ValidationError as exc:
        raise ValueError("改写方案格式不正确") from exc
    setting = value["setting"]
    if not (value["title"] or value["summary"] or any(setting.get(k) for k in SETTING_KEYS)):
        raise ValueError("改写方案内容为空")
    if not value["title"]:
        value["title"] = clip(value["summary"], 40) or (
            "Adaptation" if _is_english(language) else "改写方案"
        )
    if chapters:
        indexes = [int(c.get("index") or 0) for c in chapters if int(c.get("index") or 0) >= 1]
        goals = {g["index"]: g["goal"] for g in value["chapter_goals"] if g["index"] in indexes}
        beats_map = {
            g["index"]: g["beats"]
            for g in value["chapter_goals"]
            if g["index"] in indexes and g.get("beats")
        }
        by_index = {int(c.get("index") or 0): c for c in chapters}
        value["chapter_goals"] = [
            (
                {
                    "index": i,
                    "goal": goals.get(i) or function_goal(by_index[i], language),
                    "beats": beats_map[i],
                }
                if i in beats_map
                else {"index": i, "goal": goals.get(i) or function_goal(by_index[i], language)}
            )
            for i in sorted(set(indexes))
        ]
    else:
        value["chapter_goals"] = [
            (
                {"index": g["index"], "goal": g["goal"], "beats": g["beats"]}
                if g.get("beats")
                else {"index": g["index"], "goal": g["goal"]}
            )
            for g in value["chapter_goals"]
        ]
    return value


def normalize_chapter(raw: Any, index: int) -> dict:
    """蓝图逐章结构项的宽容归一（polarity/turning_point/钩子枚举/情绪 ≤20 字）。"""
    item = raw if isinstance(raw, Mapping) else {}
    polarity = normalize_polarity(item.get("polarity"))
    return {
        "index": int(index),
        "function": clip(item.get("function"), 200),
        "polarity": polarity,
        "turning_point": normalize_turning_point(item.get("turning_point")),
        "opening_hook_type": normalize_hook(item.get("opening_hook_type"), "opening"),
        "hook_type": normalize_hook(item.get("hook_type"), "ending"),
        "target_emotion": clip(item.get("target_emotion"), 20, ellipsis=False),
        "beats": _string_list(item.get("beats"), item_limit=120, max_items=6),
        "summary": clip(item.get("summary"), 300),
    }


# ── 存储 ─────────────────────────────────────────────────────────────────────


def ensure_table(conn: sqlite3.Connection) -> None:
    """懒建表；只在本函数自己开启了事务时提交，不吞调用方的事务。"""
    opened = conn.in_transaction
    conn.execute(_DDL)
    if not opened and conn.in_transaction:
        conn.commit()


def _default_data() -> dict[str, Any]:
    return {
        "content_language": "zh-CN",
        "blueprint_chapters": 20,
        "progress": {"stage": "structure", "done": 0, "total": 0},
        "books": [],
        "metrics": {},
        "style_profile": {},
        "style_anchors": [],
        "character_slots": [],
        "setting_archetype": {},
        "chapters": [],
        "adaptations": [],
        "rewrite_hints": None,
        "applied": None,
        "degraded": {
            "structure": False,
            "style": False,
            "archetype": False,
            "adaptation": False,
            "reasons": {"structure": None, "style": None, "archetype": None, "adaptation": None},
        },
    }


def _load_data(raw: Any) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def book_meta(index: int, book: Mapping[str, Any]) -> dict[str, Any]:
    text = book.get("text")
    chars = len(text) if isinstance(text, str) else book.get("chars")
    try:
        chars = int(chars or 0)
    except (TypeError, ValueError):
        chars = 0
    try:
        total = int(book.get("chapters_total") or 0)
    except (TypeError, ValueError):
        total = 0
    role = str(book.get("role") or "all")
    return {
        "index": index,
        "title": clip(book.get("title"), 100) or f"参考书{index + 1}",
        "role": role if role in ("all", "structure", "style", "setting") else "all",
        "chars": chars,
        "chapters_total": total,
    }


def _record_from_row(row: sqlite3.Row, *, status: str, error: Any) -> dict[str, Any]:
    data = {**_default_data(), **_load_data(row["data_json"])}
    data.pop("source_names", None)
    return {
        **data,
        "id": row["id"],
        "status": status,
        "error": error,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def create_blueprint(
    conn: sqlite3.Connection,
    *,
    content_language: str,
    blueprint_chapters: int,
    books: Sequence[Mapping[str, Any]],
) -> dict:
    """插入一行 analyzing 蓝图并返回 record；``books`` 可带原文，原文不落库。"""
    ensure_table(conn)
    blueprint_id = new_id("rbp")
    data = _default_data()
    data["content_language"] = str(content_language or "zh-CN")
    data["blueprint_chapters"] = int(blueprint_chapters)
    items = [b.model_dump() if hasattr(b, "model_dump") else b for b in books or []]
    data["books"] = [book_meta(i, b) for i, b in enumerate(items) if isinstance(b, Mapping)]
    data["source_names"] = []
    conn.execute(
        "INSERT INTO reference_blueprints(id, status, data_json) VALUES(?, 'analyzing', ?)",
        (blueprint_id, _dump(data)),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM reference_blueprints WHERE id=?",
        (blueprint_id,),
    ).fetchone()
    return _record_from_row(row, status="analyzing", error=None)


def _analysis_running(blueprint_id: str) -> bool:
    try:
        from ..coldstart.reference_analysis import is_analysis_running
    except Exception:
        return False
    try:
        return bool(is_analysis_running(blueprint_id))
    except Exception:
        return False


def _recently_updated(row: sqlite3.Row) -> bool:
    try:
        updated = calendar.timegm(time.strptime(str(row["updated_at"]), "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError, IndexError, KeyError):
        return False
    return time.time() - updated < STALE_GRACE_SECONDS


def _record(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    status, error = row["status"], row["error"]
    if status == "analyzing" and not _analysis_running(row["id"]) and not _recently_updated(row):
        # 进程重启/线程崩溃留下的 analyzing 行：读到即判失败，前端可重新上传。
        status, error = "failed", INTERRUPTED_ERROR
        opened = conn.in_transaction
        conn.execute(
            "UPDATE reference_blueprints SET status='failed', error=?, updated_at=datetime('now')"
            " WHERE id=? AND status='analyzing'",
            (INTERRUPTED_ERROR, row["id"]),
        )
        if not opened:
            conn.commit()
    return _record_from_row(row, status=status, error=error)


def get_blueprint(conn: sqlite3.Connection, blueprint_id: str) -> dict | None:
    ensure_table(conn)
    row = conn.execute(
        "SELECT * FROM reference_blueprints WHERE id=?",
        (str(blueprint_id),),
    ).fetchone()
    return _record(conn, row) if row is not None else None


def latest_blueprint(conn: sqlite3.Connection) -> dict | None:
    ensure_table(conn)
    row = conn.execute(
        "SELECT * FROM reference_blueprints ORDER BY created_at DESC, id DESC LIMIT 1"
    ).fetchone()
    return _record(conn, row) if row is not None else None


def raw_blueprint_data(conn: sqlite3.Connection, blueprint_id: str) -> dict | None:
    """内部读取：含 ``source_names`` 的完整 data（不做中断判定）。"""
    ensure_table(conn)
    row = conn.execute(
        "SELECT data_json FROM reference_blueprints WHERE id=?",
        (str(blueprint_id),),
    ).fetchone()
    return _load_data(row["data_json"]) if row is not None else None


def update_blueprint(
    conn: sqlite3.Connection,
    blueprint_id: str,
    *,
    status: str | None = None,
    error: str | None = None,
    data_updates: dict | None = None,
) -> None:
    """合并写 data_json 顶层键 + updated_at，并提交。

    给了 ``status`` 时 error 一并覆盖（None 即清空）；只给 ``error`` 时只改 error。
    """
    if status is not None and status not in STATUSES:
        raise ValueError(f"未知的蓝图状态：{status}")
    ensure_table(conn)
    row = conn.execute(
        "SELECT data_json FROM reference_blueprints WHERE id=?",
        (str(blueprint_id),),
    ).fetchone()
    if row is None:
        raise BlueprintNotFoundError("蓝图不存在")
    data = _load_data(row["data_json"])
    if data_updates:
        data.update(data_updates)
    sets = ["data_json=?", "updated_at=datetime('now')"]
    params: list[Any] = [_dump(data)]
    if status is not None:
        sets += ["status=?", "error=?"]
        params += [status, error]
    elif error is not None:
        sets.append("error=?")
        params.append(error)
    conn.execute(
        f"UPDATE reference_blueprints SET {', '.join(sets)} WHERE id=?",
        (*params, str(blueprint_id)),
    )
    conn.commit()


# ── apply ────────────────────────────────────────────────────────────────────


def normalize_chapters(data: Mapping[str, Any]) -> list[dict]:
    out: list[dict] = []
    seen: set[int] = set()
    for position, item in enumerate(data.get("chapters") or [], 1):
        if not isinstance(item, Mapping):
            continue
        try:
            index = int(item.get("index") or position)
        except (TypeError, ValueError):
            index = position
        if index < 1 or index in seen:
            continue
        seen.add(index)
        out.append(normalize_chapter(item, index))
    return sorted(out, key=lambda c: c["index"])


def _apply_setting(conn, setting: Mapping[str, Any], report: dict) -> None:
    for key in SETTING_KEYS:
        value = str(setting.get(key) or "").strip()[:2000]
        if value:
            set_meta(conn, key, value)
            report["setting_keys"].append(key)


def _apply_power_ranks(conn, setting: Mapping[str, Any], report: dict, english: bool) -> None:
    system = str(setting.get("power_system") or "").strip()[:2000]
    ranks: list[str] = []
    for rank in setting.get("power_ranks") or []:
        name = str(rank or "").strip()[:40]
        if name and name not in ranks:
            ranks.append(name)
    ranks = ranks[:30]
    if not ranks or not system:
        return
    if not _table_exists(conn, "power_ranks"):
        report["skipped"].append("项目缺少等级表，未写入等级体系")
        return
    if _table_exists(conn, "character_power_log"):
        referenced = conn.execute(
            "SELECT 1 FROM character_power_log WHERE rank_id IN (SELECT id FROM power_ranks) LIMIT 1"
        ).fetchone()
        if referenced is not None:
            report["skipped"].append("现有等级已被人物境界记录引用，未替换等级体系")
            return
    conn.execute("DELETE FROM power_ranks")
    for order, name in enumerate(ranks, 1):
        conn.execute(
            "INSERT INTO power_ranks(id, system_name, rank_name, rank_order) VALUES(?, ?, ?, ?)",
            (new_id("prk"), system, name, order),
        )
    report["power_ranks"] = len(ranks)


def _motivation(char: Mapping[str, Any], english: bool) -> str | None:
    labels = (
        (("want", "Wants"), ("need", "Truly needs"), ("lie", "Lie they believe"))
        if english
        else (("want", "想要"), ("need", "真正需要"), ("lie", "自我谎言"))
    )
    sep, colon = ("; ", ": ") if english else ("；", "：")
    parts = [f"{label}{colon}{char.get(key)}" for key, label in labels if char.get(key)]
    return sep.join(parts) or None


_CARD_KEYS = ("lie", "want", "need", "relation")


def _character_name(char: Mapping[str, Any]) -> str:
    return str(char.get("name") or "").strip()[:40]


def _entity_referenced(conn: sqlite3.Connection, entity_id: str) -> bool:
    """外键关闭时的手动引用检查：任何外键指向 entities 的表（人物卡片除外）里有该实体。"""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for table in tables:
        if table == "character_cards":
            continue
        quoted = '"' + table.replace('"', '""') + '"'
        for fk in conn.execute(f"PRAGMA foreign_key_list({quoted})").fetchall():
            # 列序：id, seq, table, from, to, on_update, on_delete, match
            if fk[2] != "entities" or fk[4] not in (None, "id"):
                continue
            column = '"' + str(fk[3]).replace('"', '""') + '"'
            if (
                conn.execute(
                    f"SELECT 1 FROM {quoted} WHERE {column}=? LIMIT 1",
                    (entity_id,),
                ).fetchone()
                is not None
            ):
                return True
    return False


def _remove_stale_characters(
    conn, blueprint_id: str, keep: set[str], report: dict, *, cards_ok: bool
) -> None:
    """重放即覆盖：撤掉本蓝图上次新建、本次方案已不包含的人物（连同卡片）。

    已被正文或设定引用的保留（外键开启时靠删除失败判断，关闭时手动查引用表），
    并在 report.skipped 里说明。作者自建或被复用的同名实体不带本蓝图 id，不会动。
    """
    rows = conn.execute(
        "SELECT id, canonical_name FROM entities WHERE entity_type='character'"
        " AND json_extract(detail_json, '$.source')='reference_blueprint'"
        " AND json_extract(detail_json, '$.blueprint_id')=?",
        (blueprint_id,),
    ).fetchall()
    stale = [row for row in rows if row["canonical_name"] not in keep]
    if not stale:
        return
    foreign_keys = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    for row in stale:
        name = row["canonical_name"]
        kept = f"上次应用的人物「{name}」已被正文或设定引用，未删除"
        if not foreign_keys and _entity_referenced(conn, row["id"]):
            report["skipped"].append(kept)
            continue
        savepoint = f"rbp_char_{uuid.uuid4().hex[:8]}"
        conn.execute(f"SAVEPOINT {savepoint}")
        try:
            if cards_ok:
                conn.execute("DELETE FROM character_cards WHERE entity_id=?", (row["id"],))
            conn.execute("DELETE FROM entities WHERE id=?", (row["id"],))
        except sqlite3.IntegrityError:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            report["skipped"].append(kept)
            continue
        conn.execute(f"RELEASE SAVEPOINT {savepoint}")


def _apply_characters(
    conn, blueprint_id: str, characters: list[dict], report: dict, english: bool
) -> None:
    named = [c for c in characters if _character_name(c)]
    entities_ok = _table_exists(conn, "entities")
    cards_ok = _table_exists(conn, "character_cards")
    if entities_ok:
        _remove_stale_characters(
            conn, blueprint_id, {_character_name(c) for c in named}, report, cards_ok=cards_ok
        )
    if not named:
        return
    if not entities_ok:
        report["skipped"].append("项目缺少实体表，未写入人物")
        return
    if not cards_ok:
        report["skipped"].append("项目缺少人物卡片表，未写入人物卡片")
    handled: set[str] = set()
    for char in named:
        name = _character_name(char)
        if name in handled:
            continue
        handled.add(name)
        row = conn.execute(
            "SELECT id, entity_type FROM entities WHERE canonical_name=?",
            (name,),
        ).fetchone()
        if row is not None and row["entity_type"] != "character":
            report["skipped"].append(f"「{name}」已作为非人物实体存在，未写入人物")
            continue
        if row is not None:
            entity_id = row["id"]
            report["entities_reused"] += 1
            if not any(char.get(key) for key in _CARD_KEYS):
                # 方案没给这个人物任何卡片内容：不拿空值覆盖已有卡片（与设定跳过空值一致）
                continue
        else:
            entity_id = new_id("ent")
            detail = {
                "source": "reference_blueprint",
                "blueprint_id": blueprint_id,
                "slot": char.get("slot") or "other",
                "identity": char.get("identity") or "",
            }
            conn.execute(
                "INSERT INTO entities(id, canonical_name, entity_type, detail_json)"
                " VALUES(?, ?, 'character', ?)",
                (entity_id, name, _dump(detail)),
            )
            report["entities_created"] += 1
        if not cards_ok:
            continue
        arc = [
            {"stage": stage, "text": char.get(stage)}
            for stage in ("lie", "need")
            if char.get(stage)
        ]
        conn.execute(
            "INSERT INTO character_cards(id, entity_id, arc_stages, motivation, relationships, updated_at)"
            " VALUES(?, ?, ?, ?, ?, datetime('now'))"
            " ON CONFLICT(entity_id) DO UPDATE SET arc_stages=excluded.arc_stages,"
            " motivation=excluded.motivation, relationships=excluded.relationships,"
            " updated_at=datetime('now')",
            (
                new_id("ccd"),
                entity_id,
                _dump(arc),
                _motivation(char, english),
                char.get("relation") or None,
            ),
        )
        report["character_cards"] += 1


def _apply_anchors(
    conn,
    blueprint_id: str,
    data: Mapping[str, Any],
    *,
    rights_confirmed: bool,
    language: str,
    report: dict,
) -> None:
    if not _table_exists(conn, "style_anchors"):
        report["skipped"].append("项目缺少文风锚点表，未写入文风锚点")
        return
    tag = SOURCE_NOTE_TAG.format(id=blueprint_id)
    # 重放即覆盖：先撤掉本蓝图上次写入的锚点（未确认权利时同样撤掉，不再注入）。
    removed = conn.execute(
        "DELETE FROM style_anchors WHERE source_note LIKE ?",
        (f"%{tag}%",),
    ).rowcount
    if not rights_confirmed:
        report["skipped"].append(RIGHTS_SKIPPED)
        if removed > 0:
            report["skipped"].append(f"已撤下本蓝图之前写入的 {removed} 段文风锚点")
        return
    english = _is_english(language)
    books = {int(b.get("index") or 0): b for b in data.get("books") or [] if isinstance(b, Mapping)}
    skipped_language = 0
    for anchor in data.get("style_anchors") or []:
        if not isinstance(anchor, Mapping):
            continue
        content = str(anchor.get("content") or "").strip()
        if not 50 <= len(content) <= 2000:
            continue
        # 先去掉脱敏占位：中文占位【人物A】会让英文摘录看起来"含汉字"
        probe = _PLACEHOLDER.sub("", content)
        if english:
            matches = not has_cjk(probe)
        else:
            matches = has_cjk(probe) and language_matches(probe, language)
        if not matches:
            skipped_language += 1
            continue
        emotion = clip(anchor.get("emotion"), 50, ellipsis=False) or (
            "neutral" if english else "中性"
        )
        try:
            book_index = int(anchor.get("book_index") or 0)
        except (TypeError, ValueError):
            book_index = 0
        book_title = (
            clip((books.get(book_index) or {}).get("title"), 60) or f"参考书{book_index + 1}"
        )
        chapter_no = anchor.get("chapter_no") or "?"
        conn.execute(
            "INSERT INTO style_anchors(id, emotion, title, content, language, source_type,"
            " source_note, rights_confirmed, profile_tags) VALUES(?, ?, ?, ?, ?, 'user', ?, 1, '[]')",
            (
                f"anchor_{uuid.uuid4().hex[:12]}",
                emotion,
                f"《{book_title}》第{chapter_no}章摘录（已脱敏）",
                content,
                language,
                f"参考书拆解（已脱敏）{tag}",
            ),
        )
        report["style_anchors"] += 1
    if skipped_language:
        report["skipped"].append(f"{skipped_language} 段摘录与项目语言不一致，未写入文风锚点")


def _next_chapter(conn: sqlite3.Connection, project_id: str) -> int:
    try:
        from ..app.chapter_suggest import next_chapter_no

        return max(1, int(next_chapter_no(conn, project_id)[0]))
    except (sqlite3.Error, TypeError, ValueError, ImportError):
        return 1


def _resolve_placeholders(text: Any, characters: list[dict], english: bool) -> str:
    """将残留的【人物A】【地点A】【势力E】等脱敏占位符替换为新故事角色或通用叙事词。"""
    s = str(text or "")
    if not s or not _PLACEHOLDER.search(s):
        return s
    protagonist = next(
        (
            str(c.get("name") or "").strip()
            for c in characters
            if c.get("slot") == "protagonist" and c.get("name")
        ),
        "",
    )
    others = [
        str(c.get("name") or "").strip()
        for c in characters
        if c.get("slot") != "protagonist" and c.get("name")
    ]

    def _repl(match: re.Match) -> str:
        token = match.group(0)
        if token.startswith("【人物") or token.lower().startswith("[character"):
            if token in ("【人物A】", "[Character A]", "[character a]"):
                return protagonist or ("the protagonist" if english else "主角")
            if token in ("【人物B】", "[Character B]", "[character b]") and others:
                return others[0]
            return "a key figure" if english else "相关人物"
        if token.startswith("【地点") or token.lower().startswith("[place"):
            return "the scene" if english else "该处"
        if token.startswith("【势力") or token.lower().startswith("[faction"):
            return "the opposing faction" if english else "各方势力"
        if token.startswith("【功法") or token.lower().startswith("[ability"):
            return "a core technique" if english else "核心手段"
        if token.startswith("【物品") or token.lower().startswith("[item"):
            return "a key item" if english else "关键信物"
        return "the key element" if english else "关键事物"

    return _PLACEHOLDER.sub(_repl, s)


def apply_blueprint(
    conn: sqlite3.Connection,
    blueprint_id: str,
    *,
    project_id: str,
    adaptation_index: int | None,
    adaptation: Mapping[str, Any] | BaseModel | None,
    rights_confirmed: bool,
) -> dict:
    """把选中/编辑后的方案写进项目（单事务），返回 ApplyReport。

    可重复执行：设定覆盖、等级整体替换、人物按名复用、本蓝图锚点先删后插。
    """
    ensure_table(conn)
    row = conn.execute(
        "SELECT * FROM reference_blueprints WHERE id=?",
        (str(blueprint_id),),
    ).fetchone()
    if row is None:
        raise BlueprintNotFoundError("蓝图不存在")
    record = _record(conn, row)
    if record["status"] not in ("analyzed", "applied"):
        if record["status"] == "failed":
            raise BlueprintStateError("蓝图分析失败，请重新上传参考书")
        raise BlueprintStateError("蓝图尚未分析完成")
    data = _load_data(row["data_json"])
    chapters = normalize_chapters(data)
    analysis_language = str(data.get("content_language") or "zh-CN")
    raw_adaptations = data.get("adaptations")
    adaptations: list[Any] = raw_adaptations if isinstance(raw_adaptations, list) else []
    if adaptation is not None:
        chosen = normalize_adaptation(adaptation, chapters=chapters, language=analysis_language)
    elif adaptation_index is not None:
        if not 0 <= int(adaptation_index) < len(adaptations):
            raise ValueError("改写方案序号超出范围，请重新选择")
        chosen = normalize_adaptation(
            adaptations[int(adaptation_index)],
            chapters=chapters,
            language=analysis_language,
        )
    else:
        raise ValueError("请选择一套改写方案或提交编辑后的方案")

    language = project_content_language(conn)
    english = _is_english(language)
    report: dict[str, Any] = {
        "setting_keys": [],
        "power_ranks": 0,
        "entities_created": 0,
        "entities_reused": 0,
        "character_cards": 0,
        "style_anchors": 0,
        "skipped": [],
        "start_chapter": 1,
    }
    owns = not conn.in_transaction
    savepoint = f"rbp_apply_{uuid.uuid4().hex[:8]}"
    conn.execute("BEGIN IMMEDIATE" if owns else f"SAVEPOINT {savepoint}")
    try:
        _apply_setting(conn, chosen["setting"], report)
        _apply_power_ranks(conn, chosen["setting"], report, english)
        _apply_characters(conn, str(blueprint_id), chosen["characters"], report, english)
        _apply_anchors(
            conn,
            str(blueprint_id),
            data,
            rights_confirmed=bool(rights_confirmed),
            language=language,
            report=report,
        )
        start = _next_chapter(conn, project_id)
        report["start_chapter"] = start
        applied_at = _now()
        goals = {g["index"]: g["goal"] for g in chosen["chapter_goals"]}
        beats_by_idx = {g["index"]: g["beats"] for g in chosen["chapter_goals"] if g.get("beats")}
        chars = chosen["characters"]
        analysis_en = _is_english(analysis_language)
        applied_doc = {
            "id": str(blueprint_id),
            "applied_at": applied_at,
            "content_language": analysis_language,
            "start_chapter": start,
            "style_profile": data.get("style_profile")
            if isinstance(data.get("style_profile"), dict)
            else {},
            "metrics": data.get("metrics") if isinstance(data.get("metrics"), dict) else {},
            "setting_archetype": (
                data.get("setting_archetype")
                if isinstance(data.get("setting_archetype"), dict)
                else {}
            ),
            "characters": chars,
            "chapters": [
                {
                    "index": c["index"],
                    "chapter": start + c["index"] - 1,
                    "goal": _resolve_placeholders(
                        goals.get(c["index"]) or function_goal(c, analysis_language),
                        chars,
                        analysis_en,
                    ),
                    "function": _resolve_placeholders(c["function"], chars, analysis_en),
                    "polarity": c["polarity"],
                    "turning_point": c["turning_point"],
                    "opening_hook_type": c["opening_hook_type"],
                    "hook_type": c["hook_type"],
                    "target_emotion": c["target_emotion"],
                    "beats": [
                        _resolve_placeholders(b, chars, analysis_en)
                        for b in (beats_by_idx.get(c["index"]) or c["beats"])
                    ],
                }
                for c in chapters
            ],
        }
        set_meta(conn, APPLIED_META_KEY, _dump(applied_doc))
        if (
            adaptation is not None
            and adaptation_index is not None
            and 0 <= int(adaptation_index) < len(adaptations)
        ):
            adaptations[int(adaptation_index)] = chosen
            data["adaptations"] = adaptations
        data["applied"] = {
            "adaptation_index": None if adaptation_index is None else int(adaptation_index),
            "start_chapter": start,
            "applied_at": applied_at,
            "report": report,
        }
        conn.execute(
            "UPDATE reference_blueprints SET status='applied', error=NULL, data_json=?,"
            " updated_at=datetime('now') WHERE id=?",
            (_dump(data), str(blueprint_id)),
        )
        if owns:
            conn.commit()
        else:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
    except Exception:
        if owns:
            conn.rollback()
        else:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise
    return report


# ── 消费方读取（规划 / 起草）─────────────────────────────────────────────────


def _str_dict(value: Any, *, limit: int = 400) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(item, (list, tuple)):
            items = _string_list(list(item), item_limit=limit, max_items=12)
            if items:
                out[str(key)] = items
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            out[str(key)] = item
        else:
            text = clip(item, limit)
            if text:
                out[str(key)] = text
    return out


def load_applied_blueprint(conn: sqlite3.Connection | None) -> dict | None:
    """读 ``meta_kv["reference_blueprint_json"]``；坏 JSON / 缺表 / 缺键 → None。"""
    if conn is None:
        return None
    try:
        raw = get_meta(conn, APPLIED_META_KEY)
    except (sqlite3.Error, TypeError, KeyError, IndexError):
        return None
    if not raw:
        return None
    try:
        doc = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("chapters"), list):
        return None
    try:
        start = max(1, int(doc.get("start_chapter") or 1))
    except (TypeError, ValueError):
        start = 1
    characters = []
    for item in doc.get("characters") or []:
        if isinstance(item, Mapping):
            try:
                characters.append(AdaptationCharacter.model_validate(dict(item)).model_dump())
            except ValidationError:
                continue
    content_lang = str(doc.get("content_language") or "zh-CN")
    is_en = _is_english(content_lang)
    chapters: list[dict] = []
    seen: set[int] = set()
    for position, item in enumerate(doc["chapters"], 1):
        if not isinstance(item, Mapping):
            continue
        try:
            index = int(item.get("index") or position)
            chapter = int(item.get("chapter") or (start + index - 1))
        except (TypeError, ValueError):
            continue
        if index < 1 or chapter < 1 or chapter in seen:
            continue
        seen.add(chapter)
        base = normalize_chapter(item, index)
        base.pop("summary", None)
        base["function"] = _resolve_placeholders(base.get("function"), characters, is_en)
        base["beats"] = [
            _resolve_placeholders(b, characters, is_en) for b in base.get("beats") or []
        ]
        goal_str = _resolve_placeholders(clip(item.get("goal"), 300), characters, is_en)
        chapters.append({**base, "chapter": chapter, "goal": goal_str})
    chapters.sort(key=lambda c: c["chapter"])
    return {
        "id": str(doc.get("id") or ""),
        "applied_at": str(doc.get("applied_at") or ""),
        "content_language": content_lang,
        "start_chapter": start,
        "style_profile": _str_dict(doc.get("style_profile")),
        "metrics": _str_dict(doc.get("metrics")),
        "setting_archetype": _str_dict(doc.get("setting_archetype")),
        "characters": characters,
        "chapters": chapters,
    }


def _window(blueprint: Mapping[str, Any], start: int, horizon: int) -> list[dict]:
    end = int(start) + max(0, int(horizon))
    return [c for c in blueprint["chapters"] if int(start) <= c["chapter"] < end]


def blueprint_window(conn: sqlite3.Connection, start_chapter: int, horizon: int) -> list[dict]:
    blueprint = load_applied_blueprint(conn)
    return _window(blueprint, start_chapter, horizon) if blueprint is not None else []


def _visible(value: Any, english: bool, limit: int) -> str:
    """规划/起草可见值：截断、剔除路由标记；英文模式丢弃含 CJK 的值。"""
    text = _strip_markers(clip(value, limit))
    if english and has_cjk_text(text):
        return ""
    return text


def _visible_list(values: Any, english: bool, limit: int, max_items: int) -> list[str]:
    out = []
    for item in values or []:
        text = _visible(item, english, limit)
        if text and text not in out:
            out.append(text)
        if len(out) >= max_items:
            break
    return out


_STYLE_KEYS = (
    "narrative_pov",
    "sentence_rhythm",
    "dialogue_style",
    "chapter_end_habit",
    "payoff_pattern",
)
_ARCHETYPE_KEYS = ("world_type", "conflict_engine", "opening_situation", "growth_loop")


def story_context(conn: sqlite3.Connection, language: str) -> dict | None:
    """给 ``_setting_context`` 的精简摘要（序列化后 ≤3000 字符）。"""
    blueprint = load_applied_blueprint(conn)
    if blueprint is None:
        return None
    english = _is_english(language)
    style = blueprint["style_profile"]
    style_points: dict[str, Any] = {}
    for key in _STYLE_KEYS:
        text = _visible(style.get(key), english, 120)
        if text:
            style_points[key] = text
    for key, limit in (("techniques", 4), ("avoid", 3)):
        items = _visible_list(style.get(key), english, 80, limit)
        if items:
            style_points[key] = items
    archetype_src = blueprint["setting_archetype"]
    archetype: dict[str, Any] = {}
    for key in _ARCHETYPE_KEYS:
        text = _visible(archetype_src.get(key), english, 160)
        if text:
            archetype[key] = text
    ladder = _visible_list(archetype_src.get("power_ladder"), english, 30, 12)
    if ladder:
        archetype["power_ladder"] = ladder
    characters = []
    for char in blueprint["characters"]:
        entry = {
            "slot": char.get("slot") or "other",
            "name": _visible(char.get("name"), english, 40),
            "identity": _visible(char.get("identity"), english, 120),
        }
        if entry["name"] or entry["identity"]:
            characters.append(entry)
    overview = []
    for chapter in blueprint["chapters"]:
        text = _visible(chapter.get("function") or chapter.get("goal"), english, 80)
        if text:
            overview.append(
                f"Chapter {chapter['chapter']}: {text}"
                if english
                else f"第{chapter['chapter']}章：{text}"
            )
    context: dict[str, Any] = {
        "note": (
            "Learn structure and craft from the reference only; rebuild every character, "
            "setting and name for this story."
            if english
            else "参考书只提供结构与技法；人物、设定一律按本项目改写，不得出现原书名词"
        ),
        "style": style_points,
        "setting_archetype": archetype,
        "characters": characters,
        "structure_overview": overview,
    }

    def size() -> int:
        return len(json.dumps(context, ensure_ascii=False))

    while size() > 3000 and context["structure_overview"]:
        context["structure_overview"].pop()
    if size() > 3000:
        for section in ("setting_archetype", "style"):
            for key, value in list(context[section].items()):
                if isinstance(value, str):
                    context[section][key] = clip(value, 50)
    while size() > 3000 and context["characters"]:
        context["characters"].pop()
    if size() > 3000:
        context["style"] = {}
        context["setting_archetype"] = {}
    return context


def _polarity_text(polarity: str | None, english: bool) -> str:
    if not polarity:
        return ""
    if english:
        return f"polarity {polarity}"
    label = {"+": "扬", "-": "抑", "±": "抑扬交错"}.get(polarity, "")
    return f"极性 {polarity}（{label}）" if label else f"极性 {polarity}"


def _turning_text(turning: str | None, english: bool) -> str:
    if not turning:
        return ""
    if english:
        return f"turning point: {turning}"
    return "转折：" + {"action": "行动", "revelation": "揭示"}.get(turning, turning)


def render_volume_block(conn: sqlite3.Connection, start: int, end: int, language: str) -> str:
    blueprint = load_applied_blueprint(conn)
    if blueprint is None:
        return ""
    english = _is_english(language)
    chapters = [c for c in blueprint["chapters"] if int(start) <= c["chapter"] <= int(end)]
    if not chapters:
        return ""
    first, last = chapters[0]["chapter"], chapters[-1]["chapter"]
    lines = [
        f"## Reference Structure (Chapters {first}–{last})"
        if english
        else f"## 参考书结构骨架（第{first}–{last}章）"
    ]
    for chapter in chapters:
        function = (
            _visible(chapter.get("function"), english, 120)
            or _visible(chapter.get("goal"), english, 120)
            or ("structural beat" if english else "结构推进")
        )
        polarity = _polarity_text(chapter.get("polarity"), english)
        if english:
            lines.append(
                f"- Chapter {chapter['chapter']}: {function}"
                + (f" ({polarity})" if polarity else "")
            )
        else:
            lines.append(
                f"- 第{chapter['chapter']}章：{function}" + (f"（{polarity}）" if polarity else "")
            )
    return "\n".join(lines)


def render_route_block(conn: sqlite3.Connection, start: int, horizon: int, language: str) -> str:
    chapters = blueprint_window(conn, start, horizon)
    if not chapters:
        return ""
    english = _is_english(language)
    lines = [
        "## Reference Beats by Chapter (match their rhythm, polarity and hooks; rebuild all "
        "characters and settings for this story and never reuse the source's names)"
        if english
        else "## 参考书逐章节拍（对齐其节奏、极性与钩子；人物与设定一律按新故事改写，不得出现原书名词）"
    ]
    for chapter in chapters:
        goal = _visible(chapter.get("goal"), english, 160)
        function = _visible(chapter.get("function"), english, 120)
        emotion = _visible(chapter.get("target_emotion"), english, 20)
        beats = _visible_list(chapter.get("beats"), english, 80, 6)
        opening = _hook_menu_text(chapter.get("opening_hook_type") or "other", english)
        ending = _hook_menu_text(chapter.get("hook_type") or "other", english)
        if english:
            parts = [f"- Chapter {chapter['chapter']}"]
            if goal:
                parts.append(f"rewrite target: {goal}")
            if function:
                parts.append(f"function: {function}")
            parts += [
                p
                for p in (
                    _polarity_text(chapter.get("polarity"), True),
                    _turning_text(chapter.get("turning_point"), True),
                )
                if p
            ]
            parts.append(f"opening hook: {opening}; ending hook: {ending}")
            if emotion:
                parts.append(f"target_emotion: {emotion}")
            if beats:
                parts.append("beats: " + " -> ".join(beats))
            lines.append(" | ".join(parts))
        else:
            parts = [f"- 第{chapter['chapter']}章"]
            if goal:
                parts.append(f"改写目标：{goal}")
            if function:
                parts.append(f"结构功能：{function}")
            parts += [
                p
                for p in (
                    _polarity_text(chapter.get("polarity"), False),
                    _turning_text(chapter.get("turning_point"), False),
                )
                if p
            ]
            parts.append(f"开篇钩子：{opening}；章末钩子：{ending}")
            if emotion:
                parts.append(f"目标情绪：{emotion}")
            if beats:
                parts.append("节拍：" + " → ".join(beats))
            lines.append("｜".join(parts))
    return "\n".join(lines)


def _route_beats(chapter: Mapping[str, Any], english: bool, hook_text: str) -> list[dict]:
    texts = _visible_list(chapter.get("beats"), english, 120, 6)
    generic = (
        [
            "Carry forward the situation and make the immediate objective clear.",
            "A choice or reversal pushes the chapter's structural function forward.",
            hook_text,
        ]
        if english
        else ["承接局势，明确本章短期目标", "以选择或反转推进本章结构功能", hook_text]
    )
    texts = texts + generic[len(texts) :]
    count = len(texts)
    beats = []
    for i, summary in enumerate(texts):
        if i == 0:
            beat_type, level = "setup", "hard"
        elif i == count - 1:
            beat_type, level = "hook", "hard"
        elif i == count - 2:
            beat_type, level = "turn", "hard"
        else:
            beat_type, level = "tension_point", "soft"
        beats.append(
            {
                "seq": i + 1,
                "beat_type": beat_type,
                "summary": summary,
                "value_axis": None,
                "constraint_level": level,
            }
        )
    return beats


def fallback_route_chapters(
    conn: sqlite3.Connection,
    start: int,
    horizon: int,
    language: str,
) -> list[dict] | None:
    """窗口内蓝图章 → 合法的 ChapterPlanDraft dict；无蓝图返回 None，未覆盖的章不返回。"""
    blueprint = load_applied_blueprint(conn)
    if blueprint is None:
        return None
    from ..planning.models import ChapterPlanDraft  # 懒加载：planning 包初始化较重

    english = _is_english(language)
    out: list[dict] = []
    for chapter in _window(blueprint, start, horizon):
        function = _visible(chapter.get("function"), english, 160)
        goal = (
            _visible(chapter.get("goal"), english, 300)
            or function
            or function_goal(chapter, "en-US" if english else "zh-CN")
        )
        opening = chapter.get("opening_hook_type")
        ending = chapter.get("hook_type")
        opening = opening if opening in OPENING_HOOK_TYPES else "other"
        ending = ending if ending in ENDING_HOOK_TYPES else "other"
        label = _hook_text(ending, english)
        number = chapter["chapter"]
        if english:
            hook_text = (
                f"End Chapter {number} on a {label} hook that demands the next move."
                if label
                else f"End Chapter {number} with a new question that demands the next move."
            )
        else:
            hook_text = (
                f"第{number}章末以「{label}」钩子逼出下一步行动"
                if label
                else f"第{number}章末出现一个迫使主角继续行动的新问题"
            )
        title = clip(function or goal, 30)
        draft = {
            "chapter": chapter["chapter"],
            "title": title,
            "goal": goal,
            "must_advance": [function] if function else [],
            "success_criteria": (
                [
                    "Deliver this chapter's structural function",
                    "Create a concrete reason to continue",
                ]
                if english
                else ["完成本章的结构功能", "章末形成下一步行动动力"]
            ),
            "hook_text": hook_text,
            "target_emotion": _visible(chapter.get("target_emotion"), english, 20) or None,
            "opening_hook_type": opening,
            "hook_type": ending,
            "expectation_score": 4 if ending != "other" else 3,
            "beats": _route_beats(chapter, english, hook_text),
            "polarity": chapter.get("polarity"),
            "turning_point": chapter.get("turning_point"),
        }
        try:
            out.append(ChapterPlanDraft.model_validate(draft).model_dump(mode="json"))
        except ValidationError:
            continue
    return out


# ── craft 扩展钩子：draft_brief ──────────────────────────────────────────────


def draft_brief(
    conn: sqlite3.Connection, chapter: int, workspace: dict, *, language: str, cfg: Any
) -> str:
    """``## 参考书写法`` 块：叙事/节奏/对话、技法、本章定位（含钩子）、节拍、避免。

    纯 DB 读、确定性、不调 LLM；块内无空行（批量连写按 ``\\n\\n`` 去重）。
    """
    try:
        chapter = int(chapter)
    except (TypeError, ValueError):
        return ""
    if conn is None or chapter < 1:
        return ""
    blueprint = load_applied_blueprint(conn)
    if blueprint is None:
        return ""
    english = _is_english(language)
    limit = 160 if english else 80
    style = blueprint["style_profile"]
    lines: list[str] = []

    voice = [
        (label, _visible(style.get(key), english, limit))
        for key, label in (
            (
                ("narrative_pov", "Narration"),
                ("sentence_rhythm", "rhythm"),
                ("dialogue_style", "dialogue"),
            )
            if english
            else (
                ("narrative_pov", "叙事"),
                ("sentence_rhythm", "节奏"),
                ("dialogue_style", "对话"),
            )
        )
    ]
    voice = [(label, text) for label, text in voice if text]
    if voice:
        if english:
            lines.append("- " + "; ".join(f"{label}: {text}" for label, text in voice))
        else:
            lines.append("- " + "；".join(f"{label}：{text}" for label, text in voice))
    techniques = _visible_list(style.get("techniques"), english, limit, 4)
    if techniques:
        lines.append(
            ("- Techniques: " + "; ".join(techniques))
            if english
            else ("- 技法：" + "；".join(techniques))
        )

    total = len(blueprint["chapters"])
    current = next((c for c in blueprint["chapters"] if c["chapter"] == chapter), None)
    if current is not None:
        function = _visible(current.get("function"), english, limit) or _visible(
            current.get("goal"), english, limit
        )
        extras = [
            p
            for p in (
                _polarity_text(current.get("polarity"), english),
                _turning_text(current.get("turning_point"), english),
            )
            if p
        ]
        # 钩子并在带拍号的定位行里：批量连写按整行去重，单独的钩子行在后续章会被当成重复删掉
        opening = _hook_text(current.get("opening_hook_type") or "", english)
        ending = _hook_text(current.get("hook_type") or "", english)
        hooks = []
        if opening:
            hooks.append(f"opening hook: {opening}" if english else f"开篇钩子：{opening}")
        if ending:
            hooks.append(f"ending hook: {ending}" if english else f"章末钩子：{ending}")
        if english:
            slot = f"- Position: reference beat {current['index']}/{total}"
            if function:
                slot += f" - {function}"
            if extras:
                slot += "; " + "; ".join(extras)
            if hooks:
                slot += "; " + "; ".join(hooks)
        else:
            slot = f"- 本章定位：第 {current['index']}/{total} 拍"
            if function:
                slot += f"——{function}"
            if extras:
                slot += "，" + "，".join(extras)
            if hooks:
                slot += "；" + "；".join(hooks)
        lines.append(slot)
        beats = _visible_list(current.get("beats"), english, limit, 6)
        if beats:
            lines.append(
                ("- Structure beats: " + " -> ".join(beats))
                if english
                else ("- 结构节拍：" + " → ".join(beats))
            )
    avoid = _visible_list(style.get("avoid"), english, limit, 2)
    if avoid:
        lines.append(
            ("- Avoid: " + "; ".join(avoid)) if english else ("- 避免：" + "；".join(avoid))
        )

    if not lines:
        return ""
    heading = (
        "## Reference Craft (learn technique and rhythm only; never copy the source's "
        "characters, plot or wording)"
        if english
        else "## 参考书写法（只学技法与节奏，不照搬原书人物、情节与措辞）"
    )
    return heading + "\n" + "\n".join(lines)
