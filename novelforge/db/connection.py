"""SQLite 连接初始化、建库、PRAGMA、FTS 重建（设计 §2.1 / §2.8）。

单一真相源 = novel.db。facts_fts 是可重建派生索引：从 status='canon' 的 facts
逐行 jieba(或回退)预分词后重灌。tokenizer_version 入 meta_kv 以支持按版本重建。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .. import SCHEMA_VERSION
from ..tokenizer import add_user_terms, tokenize, tokenizer_version

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def connect(db_path: str | Path) -> sqlite3.Connection:
    """打开连接并应用 §2.1 PRAGMA（每次开库执行）。"""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")  # 内存库会回落为 memory，无害
    conn.execute("PRAGMA synchronous  = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA temp_store  = MEMORY")
    return conn


def init_db(db_path: str | Path) -> sqlite3.Connection:
    """建库或升级现有库：执行 schema.sql（新建库），或运行迁移（已有库）。"""
    db_path = Path(db_path)
    is_new = not db_path.exists() or db_path.stat().st_size == 0
    conn = connect(db_path)
    if is_new:
        conn.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
        language, terms = project_tokenizer_context(conn)
        set_meta(conn, "schema_version", SCHEMA_VERSION)
        set_meta(conn, "tokenizer_version", tokenizer_version(language, terms))
        conn.commit()
    else:
        from .migrations import check_and_migrate

        check_and_migrate(conn)
        # 启动期 sweep：清理崩溃写入残留（F6/F7）
        from .l0 import sweep_crashed_runs, sweep_orphans, sweep_stale_batches

        sweep_orphans(conn, db_path.parent / "l0")
        sweep_crashed_runs(conn)
        sweep_stale_batches(conn)  # v22/F6：崩溃残留的连写批次
    return conn


def init_db_from_conn(conn: sqlite3.Connection) -> sqlite3.Connection:
    """建库：对已有连接执行 schema.sql，适用于 :memory: 测试 fixture。
    调用方负责 connect() + PRAGMA 设置；本函数只执行 DDL + 元数据写入。"""
    conn.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
    language, terms = project_tokenizer_context(conn)
    set_meta(conn, "schema_version", SCHEMA_VERSION)
    set_meta(conn, "tokenizer_version", tokenizer_version(language, terms))
    conn.commit()
    return conn


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta_kv(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta_kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def project_content_language(conn: sqlite3.Connection) -> str:
    """Return the project's language without importing writing_profiles.

    ``writing_profiles`` itself imports this module, so this small meta lookup
    is intentionally kept here to avoid an import cycle.  Missing metadata is
    the legacy Chinese project contract.
    """
    try:
        return (get_meta(conn, "content_language") or "zh-CN").strip() or "zh-CN"
    except sqlite3.Error:
        return "zh-CN"


def _load_user_terms(conn: sqlite3.Connection, language: str | None = None) -> tuple[str, ...]:
    """把专名（实体规范名/别名/境界名）灌入分词器词典（§2.8 关键工程点3）。"""
    terms: list[str] = []
    for tbl, col in (
        ("entities", "canonical_name"),
        ("entity_aliases", "alias"),
        ("power_ranks", "rank_name"),
    ):
        try:
            terms += [r[0] for r in conn.execute(f"SELECT {col} FROM {tbl}")]
        except sqlite3.Error:
            pass
    try:
        custom = json.loads(get_meta(conn, "tokenizer_user_terms_json") or "[]")
        if isinstance(custom, list):
            terms.extend(str(term) for term in custom)
    except (json.JSONDecodeError, sqlite3.Error):
        pass
    # Stable, project-scoped term snapshot.  add_user_terms remains for jieba
    # compatibility, while tokenize/version below receive this explicit set.
    normalized = tuple(sorted({str(term).strip() for term in terms if str(term).strip()}))
    add_user_terms(normalized, language or project_content_language(conn))
    return normalized


def project_tokenizer_context(conn: sqlite3.Connection) -> tuple[str, tuple[str, ...]]:
    """Return ``(language, project terms)`` for indexing and query parity."""
    language = project_content_language(conn)
    return language, _load_user_terms(conn, language)


def project_tokenizer_version(conn: sqlite3.Connection) -> str:
    language, terms = project_tokenizer_context(conn)
    return tokenizer_version(language, terms)


def rebuild_facts_fts(conn: sqlite3.Connection) -> int:
    """从 status='canon' 的 facts 重建 facts_fts（派生索引，可丢可重放）。返回索引行数。"""
    language, terms = project_tokenizer_context(conn)  # 词典随实体增长，重建时刷新
    conn.execute("DELETE FROM facts_fts")
    rows = conn.execute(
        "SELECT id, subject, predicate, object, COALESCE(detail_json,'') AS detail "
        "FROM facts WHERE status='canon'"
    ).fetchall()
    n = 0
    for r in rows:
        conn.execute(
            "INSERT INTO facts_fts(fact_id, subject_tok, predicate_tok, object_tok, detail_tok) "
            "VALUES(?, ?, ?, ?, ?)",
            (
                r["id"],
                tokenize(r["subject"], language, user_terms=terms),
                tokenize(r["predicate"], language, user_terms=terms),
                tokenize(r["object"], language, user_terms=terms),
                tokenize(r["detail"], language, user_terms=terms),
            ),
        )
        n += 1
    conn.commit()
    return n


def _iter_draft_chunks(text: str):
    """按空行切成带 1-based 行号的段落，供 L0 FTS 与 source_ref 共用。"""
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    start: int | None = None
    buf: list[str] = []
    for idx, line in enumerate(lines, start=1):
        if line.strip():
            if start is None:
                start = idx
            buf.append(line)
            continue
        if start is not None and buf:
            yield start, idx - 1, "\n".join(buf).strip()
        start, buf = None, []
    if start is not None and buf:
        yield start, len(lines), "\n".join(buf).strip()


def index_draft_fts(
    conn: sqlite3.Connection,
    draft_id: str,
    chapter: int,
    text: str,
    *,
    tokenizer_context: tuple[str, tuple[str, ...]] | None = None,
    clear_existing: bool = True,
) -> int:
    """把一章最新 L0 正文写入 drafts_fts；调用方控制事务。"""
    language, terms = (
        project_tokenizer_context(conn) if tokenizer_context is None else tokenizer_context
    )
    if clear_existing:
        # Recall 只应看到当前修订，换稿时移除同章旧版本索引，避免过期内容混入。
        conn.execute("DELETE FROM drafts_fts WHERE chapter_no=?", (chapter,))
    chunk_rows: list[tuple[str, int, int, int, str]] = []
    for line_start, line_end, body in _iter_draft_chunks(text):
        tokenized = tokenize(body, language, user_terms=terms)
        if not tokenized:
            continue
        chunk_rows.append((draft_id, chapter, line_start, line_end, tokenized))
    if chunk_rows:
        conn.executemany(
            "INSERT INTO drafts_fts(draft_id, chapter_no, line_start, line_end, body)"
            " VALUES(?,?,?,?,?)",
            chunk_rows,
        )
    try:
        conn.execute(
            "UPDATE draft_index SET fts_indexed_at=datetime('now') WHERE id=?",
            (draft_id,),
        )
    except sqlite3.Error:
        # 兼容尚未执行 v18 的独立旧库连接。
        pass
    return len(chunk_rows)


@dataclass(frozen=True)
class BatchDraftFtsItem:
    draft_id: str
    chapter: int
    new_text: str
    old_draft_id: str | None = None
    old_text: str | None = None
    old_fts_indexed_at: str | None = None


def update_drafts_fts_batch(
    conn: sqlite3.Connection,
    items: Sequence[BatchDraftFtsItem],
    *,
    tokenizer_context: tuple[str, tuple[str, ...]] | None = None,
) -> int:
    """Batch-update ``drafts_fts`` for multiple chapters inside the caller's transaction.

    Reuses existing tokenized ``body`` rows from ``drafts_fts`` for unchanged
    paragraphs whenever ``old_fts_indexed_at`` is set and paragraph line ranges
    are unchanged, falling back to full-chapter ``index_draft_fts`` otherwise.
    """
    if not items:
        return 0

    resolved_context = (
        project_tokenizer_context(conn) if tokenizer_context is None else tokenizer_context
    )
    language, terms = resolved_context

    incremental_candidates: list[
        tuple[
            BatchDraftFtsItem,
            list[tuple[int, int, str]],
            list[tuple[int, int, str]],
        ]
    ] = []
    fallback_items: list[BatchDraftFtsItem] = []

    for item in items:
        if (
            item.old_draft_id is None
            or item.old_fts_indexed_at is None
            or item.old_text is None
            or item.old_text.count("\n") != item.new_text.count("\n")
            or item.old_text.count("\r") != item.new_text.count("\r")
        ):
            fallback_items.append(item)
            continue

        old_chunks = list(_iter_draft_chunks(item.old_text))
        new_chunks = list(_iter_draft_chunks(item.new_text))
        if len(old_chunks) != len(new_chunks) or any(
            o_start != n_start or o_end != n_end
            for (o_start, o_end, _), (n_start, n_end, _) in zip(old_chunks, new_chunks, strict=True)
        ):
            fallback_items.append(item)
            continue

        incremental_candidates.append((item, old_chunks, new_chunks))

    existing_by_chapter: dict[int, dict[tuple[int, int], str]] = {}
    if incremental_candidates:
        expected_old_id = {item.chapter: item.old_draft_id for item, _, _ in incremental_candidates}
        candidate_chapters = list(expected_old_id.keys())
        chunk_size = 500
        for offset in range(0, len(candidate_chapters), chunk_size):
            batch_chapters = candidate_chapters[offset : offset + chunk_size]
            placeholders = ",".join("?" for _ in batch_chapters)
            rows = conn.execute(
                f"SELECT chapter_no, draft_id, line_start, line_end, body"
                f" FROM drafts_fts WHERE chapter_no IN ({placeholders})",
                batch_chapters,
            ).fetchall()
            for r in rows:
                ch = int(r["chapter_no"])
                if str(r["draft_id"]) != expected_old_id.get(ch):
                    continue
                existing_by_chapter.setdefault(ch, {})[
                    (int(r["line_start"]), int(r["line_end"]))
                ] = str(r["body"])

    incremental_chapters: list[int] = []
    incremental_draft_ids: list[str] = []
    incremental_rows: list[tuple[str, int, int, int, str]] = []

    for item, old_chunks, new_chunks in incremental_candidates:
        existing_ranges = existing_by_chapter.get(item.chapter)
        if old_chunks and not existing_ranges:
            fallback_items.append(item)
            continue

        incremental_chapters.append(item.chapter)
        incremental_draft_ids.append(item.draft_id)
        for (o_start, o_end, o_body), (n_start, n_end, n_body) in zip(
            old_chunks, new_chunks, strict=True
        ):
            if (
                n_body == o_body
                and existing_ranges is not None
                and (n_start, n_end) in existing_ranges
            ):
                tokenized = existing_ranges[(n_start, n_end)]
            else:
                tokenized = tokenize(n_body, language, user_terms=terms)
            if tokenized:
                incremental_rows.append((item.draft_id, item.chapter, n_start, n_end, tokenized))

    total_chunks = 0
    if incremental_chapters:
        chunk_size = 500
        for offset in range(0, len(incremental_chapters), chunk_size):
            batch_chapters = incremental_chapters[offset : offset + chunk_size]
            placeholders = ",".join("?" for _ in batch_chapters)
            conn.execute(
                f"DELETE FROM drafts_fts WHERE chapter_no IN ({placeholders})",
                batch_chapters,
            )
        if incremental_rows:
            conn.executemany(
                "INSERT INTO drafts_fts(draft_id, chapter_no, line_start, line_end, body)"
                " VALUES(?,?,?,?,?)",
                incremental_rows,
            )
            total_chunks += len(incremental_rows)
        try:
            for offset in range(0, len(incremental_draft_ids), chunk_size):
                batch_ids = incremental_draft_ids[offset : offset + chunk_size]
                placeholders = ",".join("?" for _ in batch_ids)
                conn.execute(
                    f"UPDATE draft_index SET fts_indexed_at=datetime('now')"
                    f" WHERE id IN ({placeholders})",
                    batch_ids,
                )
        except sqlite3.Error:
            pass

    for item in fallback_items:
        total_chunks += index_draft_fts(
            conn,
            item.draft_id,
            item.chapter,
            item.new_text,
            tokenizer_context=resolved_context,
            clear_existing=True,
        )

    return total_chunks


def rebuild_drafts_fts(conn: sqlite3.Connection) -> dict[str, int]:
    """从每章最新 L0 文件全量重建 drafts_fts。"""
    from .l0 import database_file, resolve_draft_path

    tokenizer_context = project_tokenizer_context(conn)
    conn.execute("DELETE FROM drafts_fts")
    try:
        conn.execute("UPDATE draft_index SET fts_indexed_at=NULL")
    except sqlite3.Error:
        pass
    rows = conn.execute(
        "SELECT di.id, di.chapter, di.file_path FROM draft_index di"
        " JOIN (SELECT chapter, MAX(revision_round) AS revision_round"
        "       FROM draft_index GROUP BY chapter) latest"
        "   ON latest.chapter=di.chapter AND latest.revision_round=di.revision_round"
        " ORDER BY di.chapter"
    ).fetchall()
    db_file = database_file(conn) if rows else None
    drafts = chunks = missing = 0
    for row in rows:
        file_path = row["file_path"]
        if not file_path:
            missing += 1
            continue
        try:
            text = resolve_draft_path(conn, file_path, db_path=db_file).read_text(encoding="utf-8")
        except Exception:
            missing += 1
            continue
        chunks += index_draft_fts(
            conn,
            row["id"],
            row["chapter"],
            text,
            tokenizer_context=tokenizer_context,
            clear_existing=False,
        )
        drafts += 1
    conn.commit()
    return {"drafts": drafts, "chunks": chunks, "missing_files": missing}


def index_scene_fts(
    conn: sqlite3.Connection,
    scene_id: str,
    chapter: int,
    summary: str | None,
    scene_text: str | None,
    *,
    tokenizer_context: tuple[str, tuple[str, ...]] | None = None,
) -> None:
    """将单个 L2 场景的摘要与正文写入 l2_scenes_fts；调用方控制事务。"""
    language, terms = (
        project_tokenizer_context(conn) if tokenizer_context is None else tokenizer_context
    )
    summary_tok = tokenize(summary or "", language, user_terms=terms)
    scene_text_tok = tokenize(scene_text or "", language, user_terms=terms)
    conn.execute("DELETE FROM l2_scenes_fts WHERE scene_id=?", (scene_id,))
    conn.execute(
        "INSERT INTO l2_scenes_fts(scene_id, chapter, summary_tok, scene_text_tok) VALUES(?,?,?,?)",
        (scene_id, int(chapter), summary_tok, scene_text_tok),
    )


def delete_scene_fts_by_ids(
    conn: sqlite3.Connection, scene_ids: list[str] | tuple[str, ...]
) -> None:
    """按 scene_id 列表从 l2_scenes_fts 删除陈旧场景索引；调用方控制事务。"""
    if not scene_ids:
        return
    ph = ",".join("?" * len(scene_ids))
    conn.execute(f"DELETE FROM l2_scenes_fts WHERE scene_id IN ({ph})", tuple(scene_ids))


def delete_scene_fts_by_chapter(conn: sqlite3.Connection, chapter: int) -> None:
    """按章节号清除 l2_scenes_fts 索引；调用方控制事务。"""
    conn.execute("DELETE FROM l2_scenes_fts WHERE CAST(chapter AS INTEGER)=?", (int(chapter),))


def rebuild_scenes_fts(conn: sqlite3.Connection, *, commit: bool = True) -> int:
    """从 l2_scenes 全量重建 l2_scenes_fts（派生索引，可丢可重放）。返回索引场景数。"""
    language, terms = project_tokenizer_context(conn)
    conn.execute("DELETE FROM l2_scenes_fts")
    rows = conn.execute(
        "SELECT id, chapter, summary, scene_text FROM l2_scenes ORDER BY chapter, scene_seq"
    ).fetchall()
    payload = [
        (
            row["id"],
            int(row["chapter"]),
            tokenize(row["summary"] or "", language, user_terms=terms),
            tokenize(row["scene_text"] or "", language, user_terms=terms),
        )
        for row in rows
    ]
    if payload:
        conn.executemany(
            "INSERT INTO l2_scenes_fts(scene_id, chapter, summary_tok, scene_text_tok)"
            " VALUES(?,?,?,?)",
            payload,
        )
    if commit:
        conn.commit()
    return len(payload)
