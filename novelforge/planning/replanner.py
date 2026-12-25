"""Build auditable inputs for future-window replanning."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal

ReplanMode = Literal["patch", "replan"]
_VALID_REPLAN_MODES = ("patch", "replan")


def _normalize_replan_mode(mode: str | None) -> ReplanMode:
    resolved = mode or "patch"
    if resolved not in _VALID_REPLAN_MODES:
        raise ValueError(f"unsupported replan mode: {resolved}")
    return resolved  # type: ignore[return-value]


def build_replan_context(
    conn: sqlite3.Connection,
    *,
    source_chapter: int,
    horizon: int,
    reason: str | None,
    mode: ReplanMode = "patch",
) -> dict[str, Any]:
    normalized_mode = _normalize_replan_mode(mode)
    start = source_chapter + 1
    end = source_chapter + max(1, horizon)
    versions = []
    for row in conn.execute(
        "SELECT chapter, id, version, payload_json, status FROM chapter_plan_versions"
        " WHERE chapter BETWEEN ? AND ? AND status='active' ORDER BY chapter",
        (start, end),
    ).fetchall():
        item = dict(row)
        item["payload"] = _load(item.pop("payload_json"), {})
        versions.append(item)

    actuals_row = conn.execute(
        "SELECT id, draft_id, payload_json FROM chapter_actuals"
        " WHERE chapter=? AND status='current' ORDER BY created_at DESC LIMIT 1",
        (source_chapter,),
    ).fetchone()
    actuals = None
    if actuals_row:
        actuals = {
            "id": actuals_row["id"],
            "draft_id": actuals_row["draft_id"],
            "payload": _load(actuals_row["payload_json"], {}),
        }

    report_row = conn.execute(
        "SELECT id, divergence_score, divergence_level, decision, detail_json"
        " FROM plan_alignment_reports WHERE chapter=? AND status='current'"
        " ORDER BY created_at DESC LIMIT 1",
        (source_chapter,),
    ).fetchone()
    report = None
    if report_row:
        report = dict(report_row)
        report["detail"] = _load(report.pop("detail_json"), {})

    immutable = [
        dict(row)
        for row in conn.execute(
            "SELECT c.chapter, c.status, c.locked, c.current_plan_version_id,"
            " CASE WHEN d.id IS NULL THEN 0 ELSE 1 END AS drafted"
            " FROM chapter_cards c LEFT JOIN draft_index d ON d.chapter=c.chapter"
            " WHERE c.chapter BETWEEN ? AND ? AND (c.locked=1 OR d.id IS NOT NULL)"
            " GROUP BY c.chapter ORDER BY c.chapter",
            (start, end),
        ).fetchall()
    ]
    canon = [
        dict(row)
        for row in conn.execute(
            "SELECT subject, predicate, object, valid_from_chapter FROM facts"
            " WHERE status='canon' AND valid_from_chapter<=?"
            " ORDER BY valid_from_chapter DESC, created_at DESC LIMIT 80",
            (source_chapter,),
        ).fetchall()
    ]
    return {
        "mode": normalized_mode,
        "source_chapter": source_chapter,
        "range": [start, end],
        "reason": reason,
        "original_plans": versions,
        "chapter_actuals": actuals,
        "alignment_report": report,
        "canon_facts": canon,
        "immutable_chapters": immutable,
    }


def render_replan_hints(context: dict[str, Any], *, mode: ReplanMode | None = None) -> str:
    """Render the complete replan contract for the route generator."""
    effective_mode = _normalize_replan_mode(mode if mode is not None else context.get("mode"))
    payload = (
        context if context.get("mode") == effective_mode else {**context, "mode": effective_mode}
    )
    if effective_mode == "patch":
        mode_guidance = (
            "修订模式：patch（局部补丁）。请以 original_plans 为基线，尽量保留原有章节主线、"
            "核心目标与结构节奏，仅对受偏航影响的局部章节与过渡节点做最小必要修改，"
            "避免无故推翻未受影响的后续规划。"
        )
    else:
        mode_guidance = (
            "修订模式：replan（完整重排）。请跳出 original_plans 的原有框架，"
            "围绕当前实际剧情与全书/本卷目标，对未锁定的未来窗口章节进行完整重排与结构重组，"
            "提出差异化的新路线方案。"
        )
    return (
        "请基于以下偏航对账修订未来窗口。已经发生的正文与 Canon 不得改写；"
        "immutable_chapters 中的章节不得修改。新路线必须解释如何吸收实际新增内容，"
        f"同时继续服务全书与当前卷目标。\n{mode_guidance}\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )


def _load(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return fallback
