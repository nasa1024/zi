"""记忆层健康检查与可重放维护任务。"""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from ..config import NovelForgeConfig, effective_memory_settings
from ..db.connection import rebuild_drafts_fts, rebuild_scenes_fts
from ..db.l0 import load_latest_draft_text, resolve_draft_path_from_root, resolve_l0_root
from .embedding import build_embedder
from .l1_atoms import rebuild_l1_atoms
from .l2_aggregate import run_l2_window
from .vector_store import SceneVectorStore, scene_content_hash


def _is_vector_usable(row: sqlite3.Row, embedder, expected_dim: int) -> bool:
    """判断 scene_vec 与 l2_scenes 元数据是否与当前活跃 embedder 一致且可用。"""
    if row["scene_id"] is None:
        return False
    return (
        (row["model"] or "") == embedder.name
        and (row["version"] or "") == embedder.version
        and int(row["dim"] or 0) > 0
        and (expected_dim <= 0 or int(row["dim"]) == expected_dim)
        and row["embedding_model"] == row["model"]
        and row["embedding_version"] == row["version"]
        and row["embedding_dim"] == row["dim"]
        and bool(row["indexed_at"])
    )


def _embed_scene_batches(
    embedder,
    pending: list[tuple[str, int, str, str]],
    *,
    batch_size: int,
    max_workers: int,
) -> list[tuple[str, int, str, list[float]]]:
    """按固定批次大小并发计算 embedding，全部完成后再交由主线程落库。"""
    if not pending:
        return []
    ensure_client = getattr(embedder, "_ensure_client", None)
    if callable(ensure_client):
        ensure_client()

    batches = [pending[i : i + batch_size] for i in range(0, len(pending), batch_size)]

    def _run_batch(batch: list[tuple[str, int, str, str]]) -> list[list[float]]:
        return embedder.embed([item[2] for item in batch])

    if len(batches) == 1 or max_workers <= 1:
        batch_results = [_run_batch(batch) for batch in batches]
    else:
        worker_count = min(max_workers, len(batches))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [executor.submit(_run_batch, batch) for batch in batches]
            batch_results = []
            try:
                for future in futures:
                    batch_results.append(future.result())
            except Exception:
                for future in futures:
                    future.cancel()
                raise

    embedded: list[tuple[str, int, str, list[float]]] = []
    for batch, vecs in zip(batches, batch_results):
        if len(vecs) != len(batch):
            raise ValueError(f"embedding 返回向量数与输入不匹配: {len(vecs)} != {len(batch)}")
        for (scene_id, chapter, _text, content_hash), vec in zip(batch, vecs):
            if not vec:
                raise ValueError("embedding 返回空向量")
            embedded.append((scene_id, chapter, content_hash, list(vec)))
    return embedded


def _count(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0] if row is not None else 0)


def _coverage(done: int, total: int) -> float:
    return min(100.0, round(done * 100.0 / total, 1)) if total else 100.0


def memory_health(conn: sqlite3.Connection, cfg: NovelForgeConfig) -> dict:
    latest = conn.execute(
        "SELECT di.id, di.chapter, di.file_path, di.fts_indexed_at,"
        " di.l1_status, di.l2_status FROM draft_index di"
        " JOIN (SELECT chapter, MAX(revision_round) AS revision_round"
        "       FROM draft_index GROUP BY chapter) x"
        " ON x.chapter=di.chapter AND x.revision_round=di.revision_round"
        " ORDER BY di.chapter"
    ).fetchall()
    present = missing = 0
    latest_draft_flags: dict[str, int] = {row["id"]: 0 for row in latest}
    if latest:
        try:
            base, l0_root = resolve_l0_root(conn)
        except (ValueError, OSError):
            missing = len(latest)
        else:
            for row in latest:
                try:
                    exists = resolve_draft_path_from_root(
                        row["file_path"], base=base, l0_root=l0_root
                    ).exists()
                except (TypeError, ValueError, OSError):
                    exists = False
                if exists:
                    present += 1
                    latest_draft_flags[row["id"]] = 1
                else:
                    missing += 1

    draft_chapters = len(latest)
    fts_chapters = _count(conn, "SELECT COUNT(DISTINCT chapter_no) FROM drafts_fts")
    l1_completed = sum(1 for row in latest if row["l1_status"] == "completed")
    l1_failed = sum(1 for row in latest if row["l1_status"] == "failed")
    l2_completed = sum(1 for row in latest if row["l2_status"] == "completed")
    l2_failed = sum(1 for row in latest if row["l2_status"] == "failed")
    l1_row = conn.execute(
        "WITH latest_drafts(id, is_present) AS MATERIALIZED ("
        "    SELECT key, value FROM json_each(?)"
        ")"
        " SELECT"
        "    COUNT(*) AS l1_total_rows,"
        "    COALESCE(SUM(CASE WHEN a.status='superseded' THEN 1 ELSE 0 END), 0) AS l1_superseded,"
        "    COALESCE(SUM(CASE WHEN ld.id IS NOT NULL THEN 1 ELSE 0 END), 0) AS l1_atoms,"
        "    COUNT(DISTINCT CASE WHEN ld.id IS NOT NULL THEN a.chapter END) AS l1_chapters,"
        "    COALESCE(SUM("
        "        CASE WHEN ld.is_present = 1"
        "            AND a.status='active'"
        "            AND a.source_line_start IS NOT NULL"
        "            AND a.source_line_end IS NOT NULL"
        "            AND a.source_line_start>=1"
        "            AND a.source_line_end>=a.source_line_start"
        "        THEN 1 ELSE 0 END"
        "    ), 0) AS l1_anchored"
        " FROM l1_atoms a"
        " LEFT JOIN latest_drafts ld ON ld.id = a.draft_id",
        (json.dumps(latest_draft_flags),),
    ).fetchone()
    l1_total_rows = int(l1_row[0]) if l1_row is not None else 0
    l1_superseded = int(l1_row[1]) if l1_row is not None else 0
    l1_atoms = int(l1_row[2]) if l1_row is not None else 0
    l1_chapters = int(l1_row[3]) if l1_row is not None else 0
    l1_anchored = int(l1_row[4]) if l1_row is not None else 0
    l1_unanchored = max(0, l1_atoms - l1_anchored)
    l2_scenes = _count(conn, "SELECT COUNT(*) FROM l2_scenes")
    l2_chapters = _count(conn, "SELECT COUNT(DISTINCT chapter) FROM l2_scenes")
    try:
        l2_fts_scenes = _count(
            conn,
            "SELECT COUNT(DISTINCT f.scene_id) FROM l2_scenes_fts f"
            " JOIN l2_scenes s ON s.id=f.scene_id",
        )
        l2_fts_orphans = _count(
            conn,
            "SELECT COUNT(*) FROM l2_scenes_fts f"
            " LEFT JOIN l2_scenes s ON s.id=f.scene_id WHERE s.id IS NULL",
        )
    except sqlite3.Error:
        l2_fts_scenes = 0
        l2_fts_orphans = 0
    embedder = build_embedder(cfg.memory, dim=cfg.memory.embedding_dim)
    expected_dim = int(getattr(embedder, "dim", 0) or 0)
    vector_rows = conn.execute(
        "SELECT s.id, s.embedding_model, s.embedding_dim, s.embedding_version,"
        " s.indexed_at, v.scene_id, v.dim, v.model, v.version"
        " FROM l2_scenes s LEFT JOIN scene_vec v ON v.scene_id=s.id"
    ).fetchall()
    vectors = _count(conn, "SELECT COUNT(*) FROM scene_vec")
    usable_vectors = 0
    stale_vectors = 0
    for row in vector_rows:
        if row["scene_id"] is None:
            continue
        if _is_vector_usable(row, embedder, expected_dim):
            usable_vectors += 1
        else:
            stale_vectors += 1
    orphan_vectors = max(0, vectors - (usable_vectors + stale_vectors))
    summaries = _count(conn, "SELECT COUNT(DISTINCT chapter) FROM chapter_summaries")
    warnings: list[str] = []
    if missing:
        warnings.append(f"{missing} 个最新 L0 文件缺失")
    if fts_chapters < draft_chapters:
        warnings.append(f"L0 FTS 尚有 {draft_chapters - fts_chapters} 章未索引")
    if l1_completed < draft_chapters:
        warnings.append(f"L1 尚有 {draft_chapters - l1_completed} 章未完成")
    if l1_unanchored:
        warnings.append(f"L1 有 {l1_unanchored} 条原子缺少可核验证据行")
    if cfg.memory.enable_l2 and l2_completed < draft_chapters:
        warnings.append(f"L2 尚有 {draft_chapters - l2_completed} 章待聚合")
    if l2_fts_scenes < l2_scenes:
        warnings.append(f"L2 场景词法索引尚缺 {l2_scenes - l2_fts_scenes} 条")
    if l2_fts_orphans:
        warnings.append(f"L2 场景词法索引有 {l2_fts_orphans} 条孤儿记录")
    if cfg.recall.enable_summaries and summaries < draft_chapters:
        warnings.append(f"叙事摘要尚有 {draft_chapters - summaries} 章未生成")
    if cfg.recall.enable_vector and usable_vectors < l2_scenes:
        warnings.append(f"当前模型可用场景向量尚缺 {l2_scenes - usable_vectors} 条")
    if stale_vectors:
        warnings.append(f"场景向量有 {stale_vectors} 条模型或元数据已过期")
    if orphan_vectors:
        warnings.append(f"场景向量有 {orphan_vectors} 条孤儿记录")

    return {
        "latest_chapter": max((row["chapter"] for row in latest), default=0),
        "settings": effective_memory_settings(cfg),
        "layers": {
            "l0": {
                "rows": _count(conn, "SELECT COUNT(*) FROM draft_index"),
                "chapters": draft_chapters,
                "completed_chapters": present,
                "coverage_pct": _coverage(present, draft_chapters),
                "details": {
                    "files_present": present,
                    "files_missing": missing,
                    "fts_chunks": _count(conn, "SELECT COUNT(*) FROM drafts_fts"),
                    "fts_chapters": fts_chapters,
                    "fts_coverage_pct": _coverage(fts_chapters, draft_chapters),
                },
            },
            "l1": {
                "rows": l1_atoms,
                "chapters": l1_chapters,
                "completed_chapters": l1_completed,
                "coverage_pct": _coverage(l1_completed, draft_chapters),
                "details": {
                    "anchored": l1_anchored,
                    "unanchored": l1_unanchored,
                    "failed_chapters": l1_failed,
                    "total_rows": l1_total_rows,
                    "superseded": l1_superseded,
                },
            },
            "l2": {
                "rows": l2_scenes,
                "chapters": l2_chapters,
                "completed_chapters": l2_completed,
                "coverage_pct": _coverage(l2_completed, draft_chapters),
                "details": {
                    "fts_scenes": l2_fts_scenes,
                    "fts_coverage_pct": _coverage(l2_fts_scenes, l2_scenes),
                    "orphan_fts_scenes": l2_fts_orphans,
                    "vectors": usable_vectors,
                    "vector_rows": vectors,
                    "stale_vectors": stale_vectors,
                    "orphan_vectors": orphan_vectors,
                    "vector_coverage_pct": _coverage(usable_vectors, l2_scenes),
                    "failed_chapters": l2_failed,
                },
            },
            "summaries": {
                "rows": summaries,
                "chapters": summaries,
                "completed_chapters": summaries,
                "coverage_pct": _coverage(summaries, draft_chapters),
                "details": {},
            },
        },
        "warnings": warnings,
    }


def rebuild_memory(
    conn: sqlite3.Connection,
    cfg: NovelForgeConfig,
    *,
    rebuild_l0: bool = True,
    rebuild_l1: bool = True,
    rebuild_l2: bool = True,
    rebuild_vectors: bool = True,
    force: bool = False,
    gateway=None,
) -> dict:
    """同步维护入口；所有步骤均可从 L0/业务表重放。"""
    result: dict[str, object] = {}
    if rebuild_l0:
        result["l0"] = rebuild_drafts_fts(conn)
    if rebuild_l1:
        result["l1"] = rebuild_l1_atoms(conn, force=force)

    embedder = build_embedder(cfg.memory, dim=cfg.memory.embedding_dim) if rebuild_vectors else None
    if rebuild_l2:
        up_to = _count(conn, "SELECT COALESCE(MAX(chapter),0) FROM draft_index")
        l2_stats = run_l2_window(
            conn,
            gateway,
            up_to_chapter=up_to,
            draft_loader=lambda chapter: load_latest_draft_text(conn, chapter),
            max_scenes=cfg.memory.l2_max_scenes_per_chapter,
            tier=cfg.memory.l2_tier,
            # 向量在下一阶段统一建一次，避免外部 embedding 双倍调用/费用。
            embedder=None,
            force=force,
            preserve_existing_summaries=gateway is None,
            invalidate_vectors=not rebuild_vectors,
        )
        l2_stats["fts_scenes"] = rebuild_scenes_fts(conn)
        result["l2"] = l2_stats

    if embedder is not None:
        store = SceneVectorStore(conn, embedder)
        expected_dim = int(getattr(embedder, "dim", 0) or 0)
        rows = conn.execute(
            "SELECT s.id, s.chapter, s.summary, s.scene_text,"
            " s.embedding_model, s.embedding_dim, s.embedding_version, s.indexed_at,"
            " v.scene_id, v.dim, v.model, v.version, v.content_hash"
            " FROM l2_scenes s LEFT JOIN scene_vec v ON v.scene_id=s.id"
            " ORDER BY s.chapter, s.scene_seq"
        ).fetchall()
        pending: list[tuple[str, int, str, str]] = []
        skipped = 0
        for row in rows:
            text = row["summary"] or row["scene_text"]
            content_hash = scene_content_hash(text)
            if (
                not force
                and _is_vector_usable(row, embedder, expected_dim)
                and (row["content_hash"] or "") == content_hash
            ):
                skipped += 1
                continue
            pending.append((row["id"], row["chapter"], text, content_hash))

        batch_size = max(1, int(getattr(cfg.memory, "embedding_batch_size", 64) or 64))
        max_workers = max(1, int(getattr(cfg.memory, "embedding_max_workers", 4) or 4))
        embedded = _embed_scene_batches(
            embedder,
            pending,
            batch_size=batch_size,
            max_workers=max_workers,
        )
        try:
            conn.execute("SAVEPOINT rebuild_scene_vectors")
            indexed = store.upsert_precomputed_batch(embedded)
            conn.execute("DELETE FROM scene_vec WHERE scene_id NOT IN (SELECT id FROM l2_scenes)")
            conn.execute("RELEASE SAVEPOINT rebuild_scene_vectors")
            conn.commit()
        except Exception:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT rebuild_scene_vectors")
                conn.execute("RELEASE SAVEPOINT rebuild_scene_vectors")
            except sqlite3.Error:
                conn.rollback()
            raise
        result["vectors"] = {"indexed": indexed, "skipped": skipped}
    result["health"] = memory_health(conn, cfg)
    return result
