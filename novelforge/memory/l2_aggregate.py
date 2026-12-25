"""L2 场景聚合（§06.2.2）。

把每章正文切成"场景块"，各生成短摘要写入 l2_scenes——这是向量召回（§06.4.3
"查相似桥段"）的语料层。触发：§06 规定按卷/弧线边界 或 每 3-5 章 或 idle；本模块
提供确定性切分 + 单章聚合 + 窗口回填，触发判定交由 orchestrator（卷边界）+ should_run_l2。

切分纯确定性（分隔线/空行分段 + 合并过短 + 封顶），不调 LLM；只有"场景摘要"调
FAST 档。无 gateway 时降级为截断原文当摘要，仍可建语料/向量。
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ..ids import new_id
from ..text_metrics import iter_words, language_matches
from .embedding import Embedder
from .vector_store import SceneVectorStore, scene_content_hash

# 仅由分隔符/空白构成的整行 → 场景分隔（***、———、※、=== 等）
_SEP_LINE_RE = re.compile(r"^[\s\*\-—─=~·•※◆◇＊#＝]+$")
_PARA_SPLIT_RE = re.compile(r"\n\s*\n")

_L2_SCENE_SYSTEM = (
    "你是 NovelForge 的场景速记助手。把给定的小说场景原文压缩成不超过 80 字的"
    "客观摘要：发生地点、在场人物、关键动作或转折。只输出摘要正文，不要点评。"
)

_L2_SCENE_SYSTEM_EN = (
    "You are zi's scene continuity summarizer. Compress the supplied fiction scene into "
    "an objective summary of no more than 80 words. Preserve the original proper nouns "
    "and cover location, present characters, decisive action, state change, and any turn "
    "that later chapters must remember. Follow the locked writing profile, but do not "
    "imitate the scene's prose or add facts. Return only a natural-English summary in the "
    "project's selected regional variant, with no heading or commentary."
)

_TIER_MAP = {"fast": "FAST", "mid": "MID", "strong": "STRONG"}
_EMBED_BATCH_SIZE = 64


# ── 确定性切分 ────────────────────────────────────────────────────────────────


def split_scenes(text: str, *, max_scenes: int = 6, min_chars: int = 40) -> list[str]:
    """把章正文切成 1..max_scenes 个场景块。确定性、无 LLM。

    优先按分隔线切；无分隔线则按空行分段。过短片段并入相邻块；超出 max_scenes
    的尾部块并入最后一块（不丢内容）。
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    # 显式分隔线是作者的强场景信号 → 尊重，只封顶不按长度合并。
    marked = _split_on_markers(text)
    if len(marked) > 1:
        return _cap(marked, max_scenes)

    # 无分隔线：按空行分段，过短片段并入相邻块，再封顶。
    blocks = _split_paragraphs(text)
    blocks = _merge_short(blocks, min_chars)
    return _cap(blocks, max_scenes)


def _split_on_markers(text: str) -> list[str]:
    blocks: list[str] = []
    buf: list[str] = []
    for line in text.split("\n"):
        s = line.strip()
        if s and _SEP_LINE_RE.match(s) and len(s) >= 2:
            if buf:
                blocks.append("\n".join(buf).strip())
                buf = []
            continue
        buf.append(line)
    if buf:
        blocks.append("\n".join(buf).strip())
    return [b for b in blocks if b]


def _split_paragraphs(text: str) -> list[str]:
    paras = [p.strip() for p in _PARA_SPLIT_RE.split(text) if p.strip()]
    return paras or [text]


def _merge_short(blocks: list[str], min_chars: int) -> list[str]:
    out: list[str] = []
    for b in blocks:
        if out and len(b) < min_chars:
            out[-1] = out[-1] + "\n" + b
        else:
            out.append(b)
    # 首块本身过短：并入下一块
    if len(out) >= 2 and len(out[0]) < min_chars:
        out[1] = out[0] + "\n" + out[1]
        out = out[1:]
    return out


def _cap(blocks: list[str], max_scenes: int) -> list[str]:
    if max_scenes >= 1 and len(blocks) > max_scenes:
        head = blocks[: max_scenes - 1]
        tail = "\n".join(blocks[max_scenes - 1 :])
        return head + [tail]
    return blocks


# ── 单章聚合 ──────────────────────────────────────────────────────────────────


def aggregate_chapter_scenes(
    conn: sqlite3.Connection,
    gateway,
    chapter: int,
    draft_text: str,
    *,
    max_scenes: int = 6,
    tier: str = "fast",
    embedder: Embedder | None = None,
    summarize: bool = True,
    preserve_existing_summaries: bool = False,
    invalidate_vectors: bool = True,
    writing_profile: Mapping[str, Any] | None = None,
) -> int:
    """把一章切场景、生成摘要写 l2_scenes（幂等）；embedder 给定则同步建向量。

    Returns 写入的场景数（空正文返回 0）。
    """
    profile = _resolve_writing_profile(conn, writing_profile)
    language = str(profile.get("content_language") or "zh-CN")
    scenes = split_scenes(draft_text, max_scenes=max_scenes)

    savepoint_open = False
    try:
        # Phase 1: 单次只读查询加载本章已有场景，不持有 SQLite 写锁。
        existing_rows = conn.execute(
            "SELECT id, scene_seq, scene_text, summary FROM l2_scenes WHERE chapter=?",
            (chapter,),
        ).fetchall()
        existing_by_seq = {row["scene_seq"]: row for row in existing_rows}

        # Phase 2: 在写事务外完成全部场景摘要（LLM）与分批向量计算（embedding）。
        prepared: list[tuple[int, str, str, bool]] = []
        for seq, scene_text in enumerate(scenes):
            existing = existing_by_seq.get(seq)
            if summarize and gateway is not None:
                summary = _summarize(
                    gateway,
                    tier,
                    scene_text,
                    writing_profile=profile,
                ) or _fallback_summary(scene_text, language=language)
            elif (
                preserve_existing_summaries
                and existing is not None
                and existing["scene_text"] == scene_text
                and existing["summary"]
            ):
                # 无 gateway 的维护重建不应把已有高质量摘要静默降级为截断原文。
                summary = existing["summary"]
            else:
                summary = _fallback_summary(scene_text, language=language)
            content_changed = (
                existing is None
                or existing["scene_text"] != scene_text
                or (existing["summary"] or "") != (summary or "")
            )
            prepared.append((seq, scene_text, summary, content_changed))

        embedded_vectors: list[tuple[str, Sequence[float]]] | None = None
        if embedder is not None and prepared:
            embed_texts = [summary or scene_text for _, scene_text, summary, _ in prepared]
            embedded_vectors = _embed_scene_texts(embedder, embed_texts)

        # Phase 3: 打开短写事务一次性落库场景、向量、尾部清理与状态更新。
        conn.execute("SAVEPOINT l2_chapter")
        savepoint_open = True
        precomputed_vectors: list[tuple[str, int, str, Sequence[float]]] = []
        for idx, (seq, scene_text, summary, content_changed) in enumerate(prepared):
            scene_id = _upsert_scene(conn, chapter, seq, scene_text, summary)
            if embedded_vectors is not None and scene_id:
                content_hash, vec = embedded_vectors[idx]
                precomputed_vectors.append((scene_id, chapter, content_hash, vec))
            elif scene_id and invalidate_vectors and content_changed:
                # 正文/摘要已变化但本轮未建向量，旧向量必须失效。
                conn.execute("DELETE FROM scene_vec WHERE scene_id=?", (scene_id,))
                conn.execute(
                    "UPDATE l2_scenes SET embedding_model=NULL, embedding_dim=NULL,"
                    " embedding_version=NULL, indexed_at=NULL WHERE id=?",
                    (scene_id,),
                )
            elif scene_id and content_changed:
                # 后续会统一重建向量时先保留旧 vec 便于事务失败回滚，但清空场景侧
                # 元数据，使检索/health 不会把与新正文不匹配的旧向量当成可用。
                conn.execute(
                    "UPDATE l2_scenes SET embedding_model=NULL, embedding_dim=NULL,"
                    " embedding_version=NULL, indexed_at=NULL WHERE id=?",
                    (scene_id,),
                )

        if embedder is not None and precomputed_vectors:
            SceneVectorStore(conn, embedder).upsert_precomputed_batch(precomputed_vectors)

        # 修订稿可能比旧稿场景更少；清掉尾部陈旧场景及其向量。
        stale = conn.execute(
            "SELECT id FROM l2_scenes WHERE chapter=? AND scene_seq>=?",
            (chapter, len(scenes)),
        ).fetchall()
        if stale:
            stale_ids = [row["id"] for row in stale]
            ph = ",".join("?" * len(stale_ids))
            conn.execute(f"DELETE FROM scene_vec WHERE scene_id IN ({ph})", stale_ids)
            conn.execute(f"DELETE FROM l2_scenes WHERE id IN ({ph})", stale_ids)
        try:
            conn.execute(
                "UPDATE draft_index SET l2_status='completed',"
                " l2_aggregated_at=datetime('now')"
                " WHERE id=(SELECT id FROM draft_index WHERE chapter=?"
                "           ORDER BY revision_round DESC LIMIT 1)",
                (chapter,),
            )
        except sqlite3.Error:
            pass
        conn.execute("RELEASE SAVEPOINT l2_chapter")
        savepoint_open = False
        conn.commit()
        return len(scenes)
    except Exception:
        if savepoint_open:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT l2_chapter")
                conn.execute("RELEASE SAVEPOINT l2_chapter")
            except sqlite3.Error:
                conn.rollback()
        try:
            conn.execute(
                "UPDATE draft_index SET l2_status='failed'"
                " WHERE id=(SELECT id FROM draft_index WHERE chapter=?"
                "           ORDER BY revision_round DESC LIMIT 1)",
                (chapter,),
            )
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
        raise


def _embed_scene_texts(
    embedder: Embedder,
    texts: Sequence[str],
    *,
    batch_size: int = _EMBED_BATCH_SIZE,
) -> list[tuple[str, Sequence[float]]]:
    """在写事务外分批计算场景向量，并在开写锁前校验向量数量与维度。"""
    if not texts:
        return []
    embedded: list[tuple[str, Sequence[float]]] = []
    for start in range(0, len(texts), batch_size):
        chunk = list(texts[start : start + batch_size])
        vecs = embedder.embed(chunk)
        if len(vecs) != len(chunk):
            raise ValueError(f"embedding 返回数量不匹配：期望 {len(chunk)}，实际 {len(vecs)}")
        for text, vec in zip(chunk, vecs):
            if len(vec) <= 0:
                raise ValueError("embedding 返回空向量")
            embedded.append((scene_content_hash(text), vec))
    return embedded


def _summarize(
    gateway,
    tier: str,
    scene_text: str,
    *,
    writing_profile: Mapping[str, Any] | None = None,
) -> str:
    from ..control_plane.llm.provider import Message
    from ..control_plane.llm.tiers import ModelTier
    from ..writing_profiles import compile_system_prompt

    mt = getattr(ModelTier, _TIER_MAP.get(tier, "FAST"))
    profile = _normalize_explicit_profile(writing_profile)
    language = str(profile.get("content_language") or "zh-CN")
    english = language.lower().replace("_", "-").startswith("en")
    system = compile_system_prompt(
        _L2_SCENE_SYSTEM,
        profile,
        english_system=_L2_SCENE_SYSTEM_EN,
    )
    user_content = (
        f"Scene source (preserve names and facts):\n\n{scene_text[:6000]}"
        if english
        else f"场景原文：\n\n{scene_text[:4000]}"
    )
    try:
        resp = gateway.generate(
            mt,
            [Message(role="user", content=user_content)],
            system=system,
            max_tokens=300 if english else 200,
        )
        summary = resp.text.strip()
        if english and summary and not language_matches(summary, language):
            return ""
        return summary
    except Exception:
        return ""


def _fallback_summary(
    scene_text: str,
    limit: int = 80,
    *,
    language: str = "zh-CN",
) -> str:
    """LLM 不可用时：取首段压平为单行截断当摘要。"""
    flat = " ".join(scene_text.split())
    if str(language or "").lower().replace("_", "-").startswith("en"):
        matches = list(iter_words(flat))
        if len(matches) > limit:
            return flat[: matches[limit - 1].end()].rstrip()
        return flat
    return flat[:limit]


def _upsert_scene(
    conn: sqlite3.Connection,
    chapter: int,
    seq: int,
    scene_text: str,
    summary: str,
) -> str:
    """按 (chapter, scene_seq) 幂等写入，返回场景 id（已存在则复用其 id）。"""
    row = conn.execute(
        "SELECT id FROM l2_scenes WHERE chapter=? AND scene_seq=?", (chapter, seq)
    ).fetchone()
    if row:
        sid = row["id"]
        conn.execute(
            "UPDATE l2_scenes SET scene_text=?, summary=? WHERE id=?",
            (scene_text, summary, sid),
        )
        return sid
    sid = new_id("l2")
    conn.execute(
        "INSERT INTO l2_scenes(id, chapter, scene_seq, scene_text, summary) VALUES(?,?,?,?,?)",
        (sid, chapter, seq, scene_text, summary),
    )
    return sid


# ── 触发判定 + 窗口回填 ───────────────────────────────────────────────────────


def should_run_l2(chapter: int, *, every_n: int = 4) -> bool:
    """§06.2.2 每 N 章兜底触发（卷/弧线边界由 orchestrator 另行 OR）。"""
    return chapter > 0 and every_n > 0 and chapter % every_n == 0


def pending_l2_chapters(
    conn: sqlite3.Connection,
    up_to_chapter: int,
    *,
    force: bool = False,
) -> list[int]:
    """返回最新 draft 尚未完整聚合的章节；force=True 时返回全部最新章节。"""
    rows = conn.execute(
        "SELECT di.chapter FROM draft_index di"
        " JOIN (SELECT chapter, MAX(revision_round) AS revision_round"
        "       FROM draft_index WHERE chapter<=? GROUP BY chapter) latest"
        "   ON latest.chapter=di.chapter AND latest.revision_round=di.revision_round"
        " WHERE ?=1 OR di.l2_status<>'completed'"
        "    OR (COALESCE(di.word_count,1)>0 AND NOT EXISTS ("
        "        SELECT 1 FROM l2_scenes s WHERE s.chapter=di.chapter))"
        " ORDER BY di.chapter",
        (up_to_chapter, 1 if force else 0),
    ).fetchall()
    return [r["chapter"] for r in rows]


def run_l2_window(
    conn: sqlite3.Connection,
    gateway,
    up_to_chapter: int,
    draft_loader: Callable[[int], str | None],
    *,
    max_scenes: int = 6,
    tier: str = "fast",
    embedder: Embedder | None = None,
    force: bool = False,
    preserve_existing_summaries: bool = False,
    invalidate_vectors: bool = True,
    writing_profile: Mapping[str, Any] | None = None,
) -> dict:
    """回填窗口内所有缺 L2 的章。draft_loader(chapter)→正文（None 则跳过）。"""
    explicit_profile = (
        _normalize_explicit_profile(writing_profile) if writing_profile is not None else None
    )
    processed = scenes = missing_files = 0
    for ch in pending_l2_chapters(conn, up_to_chapter, force=force):
        text = draft_loader(ch)
        if text is None:
            missing_files += 1
            try:
                conn.execute(
                    "UPDATE draft_index SET l2_status='failed'"
                    " WHERE id=(SELECT id FROM draft_index WHERE chapter=?"
                    "           ORDER BY revision_round DESC LIMIT 1)",
                    (ch,),
                )
                conn.commit()
            except sqlite3.Error:
                conn.rollback()
            continue
        n = aggregate_chapter_scenes(
            conn,
            gateway,
            ch,
            text,
            max_scenes=max_scenes,
            tier=tier,
            embedder=embedder,
            preserve_existing_summaries=preserve_existing_summaries,
            invalidate_vectors=invalidate_vectors,
            writing_profile=(explicit_profile or _resolve_writing_profile(conn, None, chapter=ch)),
        )
        processed += 1
        scenes += n
    return {"processed": processed, "scenes": scenes, "missing_files": missing_files}


def _resolve_writing_profile(
    conn: sqlite3.Connection,
    writing_profile: Mapping[str, Any] | None,
    *,
    chapter: int | None = None,
) -> dict[str, Any]:
    if writing_profile is not None:
        return _normalize_explicit_profile(writing_profile)
    try:
        from ..writing_profiles import get_project_writing_profile

        return get_project_writing_profile(conn, chapter=chapter)
    except Exception:
        return {"content_language": "zh-CN", "prompt_rules": {}, "quality_rules": {}}


def _normalize_explicit_profile(
    writing_profile: Mapping[str, Any] | None,
) -> dict[str, Any]:
    profile = dict(writing_profile or {})
    if "content_language" not in profile and profile.get("language"):
        profile["content_language"] = profile["language"]
    if "writing_profile_id" not in profile:
        profile["writing_profile_id"] = profile.get("profile_id") or profile.get("id")
    if "writing_profile_version" not in profile and profile.get("profile_version") is not None:
        profile["writing_profile_version"] = profile["profile_version"]
    profile.setdefault("content_language", "zh-CN")
    profile.setdefault("prompt_rules", {})
    profile.setdefault("quality_rules", {})
    if not profile.get("cache_key") and profile.get("writing_profile_id"):
        profile["cache_key"] = (
            f"{profile['content_language']}:{profile['writing_profile_id']}:"
            f"{profile.get('writing_profile_version', 0)}:{profile.get('prompt_version', 0)}"
        )
    return profile
