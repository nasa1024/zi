"""控制平面端点：/pipeline/run + 历史 + SSE 流式。"""

from __future__ import annotations

import json as _json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import StreamingResponse

from ...config import NovelForgeConfig
from ...control_plane.budget import CircuitTripped
from ...control_plane.llm.runtime import build_configured_gateway
from ...control_plane.orchestrator import Orchestrator
from ...control_plane.skill_registry import SkillRegistry
from ...ids import new_id
from ...skills import register_default_skills
from ..deps import ProjectRegistry, get_registry
from ..models import (
    BatchRunRequest,
    BatchRunResponse,
    BudgetSpent,
    ChapterStat,
    DraftBatchChapterInfo,
    DraftBatchDetail,
    DraftBatchInfo,
    NextChapterSuggestion,
    PassageReviseRequest,
    PipelineRunDetail,
    PipelineRunRecord,
    PipelineRunRequest,
    PipelineRunResponse,
    PipelineStats,
    SelectCandidateRequest,
    StageResult,
)

router = APIRouter(tags=["orchestrator"])


def _build_orch(cfg: NovelForgeConfig) -> Orchestrator:
    gw = build_configured_gateway(cfg)
    reg = SkillRegistry()
    register_default_skills(reg)
    return Orchestrator(gw, reg, cfg)


def _make_cfg(
    project_id: str,
    req: PipelineRunRequest | BatchRunRequest,
    registry: ProjectRegistry,
) -> NovelForgeConfig:
    from ...control_plane.llm.runtime import build_project_config

    project = registry.get(project_id)
    db_path = project.db_path if project else "novel.db"
    settings_conn = registry.open_conn(project_id) if project else None
    try:
        cfg = build_project_config(project_id, db_path, settings_conn)
    finally:
        if settings_conn is not None:
            settings_conn.close()
    if req.mode:
        cfg.governance.mode = req.mode
    if req.budget_max_tokens:
        cfg.budget.max_tokens_per_chapter = req.budget_max_tokens
    if req.budget_max_usd:
        cfg.budget.max_usd_per_chapter = req.budget_max_usd
    if req.n_candidates:
        cfg.candidates.n_candidates = max(1, min(3, req.n_candidates))
    if req.quality_check is not None:
        cfg.quality.enabled = req.quality_check
    return cfg


def _apply_embedding_env(cfg: NovelForgeConfig) -> None:
    """兼容入口：委托集中式 config.apply_embedding_env。"""
    from ...config import apply_embedding_env

    apply_embedding_env(cfg)


def _resolved_chapter_goal(conn, req: PipelineRunRequest) -> str:
    """Manual API calls get the same plan-aware default as Autopilot/Agent."""
    from ..chapter_suggest import assemble_chapter_goal
    from ..security import sanitize_user_text

    explicit = sanitize_user_text(req.chapter_goal or "")
    if explicit:
        return explicit
    goal, _ = assemble_chapter_goal(conn, req.chapter_no)
    return goal


@router.post("/{project_id}/pipeline/run", response_model=PipelineRunResponse)
def pipeline_run(
    project_id: str,
    req: PipelineRunRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    from ..security import sanitize_user_text

    cfg = _make_cfg(project_id, req, registry)
    conn = registry.open_conn(project_id)
    stages: list[StageResult] = []
    stage_acc: list[StageResult] = []

    def on_stage(stage: str, status: str, detail: dict) -> None:
        stage_acc.append(
            StageResult.model_validate({"stage": stage, "status": status, "detail": detail})
        )

    try:
        orch = _build_orch(cfg)
        outcome = orch.generate_chapter(
            req.chapter_no,
            conn,
            chapter_goal=_resolved_chapter_goal(conn, req),
            entity_ids=req.entity_ids,
            keyword_query=sanitize_user_text(req.keyword_query or "")
            if req.keyword_query
            else None,
            interaction_mode=req.interaction_mode,
            progress_cb=on_stage,
        )

        stages = stage_acc or [
            StageResult(stage="plan", status="ok", detail={}),
            StageResult(stage="recall", status="ok", detail={}),
            StageResult(
                stage="draft",
                status="ok" if outcome.ok else "blocked",
                detail={"chars": len(outcome.draft_text)},
            ),
            StageResult(stage="check", status="ok", detail={"issues": len(outcome.issues)}),
            StageResult(
                stage="gate",
                status="ok",
                detail={
                    "committed": len(outcome.fact_ids_committed),
                    "queued": len(outcome.candidates_queued),
                },
            ),
        ]
        final_gate = (
            "state_degraded"
            if getattr(outcome, "state_degraded", False)
            else "committed_canon"
            if outcome.fact_ids_committed
            else "enqueued_review"
            if outcome.candidates_queued
            else "no_candidates"
        )
        return PipelineRunResponse(
            run_id=outcome.run_id or new_id("run"),
            chapter_no=req.chapter_no,
            stages=stages,
            final_gate=final_gate,
            draft_text=outcome.draft_text,
            budget_spent=BudgetSpent(tokens=outcome.usage_tokens, usd=outcome.usage_usd),
            circuit_breaker_tripped=False,
            quality_score=getattr(outcome, "quality_score", None),
            quality_dimensions=getattr(outcome, "quality_dimensions", None),
            cache_read_tokens=getattr(outcome, "cache_read_tokens", 0),
            alignment_report=getattr(outcome, "alignment_report", None),
            recommended_plan_action=getattr(outcome, "recommended_plan_action", None),
            error=outcome.error,
        )
    except CircuitTripped as e:
        return PipelineRunResponse(
            run_id=new_id("run"),
            chapter_no=req.chapter_no,
            stages=stage_acc
            + [
                StageResult(
                    stage="circuit_breaker",
                    status="circuit_broken",
                    detail={"reason": e.reason, "spent": e.spent, "cap": e.cap},
                )
            ],
            final_gate="circuit_broken",
            budget_spent=BudgetSpent(tokens=0, usd=0.0),
            circuit_breaker_tripped=True,
            error=str(e),
        )
    except Exception as e:
        return PipelineRunResponse(
            run_id=new_id("run"),
            chapter_no=req.chapter_no,
            stages=stage_acc,
            final_gate="error",
            budget_spent=BudgetSpent(tokens=0, usd=0.0),
            error=str(e),
        )
    finally:
        conn.close()


@router.post("/{project_id}/pipeline/run/stream")
async def pipeline_run_stream(
    project_id: str,
    req: PipelineRunRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    """SSE 流式生成端点：每个 stage 完成后即时推送，最后推送 done 事件（含完整 draft_text）。"""
    import asyncio

    from ..security import sanitize_user_text

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def _push(data: dict) -> None:
        line = f"data: {_json.dumps(data, ensure_ascii=False)}\n\n"
        loop.call_soon_threadsafe(queue.put_nowait, line)

    def run_sync() -> None:
        cfg = _make_cfg(project_id, req, registry)
        conn = registry.open_conn(project_id)

        def on_stage(stage: str, status: str, detail: dict) -> None:
            _push({"event": "stage", "stage": stage, "status": status, "detail": detail})

        try:
            orch = _build_orch(cfg)
            outcome = orch.generate_chapter(
                req.chapter_no,
                conn,
                chapter_goal=_resolved_chapter_goal(conn, req),
                entity_ids=req.entity_ids,
                keyword_query=sanitize_user_text(req.keyword_query or "")
                if req.keyword_query
                else None,
                interaction_mode=req.interaction_mode,
                progress_cb=on_stage,
            )
            final_gate = (
                "state_degraded"
                if getattr(outcome, "state_degraded", False)
                else "committed_canon"
                if outcome.fact_ids_committed
                else "enqueued_review"
                if outcome.candidates_queued
                else "no_candidates"
            )
            _push(
                {
                    "event": "done",
                    "run_id": outcome.run_id or new_id("run"),
                    "chapter_no": req.chapter_no,
                    "draft_text": outcome.draft_text,
                    "final_gate": final_gate,
                    "tokens": outcome.usage_tokens,
                    "usd": outcome.usage_usd,
                    "cache_read_tokens": getattr(outcome, "cache_read_tokens", 0),
                    "quality_score": getattr(outcome, "quality_score", None),
                    "quality_dimensions": getattr(outcome, "quality_dimensions", None),
                    "alignment_report": getattr(outcome, "alignment_report", None),
                    "recommended_plan_action": getattr(outcome, "recommended_plan_action", None),
                    "error": outcome.error,
                }
            )
        except CircuitTripped as e:
            _push({"event": "error", "message": str(e), "type": "circuit_broken"})
        except Exception as e:
            _push({"event": "error", "message": str(e)})
        finally:
            conn.close()
            loop.call_soon_threadsafe(queue.put_nowait, None)

    executor = ThreadPoolExecutor(max_workers=1)
    loop.run_in_executor(executor, run_sync)

    async def event_gen():
        while True:
            item = await queue.get()
            if item is None:
                break
            yield item

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/{project_id}/chapters/{chapter}/passage/stream")
async def chapter_passage_stream(
    project_id: str,
    req: PassageReviseRequest,
    chapter: int = Path(..., ge=1),
    registry: ProjectRegistry = Depends(get_registry),
):
    """Inline passage revision SSE endpoint (rewrite / expand / shorten / continue).

    Calls LLMGateway.generate at ModelTier.MID using the project's active writing_profile
    and chapter goal. Never mutates draft_index or triggers full-chapter settlement.
    """
    import asyncio
    import threading

    from ...control_plane.llm.runtime import build_project_config
    from ...craft.passage_revise import revise_passage
    from ...writing_profiles import get_project_writing_profile
    from ..chapter_suggest import assemble_chapter_goal

    project = registry.get(project_id)
    if project is None:
        raise HTTPException(404, f"项目不存在: {project_id}")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    client_gone = threading.Event()

    def _enqueue(item: str | None) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, item)
        except RuntimeError:
            pass

    def _push(data: dict[str, Any]) -> None:
        _enqueue(f"data: {_json.dumps(data, ensure_ascii=False)}\n\n")

    def run_sync() -> None:
        conn = registry.open_conn(project_id)
        try:
            cfg = build_project_config(project_id, project.db_path, conn)
            writing_profile = get_project_writing_profile(conn, chapter=chapter)
            chapter_goal, _ = assemble_chapter_goal(conn, chapter)

            if client_gone.is_set():
                return

            _push(
                {
                    "event": "stage",
                    "stage": "prepare",
                    "status": "ok",
                    "detail": {"action": req.action, "chapter": chapter},
                }
            )
            _push(
                {
                    "event": "stage",
                    "stage": "generate",
                    "status": "running",
                    "detail": {"action": req.action},
                }
            )

            gateway = build_configured_gateway(cfg)
            result = revise_passage(
                gateway,
                action=req.action,
                selected_text=req.selected_text,
                prefix_context=req.prefix_context,
                suffix_context=req.suffix_context,
                instruction=req.instruction,
                writing_profile=writing_profile,
                chapter_goal=chapter_goal,
            )

            if client_gone.is_set():
                return

            _push(
                {
                    "event": "stage",
                    "stage": "generate",
                    "status": "ok",
                    "detail": {"chars": len(result.proposed_text)},
                }
            )
            _push(
                {
                    "event": "result",
                    "action": req.action,
                    "chapter": chapter,
                    "proposed_text": result.proposed_text,
                    "base_revision_id": req.base_revision_id,
                    "tokens": result.tokens,
                    "usd": result.usd,
                    "model": result.model,
                }
            )
            _push(
                {
                    "event": "done",
                    "action": req.action,
                    "chapter": chapter,
                    "proposed_text": result.proposed_text,
                    "base_revision_id": req.base_revision_id,
                    "tokens": result.tokens,
                    "usd": result.usd,
                    "cache_read_tokens": result.cache_read_tokens,
                    "model": result.model,
                }
            )
        except CircuitTripped as e:
            _push({"event": "error", "message": str(e), "type": "circuit_broken"})
        except Exception as e:
            _push({"event": "error", "message": str(e)})
        finally:
            conn.close()
            _enqueue(None)

    executor = ThreadPoolExecutor(max_workers=1)
    loop.run_in_executor(executor, run_sync)
    executor.shutdown(wait=False)

    async def event_gen():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            client_gone.set()

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── v22/F6 多章连写 ────────────────────────────────────────────────────────────


def _batch_orchestrator_factory(cfg: NovelForgeConfig):
    """make_orchestrator(budget_scale=1)：每次返回带全新 gateway/ledger 的编排器。

    连写调用一次起草 N 章，熔断器按 max_tokens//2 预留，故单章预算 ×N。
    ``_build_orch`` 在调用时解析（测试可 monkeypatch）。
    """
    import copy

    def make(budget_scale: int = 1) -> Orchestrator:
        local = copy.deepcopy(cfg)
        scale = max(1, int(budget_scale or 1))
        if scale > 1:
            local.budget.max_tokens_per_chapter = int(local.budget.max_tokens_per_chapter * scale)
            local.budget.max_usd_per_chapter = float(local.budget.max_usd_per_chapter * scale)
        return _build_orch(local)

    return make


def _batch_params(
    conn, project_id: str, req: BatchRunRequest, cfg: NovelForgeConfig
) -> tuple[int, int, dict[str, str]]:
    from ..chapter_suggest import next_chapter_no
    from ..security import sanitize_user_text

    start = req.start_chapter or next_chapter_no(conn, project_id)[0]
    count = req.chapters or max(1, int(cfg.batch.max_chapters))
    goals = {
        str(int(k)): sanitize_user_text(v)
        for k, v in (req.chapter_goals or {}).items()
        if str(k).strip().isdigit() and (v or "").strip()
    }
    return start, count, goals


def _batch_error_response(start: int, error: str) -> BatchRunResponse:
    return BatchRunResponse(mode="sequential", status="failed", next_chapter=start, error=error)


@router.post("/{project_id}/pipeline/batch", response_model=BatchRunResponse)
def pipeline_batch(
    project_id: str,
    req: BatchRunRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    """多章连写（同步）：长输出模型一次起草 N 章再逐章校验提交；否则逐章顺序写。"""
    from ...control_plane.batch import run_batch

    if registry.get(project_id) is None:
        raise HTTPException(404, f"项目不存在: {project_id}")
    cfg = _make_cfg(project_id, req, registry)
    conn = registry.open_conn(project_id)
    start = req.start_chapter or 1
    try:
        start, count, goals = _batch_params(conn, project_id, req, cfg)
        outcome = run_batch(
            conn,
            start_chapter=start,
            count=count,
            make_orchestrator=_batch_orchestrator_factory(cfg),
            chapter_goals=goals,
            origin="api",
            interaction_mode=req.interaction_mode,
        )
        return BatchRunResponse(**outcome.to_summary())
    except HTTPException:
        # 404/409 等协议错误照常以 HTTP 状态返回，不包装成 200 + status=failed
        raise
    except Exception as e:
        return _batch_error_response(start, str(e))
    finally:
        conn.close()


@router.post("/{project_id}/pipeline/batch/stream")
async def pipeline_batch_stream(
    project_id: str,
    req: BatchRunRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    """多章连写 SSE：batch_start → [batch_draft] → stage(带 chapter)… → chapter_done …
    → [batch_discarded → batch_regenerate …] → batch_done，随后关流。异常推 error。

    客户端断开（停止/关页）→ 当前章完成后停止，剩余章作废（status=canceled）；
    需要后台长跑请用 autopilot。
    """
    import asyncio
    import threading

    from ...control_plane.batch import run_batch

    if registry.get(project_id) is None:
        raise HTTPException(404, f"项目不存在: {project_id}")
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    client_gone = threading.Event()

    def _enqueue(item) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, item)
        except RuntimeError:
            pass  # 事件循环已关闭（服务停机）：丢弃进度，不影响连写收尾

    def _push(data: dict) -> None:
        _enqueue(f"data: {_json.dumps(data, ensure_ascii=False, default=str)}\n\n")

    def run_sync() -> None:
        conn = None
        try:
            cfg = _make_cfg(project_id, req, registry)
            conn = registry.open_conn(project_id)
            start, count, goals = _batch_params(conn, project_id, req, cfg)
            run_batch(
                conn,
                start_chapter=start,
                count=count,
                make_orchestrator=_batch_orchestrator_factory(cfg),
                chapter_goals=goals,
                origin="api",
                progress_cb=_push,
                cancel_cb=client_gone.is_set,
                interaction_mode=req.interaction_mode,
            )
        except CircuitTripped as e:
            _push({"event": "error", "message": str(e), "type": "circuit_broken"})
        except Exception as e:
            _push({"event": "error", "message": str(e)})
        finally:
            if conn is not None:
                conn.close()
            _enqueue(None)

    executor = ThreadPoolExecutor(max_workers=1)
    loop.run_in_executor(executor, run_sync)
    executor.shutdown(wait=False)

    async def event_gen():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            client_gone.set()  # 正常结束时 run_batch 已返回，置位无副作用

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _draft_batch_info(conn, row) -> dict:
    counts: dict[str, int] = {}
    try:
        for r in conn.execute(
            "SELECT status, COUNT(*) AS n FROM draft_batch_chapters WHERE batch_id=?"
            " GROUP BY status",
            (row["id"],),
        ).fetchall():
            counts[r["status"]] = r["n"]
    except Exception:
        pass
    try:
        detail = _json.loads(row["detail_json"] or "{}")
    except Exception:
        detail = {}
    return {
        "batch_id": row["id"],
        "start_chapter": row["start_chapter"],
        "end_chapter": row["end_chapter"],
        "status": row["status"],
        "origin": row["origin"],
        "model_id": row["model_id"],
        "tokens_spent": row["tokens_spent"] or 0,
        "usd_spent": row["usd_spent"] or 0.0,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "detail": detail if isinstance(detail, dict) else {},
        "counts": counts,
    }


@router.get("/{project_id}/pipeline/batches", response_model=list[DraftBatchInfo])
def list_draft_batches(
    project_id: str,
    limit: int = 20,
    registry: ProjectRegistry = Depends(get_registry),
):
    """最近的多章连写批次（每次长输出调用一行，含重写批次）。"""
    if registry.get(project_id) is None:
        raise HTTPException(404, f"项目不存在: {project_id}")
    conn = registry.open_conn(project_id)
    try:
        try:
            rows = conn.execute(
                "SELECT * FROM draft_batches ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (max(1, min(200, limit)),),
            ).fetchall()
        except Exception:
            return []
        return [DraftBatchInfo(**_draft_batch_info(conn, r)) for r in rows]
    finally:
        conn.close()


@router.get("/{project_id}/pipeline/batches/{batch_id}", response_model=DraftBatchDetail)
def get_draft_batch(
    project_id: str,
    batch_id: str,
    include_text: bool = False,
    registry: ProjectRegistry = Depends(get_registry),
):
    """单个连写批次：逐章状态（pending/accepted/rejected/discarded）、对应 run 与原因。"""
    if registry.get(project_id) is None:
        raise HTTPException(404, f"项目不存在: {project_id}")
    conn = registry.open_conn(project_id)
    try:
        try:
            row = conn.execute(
                "SELECT * FROM draft_batches WHERE id=?",
                (batch_id,),
            ).fetchone()
        except Exception:
            row = None
        if row is None:
            raise HTTPException(404, f"批次不存在: {batch_id}")
        chapters = [
            DraftBatchChapterInfo(
                chapter=r["chapter"],
                seq=r["seq"],
                status=r["status"],
                run_id=r["run_id"],
                reason=r["reason"],
                length=len(r["draft_text"] or ""),
                draft_text=r["draft_text"] if include_text else None,
                updated_at=r["updated_at"],
            )
            for r in conn.execute(
                "SELECT * FROM draft_batch_chapters WHERE batch_id=? ORDER BY seq",
                (batch_id,),
            ).fetchall()
        ]
        return DraftBatchDetail(**_draft_batch_info(conn, row), chapters=chapters)
    finally:
        conn.close()


@router.get("/{project_id}/pipeline/next", response_model=NextChapterSuggestion)
def pipeline_next(
    project_id: str,
    registry: ProjectRegistry = Depends(get_registry),
):
    """「下一章」自动建议：算出下一章号 + 最优 chapter_goal。

    章号 = 已完成生成（pipeline_run completed ∪ draft_index）的最大章 + 1；
    目标按优先级拼装：本章章节卡 → 上一章钩子 → 所属卷大纲 → 到期伏笔 → 已计划节拍。
    节拍器（pacing）建议由 generate_chapter 内部自动追加，此处不重复。
    """
    from ..chapter_suggest import assemble_chapter_goal, next_chapter_no

    if registry.get(project_id) is None:
        raise HTTPException(404, f"项目不存在: {project_id}")
    conn = registry.open_conn(project_id)
    try:
        nxt, last = next_chapter_no(conn, project_id)
        goal, sources = assemble_chapter_goal(conn, nxt)
        return NextChapterSuggestion(
            next_chapter=nxt,
            last_completed_chapter=last,
            suggested_goal=goal,
            sources=sources,
        )
    finally:
        conn.close()


def _payoff_closed_chapters(conn) -> set[int]:
    """P1#10 爽点闭环章集合（纯确定性证据，零 LLM）。

    任一即闭环：伏笔 payoff / 正向实力变动（breakthrough/unseal）/ 道具入手（acquire/craft）。
    injury_drop/seal/init、transfer/consume/destroy/lose 不算爽点。
    """
    closed: set[int] = set()
    for sql in (
        "SELECT DISTINCT chapter AS c FROM foreshadow_log WHERE action='payoff'",
        "SELECT DISTINCT change_chapter AS c FROM character_power_log"
        " WHERE change_type IN ('breakthrough','unseal')",
        "SELECT DISTINCT change_chapter AS c FROM item_log"
        " WHERE change_type IN ('acquire','craft')",
    ):
        try:
            closed |= {r["c"] for r in conn.execute(sql).fetchall()}
        except Exception:
            continue  # 老库缺表 → 该证据源退出口径
    return closed


# v22/F4：看板只需 detail_json 的三个子字段；在 SQL 里抽取，避免逐章 json.loads 整个
# detail_json（含全部候选正文，多候选长篇每次刷新要解析数十 MB）。非法 JSON → NULL。
_STAT_DETAIL_COLUMNS = (
    "       CASE WHEN json_valid(pr.detail_json)"
    "            THEN json_extract(pr.detail_json, '$.quality_gate') END AS gate_json,"
    "       CASE WHEN json_valid(pr.detail_json)"
    "            THEN json_extract(pr.detail_json, '$.quality_dimensions') END AS dims_json,"
    "       CASE WHEN json_valid(pr.detail_json)"
    "            THEN json_type(pr.detail_json, '$.judge_disagreement') END AS judge_type"
)


def _json_fragment(raw):
    """json_extract 抽出的对象/数组是 JSON 文本；解析失败或非文本 → None。"""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return _json.loads(raw)
    except ValueError:
        return None


def _stat_signals(gate_json, dims_json, judge_type, score, default_qcfg) -> tuple:
    """v22/F4：从 detail_json 子字段复算本章质量门结论 + 读取评委两序一致性。

    质量门按该 run 落库的阈值（detail_json["quality_gate"]）复算，换稿后分数/维度
    更新也随之生效；旧数据无 quality_gate 时用默认 QualityConfig（无维度分 → 旧口径
    score < min_score）。入参为 ``_STAT_DETAIL_COLUMNS`` 抽出的三列。
    Returns (quality_low|None, reasons, judge_disagreement|None)。
    """
    from ...craft.quality_gate import MODE_UNSCORED, evaluate_quality

    gate_cfg = _json_fragment(gate_json)
    if not isinstance(gate_cfg, dict):
        gate_cfg = default_qcfg
    verdict = evaluate_quality(score, _json_fragment(dims_json), gate_cfg)
    quality_low = None if verdict.mode == MODE_UNSCORED else verdict.low
    disagreement = {"true": True, "false": False}.get(judge_type)
    return quality_low, list(verdict.reasons), disagreement


@router.get("/{project_id}/pipeline/stats", response_model=PipelineStats)
def pipeline_stats(
    project_id: str,
    registry: ProjectRegistry = Depends(get_registry),
):
    """M6 质量趋势：逐章序列（每章取最新 completed run）+ 汇总指标。

    v22/F4：low_quality_count 按分维度质量门统计；judge_* 为评委正反两序不一致率
    （分母只计做过两序校验的章）。
    """
    from ...config import QualityConfig

    if registry.get(project_id) is None:
        raise HTTPException(404, f"项目不存在: {project_id}")
    default_qcfg = QualityConfig()
    threshold = default_qcfg.min_score
    conn = registry.open_conn(project_id)
    try:
        rows = conn.execute(
            "SELECT pr.chapter, pr.quality_score, pr.finished_at, di.word_count,"
            "       pr.tokens_spent, pr.usd_spent," + _STAT_DETAIL_COLUMNS + " FROM pipeline_run pr"
            " LEFT JOIN draft_index di ON di.id = pr.draft_id"
            " WHERE pr.project_id=? AND pr.status='completed'"
            "   AND pr.started_at = ("
            "       SELECT MAX(p2.started_at) FROM pipeline_run p2"
            "       WHERE p2.chapter=pr.chapter AND p2.project_id=pr.project_id"
            "         AND p2.status='completed')"
            " ORDER BY pr.chapter",
            (project_id,),
        ).fetchall()

        closed = _payoff_closed_chapters(conn)
        series = []
        for r in rows:
            quality_low, gate_reasons, judge_disagreement = _stat_signals(
                r["gate_json"],
                r["dims_json"],
                r["judge_type"],
                r["quality_score"],
                default_qcfg,
            )
            series.append(
                ChapterStat(
                    chapter=r["chapter"],
                    word_count=r["word_count"],
                    quality_score=r["quality_score"],
                    finished_at=r["finished_at"],
                    tokens_spent=r["tokens_spent"],
                    usd_spent=r["usd_spent"],
                    payoff_closed=r["chapter"] in closed,
                    quality_low=quality_low,
                    quality_gate_reasons=gate_reasons,
                    judge_disagreement=judge_disagreement,
                )
            )
        scores = [s.quality_score for s in series if s.quality_score is not None]
        judge_runs = sum(1 for s in series if s.judge_disagreement is not None)
        judge_disagreements = sum(1 for s in series if s.judge_disagreement)
        return PipelineStats(
            series=series,
            chapters_completed=len(series),
            total_words=sum(s.word_count or 0 for s in series),
            avg_quality_score=round(sum(scores) / len(scores), 2) if scores else None,
            low_quality_count=sum(1 for s in series if s.quality_low),
            min_score_threshold=threshold,
            total_tokens_spent=sum(s.tokens_spent or 0 for s in series),
            total_usd_spent=round(sum(s.usd_spent or 0.0 for s in series), 4),
            payoff_loop_rate=(
                round(sum(1 for s in series if s.payoff_closed) / len(series), 3)
                if series
                else None
            ),
            judge_runs=judge_runs,
            judge_disagreements=judge_disagreements,
            judge_disagreement_rate=(
                round(judge_disagreements / judge_runs, 3) if judge_runs else None
            ),
        )
    finally:
        conn.close()


@router.get("/{project_id}/pipeline/runs", response_model=list[PipelineRunRecord])
def list_pipeline_runs(
    project_id: str,
    limit: int = 30,
    chapter: int | None = Query(default=None, ge=1),
    registry: ProjectRegistry = Depends(get_registry),
):
    """列出生成历史（按时间倒序，最多 limit 条；可选按章号过滤）。"""
    conn = registry.open_conn(project_id)
    try:
        if chapter is not None:
            rows = conn.execute(
                "SELECT pr.run_id, pr.chapter, pr.status, pr.started_at, pr.finished_at,"
                "       pr.quality_score, pr.tokens_spent, pr.usd_spent, pr.batch_id,"
                "       di.word_count"
                " FROM pipeline_run pr"
                " LEFT JOIN draft_index di ON di.id = pr.draft_id"
                " WHERE pr.project_id = ? AND pr.chapter = ?"
                " ORDER BY pr.started_at DESC LIMIT ?",
                (project_id, chapter, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT pr.run_id, pr.chapter, pr.status, pr.started_at, pr.finished_at,"
                "       pr.quality_score, pr.tokens_spent, pr.usd_spent, pr.batch_id,"
                "       di.word_count"
                " FROM pipeline_run pr"
                " LEFT JOIN draft_index di ON di.id = pr.draft_id"
                " WHERE pr.project_id = ?"
                " ORDER BY pr.started_at DESC LIMIT ?",
                (project_id, limit),
            ).fetchall()
        return [
            PipelineRunRecord(
                run_id=r["run_id"],
                chapter=r["chapter"],
                status=r["status"],
                started_at=r["started_at"],
                finished_at=r["finished_at"],
                word_count=r["word_count"],
                quality_score=r["quality_score"],
                tokens_spent=r["tokens_spent"],
                usd_spent=r["usd_spent"],
                batch_id=r["batch_id"],
            )
            for r in rows
        ]
    finally:
        conn.close()


@router.get("/{project_id}/pipeline/runs/{run_id}", response_model=PipelineRunDetail)
def get_pipeline_run(
    project_id: str,
    run_id: str,
    include_draft_text: bool = True,
    candidate_excerpt_chars: int | None = Query(default=None, ge=0),
    registry: ProjectRegistry = Depends(get_registry),
):
    """查看单次生成详情（可选省略草稿正文并按需截断候选正文）。"""
    conn = registry.open_conn(project_id)
    try:
        return _load_run_detail(
            conn,
            registry,
            project_id,
            run_id,
            include_draft_text=include_draft_text,
            candidate_excerpt_chars=candidate_excerpt_chars,
        )
    finally:
        conn.close()


def _load_run_detail(
    conn,
    registry: ProjectRegistry,
    project_id: str,
    run_id: str,
    *,
    include_draft_text: bool = True,
    candidate_excerpt_chars: int | None = None,
) -> PipelineRunDetail:
    from pathlib import Path

    from ..models import CandidateInfo

    row = conn.execute(
        "SELECT pr.run_id, pr.chapter, pr.status, pr.started_at, pr.finished_at,"
        "       pr.quality_score, pr.tokens_spent, pr.usd_spent, pr.detail_json,"
        "       pr.batch_id, pr.draft_id, di.word_count, di.file_path, di.sha256 AS draft_sha256"
        " FROM pipeline_run pr"
        " LEFT JOIN draft_index di ON di.id = pr.draft_id"
        " WHERE pr.run_id = ? AND pr.project_id = ?",
        (run_id, project_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "run not found")

    draft_text = ""
    if include_draft_text and row["file_path"]:
        db_entry = registry.get(project_id)
        if db_entry:
            l0_path = Path(db_entry.db_path).parent / row["file_path"]
            if l0_path.exists():
                draft_text = l0_path.read_text(encoding="utf-8")

    draft_id = row["draft_id"]
    draft_sha256 = row["draft_sha256"]
    draft_matches_current: bool | None = None
    if draft_sha256 is not None:
        latest_draft = conn.execute(
            "SELECT sha256 FROM draft_index WHERE chapter = ? ORDER BY revision_round DESC LIMIT 1",
            (row["chapter"],),
        ).fetchone()
        if latest_draft is not None:
            draft_matches_current = latest_draft["sha256"] == draft_sha256

    candidates: list[CandidateInfo] = []
    candidates_truncated = False
    winner_index = None
    selected_by = None
    patch_stats = None
    quality_dimensions = None
    state_degraded = False
    foreshadow_settle = None
    plan_reconcile = None
    alignment_report = None
    recommended_plan_action = None
    quality_gate = None
    judge_disagreement = None
    if row["detail_json"]:
        try:
            detail = _json.loads(row["detail_json"])
            winner_index = detail.get("winner")
            selected_by = detail.get("selected_by")
            patch_stats = detail.get("patch_stats")
            quality_dimensions = detail.get("quality_dimensions")
            state_degraded = bool(detail.get("state_degraded"))
            foreshadow_settle = detail.get("foreshadow_settle")
            plan_reconcile = detail.get("plan_reconcile")
            alignment_report = detail.get("alignment_report")
            recommended_plan_action = detail.get("recommended_plan_action")
            if isinstance(detail.get("quality_gate"), dict):
                quality_gate = detail["quality_gate"]
            if isinstance(detail.get("judge_disagreement"), bool):
                judge_disagreement = detail["judge_disagreement"]
            scores = detail.get("scores") or []
            hard_blocks = detail.get("hard_blocks") or []
            continuity_blocks = detail.get("continuity_blocks") or []
            plan_blocks = detail.get("plan_blocks") or []
            contract_scores = detail.get("contract_scores") or []
            arc_progress_scores = detail.get("arc_progress_scores") or []
            quality_scores = detail.get("quality_scores") or scores
            for i, c in enumerate(detail.get("candidates") or []):
                full_text = c.get("draft_text", "")
                if candidate_excerpt_chars is not None and len(full_text) > candidate_excerpt_chars:
                    text = full_text[:candidate_excerpt_chars]
                    candidates_truncated = True
                else:
                    text = full_text
                candidates.append(
                    CandidateInfo(
                        index=i,
                        draft_text=text,
                        length=len(full_text),
                        score=scores[i] if i < len(scores) else None,
                        hard_blocks=hard_blocks[i] if i < len(hard_blocks) else 0,
                        continuity_blocks=(
                            continuity_blocks[i] if i < len(continuity_blocks) else 0
                        ),
                        plan_blocks=plan_blocks[i] if i < len(plan_blocks) else 0,
                        contract_score=(contract_scores[i] if i < len(contract_scores) else None),
                        arc_progress_score=(
                            arc_progress_scores[i] if i < len(arc_progress_scores) else None
                        ),
                        quality_score=(quality_scores[i] if i < len(quality_scores) else None),
                        is_winner=(i == winner_index),
                        proposal_count=len(c.get("proposals") or []),
                    )
                )
        except Exception:
            pass

    return PipelineRunDetail(
        run_id=row["run_id"],
        chapter=row["chapter"],
        status=row["status"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        word_count=row["word_count"],
        quality_score=row["quality_score"],
        tokens_spent=row["tokens_spent"],
        usd_spent=row["usd_spent"],
        batch_id=row["batch_id"],
        draft_text=draft_text,
        draft_id=draft_id,
        draft_sha256=draft_sha256,
        draft_matches_current=draft_matches_current,
        candidates_truncated=candidates_truncated,
        candidates=candidates,
        winner_index=winner_index,
        selected_by=selected_by,
        patch_stats=patch_stats,
        quality_dimensions=quality_dimensions,
        state_degraded=state_degraded,
        foreshadow_settle=foreshadow_settle,
        plan_reconcile=plan_reconcile,
        alignment_report=alignment_report,
        recommended_plan_action=recommended_plan_action,
        quality_gate=quality_gate,
        judge_disagreement=judge_disagreement,
    )


@router.post(
    "/{project_id}/pipeline/runs/{run_id}/select-candidate", response_model=PipelineRunDetail
)
def select_candidate(
    project_id: str,
    run_id: str,
    req: SelectCandidateRequest,
    registry: ProjectRegistry = Depends(get_registry),
):
    """人工确认候选，并以最终正文重跑完整校验与计划对账。"""
    from ...control_plane.budget import BudgetLedger
    from ...control_plane.llm.runtime import (
        build_project_config,
        build_project_gateway,
    )
    from ...control_plane.orchestrator import (
        _persist_chapter_summary,
        _persist_draft,
        _proposals_to_candidates,
        validate_final_candidate,
    )
    from ...control_plane.skill_base import SkillContext
    from ...control_plane.skill_registry import SkillRegistry
    from ...craft.extensions import settle_steps
    from ...craft.pacing import PacingController
    from ...craft.quality_gate import evaluate_quality, verdict_detail
    from ...memory.l1_atoms import persist_proposal_atoms
    from ...memory.recall import gather_hard_context
    from ...planning.alignment import (
        evaluate_and_persist_alignment,
        reconcile_plan,
    )
    from ...planning.context import gather_plan_context
    from ...planning.service import _planning_entity_ids
    from ...skills import register_default_skills
    from ...world.replay import get_world_state
    from ...writing_profiles import get_project_writing_profile

    conn = registry.open_conn(project_id)
    try:
        row = conn.execute(
            "SELECT chapter, draft_id, detail_json FROM pipeline_run"
            " WHERE run_id=? AND project_id=?",
            (run_id, project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "run not found")
        try:
            detail = _json.loads(row["detail_json"] or "{}")
        except Exception:
            detail = {}
        cands = detail.get("candidates") or []
        if not cands:
            raise HTTPException(422, "该 run 无候选稿（单稿生成或旧版本数据）")
        idx = req.candidate_index
        if idx >= len(cands):
            raise HTTPException(422, f"candidate_index 越界: {idx} >= {len(cands)}")

        if idx == detail.get("winner"):
            # Confirming the already-durable winner is a metadata-only author
            # acknowledgement.  Re-running today's validators against an old
            # run could reject prose that has already been committed.
            if detail.get("selected_by") != "human":
                detail["selected_by"] = "human"
                conn.execute(
                    "UPDATE pipeline_run SET detail_json=? WHERE run_id=?",
                    (_json.dumps(detail, ensure_ascii=False), run_id),
                )
                conn.commit()
            return _load_run_detail(conn, registry, project_id, run_id)

        chapter = row["chapter"]
        chosen = cands[idx]
        chosen_text = chosen.get("draft_text", "")
        if not chosen_text:
            raise HTTPException(422, "选中候选正文为空")

        db_entry = registry.get(project_id)
        db_path = db_entry.db_path if db_entry else "novel.db"
        cfg = build_project_config(project_id, db_path, conn)
        gateway = build_project_gateway(project_id, db_path, conn, allow_missing=True)
        ledger = (
            gateway.ledger
            if gateway is not None
            else BudgetLedger(
                max_tokens=cfg.budget.max_tokens_per_chapter,
                max_usd=cfg.budget.max_usd_per_chapter,
            )
        )
        plan_context = gather_plan_context(conn, chapter, lookahead_chapters=5)
        selected_interaction_mode = str(
            ((detail.get("alignment_report") or {}).get("detail") or {}).get("interaction_mode")
            or "guided"
        )
        entity_ids = _planning_entity_ids(conn, start_chapter=chapter, horizon=1, limit=20)
        recall_pack = gather_hard_context(
            entity_ids,
            chapter - 1,
            conn,
            max_keywords=cfg.recall.max_keywords,
            context_window=cfg.recall.context_window_chapters,
            summary_window=cfg.recall.summary_window_chapters,
            enable_summaries=cfg.recall.enable_summaries,
        )
        writing_profile = get_project_writing_profile(conn, chapter=chapter)
        content_language = writing_profile["content_language"]
        stable = recall_pack.to_stable_context_str(content_language)
        validation_beats = list(detail.get("beats") or plan_context.selected_beats or [])
        validation_workspace: dict[str, Any] = {
            "chapter_goal": ((plan_context.current_contract or {}).get("goal") or ""),
            "beats": validation_beats,
            "plan_context": plan_context,
            "world_state": get_world_state(chapter - 1, conn),
            "recall_pack": recall_pack,
            "stable_context": (
                (
                    f"## Stable world context\n{stable}"
                    if content_language.startswith("en")
                    else f"## 世界设定（稳定）\n{stable}"
                )
                if stable
                else ""
            ),
            "dynamic_context": recall_pack.to_dynamic_context_str(content_language),
            "pacing_state": PacingController().get_state(conn),
            "proposals": list(chosen.get("proposals") or []),
            "writing_profile": writing_profile,
        }
        skill_registry = SkillRegistry()
        register_default_skills(skill_registry)
        check_ctx = SkillContext(
            project_id=project_id,
            target_chapter=chapter,
            mode=cfg.governance.mode,
            as_of_chapter=chapter - 1,
            budget=ledger,
            llm=gateway,
            conn=conn,
            workspace=validation_workspace,
            extra={"writing_profile": writing_profile},
        )

        # New candidates are pure prose.  Extract state-change proposals once,
        # and only for the author-selected final text, before payoff validation.
        if not validation_workspace["proposals"] and gateway is not None:
            validation_workspace["source_text"] = chosen_text
            validation_workspace["chapter_no"] = chapter
            try:
                skill_registry.invoke("cold_extract", check_ctx)
            except Exception:
                validation_workspace["proposals"] = []

        validation = validate_final_candidate(
            check_ctx,
            chosen_text,
            plan_context=plan_context,
            proposals=validation_workspace.get("proposals") or [],
            registry=skill_registry,
            score_quality=gateway is not None,
            judge_tier=getattr(cfg.candidates, "judge_tier", "mid"),
        )
        if not validation_beats:
            # Legacy runs did not persist their generated beat sheet.  Missing
            # evidence is not proof that the prose violated a beat contract;
            # retain every check we can actually evaluate.
            unavailable = [
                issue
                for issue in validation["craft_issues"]
                if issue.get("check") == "beat_contract"
                and "beats 数量=0" in str(issue.get("detail") or "")
            ]
            if unavailable:
                validation["craft_issues"] = [
                    issue for issue in validation["craft_issues"] if issue not in unavailable
                ]
                validation["issues"] = [
                    issue for issue in validation["issues"] if issue not in unavailable
                ]
                validation["hard_blocks"] = [
                    issue for issue in validation["hard_blocks"] if issue not in unavailable
                ]
                validation["hard_block_count"] = len(validation["hard_blocks"])
                validation["ok"] = not validation["hard_blocks"]

        def _set_candidate_metric(name: str, value, default=None) -> None:
            values = list(detail.get(name) or [])
            values.extend(default for _ in range(len(cands) - len(values)))
            values[idx] = value
            detail[name] = values

        continuity_block_count = sum(
            1 for issue in validation["continuity_issues"] if issue.get("severity") == "block"
        )
        craft_block_count = sum(
            1 for issue in validation["craft_issues"] if issue.get("severity") == "block"
        )
        plan_block_count = len(validation["plan_issues"])
        plan_evaluation = validation["plan_evaluation"]
        _set_candidate_metric("hard_blocks", continuity_block_count + craft_block_count, 0)
        _set_candidate_metric("continuity_blocks", continuity_block_count, 0)
        _set_candidate_metric("plan_blocks", plan_block_count, 0)
        _set_candidate_metric("contract_scores", plan_evaluation.get("contract_score"), None)
        _set_candidate_metric(
            "arc_progress_scores", plan_evaluation.get("arc_progress_score"), None
        )
        _set_candidate_metric("quality_scores", validation.get("quality_score"), None)
        candidate_validations = list(detail.get("candidate_validations") or [])
        candidate_validations.extend(None for _ in range(len(cands) - len(candidate_validations)))
        candidate_validations[idx] = {
            "ok": validation["ok"],
            "issues": validation["issues"],
            "quality": validation.get("quality"),
            "plan_evaluation": plan_evaluation,
        }
        detail["candidate_validations"] = candidate_validations

        if not validation["ok"]:
            conn.execute(
                "UPDATE pipeline_run SET detail_json=? WHERE run_id=?",
                (_json.dumps(detail, ensure_ascii=False), run_id),
            )
            conn.commit()
            raise HTTPException(
                422,
                {
                    "message": "候选稿存在硬阻断，未替换当前正文",
                    "candidate_index": idx,
                    "hard_blocks": validation["hard_blocks"],
                    "issues": validation["issues"],
                },
            )

        did_replace = idx != detail.get("winner")
        if did_replace:
            draft_id = _persist_draft(conn, chosen_text, chapter, project_id, db_path)
            if draft_id is None:
                raise HTTPException(500, "换稿落盘失败")

            # The durable new revision now exists.  Supersede review work tied
            # to the old automatic winner and undo only its milestone effects.
            if row["draft_id"]:
                conn.execute(
                    "UPDATE review_queue SET status='expired',"
                    " resolved_at=datetime('now') WHERE status IN ('pending','in_review')"
                    " AND candidate_id IN (SELECT candidate_id FROM fact_candidates"
                    " WHERE source_draft_id=?)",
                    (row["draft_id"],),
                )
                conn.execute(
                    "UPDATE fact_candidates SET status='superseded'"
                    " WHERE source_draft_id=?"
                    " AND status IN ('proposed','pending_review')",
                    (row["draft_id"],),
                )
            previous_reconcile = detail.get("plan_reconcile") or {}
            for milestone_id in (
                str(item) for item in previous_reconcile.get("completed") or [] if item
            ):
                conn.execute(
                    "UPDATE arc_milestones SET status='planned', completed_chapter=NULL,"
                    " updated_at=datetime('now') WHERE id=? AND status='completed'"
                    " AND completed_chapter=?",
                    (milestone_id, chapter),
                )

            selected_proposals = list(validation.get("proposals") or [])
            candidates = _proposals_to_candidates(
                selected_proposals,
                chapter,
                conn,
                source_draft_id=draft_id,
                draft_text=chosen_text,
            )
            persist_proposal_atoms(
                conn,
                chapter=chapter,
                draft_id=draft_id,
                draft_text=chosen_text,
                proposals=selected_proposals,
                candidate_ids=[c.candidate_id for c in candidates],
                extracted_by="human_selected_draft_v1",
                commit=False,
            )
            conn.execute(
                "UPDATE pipeline_run SET draft_id=? WHERE run_id=?",
                (draft_id, run_id),
            )
            alignment = evaluate_and_persist_alignment(
                conn,
                plan_context,
                chosen_text,
                chapter,
                draft_id=draft_id,
                seed_proposals=selected_proposals,
                interaction_mode=selected_interaction_mode,
            )
            plan_reconcile = reconcile_plan(
                conn,
                plan_context,
                chosen_text,
                chapter,
                actuals=alignment.actuals,
                report=alignment.report,
                report_id=alignment.report_id,
                interaction_mode=selected_interaction_mode,
                commit=False,
            )
            detail["plan_issues"] = validation["plan_issues"]
            detail["plan_reconcile"] = plan_reconcile
            detail["alignment_report"] = plan_reconcile["alignment_report"]
            detail["alignment_report_id"] = plan_reconcile.get("alignment_report_id")
            detail["recommended_plan_action"] = plan_reconcile["recommended_plan_action"]
            detail["chapter_actuals_id"] = alignment.actuals_id
            # v22：特性扩展的确定性结算随换稿重跑（极性/游标按新稿 actuals 重算、
            # 爽点反应覆盖率与承诺提醒按新稿重报）。各步均为按章 upsert/只读，可重复；
            # 单步失败只记入报告，不影响已落袋的换稿。
            settle_workspace = {
                "draft_text": chosen_text,
                "beats": validation_beats,
                "plan_context": plan_context,
                "chapter_actuals": alignment.actuals,
                "writing_profile": writing_profile,
            }
            extensions: dict = {}
            for ext_name, ext_settle in settle_steps():
                try:
                    extensions[ext_name] = (
                        ext_settle(
                            conn,
                            chapter,
                            settle_workspace,
                            gateway=gateway,
                            cfg=cfg,
                        )
                        or {}
                    )
                except Exception as e:
                    extensions[ext_name] = {"error": f"{type(e).__name__}: {e}"}
            detail["extensions"] = extensions
            if validation.get("quality_score") is not None:
                detail["quality_dimensions"] = (validation.get("quality") or {}).get(
                    "dimensions"
                ) or {}
                # v22/F4：门控结论随换稿复算（沿用该 run 落库时的阈值）
                gate_cfg = detail.get("quality_gate")
                if not isinstance(gate_cfg, dict):
                    gate_cfg = cfg.quality
                detail["quality_gate"] = verdict_detail(
                    evaluate_quality(
                        validation["quality_score"], detail["quality_dimensions"], gate_cfg
                    ),
                    gate_cfg,
                )

        detail["winner"] = idx
        detail["selected_by"] = "human"
        conn.execute(
            "UPDATE pipeline_run SET detail_json=?,"
            " quality_score=COALESCE(?,quality_score) WHERE run_id=?",
            (
                _json.dumps(detail, ensure_ascii=False),
                validation.get("quality_score"),
                run_id,
            ),
        )
        conn.commit()

        # 章摘要与 L2 随稿更新（best-effort）。_persist_draft 已使旧 L2 失效，
        # 因此人工换稿必须立即重建本章，不能等到下一个 N 章触发点。
        try:
            if cfg.recall.enable_summaries and gateway is not None:
                # 换稿时 _persist_draft 已清掉本卷滚动摘要与全书梗概：同步重建
                _persist_chapter_summary(conn, gateway, chapter, chosen_text, redraft=did_replace)
            if did_replace and cfg.memory.enable_l2:
                from ...memory.embedding import build_embedder
                from ...memory.l2_aggregate import aggregate_chapter_scenes

                embedder = (
                    build_embedder(cfg.memory, dim=cfg.memory.embedding_dim)
                    if cfg.recall.enable_vector
                    else None
                )
                aggregate_chapter_scenes(
                    conn,
                    gateway,
                    chapter,
                    chosen_text,
                    max_scenes=cfg.memory.l2_max_scenes_per_chapter,
                    tier=cfg.memory.l2_tier,
                    embedder=embedder,
                    preserve_existing_summaries=False,
                    writing_profile=writing_profile,
                )
        except Exception:
            pass

        return _load_run_detail(conn, registry, project_id, run_id)
    finally:
        conn.close()
