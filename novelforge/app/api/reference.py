"""参考书拆解与换皮改写端点（docs/NovelForge/24-参考书拆解与换皮改写.md）。

POST /{project_id}/reference/analyze                         上传 1–3 本参考书，202 后台拆解
GET  /{project_id}/reference/blueprint                       最新蓝图（还没有时返回 null）
GET  /{project_id}/reference/blueprint/{blueprint_id}        指定蓝图
POST /{project_id}/reference/blueprint/{blueprint_id}/adapt  生成 3 套换皮改写方案
POST /{project_id}/reference/blueprint/{blueprint_id}/apply  把选中/编辑后的方案写进项目

前端只原样显示 400 的中文 detail，所以用户可修正的错误一律 400 + 纯中文原因。
"""

from __future__ import annotations

import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ...coldstart import reference_analysis as ra
from ...craft import reference_blueprint as rb
from ...db.connection import project_content_language
from .. import agent_runtime
from ..deps import ProjectMeta, ProjectRegistry, get_registry
from ..models import (
    ReferenceAdaptRequest,
    ReferenceAnalyzeRequest,
    ReferenceApplyRequest,
    ReferenceApplyResponse,
    ReferenceBlueprintResponse,
)
from ..security import sanitize_user_text

router = APIRouter(tags=["reference"])

# "查重 → 建行 → 起线程"在本进程内串行：并发上传不会各起一个分析。
_ANALYZE_LOCK = threading.Lock()


def _project(registry: ProjectRegistry, project_id: str) -> ProjectMeta:
    pm = registry.get(project_id)
    if pm is None:
        raise HTTPException(404, f"项目不存在: {project_id}")
    return pm


def _require_blueprint(conn, blueprint_id: str) -> dict:
    record = rb.get_blueprint(conn, blueprint_id)
    if record is None:
        raise HTTPException(404, "参考书蓝图不存在")
    return record


def _with_adaptation_degraded(degraded: Any, meta: dict) -> dict:
    """只改 degraded.adaptation 与 reasons.adaptation；其余阶段的降级记录原样保留。"""
    merged = dict(degraded) if isinstance(degraded, dict) else {}
    reasons = merged.get("reasons")
    reasons = dict(reasons) if isinstance(reasons, dict) else {}
    merged["adaptation"] = bool(meta.get("degraded"))
    reasons["adaptation"] = meta.get("reason")
    merged["reasons"] = reasons
    return merged


@router.post(
    "/{project_id}/reference/analyze",
    response_model=ReferenceBlueprintResponse,
    status_code=202,
)
def analyze_references(
    project_id: str,
    req: ReferenceAnalyzeRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    pm = _project(registry, project_id)
    books = [book.model_dump() for book in req.books]
    try:
        ra.validate_books(books)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    chapters = req.blueprint_chapters
    if not ra.MIN_CHAPTERS <= chapters <= ra.MAX_CHAPTERS:
        raise HTTPException(400, f"拆解参考章数需在 {ra.MIN_CHAPTERS}–{ra.MAX_CHAPTERS} 章之间")

    with _ANALYZE_LOCK:
        conn = registry.open_conn(project_id)
        try:
            # latest_blueprint 顺带把进程重启留下的 analyzing 行判为失败，不会误挡新上传
            latest = rb.latest_blueprint(conn)
            if latest is not None and latest["status"] == "analyzing":
                raise HTTPException(409, "已有参考书正在拆解，请等待完成后再上传")
            language = project_content_language(conn)
            record = rb.create_blueprint(
                conn,
                content_language=language,
                blueprint_chapters=chapters,
                books=books,
            )
        finally:
            conn.close()
        # 先关请求连接再起线程：分析线程自己开连接，两边不在同一时刻开/关同一个库。
        # 新行在登记进活动集合前不能被读到，所以在锁内起线程、返回建行时的 record。
        ra.start_analysis(
            registry,
            project_id,
            pm.db_path,
            record["id"],
            books,
            chapters,
            language,
        )
    return record


@router.get(
    "/{project_id}/reference/blueprint",
    response_model=ReferenceBlueprintResponse | None,
)
def get_latest_blueprint(
    project_id: str,
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        return rb.latest_blueprint(conn)
    finally:
        conn.close()


@router.get(
    "/{project_id}/reference/blueprint/{blueprint_id}",
    response_model=ReferenceBlueprintResponse,
)
def get_blueprint(
    project_id: str,
    blueprint_id: str,
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    conn = registry.open_conn(project_id)
    try:
        return _require_blueprint(conn, blueprint_id)
    finally:
        conn.close()


@router.post(
    "/{project_id}/reference/blueprint/{blueprint_id}/adapt",
    response_model=ReferenceBlueprintResponse,
)
def adapt_blueprint(
    project_id: str,
    blueprint_id: str,
    req: ReferenceAdaptRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    pm = _project(registry, project_id)
    hints = sanitize_user_text(req.rewrite_hints, max_length=2000) if req.rewrite_hints else None
    hints = (hints or "").strip() or None
    conn = registry.open_conn(project_id)
    try:
        record = _require_blueprint(conn, blueprint_id)
        if record["status"] not in ("analyzed", "applied"):
            if record["status"] == "failed":
                raise HTTPException(409, "蓝图分析失败，请重新上传参考书")
            raise HTTPException(409, "蓝图尚未分析完成，请稍候再生成改写方案")
        adaptations, meta = ra.generate_adaptations(
            conn,
            project_id,
            pm.db_path,
            record,
            rewrite_hints=hints,
            content_language=record.get("content_language") or project_content_language(conn),
        )
        # generate_adaptations 只返回不落库；update_blueprint 只合并顶层键，
        # 所以 degraded 要整份写回。不传 status：传了会把 error 一并覆盖。
        current = rb.raw_blueprint_data(conn, blueprint_id) or {}
        updates: dict[str, Any] = {
            "adaptations": adaptations,
            "rewrite_hints": hints,
            "degraded": _with_adaptation_degraded(current.get("degraded"), meta),
        }
        applied = current.get("applied")
        if isinstance(applied, dict):
            # 方案列表整套换新，旧序号不再指向项目里已应用的那套；其余应用记录保留
            updates["applied"] = {**applied, "adaptation_index": None}
        rb.update_blueprint(conn, blueprint_id, data_updates=updates)
        return _require_blueprint(conn, blueprint_id)
    finally:
        conn.close()


@router.post(
    "/{project_id}/reference/blueprint/{blueprint_id}/apply",
    response_model=ReferenceApplyResponse,
)
def apply_blueprint(
    project_id: str,
    blueprint_id: str,
    req: ReferenceApplyRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    _project(registry, project_id)
    # apply 会改写设定、等级和人物：Agent 推进途中改写，它会在新旧混杂的设定上继续规划和起草
    if agent_runtime.project_has_active_run(project_id):
        raise HTTPException(409, "创作助手正在推进，请等待完成后再应用改写方案")
    conn = registry.open_conn(project_id)
    try:
        try:
            report = rb.apply_blueprint(
                conn,
                blueprint_id,
                project_id=project_id,
                adaptation_index=req.adaptation_index,
                adaptation=req.adaptation,
                rights_confirmed=req.rights_confirmed,
            )
        except rb.BlueprintNotFoundError as exc:
            raise HTTPException(404, "参考书蓝图不存在") from exc
        except rb.BlueprintStateError as exc:  # ValueError 子类，须先于 ValueError
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"blueprint": _require_blueprint(conn, blueprint_id), "report": report}
    finally:
        conn.close()
