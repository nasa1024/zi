"""Recall：结构化 SQL 召回 + FTS5 关键词召回 + 常驻 taboo（§06.3）。

gather_hard_context(entity_ids, as_of, conn) → RecallPack
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field

# 作品设定（story bible）的渲染顺序与中英文标签；键序固定，保证稳定前缀逐字节一致。
_BIBLE_FIELDS = (
    ("premise", "核心前提", "Premise"),
    ("world_setting", "世界观", "World"),
    ("protagonist", "主角", "Protagonist"),
    ("main_conflict", "主线冲突", "Central conflict"),
    ("power_system", "力量体系", "Power system"),
    ("tone", "基调", "Tone"),
    ("target_audience", "目标读者", "Audience"),
)
_ENTITY_TYPE_ZH = {
    "character": "人物",
    "location": "地点",
    "item": "物品",
    "faction": "势力",
    "concept": "概念",
}
_KNOWLEDGE_ZH = {
    "knows": "知道",
    "suspects": "怀疑",
    "unaware": "不知道",
    "misinformed": "被误导为",
}
_KNOWLEDGE_EN = {
    "knows": "knows",
    "suspects": "suspects",
    "unaware": "is unaware of",
    "misinformed": "has been misinformed about",
}


@dataclass
class RecallPack:
    """一次召回的全量上下文，传入 ChapterDraftSkill。

    power_states / numeric_facts 各只保留 as_of 时的最新一行，item_states 按 replay_items 口径
    折叠 item_log（持有人 + 数量），都带实体名（无名时渲染回退到 ID）。
    """

    story_bible: dict = field(default_factory=dict)  # 作者锁定的作品设定（固定键序）
    entities: list[dict] = field(default_factory=list)  # entities 行
    power_states: list[dict] = field(default_factory=list)  # character_power_log 最新
    knowledge_edges: list[dict] = field(default_factory=list)  # knowledge_edges
    item_states: list[dict] = field(default_factory=list)  # item_log 按物品折叠（持有人 + 数量）
    numeric_facts: list[dict] = field(default_factory=list)
    taboos: list[dict] = field(default_factory=list)  # 常驻禁忌（绝对不能写的）
    timeline_events: list[dict] = field(default_factory=list)
    keyword_hits: list[dict] = field(default_factory=list)  # FTS5 关键词命中
    canon_facts: list[dict] = field(default_factory=list)  # facts where status='canon'
    recent_beats: list[dict] = field(default_factory=list)  # 近几章尚未写成正文的计划 beats
    gimmick_rules: list[dict] = field(default_factory=list)
    chapter_summaries: list[dict] = field(
        default_factory=list
    )  # M2-②: 最近 N 章前情摘要（时间正序）
    prev_chapter_tail: str = ""  # 上一章正文末尾原文（按段落边界截取）
    volume_summary: str = ""  # M2-②: 本卷至今滚动摘要
    global_synopsis: str = ""  # M2-②: 全书至此梗概（meta_kv）
    similar_scenes: list[dict] = field(
        default_factory=list
    )  # §06.4.5 相似桥段（向量+词法 RRF，可选）

    def to_stable_context_str(self, language: str = "zh-CN") -> str:
        """慢变层：跨章基本不变的设定（作品设定/taboo/金手指/实体/canon 事实）。

        放在所有 prompt 的最前面作为**稳定前缀**——provider 前缀缓存
        （DeepSeek 自动 / Anthropic cache_control）按字节级前缀匹配命中，
        同章多次调用与多候选生成共享此前缀（M1-⑥）。
        底层 SQL 均带 ORDER BY，序列化输出确定性。
        """
        if str(language).startswith("en"):
            return self._stable_context_en()
        parts = []
        bible = self._story_bible_lines(english=False)
        if bible:
            parts.append(
                "## 作品设定（作者锁定，全书保持一致；不等于本章要揭示的内容）\n" + "\n".join(bible)
            )
        if self.taboos:
            parts.append(
                "## 常驻禁忌（绝对不可违反）\n" + _fmt_rows(self.taboos, ["rule_text", "reason"])
            )
        if self.gimmick_rules:
            parts.append(
                "## 金手指规则\n"
                + _fmt_rows(self.gimmick_rules, ["gimmick_name", "cooldown_chapters"])
            )
        if self.entities:
            parts.append("## 核心实体\n" + "\n".join(_entity_line(r, False) for r in self.entities))
        if self.canon_facts:
            parts.append(
                "## 既定事实（canon）\n"
                + "\n".join(_canon_line(r, False) for r in self.canon_facts)
            )
        return "\n\n".join(parts)

    def to_dynamic_context_str(self, language: str = "zh-CN") -> str:
        """快变层：逐章演进的世界状态，放在稳定前缀之后。

        前情摘要置于动态层最前——这是 LLM 最缺的叙事语境
        （硬状态管得住等级数值，管不住上一章的情绪余韵）。
        """
        if str(language).startswith("en"):
            return self._dynamic_context_en()
        parts = []
        if self.global_synopsis:
            parts.append(f"## 全书至此\n{self.global_synopsis}")
        if self.volume_summary:
            parts.append(f"## 本卷至今\n{self.volume_summary}")
        if self.chapter_summaries:
            lines = [f"  第{r['chapter']}章：{r['summary']}" for r in self.chapter_summaries]
            parts.append("## 前情摘要（近几章）\n" + "\n".join(lines))
        if self.prev_chapter_tail:
            parts.append(
                "## 上一章结尾（原文，已发生；本章紧接其后写，不要复述）\n" + self.prev_chapter_tail
            )
        if self.power_states:
            parts.append(
                "## 当前境界\n" + "\n".join(_power_line(r, False) for r in self.power_states)
            )
        if self.knowledge_edges:
            parts.append(
                "## 知情关系\n" + "\n".join(_knowledge_line(r, False) for r in self.knowledge_edges)
            )
        if self.item_states:
            parts.append(
                "## 道具持有\n" + "\n".join(_item_line(r, False) for r in self.item_states)
            )
        if self.numeric_facts:
            parts.append(
                "## 数值事实\n" + "\n".join(_numeric_line(r, False) for r in self.numeric_facts)
            )
        if self.timeline_events:
            parts.append(
                "## 时间线事件\n"
                + _fmt_rows(self.timeline_events, ["title", "chapter", "story_time_start"])
            )
        if self.keyword_hits:
            parts.append(
                "## 关键词召回段落\n" + _fmt_rows(self.keyword_hits, ["chapter", "snippet"])
            )
        if self.recent_beats:
            parts.append(
                "## 计划节拍（尚未写成正文）\n"
                + "\n".join(_beat_line(r, False) for r in self.recent_beats)
            )
        if self.similar_scenes:
            parts.append(
                "## 相似历史桥段（参照 / 避免自我重复）\n"
                + _fmt_rows(self.similar_scenes, ["chapter", "summary"])
            )
        return "\n\n".join(parts)

    def to_context_str(self, language: str = "zh-CN") -> str:
        """全量序列化 = 稳定层 + 动态层（保持单入口兼容）。"""
        stable = self.to_stable_context_str(language)
        dynamic = self.to_dynamic_context_str(language)
        return "\n\n".join(p for p in (stable, dynamic) if p)

    def _story_bible_lines(self, *, english: bool) -> list[str]:
        """作品设定渲染行；空设定返回空列表（整段不渲染）。"""
        bible = self.story_bible or {}
        lines: list[str] = []
        for key, zh_label, en_label in _BIBLE_FIELDS:
            value = str(bible.get(key) or "").strip()
            if key == "power_system":
                ranks = _ladder_text(bible.get("power_ranks"), english=english)
                if ranks:
                    if english:
                        ladder = f"ranks, weakest to strongest: {ranks}"
                        value = f"{value} ({ladder})" if value else ladder
                    else:
                        ladder = f"境界阶梯，由弱到强：{ranks}"
                        value = f"{value}（{ladder}）" if value else ladder
            if value:
                lines.append(f"- {en_label}: {value}" if english else f"- {zh_label}：{value}")
        hook = str(bible.get("opening_hook") or "").strip()
        if hook:
            lines.append(
                f"- Opening hook (Chapter 1 opening; the chapter contract wins on conflict): {hook}"
                if english
                else f"- 开篇钩子（第 1 章开篇，与本章契约冲突时以契约为准）：{hook}"
            )
        return lines

    def _stable_context_en(self) -> str:
        parts = []
        bible = self._story_bible_lines(english=True)
        if bible:
            parts.append(
                "## Story bible (author-locked; keep every chapter consistent; "
                "not a list of things to reveal now)\n" + "\n".join(bible)
            )
        if self.taboos:
            parts.append(
                "## Permanent taboos (never violate)\n"
                + _fmt_rows(
                    self.taboos,
                    ["rule_text", "reason"],
                )
            )
        if self.gimmick_rules:
            parts.append(
                "## Special-system rules\n"
                + _fmt_rows(
                    self.gimmick_rules,
                    ["gimmick_name", "cooldown_chapters"],
                )
            )
        if self.entities:
            parts.append(
                "## Core entities\n" + "\n".join(_entity_line(r, True) for r in self.entities)
            )
        if self.canon_facts:
            parts.append(
                "## Established canon facts\n"
                + "\n".join(_canon_line(r, True) for r in self.canon_facts)
            )
        return "\n\n".join(parts)

    def _dynamic_context_en(self) -> str:
        parts = []
        if self.global_synopsis:
            parts.append(f"## Story so far\n{self.global_synopsis}")
        if self.volume_summary:
            parts.append(f"## Volume so far\n{self.volume_summary}")
        if self.chapter_summaries:
            lines = [
                f"  Chapter {row['chapter']}: {row['summary']}" for row in self.chapter_summaries
            ]
            parts.append("## Recent chapter summaries\n" + "\n".join(lines))
        if self.prev_chapter_tail:
            parts.append(
                "## End of the previous chapter (verbatim, already happened; "
                "continue from here without retelling it)\n" + self.prev_chapter_tail
            )
        # (rows, 标题, 自然句渲染函数 | None, 通用 key=value 渲染的列)
        sections = (
            (self.power_states, "Current power states", _power_line, None),
            (self.knowledge_edges, "Knowledge relationships", _knowledge_line, None),
            (self.item_states, "Item ownership", _item_line, None),
            (self.numeric_facts, "Numeric facts", _numeric_line, None),
            (
                self.timeline_events,
                "Timeline events",
                None,
                ["title", "chapter", "story_time_start"],
            ),
            (self.keyword_hits, "Keyword recall excerpts", None, ["chapter", "snippet"]),
            (self.recent_beats, "Planned beats (not yet written)", _beat_line, None),
            (
                self.similar_scenes,
                "Similar earlier scenes (reference; avoid repetition)",
                None,
                ["chapter", "summary"],
            ),
        )
        for rows, title, fmt, keys in sections:
            if rows:
                body = "\n".join(fmt(r, True) for r in rows) if fmt else _fmt_rows(rows, keys or [])
                parts.append(f"## {title}\n" + body)
        return "\n\n".join(parts)


def _fmt_rows(rows: list, keys: list[str]) -> str:
    lines = []
    for r in rows:
        if isinstance(r, dict):
            vals = [f"{k}={r.get(k, '')}" for k in keys if r.get(k) is not None]
        else:
            vals = [f"{k}={getattr(r, k, '')}" for k in keys if getattr(r, k, None) is not None]
        lines.append("  " + ", ".join(vals))
    return "\n".join(lines) if lines else "  (无)"


def _ladder_text(ladders, *, english: bool) -> str:
    """力量阶梯：单一体系只写「A < B < C」，多个体系按体系名分组（标点随语言）。"""
    if not ladders:
        return ""
    if len(ladders) == 1:
        return " < ".join(ladders[0][1])
    if english:
        return "; ".join(f"{name}: {' < '.join(ranks)}" for name, ranks in ladders)
    return "；".join(f"{name}：{' < '.join(ranks)}" for name, ranks in ladders)


def _num(value) -> str:
    """数值去掉无意义的 .0（REAL 列取出为 float）。"""
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value)


def _who(row: dict, name_key: str, id_key: str) -> str:
    """实体名；没有名字（旧数据 / 手工构造）时回退到 ID。"""
    return str(row.get(name_key) or row.get(id_key) or "")


def _entity_line(row: dict, english: bool) -> str:
    etype = str(row.get("entity_type") or "")
    if not english:
        etype = _ENTITY_TYPE_ZH.get(etype, etype)
    notes = [etype] if etype else []
    aliases = [str(a) for a in (row.get("aliases") or []) if a]
    if aliases:
        notes.append(("aka: " if english else "别名：") + ("; " if english else "、").join(aliases))
    identity = str(row.get("identity") or "").strip()
    if identity:
        notes.append(("identity: " if english else "身份：") + identity)
    name = str(row.get("canonical_name") or "")
    if not notes:
        return f"  {name}"
    return f"  {name} ({'; '.join(notes)})" if english else f"  {name}（{'；'.join(notes)}）"


def _canon_line(row: dict, english: bool) -> str:
    subject, predicate, obj = (
        row.get("subject") or "",
        row.get("predicate") or "",
        row.get("object") or "",
    )
    return f"  {subject} · {predicate}: {obj}" if english else f"  {subject}·{predicate}：{obj}"


def _power_line(row: dict, english: bool) -> str:
    name = _who(row, "entity_name", "entity_id")
    rank = row.get("rank_name")
    if rank is None or rank == "":
        rank = f"rank {row.get('rank_order')}" if english else f"第 {row.get('rank_order')} 阶"
    since = row.get("change_chapter")
    has_since = isinstance(since, int) and since >= 1 and row.get("change_type") != "init"
    if english:
        return f"  {name}: {rank}" + (f" (since chapter {since})" if has_since else "")
    return f"  {name}：{rank}" + (f"（第{since}章起）" if has_since else "")


def _knowledge_line(row: dict, english: bool) -> str:
    name = _who(row, "knower_name", "knower_entity_id")
    state = str(row.get("knowledge_state") or "knows")
    secret = row.get("secret_key") or ""
    if english:
        return f"  {name} {_KNOWLEDGE_EN.get(state, state)}: {secret}"
    return f"  {name} {_KNOWLEDGE_ZH.get(state, state)}：{secret}"


def _item_line(row: dict, english: bool) -> str:
    item = _who(row, "item_name", "item_entity_id")
    change = str(row.get("change_type") or "")
    owner = _who(row, "owner_name", "owner_id")
    chapter = row.get("change_chapter")
    qty = row.get("qty")
    gone = row.get("gone")
    mult = f" ×{qty}" if isinstance(qty, int) and qty > 1 and not gone else ""
    gone_text = {
        "consume": ("consumed", "已消耗"),
        "destroy": ("destroyed", "已毁坏"),
        "lose": ("lost", "已遗失"),
    }
    if english:
        state = gone_text[change][0] if gone else (f"held by {owner}" if owner else "owner unknown")
        return f"  {item}{mult}: {state}" + (f" (since chapter {chapter})" if chapter else "")
    state = gone_text[change][1] if gone else (f"由 {owner} 持有" if owner else "持有者未明")
    return f"  {item}{mult}：{state}" + (f"（第{chapter}章起）" if chapter else "")


def _numeric_line(row: dict, english: bool) -> str:
    name = _who(row, "entity_name", "entity_id")
    metric, unit = row.get("metric_key") or "", row.get("unit") or ""
    value = _num(row.get("value"))
    chapter = row.get("as_of_chapter")
    if english:
        return f"  {name} · {metric}: {value} {unit}".rstrip() + (
            f" (as of chapter {chapter})" if chapter else ""
        )
    return f"  {name}·{metric}：{value}{unit}" + (f"（截至第{chapter}章）" if chapter else "")


def _beat_line(row: dict, english: bool) -> str:
    axis = row.get("value_axis")
    if english:
        return f"  Chapter {row.get('chapter')} [{row.get('beat_type')}] {row.get('summary')}" + (
            f" (value axis: {axis})" if axis else ""
        )
    return f"  第{row.get('chapter')}章 [{row.get('beat_type')}] {row.get('summary')}" + (
        f"（价值轴：{axis}）" if axis else ""
    )


# ── 召回函数 ──────────────────────────────────────────────────────────────────


def gather_hard_context(
    entity_ids: list[str],
    as_of: int,
    conn: sqlite3.Connection,
    *,
    keyword_query: str | None = None,
    max_keywords: int = 30,
    context_window: int = 5,
    summary_window: int = 5,
    enable_summaries: bool = True,
    embedder=None,
    enable_vector: bool = False,
    scene_query: str | None = None,
    vector_top_k: int = 8,
    rrf_k: int = 60,
) -> RecallPack:
    """结构化 SQL 召回（§06.3 硬上下文）。

    向量召回（§06.4.3）默认关：仅当 enable_vector 且传入 embedder 且 scene_query
    非空时，才检索相似 L2 场景（向量 + 词法 RRF 融合），写入 pack.similar_scenes。
    """
    pack = RecallPack()
    pack.story_bible = _fetch_story_bible(conn, as_of)

    if entity_ids:
        pack.entities = _fetch_entities(entity_ids, conn, as_of)
        pack.power_states = _fetch_power(entity_ids, as_of, conn)
        pack.knowledge_edges = _fetch_knowledge(entity_ids, as_of, conn)
        pack.item_states = _fetch_items(entity_ids, as_of, conn)
        pack.numeric_facts = _fetch_numeric(entity_ids, as_of, conn)

    pack.timeline_events = _fetch_timeline(as_of, conn)
    pack.taboos = _fetch_taboos(conn)
    pack.gimmick_rules = _fetch_gimmicks(as_of, conn)
    pack.recent_beats = _fetch_recent_beats(as_of, conn, context_window)
    pack.canon_facts = _fetch_canon_facts(entity_ids, as_of, conn)
    # 知情边与已渲染的 canon 宾语重复的行不进 prompt（同一句话出现两次）
    pack.knowledge_edges = _dedupe_knowledge(pack.knowledge_edges, pack.canon_facts)

    if as_of >= 1:
        pack.prev_chapter_tail = _fetch_prev_chapter_tail(as_of, conn)

    if enable_summaries:
        pack.chapter_summaries = _fetch_recent_summaries(as_of, conn, summary_window)
        # volume/global 摘要只保存「当前最新值」，没有历史版本可供 as-of 回放。
        # 历史查询宁可省略，也不将未来章节的滚动结果注入上下文。
        if as_of >= _latest_recall_chapter(conn):
            pack.volume_summary = _fetch_volume_summary(as_of, conn)
            pack.global_synopsis = _fetch_global_synopsis(conn)

    if keyword_query:
        pack.keyword_hits = _fts_search(keyword_query, as_of, max_keywords, conn)

    if enable_vector and embedder is not None and scene_query:
        try:
            pack.similar_scenes = search_similar_scenes(
                conn, embedder, scene_query, as_of, top_k=vector_top_k, rrf_k=rrf_k
            )
        except Exception:
            pack.similar_scenes = []  # 向量为增强、非主路：失败不影响硬召回

    return pack


# ── 向量召回：相似场景（§06.4.3）──────────────────────────────────────────────


def rrf_fuse(rank_lists: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    """客户端 Reciprocal Rank Fusion：只用排名（1-based），不归一化原始分（§06.4.3）。"""
    scores: dict[str, float] = {}
    for ranked in rank_lists:
        for rank, doc_id in enumerate(ranked, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)


def _lexical_rank_scenes_fallback(conn, query: str, as_of: int, limit: int) -> list[str]:
    """回退词法排名：供缺失或未填充 l2_scenes_fts 的旧库/直插测试夹具使用。"""
    from .embedding import _tokens

    q_tokens = set(_tokens(query))
    if not q_tokens:
        return []
    rows = conn.execute(
        "SELECT id, summary, scene_text FROM l2_scenes WHERE chapter<=?",
        (as_of,),
    ).fetchall()
    scored: list[tuple[str, int]] = []
    for r in rows:
        hay = (r["summary"] or "") + " " + (r["scene_text"] or "")
        hits = sum(1 for t in q_tokens if t in hay)
        if hits:
            scored.append((r["id"], hits))
    scored.sort(key=lambda x: x[1], reverse=True)
    return [sid for sid, _ in scored[:limit]]


def _lexical_rank_scenes(conn, query: str, as_of: int, limit: int) -> list[str]:
    """词法排名：基于 l2_scenes_fts 的 SQLite FTS5 BM25 索引检索，并严格按 as_of 过滤。"""
    import sqlite3

    from ..db.connection import project_tokenizer_context
    from ..tokenizer import tokenize

    query = (query or "").strip()[:500]
    if not query or limit <= 0:
        return []
    as_of = max(0, int(as_of))
    limit = int(limit)

    language, terms = project_tokenizer_context(conn)
    query_tokens: list[str] = []
    for token in tokenize(query, language, user_terms=terms).split():
        token = "".join(ch for ch in token.strip() if ch.isalnum() or ch == "_")[:64]
        if token and token not in query_tokens:
            query_tokens.append(token)
    if not query_tokens:
        return []

    # OR 召回优先，按 BM25 排序；逐 token 引号包裹避免 FTS5 语法错误与操作符注入。
    match_query = " OR ".join(f'"{token}"' for token in query_tokens[:30])
    try:
        rows = conn.execute(
            "SELECT scene_id FROM l2_scenes_fts"
            " WHERE l2_scenes_fts MATCH ? AND CAST(chapter AS INTEGER)<=?"
            " ORDER BY bm25(l2_scenes_fts) LIMIT ?",
            (match_query, as_of, limit),
        ).fetchall()
        if rows:
            return [r["scene_id"] for r in rows]
        # 索引表存在但为空时（如直接 INSERT l2_scenes 的遗留/测试夹具），安全回退。
        if conn.execute("SELECT 1 FROM l2_scenes_fts LIMIT 1").fetchone() is None:
            return _lexical_rank_scenes_fallback(conn, query, as_of, limit)
        return []
    except sqlite3.Error:
        return _lexical_rank_scenes_fallback(conn, query, as_of, limit)


def search_similar_scenes(
    conn,
    embedder,
    query: str,
    as_of: int,
    *,
    top_k: int = 8,
    rrf_k: int = 60,
) -> list[dict]:
    """相似 L2 场景召回：向量路 + 词法路 RRF 融合（§06.4.3）。

    Returns [{scene_id, chapter, summary, score}]，按融合分降序，最多 top_k。
    """
    from .vector_store import SceneVectorStore

    pool = max(top_k * 2, top_k)
    vec_ranked = [sid for sid, _ in SceneVectorStore(conn, embedder).search(query, as_of, pool)]
    lex_ranked = _lexical_rank_scenes(conn, query, as_of, pool)
    fused = rrf_fuse([vec_ranked, lex_ranked], k=rrf_k)[:top_k]
    if not fused:
        return []

    ids = [sid for sid, _ in fused]
    ph = ",".join("?" * len(ids))
    meta = {
        r["id"]: r
        for r in conn.execute(
            f"SELECT id, chapter, summary FROM l2_scenes WHERE id IN ({ph})", tuple(ids)
        ).fetchall()
    }
    out: list[dict] = []
    for sid, score in fused:
        m = meta.get(sid)
        if m is None:
            continue
        out.append(
            {
                "scene_id": sid,
                "chapter": m["chapter"],
                "summary": m["summary"] or "",
                "score": round(score, 6),
            }
        )
    return out


# ── 私有查询 ──────────────────────────────────────────────────────────────────


def _rows(conn, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _fetch_story_bible(conn, as_of: int) -> dict:
    """作者锁定的作品设定：meta_kv 文本设定 + power_ranks 力量阶梯。

    键序固定、SQL 带 ORDER BY，保证稳定前缀逐字节一致；空值跳过，表或键缺失返回空 dict。
    opening_hook 只属于第 1 章开篇（as_of==0），其余章节不带。
    """
    bible: dict = {}
    try:
        meta = {
            r["key"]: r["value"]
            for r in conn.execute(
                "SELECT key, value FROM meta_kv WHERE key IN"
                " ('premise','world_setting','protagonist','main_conflict',"
                "  'power_system','tone','target_audience','opening_hook')"
            ).fetchall()
        }
    except Exception:
        return {}
    for key, _zh, _en in _BIBLE_FIELDS:
        value = (meta.get(key) or "").strip()
        if value:
            bible[key] = value
    try:
        ladders: dict[str, list[str]] = {}
        for r in conn.execute(
            "SELECT system_name, rank_name FROM power_ranks ORDER BY system_name, rank_order"
        ).fetchall():
            ladders.setdefault(r["system_name"], []).append(r["rank_name"])
        if ladders:
            bible["power_ranks"] = [(name, ranks) for name, ranks in ladders.items()]
    except Exception:
        pass
    if as_of == 0:
        hook = (meta.get("opening_hook") or "").strip()
        if hook:
            bible["opening_hook"] = hook
    return bible


def _fetch_entities(ids: list[str], conn, as_of: int | None = None) -> list[dict]:
    ph = ",".join("?" * len(ids))
    rows = _rows(
        conn,
        f"SELECT id, canonical_name, entity_type, detail_json FROM entities WHERE id IN ({ph})"
        " ORDER BY entity_type, canonical_name, id",
        tuple(ids),
    )
    aliases: dict[str, list[str]] = {}
    try:
        alias_sql = (
            f"SELECT entity_id, alias FROM entity_aliases WHERE entity_id IN ({ph})"
            " AND alias_type<>'typo'"
        )
        params: tuple = tuple(ids)
        if as_of is not None:
            alias_sql += " AND (valid_from_chapter IS NULL OR valid_from_chapter<=?)"
            params += (as_of,)
        for r in conn.execute(
            alias_sql + " ORDER BY entity_id, valid_from_chapter, alias", params
        ).fetchall():
            aliases.setdefault(r["entity_id"], []).append(r["alias"])
    except Exception:
        pass  # 旧库无别名表时静默降级
    for row in rows:
        row["aliases"] = aliases.get(row["id"], [])
        row["identity"] = _entity_identity(row.get("detail_json"))
    return rows


def _entity_identity(detail_json) -> str:
    """detail_json 里的身份描述（reference_blueprint 等写入）；无或非法 JSON 返回空串。"""
    if not detail_json:
        return ""
    try:
        detail = json.loads(detail_json)
    except (TypeError, ValueError):
        return ""
    identity = detail.get("identity") if isinstance(detail, dict) else None
    return identity.strip() if isinstance(identity, str) else ""


def _latest_by(rows: list[dict], key_fn) -> list[dict]:
    """rows 已按时间升序：每个 key 只保留最后一行，保持首次出现的 key 顺序。"""
    latest: dict = {}
    for row in rows:
        latest[key_fn(row)] = row
    return list(latest.values())


def _fetch_power(ids: list[str], as_of: int, conn) -> list[dict]:
    ph = ",".join("?" * len(ids))
    rows = _rows(
        conn,
        f"SELECT p.entity_id, e.canonical_name AS entity_name, p.system_name, r.rank_name,"
        f" p.rank_order, p.change_chapter, p.change_type"
        f" FROM character_power_log p"
        f" LEFT JOIN entities e ON e.id=p.entity_id"
        f" LEFT JOIN power_ranks r ON r.id=p.rank_id"
        f" LEFT JOIN facts f ON f.id=p.source_fact_id"
        f" WHERE p.entity_id IN ({ph}) AND p.change_chapter<=?"
        f"   AND (p.source_fact_id IS NULL OR (f.status='canon' AND f.valid_from_chapter<=?))"
        f" ORDER BY e.canonical_name, p.entity_id, p.system_name, p.change_chapter, p.created_at, p.id",
        tuple(ids) + (as_of, as_of),
    )
    return _latest_by(rows, lambda r: (r["entity_id"], r["system_name"]))


def _fetch_knowledge(ids: list[str], as_of: int, conn) -> list[dict]:
    ph = ",".join("?" * len(ids))
    rows = _rows(
        conn,
        f"SELECT k.knower_entity_id, e.canonical_name AS knower_name, e.entity_type AS knower_type,"
        f" k.secret_key, k.knowledge_state, k.learned_chapter"
        f" FROM knowledge_edges k"
        f" LEFT JOIN entities e ON e.id=k.knower_entity_id"
        f" LEFT JOIN facts f ON f.id=k.source_fact_id"
        f" WHERE k.knower_entity_id IN ({ph}) AND k.learned_chapter<=?"
        f"   AND (k.source_fact_id IS NULL OR (f.status='canon' AND f.valid_from_chapter<=?))"
        f" ORDER BY e.canonical_name, k.knower_entity_id, k.secret_key, k.learned_chapter, k.created_at, k.id",
        tuple(ids) + (as_of, as_of),
    )
    latest = _latest_by(rows, lambda r: (r["knower_entity_id"], r["secret_key"]))
    # 只有人物「知道/不知道」对写作有意义；地点、物品等的知情边没有叙事用途
    return [r for r in latest if r["knower_type"] in (None, "character")]


def _dedupe_knowledge(edges: list[dict], canon_facts: list[dict]) -> list[dict]:
    """去掉与已渲染 canon 宾语完全相同的「知道」边（空白归一后精确相等）。
    suspects / unaware / misinformed 说的是 canon 行没有的事，宾语相同也保留；
    只是包含 canon 宾语的更长秘密同样保留。"""
    objects = {" ".join(str(f.get("object") or "").split()) for f in canon_facts}
    objects.discard("")
    if not edges or not objects:
        return edges
    return [
        e
        for e in edges
        if not (
            str(e.get("knowledge_state") or "knows") == "knows"
            and " ".join(str(e.get("secret_key") or "").split()) in objects
        )
    ]


def _fetch_items(ids: list[str], as_of: int, conn) -> list[dict]:
    ph = ",".join("?" * len(ids))
    # 先按涉及的角色圈定物品（同样受 as_of 与 canon 约束，不暗示之后才发生的关联），
    # 再取这些物品的完整日志折叠，避免物品被转给圈外实体后仍显示旧持有人。
    rows = _rows(
        conn,
        f"SELECT il.item_entity_id, ie.canonical_name AS item_name,"
        f" il.to_owner_id, oe.canonical_name AS owner_name,"
        f" il.quantity_delta, il.change_type, il.change_chapter"
        f" FROM item_log il"
        f" LEFT JOIN entities ie ON ie.id=il.item_entity_id"
        f" LEFT JOIN entities oe ON oe.id=il.to_owner_id"
        f" LEFT JOIN facts f ON f.id=il.source_fact_id"
        f" WHERE il.item_entity_id IN ("
        f"     SELECT s.item_entity_id FROM item_log s"
        f"     LEFT JOIN facts sf ON sf.id=s.source_fact_id"
        f"     WHERE (s.to_owner_id IN ({ph}) OR s.from_owner_id IN ({ph}))"
        f"       AND s.change_chapter<=?"
        f"       AND (s.source_fact_id IS NULL OR (sf.status='canon' AND sf.valid_from_chapter<=?)))"
        f"   AND il.change_chapter<=?"
        f"   AND (il.source_fact_id IS NULL OR (f.status='canon' AND f.valid_from_chapter<=?))"
        f" ORDER BY ie.canonical_name, il.item_entity_id, il.change_chapter, il.created_at, il.id",
        tuple(ids) + tuple(ids) + (as_of,) * 4,
    )
    return _fold_items(rows)


def _fold_items(rows: list[dict]) -> list[dict]:
    """item_log 是账本：与 world/replay.replay_items 同口径折叠每个物品的持有人与数量。
    acquire/craft 累加并设持有人，transfer 只换持有人，consume/destroy/lose 扣减，扣到 0 才算没了。"""
    folded: dict = {}
    for row in rows:
        state = folded.setdefault(
            row["item_entity_id"], {"qty": 0, "owner_id": None, "owner_name": None}
        )
        change = row.get("change_type")
        if change in ("acquire", "craft"):
            state["qty"] += abs(row["quantity_delta"])
            state["owner_id"], state["owner_name"] = row["to_owner_id"], row["owner_name"]
        elif change == "transfer":
            state["owner_id"], state["owner_name"] = row["to_owner_id"], row["owner_name"]
        else:  # consume / destroy / lose
            state["qty"] = max(state["qty"] - abs(row["quantity_delta"]), 0)
            if state["qty"] == 0:
                state["owner_id"] = state["owner_name"] = None
        state.update(
            item_entity_id=row["item_entity_id"],
            item_name=row["item_name"],
            change_type=change,
            change_chapter=row["change_chapter"],
        )
    return [
        {**s, "gone": s["qty"] == 0 and s["change_type"] in ("consume", "destroy", "lose")}
        for s in folded.values()
    ]


def _fetch_numeric(ids: list[str], as_of: int, conn) -> list[dict]:
    ph = ",".join("?" * len(ids))
    rows = _rows(
        conn,
        f"SELECT n.entity_id, e.canonical_name AS entity_name, n.metric_key, n.value, n.unit,"
        f" n.as_of_chapter"
        f" FROM numeric_facts n"
        f" LEFT JOIN entities e ON e.id=n.entity_id"
        f" LEFT JOIN facts f ON f.id=n.source_fact_id"
        f" WHERE n.entity_id IN ({ph}) AND n.as_of_chapter<=?"
        f"   AND (n.source_fact_id IS NULL OR (f.status='canon' AND f.valid_from_chapter<=?))"
        f" ORDER BY e.canonical_name, n.entity_id, n.metric_key, n.as_of_chapter, n.created_at, n.id",
        tuple(ids) + (as_of, as_of),
    )
    return _latest_by(rows, lambda r: (r["entity_id"], r["metric_key"]))


def _fetch_timeline(as_of: int, conn) -> list[dict]:
    return _rows(
        conn,
        "SELECT te.title, te.chapter, te.story_time_start, te.location_id"
        " FROM timeline_events te"
        " LEFT JOIN facts f ON f.id=te.source_fact_id"
        " WHERE te.chapter<=?"
        "   AND (te.source_fact_id IS NULL OR f.status='canon')"
        " ORDER BY te.story_time_start",
        (as_of,),
    )


def _fetch_taboos(conn) -> list[dict]:
    try:
        return _rows(conn, "SELECT rule_text, reason FROM taboo_rules ORDER BY priority DESC")
    except Exception:
        return []


def _fetch_gimmicks(as_of: int, conn) -> list[dict]:
    return _rows(
        conn,
        "SELECT gr.gimmick_name, gr.cooldown_chapters, gr.valid_from_chapter"
        " FROM gimmick_rules gr"
        " LEFT JOIN facts f ON f.id=gr.source_fact_id"
        " WHERE gr.valid_from_chapter<=?"
        "   AND (gr.source_fact_id IS NULL OR f.status='canon')"
        " ORDER BY gr.valid_from_chapter, gr.gimmick_name",
        (as_of,),
    )


def _fetch_recent_beats(as_of: int, conn, window: int) -> list[dict]:
    """近几章仍是「计划」的 beats：已有正文的章节排除（计划与实际并列会互相矛盾），
    取最近 window*4 条后按 chapter, seq 升序返回。"""
    try:
        rows = _rows(
            conn,
            "SELECT chapter, beat_type, summary, value_axis FROM beats"
            " WHERE chapter<=? AND chapter NOT IN (SELECT chapter FROM draft_index)"
            " ORDER BY chapter DESC, seq DESC LIMIT ?",
            (as_of, window * 4),
        )
        return list(reversed(rows))
    except Exception:
        return []


def _fetch_canon_facts(ids: list[str], as_of: int, conn) -> list[dict]:
    select = (
        "SELECT id, entity_id, fact_type, subject, predicate, object,"
        " valid_from_chapter, valid_to_chapter FROM facts"
        " WHERE status='canon' AND valid_from_chapter<=?"
        " AND (valid_to_chapter IS NULL OR valid_to_chapter>?)"
    )
    # 开书设定（第 0 章生效）与世界规则排在前面，其后按生效章倒序：canon 随章节自动
    # 增长后，LIMIT 50 不能把作者锁定的基础设定挤出上下文。
    order = (
        " ORDER BY CASE WHEN valid_from_chapter=0 OR fact_type='world_rule' THEN 0 ELSE 1 END,"
        " valid_from_chapter DESC, id LIMIT 50"
    )
    if not ids:
        return _rows(conn, select + order, (as_of, as_of))
    ph = ",".join("?" * len(ids))
    # 不挂实体的事实（世界规则、地点，以及正文新出场、尚未建实体的人物）不能因为
    # 限定了实体集就丢掉
    return _rows(
        conn,
        select + f" AND (entity_id IN ({ph}) OR entity_id IS NULL)" + order,
        (as_of, as_of) + tuple(ids),
    )


def _latest_recall_chapter(conn) -> int:
    """返回可能已经推进「当前摘要」的最新章节。

    滚动卷摘要和全书梗概没有版本表；因此只要任一可回放层显示故事
    已超过 as-of，历史 Recall 就不应读取这两个最新值。
    """
    latest = 0
    queries = (
        "SELECT MAX(chapter) AS chapter FROM draft_index",
        "SELECT MAX(chapter) AS chapter FROM chapter_summaries",
        "SELECT MAX(chapter) AS chapter FROM l2_scenes",
        "SELECT MAX(chapter) AS chapter FROM timeline_events",
        "SELECT MAX(valid_from_chapter) AS chapter FROM facts WHERE status='canon'",
    )
    for sql in queries:
        try:
            row = conn.execute(sql).fetchone()
        except Exception:
            continue
        if row is not None and row["chapter"] is not None:
            latest = max(latest, int(row["chapter"]))
    return latest


def _fetch_prev_chapter_tail(as_of: int, conn) -> str:
    """上一章（as_of）最新修订正文的末尾原文，按段落边界截取；无正文返回空串。"""
    try:
        from ..db.l0 import load_latest_draft_text
        from ..text_metrics import tail_paragraphs
        from ..writing_profiles import get_project_writing_profile

        text = load_latest_draft_text(conn, as_of)
        if not text or not text.strip():
            return ""
        try:
            language = get_project_writing_profile(conn, chapter=as_of + 1)["content_language"]
        except Exception:
            language = "zh-CN"
        return tail_paragraphs(text, english=str(language).startswith("en"))
    except Exception:
        return ""


def _fetch_recent_summaries(as_of: int, conn, window: int) -> list[dict]:
    """最近 N 章前情摘要（chapter<=as_of 继承 as-of 防剧透语义），按时间正序返回。"""
    try:
        rows = _rows(
            conn,
            "SELECT chapter, summary FROM chapter_summaries"
            " WHERE chapter<=? ORDER BY chapter DESC LIMIT ?",
            (as_of, window),
        )
        return list(reversed(rows))
    except Exception:
        return []  # 旧库未迁移时静默降级


def _fetch_volume_summary(as_of: int, conn) -> str:
    """as_of 所在卷的滚动摘要。"""
    try:
        row = conn.execute(
            "SELECT rolling_summary FROM volumes"
            " WHERE start_chapter IS NOT NULL AND start_chapter<=?"
            "   AND (end_chapter IS NULL OR end_chapter>=?)"
            " ORDER BY volume_no LIMIT 1",
            (as_of, as_of),
        ).fetchone()
        return (row["rolling_summary"] or "") if row else ""
    except Exception:
        return ""


def _fetch_global_synopsis(conn) -> str:
    """全书梗概（meta_kv，由 orchestrator 每 10 章/卷末刷新）。"""
    try:
        row = conn.execute("SELECT value FROM meta_kv WHERE key='global_synopsis'").fetchone()
        return (row["value"] or "") if row else ""
    except Exception:
        return ""


def _fts_search(query: str, as_of: int, limit: int, conn) -> list[dict]:
    from ..db.connection import project_tokenizer_context
    from ..db.l0 import load_draft_texts_by_ids
    from ..tokenizer import tokenize

    try:
        query = (query or "").strip()[:500]
        if not query or limit <= 0:
            return []
        as_of = max(0, int(as_of))
        limit = min(int(limit), 100)
        language, terms = project_tokenizer_context(conn)
        query_tokens = []
        for token in tokenize(query, language, user_terms=terms).split():
            token = "".join(ch for ch in token.strip() if ch.isalnum() or ch == "_")[:64]
            if token and token not in query_tokens:
                query_tokens.append(token)
        if not query_tokens:
            return []
        # OR 召回优先，后续按 BM25 排序；逐 token 引号包裹避免 FTS 操作符注入。
        match_query = " OR ".join(f'"{token}"' for token in query_tokens[:30])
        rows = _rows(
            conn,
            "SELECT draft_id, CAST(chapter_no AS INTEGER) AS chapter,"
            " line_start, line_end,"
            " snippet(drafts_fts, 4, '<b>', '</b>', '...', 20) AS tokenized_snippet,"
            " bm25(drafts_fts) AS bm25_score"
            " FROM drafts_fts WHERE drafts_fts MATCH ?"
            " AND CAST(chapter_no AS INTEGER)<=?"
            " ORDER BY bm25_score LIMIT ?",
            (match_query, as_of, limit),
        )
        if not rows:
            return []
        draft_texts = load_draft_texts_by_ids(conn, (row["draft_id"] for row in rows))
        lines_by_draft = {
            draft_id: text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            for draft_id, text in draft_texts.items()
        }
        for row in rows:
            lines = lines_by_draft.get(row["draft_id"])
            if lines is not None:
                start = max(1, int(row.get("line_start") or 1))
                end = max(start, int(row.get("line_end") or start))
                row["snippet"] = "\n".join(lines[start - 1 : end]).strip()
            else:
                row["snippet"] = row.get("tokenized_snippet", "")
        return rows
    except Exception:
        # FTS5 表不存在时静默降级
        return []
