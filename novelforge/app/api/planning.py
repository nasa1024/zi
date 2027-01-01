"""Planning-window, chapter-contract, alignment, and revision APIs."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...planning.context import gather_plan_context
from ...planning.helpers import load_json_or_fallback
from ...planning.replanner import build_replan_context, render_replan_hints
from ...planning.repository import DecisionConflictError, load_decision, resolve_decision
from ...planning.service import PlanningService
from ..deps import ProjectRegistry, get_registry
from ..security import sanitize_user_text

router = APIRouter(tags=["planning"])


class GenerateWindowRequest(BaseModel):
    start_chapter: int = Field(ge=1)
    horizon: int = Field(default=5, ge=1, le=10)
    hints: str | None = None
    candidate_count: int = Field(default=3, ge=1, le=3)


class ApproveWindowRequest(BaseModel):
    option_id: str | None = None
    lock: bool = True
    replace_policy: Literal["preserve_locked", "unlocked_only", "replace_unwritten"] = (
        "replace_unwritten"
    )


class ReplanRequest(BaseModel):
    mode: Literal["patch", "replan"] = "patch"
    horizon: int = Field(default=5, ge=1, le=10)
    preserve_locked: bool = True
    reason: str | None = None
    apply: bool = True


class DraftUpdateRequest(BaseModel):
    draft_text: str = Field(min_length=1)
    base_revision_id: str | None = None


class DraftRestoreRequest(BaseModel):
    base_revision_id: str | None


class DraftBatchReplaceRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    replacement: str = Field(..., max_length=2000)
    case_sensitive: bool = False
    whole_word: bool = False
    chapter_from: int | None = Field(default=None, ge=1)
    chapter_to: int | None = Field(default=None, ge=1)
    chapters: list[int] | None = None
    exclude_chapters: list[int] | None = None
    dry_run: bool = True
    expected_base_revisions: dict[int, str] | None = None
    max_snippets_per_chapter: int = Field(default=5, ge=1, le=20)
    max_total_snippets: int = Field(default=50, ge=1, le=200)


def _project(registry: ProjectRegistry, project_id: str):
    project = registry.get(project_id)
    if project is None:
        raise HTTPException(404, f"项目不存在: {project_id}")
    return project


@router.post("/{project_id}/planning/windows/generate", status_code=201)
def generate_planning_window(
    project_id: str,
    req: GenerateWindowRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    project = _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        service = PlanningService(db_path=project.db_path)
        window = service.generate_window(
            conn,
            project_id=project_id,
            start_chapter=req.start_chapter,
            horizon=req.horizon,
            source="planning_api",
            hints=(sanitize_user_text(req.hints, max_length=2000) if req.hints else None),
            candidate_count=req.candidate_count,
        )
        if window.error:
            raise HTTPException(503, window.error)
        decision = service.create_pending_decision(
            conn,
            project_id=project_id,
            window=window,
            actor="planning:web",
        )
        return {**window.to_dict(), "decision": decision}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        conn.close()


@router.post("/{project_id}/planning/windows/{decision_id}/approve")
def approve_planning_window(
    project_id: str,
    decision_id: str,
    req: ApproveWindowRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        decision = load_decision(conn, decision_id)
        if (
            decision.get("stage") != "chapter_route"
            or decision.get("scope_type") != "chapter"
            or (decision.get("context") or {}).get("project_id") != project_id
        ):
            # A decision id is not a bearer capability: only a planning-route
            # decision created for this project may mutate its chapter plans.
            raise HTTPException(404, "planning decision not found for this project")
        option_id = req.option_id or decision.get("recommended_option_id")
        if not option_id:
            raise HTTPException(422, "decision has no selectable option")
        if decision["status"] == "awaiting_choice":
            # Keep resolution and plan projection in one transaction.  If any
            # chapter fails validation/write, the decision remains selectable.
            decision = resolve_decision(conn, decision_id, option_id, commit=False)
        elif decision.get("selected_option_id") != option_id:
            raise HTTPException(409, "decision already approved with another option")
        applied = PlanningService().apply_decision(
            conn,
            decision,
            lock=req.lock,
            replace_policy=req.replace_policy,
            source="planning_api",
        )
        conn.commit()
        return {
            "decision_id": decision_id,
            "selected_option_id": option_id,
            "planned": applied.planned,
            "skipped": applied.skipped,
            "version_ids": applied.version_ids,
        }
    except KeyError as exc:
        conn.rollback()
        raise HTTPException(404, str(exc)) from exc
    except DecisionConflictError as exc:
        conn.rollback()
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        conn.rollback()
        raise HTTPException(422, str(exc)) from exc
    finally:
        conn.close()


@router.get("/{project_id}/chapters/{chapter}/contract")
def get_chapter_contract(
    project_id: str,
    chapter: int,
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        context = gather_plan_context(conn, chapter)
        if context.current_contract is None:
            raise HTTPException(404, f"第 {chapter} 章没有章节契约")
        version = None
        version_id = context.current_contract.get("current_plan_version_id")
        if version_id:
            row = conn.execute(
                "SELECT id, version, status, source_decision_id,"
                " source_alignment_report_id, based_on_chapter, reason, divergence_score,"
                " created_at, activated_at FROM chapter_plan_versions WHERE id=?",
                (version_id,),
            ).fetchone()
            version = dict(row) if row else None
        return {
            "chapter": chapter,
            "contract": context.current_contract,
            "story_plan": context.story_plan,
            "current_volume": context.current_volume,
            "active_arcs": context.active_arcs,
            "due_milestones": context.due_milestones,
            "plan_version": version,
        }
    finally:
        conn.close()


@router.get("/{project_id}/chapters/{chapter}/alignment")
def get_chapter_alignment(
    project_id: str,
    chapter: int,
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        row = conn.execute(
            "SELECT * FROM plan_alignment_reports WHERE chapter=? AND status='current'"
            " ORDER BY created_at DESC LIMIT 1",
            (chapter,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"第 {chapter} 章尚无偏航报告")
        report = dict(row)
        report["detail"] = load_json_or_fallback(report.pop("detail_json"), {})
        actuals = conn.execute(
            "SELECT id, draft_id, payload_json, extractor_version, created_at"
            " FROM chapter_actuals WHERE id=?",
            (report["actuals_id"],),
        ).fetchone()
        report["actuals"] = None
        if actuals:
            report["actuals"] = {
                **{
                    key: actuals[key]
                    for key in ("id", "draft_id", "extractor_version", "created_at")
                },
                "payload": load_json_or_fallback(actuals["payload_json"], {}),
            }
        return report
    finally:
        conn.close()


@router.post("/{project_id}/chapters/{chapter}/replan", status_code=201)
def replan_after_chapter(
    project_id: str,
    chapter: int,
    req: ReplanRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    project = _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        reason = sanitize_user_text(req.reason, max_length=2000) if req.reason else None
        replan_context = build_replan_context(
            conn,
            source_chapter=chapter,
            horizon=req.horizon,
            reason=reason,
            mode=req.mode,
        )
        service = PlanningService(db_path=project.db_path)
        window = service.generate_window(
            conn,
            project_id=project_id,
            start_chapter=chapter + 1,
            horizon=req.horizon,
            source="replan",
            hints=render_replan_hints(replan_context, mode=req.mode),
            candidate_count=3,
        )
        if window.error:
            raise HTTPException(503, window.error)
        if not req.apply:
            decision = service.create_pending_decision(
                conn,
                project_id=project_id,
                window=window,
                actor="planning:replan",
                question=f"第 {chapter} 章偏航后采用哪一套未来路线？",
            )
            return {**window.to_dict(), "decision": decision, "applied": None}

        decision = service.create_compatibility_decision(
            conn,
            project_id=project_id,
            window=window,
            actor="planning:replan:auto",
        )
        report = replan_context.get("alignment_report") or {}
        applied = service.apply_decision(
            conn,
            decision,
            lock=True,
            replace_policy=("preserve_locked" if req.preserve_locked else "replace_unwritten"),
            source="replan",
            based_on_chapter=chapter,
            reason=reason or req.mode,
            divergence_score=report.get("divergence_score"),
            source_alignment_report_id=report.get("id"),
        )
        # create_compatibility_decision intentionally leaves resolution open;
        # resolution and every plan projection become durable together.
        conn.commit()
        return {
            **window.to_dict(),
            "decision": decision,
            "applied": {
                "planned": applied.planned,
                "skipped": applied.skipped,
                "version_ids": applied.version_ids,
            },
        }
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        conn.close()


@router.get("/{project_id}/chapters/{chapter}/plan-versions")
def get_plan_versions(
    project_id: str,
    chapter: int,
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        out = []
        for row in conn.execute(
            "SELECT * FROM chapter_plan_versions WHERE chapter=? ORDER BY version DESC",
            (chapter,),
        ).fetchall():
            item = dict(row)
            item["payload"] = load_json_or_fallback(item.pop("payload_json"), {})
            item["beats"] = []
            for beat in conn.execute(
                "SELECT seq, beat_type, summary, value_axis, arc_id, constraint_level,"
                " witnesses_json FROM chapter_plan_version_beats"
                " WHERE plan_version_id=? ORDER BY seq",
                (item["id"],),
            ).fetchall():
                beat_item = dict(beat)
                beat_item["witnesses"] = load_json_or_fallback(beat_item.pop("witnesses_json"), [])
                item["beats"].append(beat_item)
            out.append(item)
        return out
    finally:
        conn.close()


@router.get("/{project_id}/chapters/{chapter}/draft")
def get_chapter_draft(
    project_id: str,
    chapter: int,
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        row = conn.execute(
            "SELECT id, revision_round, word_count, status, created_at, sha256 FROM draft_index"
            " WHERE chapter=? ORDER BY revision_round DESC LIMIT 1",
            (chapter,),
        ).fetchone()
        if row is None:
            return {
                "chapter": chapter,
                "revision_id": None,
                "revision_round": -1,
                "draft_text": "",
                "word_count": 0,
                "status": "empty",
                "sha256": None,
            }
        from ...db.l0 import load_latest_draft_text

        return {
            "chapter": chapter,
            "revision_id": row["id"],
            "revision_round": row["revision_round"],
            "draft_text": load_latest_draft_text(conn, chapter) or "",
            "word_count": row["word_count"] or 0,
            "status": row["status"],
            "created_at": row["created_at"],
            "sha256": row["sha256"],
        }
    finally:
        conn.close()


@router.patch("/{project_id}/chapters/{chapter}/draft")
def update_chapter_draft(
    project_id: str,
    chapter: int,
    req: DraftUpdateRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    project = _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        latest = conn.execute(
            "SELECT id FROM draft_index WHERE chapter=?"
            " ORDER BY revision_round DESC, created_at DESC LIMIT 1",
            (chapter,),
        ).fetchone()
        latest_id = latest["id"] if latest is not None else None
        if latest_id != req.base_revision_id:
            raise HTTPException(
                409,
                {
                    "message": "草稿已产生新修订，请刷新后再保存",
                    "expected_revision_id": req.base_revision_id,
                    "current_revision_id": latest_id,
                },
            )
        from ...control_plane.orchestrator import (
            DraftRevisionConflict,
            _persist_draft,
        )

        try:
            draft_id = _persist_draft(
                conn,
                req.draft_text,
                chapter,
                project_id,
                project.db_path,
                expected_base_revision_id=req.base_revision_id,
            )
        except DraftRevisionConflict as exc:
            raise HTTPException(
                409,
                {
                    "message": "草稿已产生新修订，请刷新后再保存",
                    "expected_revision_id": exc.expected_id,
                    "current_revision_id": exc.current_id,
                },
            ) from exc
        if draft_id is None:
            raise HTTPException(500, "草稿修订落盘失败")
        # Alignment is derived from the exact draft revision.  Mark the prior
        # report stale until the next validation pass instead of presenting it
        # as evidence for the edited text.
        conn.execute(
            "UPDATE chapter_actuals SET status='superseded', superseded_at=datetime('now')"
            " WHERE chapter=? AND status='current'",
            (chapter,),
        )
        conn.execute(
            "UPDATE plan_alignment_reports SET status='superseded',"
            " superseded_at=datetime('now') WHERE chapter=? AND status='current'",
            (chapter,),
        )
        conn.commit()
        row = conn.execute(
            "SELECT revision_round, word_count, status, created_at, sha256"
            " FROM draft_index WHERE id=?",
            (draft_id,),
        ).fetchone()
        return {
            "chapter": chapter,
            "revision_id": draft_id,
            "revision_round": row["revision_round"],
            "draft_text": req.draft_text,
            "word_count": row["word_count"],
            "status": row["status"],
            "created_at": row["created_at"],
            "sha256": row["sha256"],
            "alignment_status": "stale",
        }
    finally:
        conn.close()


@router.get("/{project_id}/chapters/{chapter}/draft/revisions")
def list_chapter_draft_revisions(
    project_id: str,
    chapter: int,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        total_row = conn.execute(
            "SELECT COUNT(*) AS n FROM draft_index WHERE chapter=?",
            (chapter,),
        ).fetchone()
        total = int(total_row["n"]) if total_row is not None else 0

        head_row = conn.execute(
            "SELECT id FROM draft_index WHERE chapter=?"
            " ORDER BY revision_round DESC, created_at DESC LIMIT 1",
            (chapter,),
        ).fetchone()
        head_id = head_row["id"] if head_row is not None else None

        rows = conn.execute(
            "SELECT id, revision_round, word_count, status, sha256, created_at"
            " FROM draft_index WHERE chapter=?"
            " ORDER BY revision_round DESC, created_at DESC LIMIT ? OFFSET ?",
            (chapter, limit, offset),
        ).fetchall()
        revisions = [
            {
                "revision_id": row["id"],
                "revision_round": row["revision_round"],
                "word_count": row["word_count"] or 0,
                "status": row["status"],
                "sha256": row["sha256"],
                "created_at": row["created_at"],
                "is_current": row["id"] == head_id,
            }
            for row in rows
        ]
        return {
            "chapter": chapter,
            "total": total,
            "limit": limit,
            "offset": offset,
            "revisions": revisions,
        }
    finally:
        conn.close()


@router.get("/{project_id}/chapters/{chapter}/draft/revisions/{revision_id}")
def get_chapter_draft_revision(
    project_id: str,
    chapter: int,
    revision_id: str,
    registry: ProjectRegistry = Depends(get_registry),
):
    project = _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        row = conn.execute(
            "SELECT id, revision_round, word_count, status, sha256, created_at"
            " FROM draft_index WHERE id=? AND chapter=?",
            (revision_id, chapter),
        ).fetchone()
        if row is None:
            raise HTTPException(404, f"草稿修订不存在: {revision_id}")

        from ...db.l0 import load_draft_text_by_id

        draft_text = load_draft_text_by_id(conn, revision_id, db_path=project.db_path)
        if draft_text is None:
            raise HTTPException(404, f"草稿修订正文文件缺失: {revision_id}")

        head_row = conn.execute(
            "SELECT id FROM draft_index WHERE chapter=?"
            " ORDER BY revision_round DESC, created_at DESC LIMIT 1",
            (chapter,),
        ).fetchone()
        head_id = head_row["id"] if head_row is not None else None

        return {
            "chapter": chapter,
            "revision_id": row["id"],
            "revision_round": row["revision_round"],
            "draft_text": draft_text,
            "word_count": row["word_count"] or 0,
            "status": row["status"],
            "sha256": row["sha256"],
            "created_at": row["created_at"],
            "is_current": row["id"] == head_id,
        }
    finally:
        conn.close()


@router.post("/{project_id}/chapters/{chapter}/draft/revisions/{revision_id}/restore")
def restore_chapter_draft_revision(
    project_id: str,
    chapter: int,
    revision_id: str,
    req: DraftRestoreRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    project = _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        target = conn.execute(
            "SELECT id FROM draft_index WHERE id=? AND chapter=?",
            (revision_id, chapter),
        ).fetchone()
        if target is None:
            raise HTTPException(404, f"草稿修订不存在: {revision_id}")

        from ...db.l0 import load_draft_text_by_id

        target_text = load_draft_text_by_id(conn, revision_id, db_path=project.db_path)
        if target_text is None:
            raise HTTPException(404, f"草稿修订正文文件缺失: {revision_id}")

        latest = conn.execute(
            "SELECT id FROM draft_index WHERE chapter=?"
            " ORDER BY revision_round DESC, created_at DESC LIMIT 1",
            (chapter,),
        ).fetchone()
        latest_id = latest["id"] if latest is not None else None
        if latest_id != req.base_revision_id:
            raise HTTPException(
                409,
                {
                    "message": "草稿已产生新修订，请刷新后再恢复",
                    "expected_revision_id": req.base_revision_id,
                    "current_revision_id": latest_id,
                },
            )

        from ...control_plane.orchestrator import (
            DraftRevisionConflict,
            _persist_draft,
        )

        try:
            draft_id = _persist_draft(
                conn,
                target_text,
                chapter,
                project_id,
                project.db_path,
                expected_base_revision_id=req.base_revision_id,
            )
        except DraftRevisionConflict as exc:
            raise HTTPException(
                409,
                {
                    "message": "草稿已产生新修订，请刷新后再恢复",
                    "expected_revision_id": exc.expected_id,
                    "current_revision_id": exc.current_id,
                },
            ) from exc
        if draft_id is None:
            raise HTTPException(500, "草稿修订落盘失败")

        conn.execute(
            "UPDATE chapter_actuals SET status='superseded', superseded_at=datetime('now')"
            " WHERE chapter=? AND status='current'",
            (chapter,),
        )
        conn.execute(
            "UPDATE plan_alignment_reports SET status='superseded',"
            " superseded_at=datetime('now') WHERE chapter=? AND status='current'",
            (chapter,),
        )
        conn.commit()
        row = conn.execute(
            "SELECT revision_round, word_count, status, created_at, sha256"
            " FROM draft_index WHERE id=?",
            (draft_id,),
        ).fetchone()
        return {
            "chapter": chapter,
            "revision_id": draft_id,
            "revision_round": row["revision_round"],
            "draft_text": target_text,
            "word_count": row["word_count"],
            "status": row["status"],
            "created_at": row["created_at"],
            "sha256": row["sha256"],
            "alignment_status": "stale",
            "restored_from_revision_id": revision_id,
        }
    finally:
        conn.close()


@router.post("/{project_id}/drafts/replace")
def replace_project_drafts(
    project_id: str,
    req: DraftBatchReplaceRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    project = _project(registry, project_id)
    if (
        req.chapter_from is not None
        and req.chapter_to is not None
        and req.chapter_from > req.chapter_to
    ):
        raise HTTPException(422, "chapter_from 不能大于 chapter_to")
    conn = registry.open_conn(project_id)
    try:
        from ...memory.draft_search import BatchReplaceError, replace_drafts

        try:
            return replace_drafts(
                conn,
                project_id=project_id,
                db_path=project.db_path,
                query=req.query,
                replacement=req.replacement,
                case_sensitive=req.case_sensitive,
                whole_word=req.whole_word,
                chapter_from=req.chapter_from,
                chapter_to=req.chapter_to,
                chapters=req.chapters,
                exclude_chapters=req.exclude_chapters,
                dry_run=req.dry_run,
                expected_base_revisions=req.expected_base_revisions,
                max_snippets_per_chapter=req.max_snippets_per_chapter,
                max_total_snippets=req.max_total_snippets,
            )
        except BatchReplaceError as exc:
            if exc.status_code == 409:
                raise HTTPException(
                    409,
                    {
                        "code": exc.code,
                        "message": exc.message,
                        **exc.details,
                    },
                ) from exc
            raise HTTPException(exc.status_code, exc.message) from exc
    finally:
        conn.close()
