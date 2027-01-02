"""Manuscript-wide draft search and batch find-and-replace over latest L0 drafts.

Search uses ``drafts_fts`` to narrow candidate chapters when FTS tokenization is
provably sound (ASCII whole-word queries where all target chapters are indexed),
and falls back to scanning the latest L0 draft files directly for CJK substrings,
punctuation, or substring matches.  Batch replace supports ``dry_run`` preview
and atomic-precheck commit mode using append-only ``_persist_draft`` revisions.
"""

from __future__ import annotations

import bisect
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..db.connection import project_tokenizer_context
from ..db.l0 import load_draft_text_by_id, resolve_draft_path
from ..tokenizer import tokenize

_ASCII_WORD_QUERY_RE = re.compile(r"^[A-Za-z0-9]+(?:\s+[A-Za-z0-9]+)*$")
_ASCII_WORD_CHAR_RE = re.compile(r"[A-Za-z0-9_]")
_SNIPPET_CONTEXT_CHARS = 36

_PROJECT_REPLACE_LOCKS_GUARD = threading.Lock()
_PROJECT_REPLACE_LOCKS: dict[str, threading.Lock] = {}


def _project_replace_lock(project_id: str) -> threading.Lock:
    with _PROJECT_REPLACE_LOCKS_GUARD:
        lock = _PROJECT_REPLACE_LOCKS.get(project_id)
        if lock is None:
            lock = threading.Lock()
            _PROJECT_REPLACE_LOCKS[project_id] = lock
        return lock


@dataclass(frozen=True)
class LatestDraftRow:
    draft_id: str
    chapter: int
    revision_round: int
    file_path: str
    fts_indexed_at: str | None
    title: str | None


class BatchReplaceError(Exception):
    """Base error for batch replace validation/conflict failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 409,
        code: str = "conflict",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details or {}


def _compile_search_pattern(
    query: str,
    *,
    case_sensitive: bool,
    whole_word: bool,
) -> re.Pattern[str]:
    escaped = re.escape(query)
    if whole_word:
        prefix = r"(?<![A-Za-z0-9_])" if _ASCII_WORD_CHAR_RE.match(query[0]) else ""
        suffix = r"(?![A-Za-z0-9_])" if _ASCII_WORD_CHAR_RE.match(query[-1]) else ""
        escaped = f"{prefix}{escaped}{suffix}"
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(escaped, flags)


def _fts_tokens_for_query(
    conn: sqlite3.Connection,
    query: str,
) -> list[str]:
    language, terms = project_tokenizer_context(conn)
    tokens: list[str] = []
    for raw in tokenize(query[:500], language, user_terms=terms).split():
        cleaned = "".join(ch for ch in raw.strip() if ch.isalnum() or ch == "_")[:64]
        if cleaned and cleaned not in tokens:
            tokens.append(cleaned)
    return tokens


def _load_latest_draft_rows(
    conn: sqlite3.Connection,
    *,
    chapter_from: int | None = None,
    chapter_to: int | None = None,
    chapters: list[int] | None = None,
    exclude_chapters: list[int] | None = None,
) -> list[LatestDraftRow]:
    clauses: list[str] = []
    params: list[Any] = []
    if chapter_from is not None:
        clauses.append("di.chapter >= ?")
        params.append(chapter_from)
    if chapter_to is not None:
        clauses.append("di.chapter <= ?")
        params.append(chapter_to)
    if chapters is not None:
        unique_chapters = sorted(set(chapters))
        if not unique_chapters:
            return []
        placeholders = ",".join("?" for _ in unique_chapters)
        clauses.append(f"di.chapter IN ({placeholders})")
        params.extend(unique_chapters)
    if exclude_chapters:
        unique_excluded = sorted(set(exclude_chapters))
        placeholders = ",".join("?" for _ in unique_excluded)
        clauses.append(f"di.chapter NOT IN ({placeholders})")
        params.extend(unique_excluded)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        rows = conn.execute(
            "SELECT di.id, di.chapter, di.revision_round, di.file_path, di.fts_indexed_at"
            " FROM draft_index di"
            " JOIN (SELECT chapter, MAX(revision_round) AS revision_round"
            "       FROM draft_index GROUP BY chapter) latest"
            "   ON latest.chapter = di.chapter AND latest.revision_round = di.revision_round"
            f" {where_sql}"
            " ORDER BY di.chapter ASC",
            params,
        ).fetchall()
    except sqlite3.OperationalError:
        # Backward compatibility for older DB connections without fts_indexed_at.
        rows = conn.execute(
            "SELECT di.id, di.chapter, di.revision_round, di.file_path, NULL AS fts_indexed_at"
            " FROM draft_index di"
            " JOIN (SELECT chapter, MAX(revision_round) AS revision_round"
            "       FROM draft_index GROUP BY chapter) latest"
            "   ON latest.chapter = di.chapter AND latest.revision_round = di.revision_round"
            f" {where_sql}"
            " ORDER BY di.chapter ASC",
            params,
        ).fetchall()

    titles: dict[int, str] = {}
    if rows:
        chapter_nos = [int(r["chapter"]) for r in rows]
        placeholders = ",".join("?" for _ in chapter_nos)
        try:
            card_rows = conn.execute(
                f"SELECT chapter, title FROM chapter_cards WHERE chapter IN ({placeholders})",
                chapter_nos,
            ).fetchall()
            for cr in card_rows:
                if cr["title"]:
                    titles[int(cr["chapter"])] = str(cr["title"])
        except sqlite3.OperationalError:
            pass

    return [
        LatestDraftRow(
            draft_id=str(r["id"]),
            chapter=int(r["chapter"]),
            revision_round=int(r["revision_round"]),
            file_path=str(r["file_path"] or ""),
            fts_indexed_at=str(r["fts_indexed_at"]) if r["fts_indexed_at"] else None,
            title=titles.get(int(r["chapter"])),
        )
        for r in rows
    ]


def _narrow_candidates_via_fts(
    conn: sqlite3.Connection,
    latest_rows: list[LatestDraftRow],
    *,
    query: str,
    whole_word: bool,
) -> tuple[list[LatestDraftRow], str]:
    """Use ``drafts_fts`` to narrow candidate chapters when provably sound.

    FTS narrowing is used only when:
    - ``whole_word`` is enabled (so partial-word substrings cannot be missed),
    - ``query`` contains only ASCII alphanumeric tokens and whitespace (no CJK
      substrings or punctuation that tokenization strips or splits), and
    - every latest chapter in scope has ``fts_indexed_at`` populated.

    Otherwise we fall back to scanning the latest L0 files directly.
    """
    if not latest_rows:
        return latest_rows, "l0_scan"
    if not whole_word or not _ASCII_WORD_QUERY_RE.match(query.strip()):
        return latest_rows, "l0_scan"
    if any(row.fts_indexed_at is None for row in latest_rows):
        return latest_rows, "l0_scan"

    tokens = _fts_tokens_for_query(conn, query)
    if not tokens:
        return latest_rows, "l0_scan"

    fts_expr = " AND ".join(f'"{tok}"' for tok in tokens)
    try:
        fts_rows = conn.execute(
            "SELECT DISTINCT chapter_no FROM drafts_fts WHERE drafts_fts MATCH ?",
            (fts_expr,),
        ).fetchall()
    except sqlite3.Error:
        return latest_rows, "l0_scan"

    candidate_chapters = {int(r["chapter_no"]) for r in fts_rows}
    narrowed = [row for row in latest_rows if row.chapter in candidate_chapters]
    return narrowed, "fts_narrowed"


def _read_row_text(
    conn: sqlite3.Connection,
    row: LatestDraftRow,
    *,
    db_path: str | Path | None,
) -> str | None:
    if row.file_path:
        try:
            return resolve_draft_path(conn, row.file_path, db_path=db_path).read_text(
                encoding="utf-8"
            )
        except Exception:
            pass
    return load_draft_text_by_id(conn, row.draft_id, db_path=db_path)


def _line_starts(text: str) -> list[int]:
    starts = [0]
    idx = text.find("\n")
    while idx != -1:
        starts.append(idx + 1)
        idx = text.find("\n", idx + 1)
    return starts


def _line_bounds_for_offset(text: str, starts: list[int], offset: int) -> tuple[int, int, int, int]:
    """Return ``(line_no, column, line_start, line_end)`` for a 0-based offset."""
    line_idx = bisect.bisect_right(starts, offset) - 1
    line_start = starts[line_idx]
    if line_idx + 1 < len(starts):
        line_end = starts[line_idx + 1] - 1  # exclude '\n'
    else:
        line_end = len(text)
    if line_end > line_start and text[line_end - 1] == "\r":
        line_end -= 1
    return line_idx + 1, (offset - line_start) + 1, line_start, line_end


def _build_match_snippet(
    text: str,
    start: int,
    end: int,
    *,
    line_start: int,
    line_end: int,
    context_chars: int = _SNIPPET_CONTEXT_CHARS,
) -> tuple[str, int, int]:
    win_start = max(line_start, start - context_chars)
    win_end = min(line_end, max(end, start) + context_chars)
    prefix = "…" if win_start > line_start else ""
    suffix = "…" if win_end < line_end else ""
    raw_before = text[win_start:start].replace("\r", " ").replace("\n", " ")
    raw_match = text[start:end].replace("\r", " ").replace("\n", " ")
    raw_after = text[end:win_end].replace("\r", " ").replace("\n", " ")
    snippet = f"{prefix}{raw_before}{raw_match}{raw_after}{suffix}"
    match_start = len(prefix) + len(raw_before)
    match_end = match_start + len(raw_match)
    return snippet, match_start, match_end


def search_drafts(
    conn: sqlite3.Connection,
    *,
    db_path: str | Path | None,
    query: str,
    case_sensitive: bool = False,
    whole_word: bool = False,
    chapter_from: int | None = None,
    chapter_to: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Search the latest revision of every chapter draft in range."""
    latest_rows = _load_latest_draft_rows(
        conn,
        chapter_from=chapter_from,
        chapter_to=chapter_to,
    )
    candidate_rows, search_mode = _narrow_candidates_via_fts(
        conn,
        latest_rows,
        query=query,
        whole_word=whole_word,
    )
    pattern = _compile_search_pattern(
        query,
        case_sensitive=case_sensitive,
        whole_word=whole_word,
    )

    total_matches = 0
    total_chapters = 0
    returned_matches = 0
    chapter_results: list[dict[str, Any]] = []

    for row in candidate_rows:
        text = _read_row_text(conn, row, db_path=db_path)
        if not text:
            continue
        matches_in_chapter = list(pattern.finditer(text))
        if not matches_in_chapter:
            continue

        chapter_match_count = len(matches_in_chapter)
        chapter_start_global = total_matches
        chapter_end_global = total_matches + chapter_match_count
        total_matches = chapter_end_global
        total_chapters += 1

        # Determine slice of this chapter's matches falling into [offset, offset + limit).
        slice_start = max(0, offset - chapter_start_global)
        slice_end = min(chapter_match_count, (offset + limit) - chapter_start_global)
        if slice_start >= slice_end:
            continue

        starts = _line_starts(text)
        page_hits: list[dict[str, Any]] = []
        for match in matches_in_chapter[slice_start:slice_end]:
            start, end = match.start(), match.end()
            line_no, column, line_start, line_end = _line_bounds_for_offset(text, starts, start)
            snippet, s_start, s_end = _build_match_snippet(
                text,
                start,
                end,
                line_start=line_start,
                line_end=line_end,
            )
            page_hits.append(
                {
                    "line_no": line_no,
                    "column": column,
                    "start_offset": start,
                    "end_offset": end,
                    "match_text": match.group(0),
                    "snippet": snippet,
                    "snippet_match_start": s_start,
                    "snippet_match_end": s_end,
                }
            )

        returned_matches += len(page_hits)
        chapter_results.append(
            {
                "chapter": row.chapter,
                "title": row.title,
                "revision_id": row.draft_id,
                "revision_round": row.revision_round,
                "match_count": chapter_match_count,
                "matches": page_hits,
            }
        )

    return {
        "query": query,
        "case_sensitive": case_sensitive,
        "whole_word": whole_word,
        "chapter_from": chapter_from,
        "chapter_to": chapter_to,
        "search_mode": search_mode,
        "total_matches": total_matches,
        "total_chapters": total_chapters,
        "returned_matches": returned_matches,
        "truncated": (offset + returned_matches) < total_matches,
        "limit": limit,
        "offset": offset,
        "chapters": chapter_results,
    }


def _check_active_generation_locks(
    conn: sqlite3.Connection,
    project_id: str,
    target_chapters: set[int],
) -> None:
    """Raise 409 BatchReplaceError if an active generation job locks target chapters."""
    from ..app import agent_runtime
    from ..app.autopilot_manager import get_autopilot_manager

    if agent_runtime.project_has_active_run(project_id):
        raise BatchReplaceError(
            "创作助手正在推进本项目，请等待完成后再执行批量替换",
            status_code=409,
            code="active_generation_lock",
            details={"reason": "agent_active"},
        )

    mgr = get_autopilot_manager()
    for session in mgr.list_for_project(project_id):
        if session.status in ("running", "degraded"):
            raise BatchReplaceError(
                "自动连写任务正在运行，请等待或取消后再执行批量替换",
                status_code=409,
                code="active_generation_lock",
                details={"reason": "autopilot_active", "session_id": session.session_id},
            )

    try:
        batch_row = conn.execute(
            "SELECT id FROM draft_batches WHERE status='running' LIMIT 1"
        ).fetchone()
        if batch_row is not None:
            raise BatchReplaceError(
                "批量生成任务正在运行，请等待完成后再执行批量替换",
                status_code=409,
                code="active_generation_lock",
                details={"reason": "batch_active", "batch_id": str(batch_row["id"])},
            )
    except sqlite3.OperationalError:
        pass

    try:
        running_rows = conn.execute(
            "SELECT DISTINCT chapter FROM pipeline_run WHERE status='running' ORDER BY chapter ASC"
        ).fetchall()
        running_chapters = [int(r["chapter"]) for r in running_rows if r["chapter"] is not None]
        locked_targets = sorted(ch for ch in running_chapters if ch in target_chapters)
        if locked_targets:
            chapters_label = "、".join(f"第 {ch} 章" for ch in locked_targets)
            raise BatchReplaceError(
                f"{chapters_label}正在生成中，请等待完成或在批量替换中排除锁定章节",
                status_code=409,
                code="active_generation_lock",
                details={"reason": "pipeline_running", "locked_chapters": locked_targets},
            )
    except sqlite3.OperationalError:
        pass


def _build_replace_snippets(
    text: str,
    matches: list[re.Match[str]],
    replacement: str,
    *,
    max_snippets: int,
) -> list[dict[str, Any]]:
    if max_snippets <= 0 or not matches:
        return []
    starts = _line_starts(text)
    snippets: list[dict[str, Any]] = []
    for match in matches[:max_snippets]:
        start, end = match.start(), match.end()
        line_no, _, line_start, line_end = _line_bounds_for_offset(text, starts, start)
        win_start = max(line_start, start - _SNIPPET_CONTEXT_CHARS)
        win_end = min(line_end, end + _SNIPPET_CONTEXT_CHARS)
        prefix = "…" if win_start > line_start else ""
        suffix = "…" if win_end < line_end else ""
        before_part = text[win_start:start].replace("\r", " ").replace("\n", " ")
        matched_part = text[start:end].replace("\r", " ").replace("\n", " ")
        after_part = text[end:win_end].replace("\r", " ").replace("\n", " ")
        repl_display = replacement.replace("\r", " ").replace("\n", " ")
        snippets.append(
            {
                "line_no": line_no,
                "before": f"{prefix}{before_part}{matched_part}{after_part}{suffix}",
                "after": f"{prefix}{before_part}{repl_display}{after_part}{suffix}",
            }
        )
    return snippets


def replace_drafts(
    conn: sqlite3.Connection,
    *,
    project_id: str,
    db_path: str | Path,
    query: str,
    replacement: str,
    case_sensitive: bool = False,
    whole_word: bool = False,
    chapter_from: int | None = None,
    chapter_to: int | None = None,
    chapters: list[int] | None = None,
    exclude_chapters: list[int] | None = None,
    dry_run: bool = True,
    expected_base_revisions: dict[int, str] | None = None,
    max_snippets_per_chapter: int = 5,
    max_total_snippets: int = 50,
) -> dict[str, Any]:
    """Preview or commit a batch find-and-replace across latest chapter drafts."""
    pattern = _compile_search_pattern(
        query,
        case_sensitive=case_sensitive,
        whole_word=whole_word,
    )

    if dry_run:
        latest_rows = _load_latest_draft_rows(
            conn,
            chapter_from=chapter_from,
            chapter_to=chapter_to,
            chapters=chapters,
            exclude_chapters=exclude_chapters,
        )
        candidate_rows, _ = _narrow_candidates_via_fts(
            conn,
            latest_rows,
            query=query,
            whole_word=whole_word,
        )
        preview_chapters: list[dict[str, Any]] = []
        total_replacements = 0
        emitted_snippets = 0
        snippets_truncated = False

        for row in candidate_rows:
            text = _read_row_text(conn, row, db_path=db_path)
            if not text:
                continue
            matches = list(pattern.finditer(text))
            if not matches:
                continue
            new_text = pattern.sub(lambda _m: replacement, text)
            if new_text == text:
                continue
            remaining_budget = max(0, max_total_snippets - emitted_snippets)
            allowed = min(max_snippets_per_chapter, remaining_budget)
            snippets = _build_replace_snippets(text, matches, replacement, max_snippets=allowed)
            emitted_snippets += len(snippets)
            if len(snippets) < len(matches):
                snippets_truncated = True
            total_replacements += len(matches)
            preview_chapters.append(
                {
                    "chapter": row.chapter,
                    "title": row.title,
                    "base_revision_id": row.draft_id,
                    "base_revision_round": row.revision_round,
                    "new_revision_id": None,
                    "new_revision_round": None,
                    "replacement_count": len(matches),
                    "snippets": snippets,
                }
            )

        return {
            "dry_run": True,
            "query": query,
            "replacement": replacement,
            "case_sensitive": case_sensitive,
            "whole_word": whole_word,
            "total_replacements": total_replacements,
            "affected_chapters": len(preview_chapters),
            "snippets_truncated": snippets_truncated,
            "chapters": preview_chapters,
        }

    # Commit mode
    if not expected_base_revisions:
        raise BatchReplaceError(
            "提交批量替换前必须先预览并提供每章的 expected_base_revisions",
            status_code=422,
            code="missing_expected_revisions",
        )

    from ..control_plane.orchestrator import (
        BatchDraftItem,
        DraftRevisionConflict,
        _persist_drafts_batch,
    )

    with _project_replace_lock(project_id):
        latest_rows = _load_latest_draft_rows(
            conn,
            chapter_from=chapter_from,
            chapter_to=chapter_to,
            chapters=chapters,
            exclude_chapters=exclude_chapters,
        )
        latest_by_chapter = {row.chapter: row for row in latest_rows}

        # Compute planned edits across all chapters in scope, keeping initial
        # text in memory for incremental FTS reuse and commit snippet building.
        planned: list[tuple[LatestDraftRow, str, str, list[re.Match[str]]]] = []
        for row in latest_rows:
            text = _read_row_text(conn, row, db_path=db_path)
            if not text:
                continue
            matches = list(pattern.finditer(text))
            if not matches:
                continue
            new_text = pattern.sub(lambda _m: replacement, text)
            if new_text == text:
                continue
            planned.append((row, text, new_text, matches))

        # Validate every affected chapter AND every chapter in expected_base_revisions
        # before writing anything so no partial replacements ever occur.
        chapters_to_validate = sorted(
            {row.chapter for row, _, _, _ in planned} | set(expected_base_revisions.keys())
        )
        conflicts: list[dict[str, Any]] = []
        for ch in chapters_to_validate:
            expected_id = expected_base_revisions.get(ch)
            matched_row = latest_by_chapter.get(ch)
            if matched_row is None:
                # Chapter may exist outside filter or have been deleted; check DB directly.
                db_row = conn.execute(
                    "SELECT id FROM draft_index WHERE chapter=?"
                    " ORDER BY revision_round DESC, created_at DESC LIMIT 1",
                    (ch,),
                ).fetchone()
                current_id = str(db_row["id"]) if db_row is not None else None
            else:
                current_id = matched_row.draft_id
            if expected_id != current_id:
                conflicts.append(
                    {
                        "chapter": ch,
                        "expected_revision_id": expected_id,
                        "current_revision_id": current_id,
                    }
                )

        if conflicts:
            first = conflicts[0]
            conflict_chapters = "、".join(f"第 {c['chapter']} 章" for c in conflicts)
            raise BatchReplaceError(
                f"{conflict_chapters}已产生新修订，请重新预览后再执行批量替换",
                status_code=409,
                code="revision_conflict",
                details={
                    "chapter": first["chapter"],
                    "expected_revision_id": first["expected_revision_id"],
                    "current_revision_id": first["current_revision_id"],
                    "conflicts": conflicts,
                },
            )

        target_chapters = {row.chapter for row, _, _, _ in planned}
        if target_chapters:
            _check_active_generation_locks(conn, project_id, target_chapters)

        batch_items = [
            BatchDraftItem(
                chapter=row.chapter,
                text=new_text,
                expected_base_revision_id=row.draft_id,
                old_text=old_text,
            )
            for row, old_text, new_text, _ in planned
        ]

        try:
            batch_results = _persist_drafts_batch(
                conn,
                batch_items,
                project_id,
                str(db_path),
                supersede_alignment=True,
                extra_expected_revisions=expected_base_revisions,
            )
        except DraftRevisionConflict as exc:
            conflict_list = exc.conflicts or [
                {
                    "chapter": exc.chapter,
                    "expected_revision_id": exc.expected_id,
                    "current_revision_id": exc.current_id,
                }
            ]
            first = conflict_list[0]
            conflict_chapters = "、".join(
                f"第 {c['chapter']} 章" for c in conflict_list if c.get("chapter") is not None
            )
            msg = (
                f"{conflict_chapters}已产生新修订，请重新预览后再执行批量替换"
                if conflict_chapters
                else "草稿已产生新修订，请重新预览后再执行批量替换"
            )
            raise BatchReplaceError(
                msg,
                status_code=409,
                code="revision_conflict",
                details={
                    "chapter": first["chapter"],
                    "expected_revision_id": first["expected_revision_id"],
                    "current_revision_id": first["current_revision_id"],
                    "conflicts": conflict_list,
                },
            ) from exc
        except Exception as exc:
            raise BatchReplaceError(
                "批量替换草稿修订落盘失败",
                status_code=500,
                code="persist_failed",
            ) from exc

        results_by_chapter = {res.chapter: res for res in batch_results}
        committed_chapters: list[dict[str, Any]] = []
        total_replacements = 0
        emitted_snippets = 0
        snippets_truncated = False

        for row, old_text, _new_text, matches in planned:
            res = results_by_chapter[row.chapter]
            remaining_budget = max(0, max_total_snippets - emitted_snippets)
            allowed = min(max_snippets_per_chapter, remaining_budget)
            snippets = _build_replace_snippets(old_text, matches, replacement, max_snippets=allowed)
            emitted_snippets += len(snippets)
            if len(snippets) < len(matches):
                snippets_truncated = True
            total_replacements += len(matches)
            committed_chapters.append(
                {
                    "chapter": row.chapter,
                    "title": row.title,
                    "base_revision_id": row.draft_id,
                    "base_revision_round": row.revision_round,
                    "new_revision_id": res.draft_id,
                    "new_revision_round": res.revision_round,
                    "replacement_count": len(matches),
                    "snippets": snippets,
                }
            )

        return {
            "dry_run": False,
            "query": query,
            "replacement": replacement,
            "case_sensitive": case_sensitive,
            "whole_word": whole_word,
            "total_replacements": total_replacements,
            "affected_chapters": len(committed_chapters),
            "snippets_truncated": snippets_truncated,
            "chapters": committed_chapters,
        }
