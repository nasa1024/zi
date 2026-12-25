"""伏笔结算（P1#6，inkos settler/hook-arbiter 同构）。

mention/advance 二分防假回收：
- mention 只记 last_mentioned_chapter，**不改 state**——「被提及 ≠ 被推进」
- advance/payoff 必须有逐字 evidence（空白归一后是终稿子串），否则降为 mention
- 新伏笔不许 LLM 直接建档：先与未解伏笔做字符 bigram Jaccard 确定性仲裁
  （≥0.5 映射为旧伏笔 mention；≤0.25 自动建档 origin='settle'；中间带拒绝）
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from ..control_plane.llm.tiers import ModelTier
from ..ids import new_id
from ..text_metrics import chapter_window

_OPEN_STATES = ("planted", "reinforced", "misled", "overdue")
_MAP_THRESHOLD = 0.5  # ≥ 此值：映射为既有伏笔的 mention
_NEW_THRESHOLD = 0.25  # ≤ 此值：自动建档；(0.25, 0.5) 拒绝（疑似重述）
_MAX_EVALUATED = 20  # 每章交给结算员评估的未解伏笔上限

_SETTLE_SYSTEM = """\
你是 NovelForge 的伏笔结算员。对照「未解伏笔列表」审读本章终稿，判定每条伏笔在本章的遭遇：
- mention：被提及/暗示，但剧情没有实质推进
- advance：有实质推进（新线索浮现/逼近真相/相关冲突升级）
- payoff：完全兑现回收（真相揭开/承诺兑现/反转落地）
未在本章出现的伏笔不要输出。advance/payoff 必须给 evidence（逐字摘自终稿原文，10-80字）。
列表标签仅供参考：长线/短线/微线=承诺跨度；读者可见=读者已知的悬问，仅作者知=暗线；
父承诺=外层承诺（后开先关：内层未收时，外层通常还不是 payoff）。
另外：若本章埋下了列表之外的新伏笔（明示的未解之谜/预言/反常细节），列入 new_hooks
（label ≤20字、description ≤80字、entity=关联角色名可空）；没有则空数组。
输出 JSON 对象（不要其他说明）：
{"settlements":[{"id":"fs_xxx","action":"mention|advance|payoff","evidence":"原文片段"}],
 "new_hooks":[{"label":"...","description":"...","entity":"..."}]}
"""

# 英文项目的结算 prompt：JSON 键与 action 枚举同中文版（解析/写回不分语言）；
# label/description 用作品语言写，否则账本里的中文条目会以中文混进英文起草 prompt。
_SETTLE_SYSTEM_EN = """\
You are NovelForge's foreshadowing settler. Read the chapter's final text against the "open foreshadowing" list and decide what happened to each item in this chapter:
- mention: referred to or hinted at, but the plot did not really move it
- advance: moved in a real way (a new clue surfaces / the truth comes closer / the related conflict escalates)
- payoff: fully resolved (the truth is revealed / the promise is kept / the reversal lands)
Do not output items that do not appear in this chapter. advance/payoff need evidence (copied verbatim from the final text, 5-30 words).
List tags are for reference only: long/short/micro = the promise's span; reader-visible = a question the reader already knows, author-only = an undercurrent; parent promise = the outer promise (last opened, first closed: while an inner promise is still open, the outer one is usually not yet a payoff).
Also, if this chapter plants a new foreshadowing item that is not on the list (an explicit unsolved mystery, prophecy or odd detail), put it in new_hooks (label at most 8 words, description at most 30 words, entity = the related character name, may be empty); otherwise use an empty array. Write label and description in the language of the text, and spell proper nouns exactly as they appear in the text.
Output a JSON object (no other commentary):
{"settlements":[{"id":"fs_xxx","action":"mention|advance|payoff","evidence":"verbatim text"}],
 "new_hooks":[{"label":"...","description":"...","entity":"..."}]}
"""


def _settle_english(conn: sqlite3.Connection, chapter: int) -> bool:
    """项目写作语言是否为英文；读不出 profile 时按中文（旧行为）。"""
    try:
        from ..writing_profiles import get_project_writing_profile

        profile = get_project_writing_profile(conn, chapter=chapter)
        language = str((profile or {}).get("content_language") or "")
    except Exception:
        return False
    return language.lower().replace("_", "-").startswith("en")


def settle_foreshadow(
    gateway,
    tier: str,
    conn: sqlite3.Connection,
    chapter: int,
    draft_text: str,
    *,
    max_new_hooks: int = 2,
) -> dict:
    """章末伏笔结算。返回报告 dict（落 detail_json["foreshadow_settle"]）。

    解析/调用失败抛异常，由调用方（orchestrator 结算块降级保护）处理。
    """
    report: dict[str, Any] = {
        "mentions": 0,
        "advances": 0,
        "payoffs": 0,
        "new_created": [],
        "rejected": [],
        "dropped_no_evidence": 0,
    }
    open_rows = _evaluated_open_rows(conn, draft_text)
    english = _settle_english(conn, chapter)

    data = _call_settler(gateway, tier, open_rows, chapter, draft_text, english=english)
    if data is None:
        raise RuntimeError("伏笔结算输出不可解析")

    open_ids = {r["id"] for r in open_rows}
    draft_norm = _norm_ws(draft_text)

    for s in data.get("settlements") or []:
        if not isinstance(s, dict):
            continue
        fs_id = str(s.get("id") or "")
        action = str(s.get("action") or "")
        if fs_id not in open_ids or action not in ("mention", "advance", "payoff"):
            continue
        evidence = str(s.get("evidence") or "").strip()
        # 确定性闸门（防假回收）：advance/payoff 证据必须在终稿中找到
        if action in ("advance", "payoff") and (
            not evidence or _norm_ws(evidence) not in draft_norm
        ):
            report["dropped_no_evidence"] += 1
            action, evidence = "mention", ""
        _apply_settlement(conn, fs_id, action, chapter, evidence)
        report[action + "s"] += 1

    created = 0
    for h in data.get("new_hooks") or []:
        if not isinstance(h, dict):
            continue
        # 英文标签/描述按词写，字符上限放宽，免得截在词中间
        label = str(h.get("label") or "").strip()[: 80 if english else 40]
        desc = str(h.get("description") or "").strip()[: 400 if english else 200]
        if not label:
            continue
        best_id, best_sim = _best_match(label + " " + desc, open_rows, english=english)
        if best_sim >= _MAP_THRESHOLD and best_id:
            _apply_settlement(conn, best_id, "mention", chapter, "")
            report["mentions"] += 1
        elif best_sim <= _NEW_THRESHOLD and created < max_new_hooks:
            _create_foreshadow(conn, label, desc, chapter, h.get("entity"))
            report["new_created"].append(label)
            created += 1
        else:
            report["rejected"].append(label)
    conn.commit()
    return report


def _evaluated_open_rows(conn: sqlite3.Connection, draft_text: str) -> list[dict]:
    """The ≤20 open promises the settler evaluates this chapter (v22/F1).

    Priority: promises the final draft visibly references (label/short
    description, see ``promise_ledger.DraftMatcher``) → reader-visible before
    hidden → longest untouched first (so dormant long lines that the drafter
    was reminded about are never starved by the cap) → oldest → id.
    """
    from .promise_ledger import DraftMatcher, last_touch_chapter

    ph = ",".join("?" * len(_OPEN_STATES))
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT f.id, f.label, f.description, f.state, f.due_chapter, f.planted_chapter,"
                "       f.last_mentioned_chapter, f.last_advanced_chapter,"
                "       f.line_type, f.visibility, p.label AS parent_label,"
                "       e.canonical_name AS entity_name"
                " FROM foreshadow f LEFT JOIN entities e ON e.id = f.related_entity_id"
                " LEFT JOIN foreshadow p ON p.id = f.parent_id"
                f" WHERE f.state IN ({ph})",
                _OPEN_STATES,
            ).fetchall()
        ]
    except sqlite3.OperationalError:  # v22 之前的库：无承诺列，保留旧口径
        return [
            dict(r)
            for r in conn.execute(
                "SELECT f.id, f.label, f.description, f.state, f.due_chapter,"
                "       e.canonical_name AS entity_name"
                " FROM foreshadow f LEFT JOIN entities e ON e.id = f.related_entity_id"
                f" WHERE f.state IN ({ph})"
                f" ORDER BY f.planted_chapter LIMIT {_MAX_EVALUATED}",
                _OPEN_STATES,
            ).fetchall()
        ]
    matcher = DraftMatcher(draft_text)
    rows.sort(
        key=lambda r: (
            not matcher.mentions(r["label"], r["description"]),
            r.get("visibility") != "reader",
            last_touch_chapter(r),
            r.get("planted_chapter") or 0,
            str(r["id"]),
        )
    )
    return rows[:_MAX_EVALUATED]


_LINE_TAGS = {"long": "长线", "short": "短线", "micro": "微线"}
_VISIBILITY_TAGS = {"reader": "读者可见", "hidden": "仅作者知"}


_LINE_TAGS_EN = {"long": "long", "short": "short", "micro": "micro"}
_VISIBILITY_TAGS_EN = {"reader": "reader-visible", "hidden": "author-only"}


def _fs_line_en(r: dict) -> str:
    line = f"- id={r['id']} label={r['label']} description={r['description']}"
    tags = [
        t
        for t in (
            _LINE_TAGS_EN.get(r.get("line_type") or ""),
            _VISIBILITY_TAGS_EN.get(r.get("visibility") or ""),
        )
        if t
    ]
    if tags:
        line += f" [{' · '.join(tags)}]"
    if r.get("due_chapter"):
        line += f" (due chapter {r['due_chapter']})"
    if r.get("entity_name"):
        line += f" (character: {r['entity_name']})"
    if r.get("parent_label"):
        line += f" (parent promise: {r['parent_label']})"
    return line


def _fs_line(r: dict) -> str:
    line = f"- id={r['id']} label={r['label']} 描述={r['description']}"
    tags = [
        t
        for t in (
            _LINE_TAGS.get(r.get("line_type") or ""),
            _VISIBILITY_TAGS.get(r.get("visibility") or ""),
        )
        if t
    ]
    if tags:
        line += f"［{'·'.join(tags)}］"
    if r.get("due_chapter"):
        line += f"（第{r['due_chapter']}章到期）"
    if r.get("entity_name"):
        line += f"（角色：{r['entity_name']}）"
    if r.get("parent_label"):
        line += f"（父承诺：{r['parent_label']}）"
    return line


# ── LLM 调用与解析 ────────────────────────────────────────────────────────────


def _parse_settle_json(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _call_settler(
    gateway,
    tier: str,
    open_rows: list[dict],
    chapter: int,
    draft_text: str,
    *,
    english: bool = False,
) -> dict | None:
    from ..control_plane.llm.provider import Message

    try:
        mt = ModelTier(tier)
    except ValueError:
        mt = ModelTier.FAST
    # 整章窗口：常见章长原样给，超长才保留首尾（回收/钩子多在章尾）。不加 stable 前缀——
    # 结算 system prompt 独有，加了永远不会命中前缀缓存（同 dedup 仲裁的取舍）。
    excerpt = chapter_window(draft_text, english=english)
    if english:
        fs_lines = "\n".join(_fs_line_en(r) for r in open_rows) or "(no open foreshadowing)"
        user = f"## Open foreshadowing\n{fs_lines}\n\n## Chapter {chapter} final text\n{excerpt}"
        system = _SETTLE_SYSTEM_EN
    else:
        fs_lines = "\n".join(_fs_line(r) for r in open_rows) or "（当前没有未解伏笔）"
        user = f"## 未解伏笔列表\n{fs_lines}\n\n## 本章（第 {chapter} 章）终稿（节选）\n{excerpt}"
        system = _SETTLE_SYSTEM
    # P2#14：FAST 默认、解析失败升 MID 抢救（结算不值得烧 STRONG）。
    result = gateway.generate_validated(
        mt,
        [Message(role="user", content=user)],
        parse=_parse_settle_json,
        system=system,
        max_tokens=2048,
        max_tier=ModelTier.MID,
    )
    return result.value


# ── 确定性写回 ────────────────────────────────────────────────────────────────


def _apply_settlement(conn, fs_id: str, action: str, chapter: int, evidence: str) -> None:
    if action == "mention":
        conn.execute(
            "UPDATE foreshadow SET last_mentioned_chapter=?, updated_at=datetime('now') WHERE id=?",
            (chapter, fs_id),
        )
    elif action == "advance":
        conn.execute(
            "UPDATE foreshadow SET advance_count=advance_count+1,"
            " last_advanced_chapter=?, last_mentioned_chapter=?,"
            " state=CASE WHEN state='planted' THEN 'reinforced' ELSE state END,"
            " updated_at=datetime('now') WHERE id=?",
            (chapter, chapter, fs_id),
        )
    elif action == "payoff":
        conn.execute(
            "UPDATE foreshadow SET state='paid_off', paid_off_chapter=?,"
            " last_mentioned_chapter=?, updated_at=datetime('now') WHERE id=?",
            (chapter, chapter, fs_id),
        )
    conn.execute(
        "INSERT INTO foreshadow_log(id, foreshadow_id, chapter, action, evidence)"
        " VALUES(?,?,?,?,?)",
        (new_id("fsl"), fs_id, chapter, action, evidence or None),
    )


def _create_foreshadow(conn, label: str, desc: str, chapter: int, entity) -> None:
    entity_id = None
    if entity:
        row = conn.execute(
            "SELECT id FROM entities WHERE id=? OR canonical_name=? LIMIT 1",
            (str(entity), str(entity)),
        ).fetchone()
        entity_id = row["id"] if row else None
    fs_id = new_id("fs")
    try:
        # v22/F1：结算新发现的钩子默认是读者可见的短线（几章内应有回应）
        conn.execute(
            "INSERT INTO foreshadow(id, label, description, state, planted_chapter,"
            " related_entity_id, importance, origin, line_type, visibility)"
            " VALUES(?,?,?,'planted',?,?,2,'settle','short','reader')",
            (fs_id, label, desc, chapter, entity_id),
        )
    except sqlite3.OperationalError:  # v22 之前的库
        conn.execute(
            "INSERT INTO foreshadow(id, label, description, state, planted_chapter,"
            " related_entity_id, importance, origin)"
            " VALUES(?,?,?,'planted',?,?,2,'settle')",
            (fs_id, label, desc, chapter, entity_id),
        )
    conn.execute(
        "INSERT INTO foreshadow_log(id, foreshadow_id, chapter, action, evidence)"
        " VALUES(?,?,?,'plant',NULL)",
        (new_id("fsl"), fs_id, chapter),
    )


# ── 确定性仲裁（零 LLM）──────────────────────────────────────────────────────


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _bigrams(s: str) -> set:
    s = _norm_ws(s)
    return {s[i : i + 2] for i in range(len(s) - 1)} if len(s) > 1 else ({s} if s else set())


def _similarity(a: str, b: str, *, english: bool = False) -> float:
    if english:
        # 英文：字符 bigram 对不相关短语也有大量共同项（th/he/in/er），改用词级内容词 Jaccard
        from .promise_ledger import _content_tokens, _stem

        ba, bb = set(map(_stem, _content_tokens(a))), set(map(_stem, _content_tokens(b)))
    else:
        ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return 0.0
    return len(ba & bb) / len(ba | bb)


def _best_match(
    text: str, open_rows: list[dict], *, english: bool = False
) -> tuple[str | None, float]:
    best_id, best_sim = None, 0.0
    for r in open_rows:
        sim = _similarity(text, f"{r['label']} {r['description']}", english=english)
        if sim > best_sim:
            best_id, best_sim = r["id"], sim
    return best_id, best_sim
