"""Orchestrator：generate_chapter() 主循环（§07.4 / §12）。

流程：0.init → 1.RECALL+PACING → 2.PLAN → 3.DRAFT → 4.CHECK → 5.REVISE(loop) → 6.DEDUP+CONFLICT+GATE → 7.COMMIT
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from ..config import NovelForgeConfig
from ..contracts import FactCandidate, RunContext, normalize_proposal_fact_type
from ..craft.extensions import build_draft_briefs, settle_steps
from ..craft.pacing import PacingController
from ..dedup.dedup_engine import DeduplicationEngine
from ..governance.conflict import ConflictSet, classify_risk, detect_conflict
from ..governance.gate import GateOutcome, apply_gate_routes
from ..governance.promotion_policy import GateDecision, PromotionPolicy
from ..ids import new_id
from ..memory.recall import gather_hard_context
from ..planning.alignment import (
    check_plan_alignment,
    evaluate_and_persist_alignment,
    reconcile_plan,
)
from ..planning.context import gather_plan_context
from ..skills.chapter_draft_skill import clean_rewrite_output
from ..text_metrics import chapter_window
from ..world.replay import get_world_state
from ..writing_profiles import (
    compile_system_prompt,
    get_project_writing_profile,
    get_project_writing_profiles_for_chapters,
    profile_prompt_block,
)
from .budget import CircuitTripped
from .llm.gateway import LLMGateway
from .llm.tiers import ModelTier
from .skill_base import SkillContext
from .skill_registry import SkillRegistry, get_registry


class DraftRevisionConflict(RuntimeError):
    """The requested base draft is no longer the chapter's latest revision."""

    def __init__(
        self,
        expected_id: str | None,
        current_id: str | None,
        *,
        chapter: int | None = None,
        conflicts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.expected_id = expected_id
        self.current_id = current_id
        self.chapter = chapter
        self.conflicts = conflicts
        super().__init__(
            f"draft base revision changed: expected={expected_id}, current={current_id}"
        )


_NO_BASE_REVISION_CHECK: Any = object()
_L0_BATCH_WRITE_WORKERS = 8


@dataclass(frozen=True)
class BatchDraftItem:
    chapter: int
    text: str
    expected_base_revision_id: Any = _NO_BASE_REVISION_CHECK
    old_text: str | None = None


@dataclass(frozen=True)
class BatchDraftResult:
    chapter: int
    draft_id: str
    revision_round: int
    file_path: str


@dataclass
class ChapterOutcome:
    chapter: int
    ok: bool
    run_id: str = ""
    draft_text: str = ""
    fact_ids_committed: list[str] = field(default_factory=list)
    candidates_queued: list[str] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)
    gate: GateOutcome | None = None
    error: str | None = None
    usage_tokens: int = 0
    usage_usd: float = 0.0
    cache_read_tokens: int = 0
    quality_score: float | None = None
    quality_dimensions: dict | None = None  # {hook,pacing,character,prose: 0-10}
    state_degraded: bool = False  # P1#11: 结算块失败但正文已落袋（连载继续，留修复入口）
    alignment_report: dict | None = None
    recommended_plan_action: str | None = None

    def summary(self) -> str:
        if not self.ok:
            return f"章节 {self.chapter} 失败: {self.error}"
        return (
            f"章节 {self.chapter} 完成: committed={len(self.fact_ids_committed)}"
            f" queued={len(self.candidates_queued)}"
            f" tokens={self.usage_tokens}"
        )


def _ensure_final_proposals(
    registry: SkillRegistry,
    skill_ctx: SkillContext,
) -> bool:
    """Ensure proposals correspond to the currently selected draft text.

    Returns ``True`` when the selected text changed and extraction was refreshed.
    Empty output is a valid, memoized result and is not repeatedly re-extracted.
    """
    workspace = skill_ctx.workspace
    draft_text = str(workspace.get("draft_text") or "")
    if workspace.get("proposal_source_text") == draft_text:
        return False

    # Compatibility: an older chapter-draft model may already have returned
    # proposals alongside the selected candidate.  They belong to this text.
    if workspace.get("proposal_source_text") is None and workspace.get("proposals"):
        workspace["proposal_source_text"] = draft_text
        workspace["final_proposals_extracted"] = True
        return True

    previous_proposals = list(workspace.get("proposals") or [])
    workspace["proposals"] = []
    if draft_text:
        workspace["source_text"] = draft_text
        workspace["chapter_no"] = skill_ctx.target_chapter
        try:
            registry.invoke("cold_extract", skill_ctx)
        except Exception as exc:
            workspace["proposals"] = []
            workspace["actuals_extractor_error"] = str(exc)
    if not workspace.get("proposals") and previous_proposals:
        # A revision may leave an already extracted state change untouched.
        # Retain only proposals whose explicit evidence/value still occurs in
        # the accepted text; removed events must not leak into settlement.
        workspace["proposals"] = [
            proposal
            for proposal in previous_proposals
            if _proposal_supported_by_text(proposal, draft_text)
        ]
    workspace["proposal_source_text"] = draft_text
    workspace["final_proposals_extracted"] = True
    return True


def _proposal_supported_by_text(proposal: dict, draft_text: str) -> bool:
    refs = proposal.get("evidence_refs") or []
    quotes = [str(ref.get("quote") or "").strip() for ref in refs if isinstance(ref, dict)]
    quotes = [quote for quote in quotes if quote]
    if quotes:
        return any(quote in draft_text for quote in quotes)
    raw_new = proposal.get("new")
    new = raw_new if isinstance(raw_new, dict) else {}
    values = [
        new.get("object"),
        new.get("value"),
        new.get("after"),
        new.get("statement"),
        new.get("detail"),
    ]
    targets = [str(value).strip() for value in values if value is not None]
    return any(len(target) >= 2 and target in draft_text for target in targets)


def validate_final_candidate(
    skill_ctx: SkillContext,
    draft_text: str,
    *,
    plan_context=None,
    proposals: list[dict] | None = None,
    registry: SkillRegistry | None = None,
    score_quality: bool = True,
    judge_tier: str = "mid",
) -> dict:
    """Validate a generated or manually selected final candidate.

    The order is intentional and shared by the manual replacement API:
    continuity → plan alignment → craft.  Validation runs in a copied workspace
    so inspecting a candidate cannot overwrite the caller's selected draft.
    """
    workspace = dict(skill_ctx.workspace)
    workspace["draft_text"] = draft_text
    workspace["proposals"] = list(proposals or [])
    writing_profile = (
        workspace.get("writing_profile")
        or skill_ctx.extra.get("writing_profile")
        or get_project_writing_profile(
            skill_ctx.require_conn(),
            chapter=skill_ctx.target_chapter,
        )
    )
    workspace["writing_profile"] = writing_profile
    context = plan_context or workspace.get("plan_context")
    if context is None:
        context = gather_plan_context(skill_ctx.require_conn(), skill_ctx.target_chapter)
    workspace["plan_context"] = context
    # 人工换稿路径的 workspace 不带契约：补上，软检查才看得到本章契约
    if context is not None and not workspace.get("chapter_contract_context"):
        language = str(writing_profile.get("content_language") or "zh-CN")
        workspace["chapter_contract_context"] = context.render_contract_for_draft(language)
        workspace.setdefault("future_guardrails", context.render_guardrails_for_draft(language))
    if not workspace.get("beats") and context is not None:
        workspace["beats"] = list(context.selected_beats)
    if workspace.get("world_state") is None:
        workspace["world_state"] = get_world_state(
            skill_ctx.as_of_chapter, skill_ctx.require_conn()
        )

    check_ctx = SkillContext(
        project_id=skill_ctx.project_id,
        target_chapter=skill_ctx.target_chapter,
        mode=skill_ctx.mode,
        as_of_chapter=skill_ctx.as_of_chapter,
        budget=skill_ctx.budget,
        llm=skill_ctx.llm,
        conn=skill_ctx.conn,
        workspace=workspace,
        extra={**skill_ctx.extra, "writing_profile": writing_profile},
    )
    reg = registry or get_registry()

    # Pure candidates intentionally carry no proposals.  Extract state changes
    # once for the selected candidate before continuity/craft checks that may
    # require payoff evidence.
    _ensure_final_proposals(reg, check_ctx)

    reg.invoke("continuity_check", check_ctx)
    continuity_issues = list(workspace.get("continuity_issues") or [])

    from ..planning.scoring import evaluate_candidate_against_plan

    plan_evaluation = evaluate_candidate_against_plan(
        draft_text,
        chapter_contract=getattr(context, "current_contract", None),
        plan_context=context,
    )
    plan_issues = list(plan_evaluation["plan_blocks"])

    reg.invoke("craft_check", check_ctx)
    raw_craft_issues = list(workspace.get("craft_issues") or [])
    if not workspace.get("beats"):
        # Legacy runs did not persist dynamically generated planner beats in
        # detail_json.  Absence is then "unknown", not proof of a broken beat
        # contract; retain all other craft checks.
        raw_craft_issues = [
            issue for issue in raw_craft_issues if issue.get("check") != "beat_contract"
        ]
    craft_issues = [
        issue if issue.get("source") else {"source": "craft", **issue} for issue in raw_craft_issues
    ]
    issues = continuity_issues + plan_issues + craft_issues
    hard_blocks = [issue for issue in issues if issue.get("severity") == "block"]

    quality = None
    if score_quality and draft_text:
        from ..craft.candidate_judge import score_chapter_detailed

        quality = score_chapter_detailed(
            skill_ctx.llm,
            judge_tier,
            workspace.get("chapter_goal", ""),
            draft_text,
            writing_profile,
        )
    return {
        "ok": not hard_blocks,
        "issues": issues,
        "hard_blocks": hard_blocks,
        "hard_block_count": len(hard_blocks),
        "quality": quality,
        "quality_score": quality.get("score") if quality else None,
        "proposals": list(workspace.get("proposals") or []),
        "continuity_issues": continuity_issues,
        "plan_issues": plan_issues,
        "craft_issues": craft_issues,
        "plan_evaluation": plan_evaluation,
    }


# 润色/修订全文重写的系统提示词。调用时按模块全局名读取，外部可 setattr 覆盖。
_POLISH_SYSTEM = (
    "你是 NovelForge 润色助手。在不改变情节走向、人物行为与事实设定的前提下"
    "润色草稿，重点解决列出的工艺问题。只输出润色后的完整草稿，不要其他说明。"
)

_POLISH_SYSTEM_EN = (
    "You are zi's prose editor. Fix only the listed craft problems while preserving "
    "plot direction, character actions, facts, point of view, tense, and American "
    "English spelling. Return only the complete polished chapter."
)

_REVISE_SYSTEM = (
    "你是 NovelForge 修订助手。根据以下一致性问题修改草稿。只输出修改后的完整草稿，不要其他说明。"
)

_REVISE_SYSTEM_EN = (
    "You are zi's revision editor. Correct the listed continuity and profile "
    "violations while preserving unaffected events and prose. Keep the configured "
    "point of view, tense, and American English. Return only the complete revised chapter."
)

# 全文重写（修订/润色补丁失败后的回退）是"整章送入、整章替换"：只送前缀再整章替换
# 会静默丢掉章尾（常是钩子）。输出预算按草稿长度成比例估算（中文 ≈1.25 token/字，
# 英文 ≈0.35 token/字符），只用来判断整章能否放进上限 8192（润色一直用的预算，
# 也是默认/DeepSeek 等模型的 max_tokens_out）；放得进就直接给满 8192，不按字数收紧——
# OpenAI 兼容 provider 的推理 token 与正文共用 max_tokens，收紧会让短章也被截断。估算超过上限（中文约 6500 字、英文
# 约 23000 字符以上）时不做全文重写、保留原稿——前缀改写稿拼原文章尾会在拼接处
# 重复或矛盾（模型被要求输出"完整章节"，常给前缀补一个结尾）。
_FULL_REWRITE_MAX_TOKENS = 8192
_FULL_REWRITE_TOKENS_PER_CHAR = 1.25
_FULL_REWRITE_TOKENS_PER_CHAR_EN = 0.35


def _full_rewrite_max_tokens(draft_text: str, *, is_english: bool) -> int | None:
    """整章重写的 max_tokens；草稿太长、整章输出放不进上限时返回 None（调用方保留原稿）。"""
    ratio = _FULL_REWRITE_TOKENS_PER_CHAR_EN if is_english else _FULL_REWRITE_TOKENS_PER_CHAR
    needed = int(len(draft_text) * ratio)
    if needed > _FULL_REWRITE_MAX_TOKENS:
        return None
    return _FULL_REWRITE_MAX_TOKENS


# 输出截断的 stop_reason：Anthropic/Gemini/AGY 归一为 "max_tokens"，OpenAI 兼容
# provider（deepseek/openai_compat）原样透传 finish_reason，截断时为 "length"
_TRUNCATED_STOP_REASONS = frozenset({"max_tokens", "length"})


def _is_truncated(resp) -> bool:
    """模型输出是否因 max_tokens 被截断（章尾可能已丢失）。"""
    return getattr(resp, "stop_reason", None) in _TRUNCATED_STOP_REASONS


def _record_full_rewrite_skip(workspace: dict, kind: str, reason: str, chars: int) -> None:
    """全文重写未采用、保留原稿（kind = revise|polish；reason = draft_too_long|
    truncated|empty），随 detail_json 落库供观测。"""
    skipped = workspace.setdefault("full_rewrite_skipped", {})
    s = skipped.setdefault(kind, {"count": 0})
    s["count"] += 1
    s["reason"] = reason
    s["chars"] = chars


def _revise_rounds_left(ledger) -> int | None:
    """账本还能再记几轮 revise 而不熔断；账本没有轮数上限信息时返回 None（不夹紧）。

    CircuitBreaker.guard 在 revise_rounds >= max_revise_rounds 后对**之后每一次**
    LLM 调用都抛 CircuitTripped（含本轮修订、复检、结算、摘要），所以每章最多只能
    记到 max_revise_rounds-1 轮。
    """
    cap = getattr(ledger, "max_revise_rounds", None)
    spent = getattr(ledger, "revise_rounds", None)
    if not isinstance(cap, int) or not isinstance(spent, int):
        return None
    return max(0, cap - 1 - spent)


class Orchestrator:
    def __init__(
        self,
        gateway: LLMGateway,
        registry: SkillRegistry | None = None,
        cfg: NovelForgeConfig | None = None,
    ) -> None:
        self._gw = gateway
        self._reg = registry or get_registry()
        self._cfg = cfg or NovelForgeConfig()

    # 只读访问器（v22/F6 连写编排器复用同一 gateway/registry/cfg 构造批量调用）
    @property
    def gateway(self) -> LLMGateway:
        return self._gw

    @property
    def registry(self) -> SkillRegistry:
        return self._reg

    @property
    def config(self) -> NovelForgeConfig:
        return self._cfg

    def generate_chapter(
        self,
        chapter: int,
        conn: sqlite3.Connection,
        *,
        chapter_goal: str = "",
        entity_ids: list[str] | None = None,
        keyword_query: str | None = None,
        interaction_mode: str | None = None,
        progress_cb=None,  # Optional[Callable[[str, str, dict], None]]
        predrafted_text: str | None = None,
        predrafted_beats: list[dict] | None = None,
        batch_id: str | None = None,
    ) -> ChapterOutcome:
        """生成并提交一章。

        v22/F6 多章连写：``predrafted_text`` 给出时跳过 DRAFT（正文来自一次长输出
        连写调用），PLAN 优先采用 ``predrafted_beats``（起草该正文所依据的节拍），
        其后的 check → revise → quality → persist → actuals → settle 与单章完全一致；
        ``batch_id`` 记入 ``pipeline_run.batch_id``。三者缺省时行为与旧版逐字节一致。
        """
        cfg = self._cfg
        ledger = self._gw.ledger
        writing_profile = get_project_writing_profile(conn, chapter=chapter)
        # 成本快照：落库本章净消耗（调用方复用 ledger 跨章时差值依然正确）
        _tokens0, _usd0 = ledger.tokens_spent, ledger.usd_spent
        _cache0 = getattr(ledger, "cache_read_tokens", 0)
        resolved_interaction_mode = interaction_mode or {
            "auto_promote": "autonomous",
            "hybrid": "copilot",
        }.get(cfg.governance.mode, "guided")

        # ── 0. init workspace + pipeline_run 状态机 ──────────────────────────
        run_id = new_id("run")
        try:
            generation_model = self._gw.model_for(ModelTier.STRONG)
        except Exception:
            generation_model = None
        _begin_pipeline_run(
            conn,
            chapter,
            cfg.project_id,
            run_id,
            writing_profile=writing_profile,
            model_id=generation_model,
            batch_id=batch_id,
        )
        workspace: dict = {
            "chapter_goal": chapter_goal,
            "writing_profile": writing_profile,
            "profile_cache_key": writing_profile["cache_key"],
        }
        quality_rules = writing_profile.get("quality_rules") or {}
        target_range = quality_rules.get("chapter_word_range") or [1500, 2500]
        target_words = int((int(target_range[0]) + int(target_range[1])) / 2)
        skill_ctx = SkillContext(
            project_id=cfg.project_id,
            target_chapter=chapter,
            mode=cfg.governance.mode,
            as_of_chapter=chapter - 1,
            budget=ledger,
            llm=self._gw,
            conn=conn,
            workspace=workspace,
            extra={
                "draft_target_chars": cfg.draft_target_chars,
                "draft_target_words": target_words,
                "writing_profile": writing_profile,
            },
        )

        pacing = PacingController()

        try:
            # ── 1. RECALL + PACING ────────────────────────────────────────────
            recall_pack = gather_recall_pack(
                cfg,
                conn,
                chapter,
                entity_ids=entity_ids,
                keyword_query=keyword_query,
                chapter_goal=chapter_goal,
            )
            world_state = get_world_state(chapter - 1, conn)
            workspace["recall_pack"] = recall_pack
            workspace["world_state"] = world_state
            # M1-⑥：稳定前缀一次构建（含标题头，保证各 skill 的 user 消息从第 0 字节
            # 起完全一致），draft/check/revise 共享，吃 provider 前缀缓存
            content_language = writing_profile["content_language"]
            workspace["stable_context"] = compose_stable_context(writing_profile, recall_pack)
            workspace["dynamic_context"] = recall_pack.to_dynamic_context_str(
                content_language,
            )

            # v16：历史事实继续严格 as_of(N-1)；未来路线走独立 PlanContext，
            # 只作为作者意图/创作护栏，绝不进入 World State 或 canon。
            plan_context = gather_plan_context(conn, chapter, lookahead_chapters=5)
            workspace["plan_context"] = plan_context
            workspace["future_plan_context"] = plan_context.render_for_planner(
                content_language,
            )
            workspace["future_guardrails"] = plan_context.render_guardrails_for_draft(
                content_language,
            )
            workspace["chapter_contract_context"] = plan_context.render_contract_for_draft(
                content_language,
            )

            # P1#9：文风锚点 few-shot——按本章细纲目标情绪选段，注入动态段。
            # 无情绪/无匹配锚点 → 空块（fail-fast 不瞎编）；不碰稳定前缀，缓存无损。
            from ..craft.style_anchor import pick_style_anchors, render_anchor_block

            try:
                emo_row = conn.execute(
                    "SELECT target_emotion FROM chapter_cards WHERE chapter=?",
                    (chapter,),
                ).fetchone()
                target_emotion = emo_row["target_emotion"] if emo_row else None
            except sqlite3.OperationalError:
                target_emotion = None  # 老库无 v13 列
            workspace["style_anchor_block"] = render_anchor_block(
                pick_style_anchors(
                    conn,
                    target_emotion,
                    language=writing_profile["content_language"],
                    profile_tags=writing_profile.get("story_tags") or [],
                ),
                language=writing_profile["content_language"],
            )

            # PacingController：读取节拍状态，附加建议到 chapter_goal
            pacing_state = pacing.get_state(
                conn,
                max_low_streak=getattr(getattr(cfg, "polarity", None), "max_low_streak", None),
            )
            workspace["pacing_state"] = pacing_state
            hint = _profile_pacing_hint(writing_profile, pacing, pacing_state)
            if hint:
                workspace["chapter_goal"] = (chapter_goal + "\n" + hint).strip()

            # v22：特性扩展的动态提示块（承诺提醒/转机要求/信息差机会…）。
            # 只进动态段（planner 与 draft 均在契约之后渲染），绝不进入稳定前缀。
            workspace["cfg"] = cfg  # 供 craft 扩展检查读取各特性配置（F2 plausibility）
            workspace["craft_brief"] = build_draft_briefs(
                conn,
                chapter,
                workspace,
                language=content_language,
                cfg=cfg,
            )

            if progress_cb:
                progress_cb(
                    "recall",
                    "ok",
                    {
                        "future_cards": len(plan_context.lookahead),
                        "active_arcs": len(plan_context.active_arcs),
                        "due_milestones": len(plan_context.due_milestones),
                        "locked_contract": plan_context.has_locked_contract,
                    },
                )

            # ── 2. PLAN ───────────────────────────────────────────────────────
            if predrafted_text is not None and predrafted_beats is not None:
                # v22/F6：连写正文按这些节拍起草，校验必须对照同一份节拍。
                workspace["beats"] = [dict(b) for b in predrafted_beats if isinstance(b, dict)]
                workspace["planner_source"] = "batch"
                if progress_cb:
                    progress_cb(
                        "plan",
                        "ok",
                        {
                            "source": "batch",
                            "beats": len(workspace["beats"]),
                        },
                    )
            elif plan_context.has_locked_contract:
                # 用户/Agent 已选细纲就是本章契约。Planner 不得静默重写。
                workspace["beats"] = plan_context.selected_beats
                workspace["planner_source"] = "selected_contract"
                if progress_cb:
                    progress_cb(
                        "plan",
                        "ok",
                        {
                            "source": "selected_contract",
                            "beats": len(plan_context.selected_beats),
                        },
                    )
            else:
                plan_result = self._reg.invoke("planner", skill_ctx)
                workspace["planner_source"] = "generated"
                if progress_cb:
                    progress_cb(
                        "plan",
                        "ok" if plan_result.ok else "blocked",
                        {
                            "source": "generated",
                        },
                    )
                if not plan_result.ok:
                    workspace["beats"] = []

            # ── 3. DRAFT（M3-①: n_candidates>1 时多候选 + 三级漏斗择优；
            #             候选间无依赖 → 线程池并行，单章等待时间 ≈ 最慢一稿）──
            n_cands = max(
                1, min(3, getattr(getattr(cfg, "candidates", None), "n_candidates", 1) or 1)
            )
            if predrafted_text is not None:
                # v22/F6：正文已由多章连写调用产出，跳过起草；其后流程逐字节不变。
                workspace["draft_text"] = predrafted_text
                workspace["candidate_report"] = {"selected_by": "batch", "batch_id": batch_id}
                draft_ok = bool(predrafted_text.strip())
            elif n_cands <= 1:
                draft_result = self._reg.invoke("chapter_draft", skill_ctx)
                draft_ok = draft_result.ok
            else:
                from concurrent.futures import ThreadPoolExecutor

                from ..craft.candidate_judge import select_best

                spread = getattr(cfg.candidates, "temperature_spread", 0.15)

                def _gen_candidate(i: int) -> dict:
                    # 每候选独立 workspace/extra（chapter_draft 会写 draft_text/proposals）；
                    # recall_pack 等大对象按引用共享（只读）。ledger 共享，charge 已加锁。
                    # 注意：chapter_draft 不触 conn；并行路径中的 skill 不得使用 sqlite 连接。
                    local_ctx = SkillContext(
                        project_id=skill_ctx.project_id,
                        target_chapter=skill_ctx.target_chapter,
                        mode=skill_ctx.mode,
                        as_of_chapter=skill_ctx.as_of_chapter,
                        budget=skill_ctx.budget,
                        llm=skill_ctx.llm,
                        conn=skill_ctx.conn,
                        workspace=dict(workspace),
                        extra={**skill_ctx.extra, "temperature": max(0.1, 1.0 - i * spread)},
                    )
                    try:
                        r = self._reg.invoke("chapter_draft", local_ctx)
                        ok = r.ok
                    except CircuitTripped:
                        raise  # 预算熔断终止整章
                    except Exception:
                        ok = False  # 单候选失败不拖垮其余候选
                    return {
                        "draft_text": local_ctx.workspace.get("draft_text", ""),
                        "proposals": local_ctx.workspace.get("proposals", []),
                        "ok": ok,
                    }

                with ThreadPoolExecutor(max_workers=n_cands, thread_name_prefix="cand") as pool:
                    cand_list: list[dict] = list(pool.map(_gen_candidate, range(n_cands)))
                report = select_best(
                    cand_list,
                    world=workspace.get("world_state"),
                    chapter_goal=workspace.get("chapter_goal", ""),
                    chapter_contract=plan_context.current_contract,
                    plan_context=plan_context,
                    gateway=self._gw,
                    judge_tier=getattr(cfg.candidates, "judge_tier", "mid"),
                    writing_profile=writing_profile,
                    judge_both_orders=getattr(cfg.candidates, "judge_both_orders", True),
                    ai_tone=getattr(getattr(cfg, "ai_tone", None), "enabled", True),
                )
                winner = cand_list[report["winner"]]
                workspace["draft_text"] = winner["draft_text"]
                workspace["proposals"] = winner["proposals"]
                workspace["candidate_report"] = {
                    **report,
                    "n_candidates": n_cands,
                    "lengths": [
                        _content_units(c["draft_text"], writing_profile["content_language"])
                        for c in cand_list
                    ],
                    "length_unit": (
                        "words"
                        if writing_profile["content_language"].startswith("en")
                        else "characters"
                    ),
                    "beats": list(workspace.get("beats") or []),
                    "selected_by": "auto",
                    # 候选全文 + 提案持久化（M6: human_gate 下前端 3 选 1 换稿的数据源）
                    "candidates": [
                        {"draft_text": c["draft_text"][:20000], "proposals": c["proposals"]}
                        for c in cand_list
                    ],
                }
                draft_ok = winner["ok"]
                if progress_cb:
                    progress_cb(
                        "candidates",
                        "ok",
                        {
                            "n": n_cands,
                            "winner": report["winner"],
                            "scores": report["scores"],
                            "reason": report["reason"],
                            "judge_disagreement": report.get("judge_disagreement"),
                        },
                    )

            _draft_length = _content_units(
                workspace.get("draft_text", ""), writing_profile["content_language"]
            )
            if progress_cb:
                draft_stage_ok = bool(
                    draft_ok
                    or (
                        workspace.get("draft_text")
                        and not writing_profile["content_language"].startswith("en")
                    )
                )
                progress_cb(
                    "draft",
                    "ok" if draft_stage_ok else "blocked",
                    {
                        "length": _draft_length,
                        "unit": "words"
                        if writing_profile["content_language"].startswith("en")
                        else "characters",
                    },
                )
            if not draft_ok and not workspace.get("draft_text"):
                _fail_pipeline_run(
                    conn,
                    run_id,
                    "draft_empty",
                    {"chapter": chapter},
                )
                return ChapterOutcome(
                    chapter=chapter,
                    ok=False,
                    run_id=run_id,
                    error="draft 失败: 所有候选均无产出",
                    usage_tokens=ledger.tokens_spent - _tokens0,
                    usage_usd=ledger.usd_spent - _usd0,
                    cache_read_tokens=(getattr(ledger, "cache_read_tokens", 0) - _cache0),
                )

            # English language and hard word floor are locked profile
            # constraints, not advisory craft findings.  The drafting skill has
            # already retried invalid output; never extract or persist a last
            # invalid response merely because it contains some text.
            profile_blocks = _locked_profile_blocks(
                workspace.get("draft_text", ""),
                writing_profile,
            )
            if profile_blocks:
                _fail_pipeline_run(
                    conn,
                    run_id,
                    "writing_profile_constraints",
                    {
                        "chapter": chapter,
                        "issues": profile_blocks,
                    },
                )
                if progress_cb:
                    progress_cb(
                        "draft",
                        "blocked",
                        {
                            "reason": "writing_profile_constraints",
                            "issues": profile_blocks,
                        },
                    )
                return ChapterOutcome(
                    chapter=chapter,
                    ok=False,
                    run_id=run_id,
                    draft_text=workspace.get("draft_text", ""),
                    issues=profile_blocks,
                    error="draft failed locked writing-profile constraints",
                    usage_tokens=ledger.tokens_spent - _tokens0,
                    usage_usd=ledger.usd_spent - _usd0,
                    cache_read_tokens=(getattr(ledger, "cache_read_tokens", 0) - _cache0),
                )

            # ── 3b. AI 腔局部修订：确定性检测越界项 → 一轮锚点补丁 → 复检不改善就回退。
            # 放在抽取与检查之前，后续抽取、检查、修订都基于修过的正文，不额外复检。
            self._ai_tone_pass(skill_ctx, writing_profile, progress_cb)

            # Only the selected final candidate gets state-change extraction.
            # This must precede craft validation because payoff_binding uses the
            # extracted proposals as evidence that a promised payoff happened.
            _ensure_final_proposals(self._reg, skill_ctx)

            # ── 4. CHECK（continuity + craft 并行）────────────────────────────
            _check_continuity = self._reg.invoke("continuity_check", skill_ctx)
            _check_craft = self._reg.invoke("craft_check", skill_ctx)

            continuity_issues: list[dict] = workspace.get("continuity_issues", [])
            craft_issues: list[dict] = workspace.get("craft_issues", [])
            plan_issues = check_plan_alignment(
                plan_context, workspace.get("draft_text", ""), chapter
            )
            workspace["plan_issues"] = plan_issues
            all_issues: list[dict] = (
                continuity_issues + [{"source": "craft", **i} for i in craft_issues] + plan_issues
            )
            if progress_cb:
                progress_cb("check", "ok", {"issues": len(all_issues)})

            # ── 5. REVISE loop ────────────────────────────────────────────────
            # M2-⑤ 中段加压：ConStory-Bench 实证一致性错误集中在叙事进程 40-60% 处，
            # 卷中段章节 revise 上限 +1
            revise_budget = cfg.max_revise_loops
            if getattr(cfg, "midpoint_boost", True):
                _prog = _volume_progress(conn, chapter)
                if _prog is not None and 0.4 <= _prog <= 0.6:
                    revise_budget += 1
            # 夹紧到账本剩余 revise 轮数：记满 max_revise_rounds 后 guard 会让之后每次
            # 调用都熔断，整章失败。夹紧后带着残留 block 收尾（保留当前稿），不再硬撞熔断。
            rounds_left = _revise_rounds_left(ledger)
            revise_allowed = (
                revise_budget if rounds_left is None else min(revise_budget, rounds_left)
            )
            hard_blocks = [i for i in all_issues if i.get("severity") == "block"]
            for _iter in range(revise_allowed):
                if not hard_blocks:
                    break
                if ledger and hasattr(ledger, "charge_revise_round"):
                    ledger.charge_revise_round()
                revise_result = self._revise(skill_ctx, hard_blocks)
                if not revise_result:
                    # 全文重写未采用（草稿超长/输出截断或为空）且无补丁命中：正文未变，
                    # 复检与再修都是白花钱
                    workspace["revise_stopped_early"] = {
                        "reason": "full_rewrite_skipped",
                        "rounds_done": _iter + 1,
                        "unresolved_blocks": len(hard_blocks),
                    }
                    break
                workspace.update(revise_result)
                _ensure_final_proposals(self._reg, skill_ctx)
                # 重跑两项 check
                self._reg.invoke("continuity_check", skill_ctx)
                self._reg.invoke("craft_check", skill_ctx)
                continuity_issues = workspace.get("continuity_issues", [])
                craft_issues = workspace.get("craft_issues", [])
                plan_issues = check_plan_alignment(
                    plan_context, workspace.get("draft_text", ""), chapter
                )
                workspace["plan_issues"] = plan_issues
                all_issues = (
                    continuity_issues
                    + [{"source": "craft", **i} for i in craft_issues]
                    + plan_issues
                )
                hard_blocks = [i for i in all_issues if i.get("severity") == "block"]
            if (
                hard_blocks
                and revise_allowed < revise_budget
                and "revise_stopped_early" not in workspace
            ):
                workspace["revise_stopped_early"] = {
                    "reason": "revise_rounds_cap",
                    "planned_rounds": revise_budget,
                    "allowed_rounds": revise_allowed,
                    "unresolved_blocks": len(hard_blocks),
                }

            # ── 5b. 质量评分 + 软问题润色（M5-⑦，enabled=False 时零额外调用）──
            quality_score: float | None = None
            qcfg = getattr(cfg, "quality", None)
            if qcfg is not None and qcfg.enabled and workspace.get("draft_text"):
                quality_score = self._quality_pass(
                    skill_ctx, cfg, hard_blocks, all_issues, progress_cb
                )
                # Polishing may have changed the accepted text.  Refresh its
                # actual state changes before the final validation snapshot.
                proposals_refreshed = _ensure_final_proposals(self._reg, skill_ctx)
                if proposals_refreshed:
                    self._reg.invoke("continuity_check", skill_ctx)
                    self._reg.invoke("craft_check", skill_ctx)
                continuity_issues = workspace.get("continuity_issues", [])
                craft_issues = workspace.get("craft_issues", [])
                plan_issues = check_plan_alignment(
                    plan_context, workspace.get("draft_text", ""), chapter
                )
                workspace["plan_issues"] = plan_issues
                all_issues = (
                    continuity_issues
                    + [{"source": "craft", **i} for i in craft_issues]
                    + plan_issues
                )

            # A revise/polish pass can replace the accepted text.  Re-evaluate
            # the two locked English constraints immediately before durability
            # so no later mutation can bypass them.
            final_profile_blocks = _locked_profile_blocks(
                workspace.get("draft_text", ""),
                writing_profile,
            )
            if final_profile_blocks:
                all_issues = _merge_issues(all_issues, final_profile_blocks)
                _fail_pipeline_run(
                    conn,
                    run_id,
                    "writing_profile_constraints",
                    {
                        "chapter": chapter,
                        "issues": final_profile_blocks,
                    },
                )
                if progress_cb:
                    progress_cb(
                        "check",
                        "blocked",
                        {
                            "reason": "writing_profile_constraints",
                            "issues": final_profile_blocks,
                        },
                    )
                return ChapterOutcome(
                    chapter=chapter,
                    ok=False,
                    run_id=run_id,
                    draft_text=workspace.get("draft_text", ""),
                    issues=all_issues,
                    error="revised draft failed locked writing-profile constraints",
                    usage_tokens=ledger.tokens_spent - _tokens0,
                    usage_usd=ledger.usd_spent - _usd0,
                    cache_read_tokens=(getattr(ledger, "cache_read_tokens", 0) - _cache0),
                    quality_score=quality_score,
                    quality_dimensions=workspace.get("quality_dimensions"),
                )

            # ── 6. COMMIT-DRAFT（P1#11：正文先落袋，结算失败不丢章）─────────
            draft_text: str = workspace.get("draft_text", "")
            proposals: list[dict] = list(workspace.get("proposals") or [])
            draft_id = _persist_draft(
                conn,
                draft_text,
                chapter,
                cfg.project_id,
                cfg.db_path,
                writing_profile=writing_profile,
            )

            try:
                alignment = evaluate_and_persist_alignment(
                    conn,
                    plan_context,
                    draft_text,
                    chapter,
                    draft_id=draft_id,
                    seed_proposals=proposals,
                    interaction_mode=resolved_interaction_mode,
                )
                workspace["chapter_actuals"] = alignment.actuals
                workspace["alignment_report"] = alignment.report
                workspace["chapter_actuals_id"] = alignment.actuals_id
                workspace["alignment_report_id"] = alignment.report_id
                workspace["recommended_plan_action"] = alignment.report.decision
                proposals = alignment.proposals
                workspace["proposals"] = proposals
                conn.commit()
                if progress_cb:
                    progress_cb(
                        "plan_alignment",
                        "ok",
                        {
                            "divergence_score": alignment.report.divergence_score,
                            "divergence_level": alignment.report.divergence_level,
                            "recommended_plan_action": alignment.report.decision,
                        },
                    )
            except Exception as exc:
                try:
                    conn.rollback()
                except Exception:
                    pass
                workspace["alignment_error"] = str(exc)

            # ── 7. SETTLE（canon 结算 + 写回类结算；失败降级不阻塞连载）──────
            settle = self._settle_chapter(
                skill_ctx,
                conn,
                chapter,
                draft_text,
                proposals,
                pacing,
                draft_id=draft_id,
                progress_cb=progress_cb,
                interaction_mode=resolved_interaction_mode,
            )

            plan_reconcile = settle.get("plan_reconcile") or {}
            final_alignment_report = plan_reconcile.get("alignment_report") or (
                workspace["alignment_report"].model_dump(mode="json")
                if hasattr(workspace.get("alignment_report"), "model_dump")
                else workspace.get("alignment_report")
            )
            recommended_plan_action = plan_reconcile.get(
                "recommended_plan_action"
            ) or workspace.get("recommended_plan_action")

            run_detail = workspace.get("candidate_report")
            run_detail = {
                **(run_detail or {}),
                "writing_profile": {
                    "content_language": writing_profile["content_language"],
                    "profile_id": writing_profile["writing_profile_id"],
                    "profile_version": writing_profile["writing_profile_version"],
                    "catalog_version": writing_profile["writing_profile_catalog_version"],
                    "prompt_version": writing_profile["prompt_version"],
                    "effective_from_chapter": writing_profile["effective_from_chapter"],
                },
                "model": generation_model,
            }
            if workspace.get("patch_stats"):
                run_detail = {**(run_detail or {}), "patch_stats": workspace["patch_stats"]}
            # revise/润色提前收手的原因（账本轮数触顶、全文重写未采用）
            for _key in ("revise_stopped_early", "polish_skipped", "full_rewrite_skipped"):
                if workspace.get(_key):
                    run_detail = {**(run_detail or {}), _key: workspace[_key]}
            if workspace.get("quality_dimensions"):
                run_detail = {
                    **(run_detail or {}),
                    "quality_dimensions": workspace["quality_dimensions"],
                }
            if workspace.get("quality_gate"):
                run_detail = {**(run_detail or {}), "quality_gate": workspace["quality_gate"]}
            if settle["foreshadow_settle"] is not None:
                run_detail = {
                    **(run_detail or {}),
                    "foreshadow_settle": settle["foreshadow_settle"],
                }
            if settle.get("plan_reconcile") is not None:
                run_detail = {**(run_detail or {}), "plan_reconcile": settle["plan_reconcile"]}
            if settle.get("extensions"):
                run_detail = {**(run_detail or {}), "extensions": settle["extensions"]}
            if final_alignment_report is not None:
                run_detail = {
                    **(run_detail or {}),
                    "alignment_report": final_alignment_report,
                    "recommended_plan_action": recommended_plan_action,
                    "chapter_actuals_id": workspace.get("chapter_actuals_id"),
                    "alignment_report_id": workspace.get("alignment_report_id"),
                }
            if workspace.get("actuals_extractor_error") or workspace.get("alignment_error"):
                run_detail = {
                    **(run_detail or {}),
                    "actuals_extractor_error": workspace.get("actuals_extractor_error"),
                    "alignment_error": workspace.get("alignment_error"),
                }
            if settle["degraded"]:
                run_detail = {
                    **(run_detail or {}),
                    "state_degraded": True,
                    "settle_error": settle["error"],
                    "failed_steps": settle["failed_steps"],
                    # 修复入口：未结算 proposals 快照，可经 seed API 重放
                    "unsettled_proposals": proposals[:50],
                }
            _complete_pipeline_run(
                conn,
                run_id,
                draft_id,
                detail=run_detail,
                quality_score=quality_score,
                tokens_spent=ledger.tokens_spent - _tokens0,
                usd_spent=ledger.usd_spent - _usd0,
            )

            if progress_cb:
                progress_cb(
                    "gate",
                    "degraded" if settle["degraded"] else "ok",
                    {
                        "committed": len(settle["committed_ids"]),
                        "queued": len(settle["queued"]),
                        "state_degraded": settle["degraded"],
                    },
                )
            return ChapterOutcome(
                chapter=chapter,
                ok=True,
                run_id=run_id,
                draft_text=draft_text,
                fact_ids_committed=settle["committed_ids"],
                candidates_queued=settle["queued"],
                issues=all_issues,
                gate=settle["gate_outcome"],
                error=settle["error"] if settle["degraded"] else None,
                usage_tokens=ledger.tokens_spent - _tokens0,
                usage_usd=ledger.usd_spent - _usd0,
                cache_read_tokens=(getattr(ledger, "cache_read_tokens", 0) - _cache0),
                quality_score=quality_score,
                quality_dimensions=workspace.get("quality_dimensions"),
                state_degraded=settle["degraded"],
                alignment_report=final_alignment_report,
                recommended_plan_action=recommended_plan_action,
            )

        except Exception as e:
            # 未预期异常（含熔断）：回滚半截事务并把本次 run 标为 crashed，
            # 不再留下 status='running' 的僵尸行等启动期 sweep。
            try:
                conn.rollback()
            except Exception:
                pass
            _fail_pipeline_run(
                conn,
                run_id,
                "exception",
                {
                    "chapter": chapter,
                    "error_type": type(e).__name__,
                    "error": str(e)[:500],
                },
            )
            return ChapterOutcome(
                chapter=chapter,
                ok=False,
                run_id=run_id,
                error=str(e),
                usage_tokens=ledger.tokens_spent - _tokens0,
                usage_usd=ledger.usd_spent - _usd0,
                cache_read_tokens=(getattr(ledger, "cache_read_tokens", 0) - _cache0),
            )

    def _settle_chapter(
        self,
        skill_ctx: SkillContext,
        conn: sqlite3.Connection,
        chapter: int,
        draft_text: str,
        proposals: list[dict],
        pacing: PacingController,
        *,
        draft_id: str | None = None,
        progress_cb=None,
        interaction_mode: str = "guided",
    ) -> dict:
        """P1#11（inkos state-degraded）：结算块降级保护——正文已落袋，结算
        任一步失败只标记降级、不丢章。

        步骤 A（canon 结算：candidates→dedup→conflict→gate）失败时清理本次
        创建的候选行后重试一次——重放安全性：候选行已删、dedup 会把与既提交
        事实重复的提案判 merge。步骤 B-E（pacing/摘要/伏笔翻转/伏笔结算）
        各自单次、单独降级，互不阻塞。含 CircuitTripped：正文已花钱生成，
        熔断时丢整章是最差结局，同样走降级。
        """
        cfg = self._cfg
        workspace = skill_ctx.workspace
        out: dict = {
            "degraded": False,
            "error": None,
            "failed_steps": [],
            "gate_outcome": None,
            "committed_ids": [],
            "queued": [],
            "foreshadow_settle": None,
            "plan_reconcile": None,
            "extensions": {},
        }
        successful_candidates: list[FactCandidate] = []

        # ── 步骤 A：canon 结算（失败清理后重试一次）──────────────────────────
        for attempt in (1, 2):
            created: list[str] = []
            try:
                ctx = RunContext(conn=conn, policy_mode=cfg.governance.mode, actor="orchestrator")
                candidates = _proposals_to_candidates(
                    proposals,
                    chapter,
                    conn,
                    source_draft_id=draft_id,
                    draft_text=draft_text,
                )
                successful_candidates = list(candidates)
                created = [c.candidate_id for c in candidates]
                dedup_gw = self._gw if cfg.dedup.enable_llm_arbiter else None
                dedup_engine = DeduplicationEngine(
                    bm25_gap_min=cfg.dedup.bm25_gap_min, llm_gateway=dedup_gw
                )
                candidates = _apply_dedup(candidates, dedup_engine, conn)

                conflict_map: dict[str, ConflictSet] = {}
                for cand in candidates:
                    cset = detect_conflict(cand, conn)
                    cand.risk_tier = classify_risk(cand, cfg)
                    if cset.has_block:
                        conflict_map[cand.candidate_id] = cset
                        try:
                            conn.execute(
                                "UPDATE fact_candidates SET risk_tier=? WHERE candidate_id=?",
                                (cand.risk_tier, cand.candidate_id),
                            )
                        except Exception:
                            pass
                conn.commit()

                world = workspace.get("world_state")
                gate_decision: GateDecision = PromotionPolicy.decide_batch(
                    candidates, world, cfg, conflict_map=conflict_map
                )
                gate_outcome: GateOutcome = apply_gate_routes(
                    ctx, gate_decision, {"chapter": chapter}
                )
                out["gate_outcome"] = gate_outcome
                out["committed_ids"] = [fid for _, fid in gate_outcome.committed]
                out["queued"] = gate_outcome.queued
                break
            except Exception as e:
                successful_candidates = []
                try:
                    if created:
                        ph = ",".join("?" * len(created))
                        conn.execute(
                            f"DELETE FROM fact_candidates WHERE candidate_id IN ({ph})", created
                        )
                    conn.commit()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                if attempt == 2:
                    out["degraded"] = True
                    out["failed_steps"].append("gate")
                    out["error"] = f"gate: {e}"

        # ── 步骤 B-E：写回类结算，各自降级互不阻塞 ───────────────────────────
        def _step(name: str, fn) -> None:
            try:
                fn()
            except Exception as e:
                out["degraded"] = True
                out["failed_steps"].append(name)
                if out["error"] is None:
                    out["error"] = f"{name}: {e}"

        # L1 是 proposals 的证据/审计层，不参与 canon 裁决。复用已有提案，零额外
        # LLM；即便本章无提案也会把 draft 标为 completed，区分“未处理”和“无原子”。
        def _write_l1() -> None:
            from ..memory.l1_atoms import persist_proposal_atoms

            persist_proposal_atoms(
                conn,
                chapter=chapter,
                draft_id=draft_id,
                draft_text=draft_text,
                proposals=proposals,
                candidate_ids=[c.candidate_id for c in successful_candidates],
            )

        _step("l1_atoms", _write_l1)
        beats = workspace.get("beats", [])
        _step(
            "pacing",
            lambda: pacing.update(
                chapter,
                beats,
                _content_units(
                    draft_text,
                    str(
                        (workspace.get("writing_profile") or {}).get("content_language") or "zh-CN"
                    ),
                ),
                conn,
                actuals=workspace.get("chapter_actuals"),
                contract=getattr(workspace.get("plan_context"), "current_contract", None),
            ),
        )
        if getattr(cfg.recall, "enable_summaries", True) and draft_text:
            _redraft = False
            if draft_id:
                try:
                    _rr = conn.execute(
                        "SELECT revision_round FROM draft_index WHERE id=?",
                        (draft_id,),
                    ).fetchone()
                    _redraft = bool(_rr and (_rr["revision_round"] or 0) > 0)
                except sqlite3.Error:
                    pass
            _step(
                "summary",
                lambda: _persist_chapter_summary(
                    conn, self._gw, chapter, draft_text, redraft=_redraft
                ),
            )
        _step("foreshadow_flip", lambda: _flip_overdue_foreshadow(conn, chapter))
        plan_context = workspace.get("plan_context")
        has_future_plan = bool(
            plan_context is not None
            and (
                plan_context.story_plan
                or plan_context.current_contract
                or plan_context.active_arcs
                or plan_context.due_milestones
            )
        )
        if has_future_plan and plan_context is not None and draft_text:
            active_plan_context = plan_context

            def _reconcile() -> None:
                out["plan_reconcile"] = reconcile_plan(
                    conn,
                    active_plan_context,
                    draft_text,
                    chapter,
                    actuals=workspace.get("chapter_actuals"),
                    report=workspace.get("alignment_report"),
                    report_id=workspace.get("alignment_report_id"),
                    interaction_mode=interaction_mode,
                )
                if out["plan_reconcile"]:
                    workspace["alignment_report"] = out["plan_reconcile"].get(
                        "alignment_report", workspace.get("alignment_report")
                    )
                    workspace["recommended_plan_action"] = out["plan_reconcile"].get(
                        "recommended_plan_action",
                        workspace.get("recommended_plan_action"),
                    )

            _step("plan_reconcile", _reconcile)
            if progress_cb:
                progress_cb("plan_reconcile", "ok", out["plan_reconcile"] or {})

        # §06 L2/L3 异步记忆管线（默认关；各自降级互不阻塞）。
        mcfg = getattr(cfg, "memory", None)
        if mcfg is not None and mcfg.enable_l2 and draft_text:
            _step("l2_aggregate", lambda: _run_l2(conn, self._gw, cfg, chapter, draft_text))
        if mcfg is not None and mcfg.enable_l3 and draft_text:
            _step(
                "l3_events",
                lambda: _run_l3(conn, self._gw, cfg, chapter, draft_text, draft_id=draft_id),
            )

        scfg = getattr(cfg, "settle", None)
        if scfg is not None and scfg.enabled and draft_text:

            def _do_settle() -> None:
                from ..craft.foreshadow_settle import settle_foreshadow

                out["foreshadow_settle"] = settle_foreshadow(
                    self._gw, scfg.tier, conn, chapter, draft_text, max_new_hooks=scfg.max_new_hooks
                )

            _step("foreshadow_settle", _do_settle)
            if progress_cb:
                progress_cb(
                    "settle",
                    "degraded" if "foreshadow_settle" in out["failed_steps"] else "ok",
                    out["foreshadow_settle"] or {},
                )

        # v22：特性扩展的结算步骤（承诺账本校验 / 实际转向入库 …），各自降级互不阻塞。
        if draft_text:
            for ext_name, ext_settle in settle_steps():

                def _run_extension(ext_name=ext_name, ext_settle=ext_settle) -> None:
                    out["extensions"][ext_name] = (
                        ext_settle(
                            conn,
                            chapter,
                            workspace,
                            gateway=self._gw,
                            cfg=cfg,
                        )
                        or {}
                    )

                _step(f"ext_{ext_name}", _run_extension)
        return out

    def _quality_pass(
        self,
        ctx: SkillContext,
        cfg,
        hard_blocks: list[dict],
        all_issues: list[dict],
        progress_cb=None,
    ) -> float | None:
        """M5-⑦：质量评分；未过质量门或 craft warn 堆积时做一轮润色，取更优版本。

        v22/F4：是否"低质量"统一由 craft.quality_gate.evaluate_quality 判定（默认
        gate_mode="dimensions"：任一维度低于下限即低分，总分只作展示；无维度分时回落
        min_score）。维度分写入 workspace["quality_dimensions"]，门控结论（含当时阈值）
        写入 workspace["quality_gate"]，随 detail_json 落库。

        多候选路径的评委只给总分：gate_mode="total" 时照旧复用评委（两序均值）分数省一次
        调用；维度门控下对终稿（已 revise）调用一次 score_chapter_detailed 取总分+维度，
        与润色复评同一量表；评分失败时回落评委分数。

        Returns 最终质量分（评分失败返回 None，等同未启用）。
        """
        from ..craft.candidate_judge import score_chapter_detailed
        from ..craft.quality_gate import (
            GATE_DIMENSIONS,
            evaluate_quality,
            gate_mode,
            is_improvement,
            verdict_detail,
        )

        qcfg = cfg.quality
        judge_tier = getattr(cfg.candidates, "judge_tier", "mid")
        chapter_goal = ctx.workspace.get("chapter_goal", "")

        def _score(text: str) -> dict | None:
            return score_chapter_detailed(
                self._gw,
                judge_tier,
                chapter_goal,
                text,
                ctx.extra.get("writing_profile")
                or get_project_writing_profile(
                    ctx.require_conn(),
                    chapter=ctx.target_chapter,
                ),
            )

        # 多候选模式下评委已给胜者打过分（总分、无维度）
        score: float | None = None
        dims: dict = {}
        report = ctx.workspace.get("candidate_report") or {}
        w = report.get("winner")
        scores = report.get("scores") or []
        if isinstance(w, int) and w < len(scores) and scores[w] is not None:
            score = float(scores[w])
        if score is None or gate_mode(qcfg) == GATE_DIMENSIONS:
            detail = _score(ctx.workspace.get("draft_text", ""))
            if detail is not None:
                score = detail["score"]
                dims = dict(detail["dimensions"] or {})
                if dims:
                    ctx.workspace["quality_dimensions"] = dims
        if score is None:
            return None

        verdict = evaluate_quality(score, dims, qcfg)
        craft_warns = [
            i for i in ctx.workspace.get("craft_issues", []) if i.get("severity") == "warn"
        ]
        # v22：扩展检查（承诺账本/天降外挂/极性/爽点反应）的 warn 是情节层提示
        # （advisory），稳态长篇几乎每章都有；它们照常进 outcome.issues，润色触发时
        # 也一并交给润色，但不计入"≥3 warn 才润色"的阈值——否则每章都多一轮 MID
        # 润色+复评，且平分时 STRONG 初稿被 MID 改写稿替换。
        polish_trigger_warns = [i for i in craft_warns if not i.get("advisory")]
        need_polish = (
            qcfg.polish_enabled
            and not hard_blocks
            and (verdict.low or len(polish_trigger_warns) >= 3)
        )
        if need_polish and _revise_rounds_left(self._gw.ledger) == 0:
            # 润色也记一轮 revise：再记就触顶，之后结算/摘要的每次调用都会熔断
            need_polish = False
            ctx.workspace["polish_skipped"] = "revise_rounds_cap"
        if need_polish:
            old_draft = ctx.workspace.get("draft_text", "")
            old_craft = list(ctx.workspace.get("craft_issues", []))
            try:
                if self._gw.ledger and hasattr(self._gw.ledger, "charge_revise_round"):
                    self._gw.ledger.charge_revise_round()
                polished = self._polish(ctx, craft_warns)
                if polished and polished != old_draft:
                    ctx.workspace["draft_text"] = polished
                    self._reg.invoke("craft_check", ctx)
                    new_detail = _score(polished)
                    new_verdict = (
                        evaluate_quality(new_detail["score"], new_detail["dimensions"], qcfg)
                        if new_detail is not None
                        else None
                    )
                    if (
                        new_detail is not None
                        and new_verdict is not None
                        and is_improvement(
                            score,
                            verdict,
                            new_detail["score"],
                            new_verdict,
                        )
                    ):
                        score = new_detail["score"]
                        dims = dict(new_detail["dimensions"] or {})
                        verdict = new_verdict
                        # 维度分必须与保留的正文同源：新评分无维度时清掉旧稿的维度
                        if dims:
                            ctx.workspace["quality_dimensions"] = dims
                        else:
                            ctx.workspace.pop("quality_dimensions", None)
                    else:
                        # 润色变差 → 回退（HoLLMwood 渐进精炼 + 保底）
                        ctx.workspace["draft_text"] = old_draft
                        ctx.workspace["craft_issues"] = old_craft
            except Exception:
                # 预算熔断等 → 保留原稿原分
                ctx.workspace["draft_text"] = old_draft
                ctx.workspace["craft_issues"] = old_craft

        gate = verdict_detail(verdict, qcfg)
        ctx.workspace["quality_gate"] = gate
        if progress_cb:
            progress_cb(
                "quality",
                "ok",
                {
                    "score": score,
                    "polished": need_polish,
                    "min_score": qcfg.min_score,
                    "dimensions": ctx.workspace.get("quality_dimensions"),
                    "gate": gate,
                },
            )
        return score

    def _ai_tone_pass(self, ctx: SkillContext, profile: dict, progress_cb=None) -> None:
        """一轮 AI 腔锚点补丁（craft/ai_tone.py）。不记 revise 轮数：每章至多一次、
        不循环；预算熔断等异常一律保留原稿，后续调用照常受熔断约束。"""
        acfg = getattr(self._cfg, "ai_tone", None)
        draft_text = ctx.workspace.get("draft_text", "")
        if acfg is None or not (acfg.enabled and acfg.repair) or not draft_text:
            return
        from ..craft.ai_tone import profile_whitelist, repair_ai_tone

        try:
            text, info = repair_ai_tone(
                self._gw,
                ModelTier.MID,
                draft_text,
                profile["content_language"],
                stable_context=ctx.workspace.get("stable_context", ""),
                contract_context=_contract_block(ctx.workspace),
                writing_profile=profile,
                whitelist=profile_whitelist(profile),
                max_findings=acfg.max_findings,
            )
        except Exception as exc:
            text, info = draft_text, {"status": "error", "error": str(exc)[:200]}
        ctx.workspace["ai_tone"] = info
        if "patches" in info:
            stats = ctx.workspace.setdefault("patch_stats", {}).setdefault(
                "ai_tone", {"rounds": 0, "patches": 0, "applied": 0, "failed": 0}
            )
            stats["rounds"] += 1
            stats["patches"] += info["patches"]
            stats["applied"] += info["applied"] if info["status"] == "applied" else 0
            stats["failed"] += info["failed"]
        if text != draft_text:
            ctx.workspace["draft_text"] = text
        if progress_cb and info.get("status") != "clean":
            progress_cb("ai_tone", "ok", dict(info))

    def _polish(self, ctx: SkillContext, craft_warns: list[dict]) -> str:
        """单轮工艺润色：不改情节/人物行为/事实设定，只解决 craft warn。

        M7：优先锚点补丁（局部润色），失败回退全文润色。
        """
        from ..craft.findings import findings_to_issues_str

        draft_text: str = ctx.workspace.get("draft_text", "")
        profile = ctx.workspace.get("writing_profile") or get_project_writing_profile(
            ctx.require_conn(),
            chapter=ctx.target_chapter,
        )
        is_english = profile["content_language"].startswith("en")
        warns_str = findings_to_issues_str(craft_warns, english=is_english) or (
            "- Improve pacing, prose clarity, and the continuation hook."
            if is_english
            else "- 整体打磨节奏与钩子"
        )
        stable = ctx.workspace.get("stable_context", "")
        # 本章契约块：润色不能抹掉契约要求的节拍/章末情境（紧跟稳定前缀，缓存无损）
        contract_block = _contract_block(ctx.workspace)

        if getattr(self._cfg, "patch_revise", True):
            from ..craft.patch_revise import apply_patches, generate_patches

            patches = generate_patches(
                self._gw,
                ModelTier.MID,
                stable_context=stable,
                draft_text=chapter_window(draft_text, english=is_english),
                issues_str=warns_str,
                task_label="Polish Patch Task" if is_english else "润色补丁任务",
                writing_profile=profile,
                contract_context=contract_block,
                english=is_english,
            )
            if patches:
                result = apply_patches(draft_text, patches)
                _record_patch_stats(ctx.workspace, "polish", result, len(patches))
                if result.applied > 0:
                    return result.text

        # 全文润色整章送入、整章替换：放不进输出上限就保留原稿（见 _full_rewrite_max_tokens）
        budget = _full_rewrite_max_tokens(draft_text, is_english=is_english)
        if budget is None:
            _record_full_rewrite_skip(ctx.workspace, "polish", "draft_too_long", len(draft_text))
            return draft_text

        from .llm.provider import CacheHint, Message

        system = compile_system_prompt(
            _POLISH_SYSTEM,
            profile,
            english_system=_POLISH_SYSTEM_EN,
        )
        prefix = f"{stable}\n\n" if stable else ""
        if contract_block:
            prefix += f"{contract_block}\n\n"
        # P1#9：润色是文风敏感环节，注入锚点块（锚点补丁分支不注入——局部修复
        # 引入风格样本反而引导改写过多）
        anchor_block = ctx.workspace.get("style_anchor_block", "")
        llm = ctx.llm
        if llm is None:
            raise RuntimeError("SkillContext.llm is required")
        resp = llm.generate(
            ModelTier.MID,
            [
                Message(
                    role="user",
                    content=(
                        f"{prefix}"
                        + (f"{anchor_block}\n\n" if anchor_block else "")
                        + (
                            f"Craft issues:\n{warns_str}\n\nCurrent draft:\n{draft_text}"
                            if is_english
                            else f"工艺问题：\n{warns_str}\n\n当前草稿：\n{draft_text}"
                        )
                    ),
                )
            ],
            system=system,
            max_tokens=budget,
            cache_hint=CacheHint(user_prefix_chars=len(stable)) if stable else None,
        )
        polished = clean_rewrite_output(resp.text, is_english)
        # 输出被截断（章尾丢失）或为空时不能整章替换
        if _is_truncated(resp) or not polished:
            _record_full_rewrite_skip(
                ctx.workspace,
                "polish",
                "truncated" if polished else "empty",
                len(draft_text),
            )
            return draft_text
        return polished

    def _revise(self, ctx: SkillContext, hard_blocks: list[dict]) -> dict:
        from ..craft.findings import findings_to_issues_str

        draft_text: str = ctx.workspace.get("draft_text", "")
        stable = ctx.workspace.get("stable_context", "")
        profile = ctx.workspace.get("writing_profile") or get_project_writing_profile(
            ctx.require_conn(),
            chapter=ctx.target_chapter,
        )
        is_english = profile["content_language"].startswith("en")
        issues_str = findings_to_issues_str(hard_blocks, english=is_english)
        # 本章契约块：修订不能把契约要求的内容当违规删掉（紧跟稳定前缀，缓存无损）
        contract_block = _contract_block(ctx.workspace)

        # P0#2/P1#8（inkos repair_scope 路由）：结构性问题（OOC/主线偏离/时间线）
        # 补丁救不了，跳过锚点补丁直接全文重写；全 local 才走补丁。
        # M7：先尝试锚点补丁（输出短、不碰好段落）；锚定失败回退全文重写
        structural = any(i.get("repair_scope") == "structural" for i in hard_blocks)
        if not structural and getattr(self._cfg, "patch_revise", True):
            from ..craft.patch_revise import apply_patches, generate_patches

            patches = generate_patches(
                self._gw,
                ModelTier.STRONG,
                stable_context=stable,
                draft_text=chapter_window(draft_text, english=is_english),
                issues_str=issues_str,
                task_label="Revision Patch Task" if is_english else "修订补丁任务",
                writing_profile=profile,
                contract_context=contract_block,
                english=is_english,
            )
            if patches:
                result = apply_patches(draft_text, patches)
                _record_patch_stats(ctx.workspace, "revise", result, len(patches))
                if result.applied > 0:
                    return {"draft_text": result.text}

        # 全文重写整章送入、整章替换：放不进输出上限就保留原稿（返回 {} = 未改动）
        budget = _full_rewrite_max_tokens(draft_text, is_english=is_english)
        if budget is None:
            _record_full_rewrite_skip(ctx.workspace, "revise", "draft_too_long", len(draft_text))
            return {}

        from .llm.provider import CacheHint, Message

        system = compile_system_prompt(
            _REVISE_SYSTEM,
            profile,
            english_system=_REVISE_SYSTEM_EN,
        )
        prefix = f"{stable}\n\n" if stable else ""
        if contract_block:
            prefix += f"{contract_block}\n\n"
        user_msg = f"{prefix}" + (
            f"Issues to correct:\n{issues_str}\n\nCurrent draft:\n{draft_text}"
            if is_english
            else f"一致性问题：\n{issues_str}\n\n当前草稿：\n{draft_text}"
        )
        llm = ctx.llm
        if llm is None:
            raise RuntimeError("SkillContext.llm is required")
        resp = llm.generate(
            ModelTier.STRONG,
            [Message(role="user", content=user_msg)],
            system=system,
            max_tokens=budget,
            cache_hint=CacheHint(user_prefix_chars=len(stable)) if stable else None,
        )
        revised = clean_rewrite_output(resp.text, is_english)
        # 输出被截断（章尾丢失）或为空时不能整章替换
        if _is_truncated(resp) or not revised:
            _record_full_rewrite_skip(
                ctx.workspace,
                "revise",
                "truncated" if revised else "empty",
                len(draft_text),
            )
            return {}
        return {"draft_text": revised}


# ── 辅助函数 ──────────────────────────────────────────────────────────────────


def _contract_block(workspace: dict) -> str:
    """本章契约块（无则未来护栏），供检查/修订/润色拼在稳定前缀之后。"""
    return str(
        workspace.get("chapter_contract_context") or workspace.get("future_guardrails") or ""
    )


def _name_in_text(name: str, text: str) -> bool:
    """名字/别名是否出现在文本中：中文子串匹配；纯 ASCII 名字按单词边界匹配
    （避免 "Al" 命中 "Also"、"Kit" 命中 "Kitchen"）。"""
    if len(name) < 2:
        return False
    if name.isascii():
        return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None
    return name in text


def _infer_entity_ids(
    conn: sqlite3.Connection,
    chapter: int,
    limit: int = 10,
    chapter_goal: str = "",
) -> list[str]:
    """召回实体集：chapter_goal 中出现名字/别名的实体 ∪ 有境界日志的实体，
    再按稳定顺序（创建先后）补满到 limit；结果按创建先后输出。

    只取境界日志实体会让其他角色及其 canon 从 prompt 消失；无序 LIMIT 则让
    实体超过上限后后加入的角色永远进不了上下文。
    """
    chosen: list[str] = []

    def _add(eid: str) -> None:
        if eid and eid not in chosen:
            chosen.append(eid)

    ordered = [r["id"] for r in conn.execute("SELECT id FROM entities ORDER BY rowid").fetchall()]
    if chapter_goal:
        names: dict[str, list[str]] = {}
        for r in conn.execute(
            "SELECT id, canonical_name AS name FROM entities ORDER BY rowid"
        ).fetchall():
            names.setdefault(r["id"], []).append(r["name"] or "")
        try:
            for r in conn.execute(
                "SELECT entity_id, alias FROM entity_aliases ORDER BY rowid"
            ).fetchall():
                names.setdefault(r["entity_id"], []).append(r["alias"] or "")
        except sqlite3.OperationalError:
            pass
        for eid in ordered:
            if any(_name_in_text(n, chapter_goal) for n in names.get(eid, [])):
                _add(eid)
    # 按最近一次变化排序（GROUP BY 取 MAX，DISTINCT+ORDER BY 会按任意一行排）
    for r in conn.execute(
        "SELECT entity_id, MAX(change_chapter) AS last_ch FROM character_power_log"
        " WHERE change_chapter<=? GROUP BY entity_id ORDER BY last_ch DESC, entity_id",
        (chapter,),
    ).fetchall():
        _add(r["entity_id"])
    chosen = chosen[:limit]
    for eid in ordered:
        if len(chosen) >= limit:
            break
        if eid not in chosen:
            chosen.append(eid)
    # 选中集合按创建先后输出：实体不超过上限时各章集合相同，稳定前缀可跨章命中缓存
    rank = {eid: i for i, eid in enumerate(ordered)}
    return sorted(chosen, key=lambda eid: rank.get(eid, len(rank)))


def gather_recall_pack(
    cfg: NovelForgeConfig,
    conn: sqlite3.Connection,
    chapter: int,
    *,
    entity_ids: list[str] | None = None,
    keyword_query: str | None = None,
    chapter_goal: str = "",
):
    """as_of(chapter-1) 的召回包。单章流程与多章连写（v22/F6）共用，保证两者
    的稳定前缀逐字节一致。"""
    entity_ids = entity_ids or _infer_entity_ids(
        conn,
        chapter,
        limit=getattr(cfg.recall, "max_entities", 10) or 10,
        chapter_goal=chapter_goal,
    )
    mcfg = getattr(cfg, "memory", None)
    _vec_on = getattr(cfg.recall, "enable_vector", False) and mcfg is not None
    _embedder = None
    if _vec_on and mcfg is not None:
        from ..memory.embedding import build_embedder

        _embedder = build_embedder(mcfg, dim=mcfg.embedding_dim)
    return gather_hard_context(
        entity_ids,
        chapter - 1,
        conn,
        keyword_query=keyword_query,
        max_keywords=cfg.recall.max_keywords,
        context_window=cfg.recall.context_window_chapters,
        summary_window=getattr(cfg.recall, "summary_window_chapters", 5),
        enable_summaries=getattr(cfg.recall, "enable_summaries", True),
        embedder=_embedder,
        enable_vector=_vec_on,
        scene_query=keyword_query or chapter_goal,
        vector_top_k=getattr(mcfg, "vector_top_k", 8) if mcfg else 8,
        rrf_k=getattr(mcfg, "rrf_k", 60) if mcfg else 60,
    )


def compose_stable_context(writing_profile: dict, recall_pack) -> str:
    """稳定前缀 = 锁定写作配置 + 稳定世界设定（含标题头）。只放慢变内容。"""
    content_language = writing_profile["content_language"]
    _stable = recall_pack.to_stable_context_str(content_language)
    _world_stable = (
        (
            f"## Stable world context\n{_stable}"
            if content_language.startswith("en")
            else f"## 世界设定（稳定）\n{_stable}"
        )
        if _stable
        else ""
    )
    return "\n\n".join(
        part for part in (profile_prompt_block(writing_profile), _world_stable) if part
    )


def _content_units(text: str, language: str) -> int:
    from ..text_metrics import count_content_units

    return count_content_units(text or "", language)


def _profile_pacing_hint(profile: dict, pacing: PacingController, state) -> str:
    """Keep legacy cadence for Chinese; English rules follow the profile.

    v22/F3: once ``state.needs_turn`` (``max_low_streak`` chapters in a row turned
    against the protagonist) the next chapter must turn, whatever the profile
    (Story Grid: every chapter turns).  That note comes first; the profile's
    cadence note may follow it.
    """
    if not str(profile.get("content_language") or "").startswith("en"):
        return pacing.recommend_beat_hint(state)
    notes: list[str] = []
    if getattr(state, "needs_turn", False):
        notes.append(
            f"Pacing note: the last {state.low_streak} chapters all turned against the "
            "protagonist (polarity -). This chapter must turn toward the goal "
            "(polarity + or ±) so the pressure does not go numb."
        )
    quality = profile.get("quality_rules") or {}
    if state.needs_cooldown:
        notes.append(
            "Pacing note: recent chapters have stayed at high tension. Let this chapter "
            "breathe through character reaction, consequence, or relationship movement."
        )
    elif quality.get("requires_progress_event"):
        if state.needs_big_payoff and state.buildup >= 5:
            notes.append(
                "Pacing note: deliver an earned major progress event that resolves prior "
                "setup and creates a concrete new cost or objective."
            )
        elif state.needs_small_payoff:
            notes.append(
                "Pacing note: include at least one observable, earned progress event or "
                "useful feedback loop in this chapter."
            )
    return "\n".join(notes)


def _proposals_to_candidates(
    proposals: list[dict],
    chapter: int,
    conn: sqlite3.Connection,
    *,
    source_draft_id: str | None = None,
    draft_text: str = "",
) -> list[FactCandidate]:
    """提案落 fact_candidates。draft_text 给出时为每条提案找原文证据写入 evidence_refs：
    auto_promote 只凭证据分（score_evidence）自动入 canon，没有证据的提案一律进人审。"""
    candidates = []
    for p in proposals:
        p = normalize_proposal_fact_type(p)
        cid = new_id("cand")
        fact_type = p.get("fact_type", "unknown")
        entity = p.get("entity")
        entity_id = _resolve_entity(entity, conn) if entity else None
        risk_tier = p.get("risk_tier", "low")
        proposal_json = json.dumps(p, ensure_ascii=False)
        op = p.get("op", "add")
        evidence_refs = _evidence_refs_json(p, draft_text, chapter)
        conn.execute(
            "INSERT INTO fact_candidates"
            "(candidate_id, op, entity_id, fact_type, proposal_json, status, risk_tier,"
            " source_chapter, source_draft_id, evidence_refs)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                cid,
                op,
                entity_id,
                fact_type,
                proposal_json,
                "proposed",
                risk_tier,
                chapter,
                source_draft_id,
                evidence_refs,
            ),
        )
        conn.commit()
        candidates.append(
            FactCandidate(
                candidate_id=cid,
                entity_id=entity_id,
                fact_type=fact_type,
                proposal_json=proposal_json,
                status="proposed",
                risk_tier=risk_tier,
                source_chapter=chapter,
                evidence_refs=evidence_refs,
            )
        )
    return candidates


# 模糊定位证据句的门槛：目标词在同一句里的覆盖率。自动入 canon 只认几乎逐字的出处。
_EVIDENCE_MATCH_THRESHOLD = 0.8
_EVIDENCE_QUOTE_MAX = 300


def _evidence_refs_json(proposal: dict, draft_text: str, chapter: int) -> str | None:
    """提案在终稿里的原文出处 → JSON 数组 [{"chapter", "quote"}]；找不到返回 None。

    优先用提案自带、且确实出现在正文里的 quote；否则用提案的宾语/取值/陈述在正文中
    逐字或按句高覆盖率定位。宁缺毋滥：找不到可核验片段的提案保持无证据，走人审。
    """
    text = draft_text or ""
    if not text.strip():
        return None
    refs: list[dict] = []
    for ref in proposal.get("evidence_refs") or []:
        if not isinstance(ref, dict):
            continue
        quote = str(ref.get("quote") or "").strip()
        if quote and quote in text:
            refs.append(
                {
                    "chapter": int(ref.get("chapter") or chapter),
                    "quote": quote[:_EVIDENCE_QUOTE_MAX],
                }
            )
    if not refs:
        from ..planning.actuals import find_evidence_span

        raw_new = proposal.get("new")
        new: dict[str, Any] = raw_new if isinstance(raw_new, dict) else {}
        for key in ("object", "value", "after", "statement", "detail"):
            target = new.get(key)
            if target is None or isinstance(target, (dict, list)):
                continue
            target = str(target).strip()
            if len(target) < 2:
                continue
            span = find_evidence_span(text, target, threshold=_EVIDENCE_MATCH_THRESHOLD)
            if span is not None and span.text.strip():
                refs.append({"chapter": chapter, "quote": span.text.strip()[:_EVIDENCE_QUOTE_MAX]})
                break
    return json.dumps(refs, ensure_ascii=False) if refs else None


def _apply_dedup(
    candidates: list[FactCandidate],
    engine: DeduplicationEngine,
    conn: sqlite3.Connection,
) -> list[FactCandidate]:
    """去重过滤：merge/conflict 的候选从活跃列表中移除。"""
    keep: list[FactCandidate] = []
    for cand in candidates:
        verdict = engine.check(cand, conn)
        if verdict.action == "store":
            keep.append(cand)
        elif verdict.action == "merge":
            # 标记为 superseded，不进入 gate
            try:
                conn.execute(
                    "UPDATE fact_candidates SET status='superseded' WHERE candidate_id=?",
                    (cand.candidate_id,),
                )
            except Exception:
                pass
        elif verdict.action == "conflict":
            # 保留进入 gate，但会被 conflict_map 捕获
            keep.append(cand)
    return keep


def _resolve_entity(ref: str, conn: sqlite3.Connection) -> str | None:
    """id → canonical_name → 别名（与 commit 时的 resolve_entity_id 同口径）；未知返回 None。"""
    from ..world.projection import ProjectionError, resolve_entity_id

    try:
        return resolve_entity_id(ref, conn)
    except (ProjectionError, sqlite3.Error):
        return None


def _begin_pipeline_run(
    conn: sqlite3.Connection,
    chapter: int,
    project_id: str,
    run_id: str,
    *,
    writing_profile: dict | None = None,
    model_id: str | None = None,
    batch_id: str | None = None,
) -> None:
    """在 pipeline_run 表插入 'running' 行（F6 状态机开始）。

    ``batch_id``（v22 多章连写）记入 ``pipeline_run.batch_id``；老库无此列时静默跳过。
    """
    try:
        profile = writing_profile or {}
        try:
            conn.execute(
                "INSERT OR IGNORE INTO pipeline_run("
                "run_id, chapter, project_id, status, content_language,"
                " writing_profile_id, writing_profile_version, prompt_version, model_id)"
                " VALUES(?, ?, ?, 'running', ?, ?, ?, ?, ?)",
                (
                    run_id,
                    chapter,
                    project_id,
                    profile.get("content_language"),
                    profile.get("writing_profile_id"),
                    profile.get("writing_profile_version"),
                    profile.get("prompt_version"),
                    model_id,
                ),
            )
        except sqlite3.OperationalError:
            conn.execute(
                "INSERT OR IGNORE INTO pipeline_run(run_id, chapter, project_id, status)"
                " VALUES(?, ?, ?, 'running')",
                (run_id, chapter, project_id),
            )
        if batch_id:
            try:
                conn.execute(
                    "UPDATE pipeline_run SET batch_id=? WHERE run_id=?",
                    (batch_id, run_id),
                )
            except sqlite3.OperationalError:
                pass  # pre-v22 库
        conn.commit()
    except Exception:
        pass


def _complete_pipeline_run(
    conn: sqlite3.Connection,
    run_id: str,
    draft_id: str | None,
    detail: dict | None = None,
    quality_score: float | None = None,
    tokens_spent: int | None = None,
    usd_spent: float | None = None,
) -> None:
    """将 pipeline_run 行更新为 'completed'（F6 状态机结束）。detail=候选择优报告等明细。"""
    try:
        detail_json = json.dumps(detail, ensure_ascii=False) if detail else None
        conn.execute(
            "UPDATE pipeline_run SET status='completed', draft_id=?, detail_json=?,"
            " quality_score=?, tokens_spent=?, usd_spent=?, finished_at=datetime('now')"
            " WHERE run_id=?",
            (
                draft_id,
                detail_json,
                quality_score,
                tokens_spent,
                round(usd_spent, 6) if usd_spent is not None else None,
                run_id,
            ),
        )
        conn.commit()
    except Exception:
        pass


def _fail_pipeline_run(
    conn: sqlite3.Connection,
    run_id: str,
    reason: str,
    detail: dict | None = None,
) -> None:
    """Close a run rejected before draft durability using the legacy state enum."""
    try:
        payload = {"failure_reason": reason, **(detail or {})}
        conn.execute(
            "UPDATE pipeline_run SET status='crashed', detail_json=?,"
            " finished_at=datetime('now') WHERE run_id=?",
            (json.dumps(payload, ensure_ascii=False), run_id),
        )
        conn.commit()
    except Exception:
        pass


def _locked_profile_blocks(text: str, writing_profile: dict) -> list[dict]:
    """Return only non-negotiable language/length findings for English prose."""
    language = str(writing_profile.get("content_language") or "")
    if not language.startswith("en"):
        return []
    from ..craft.language_quality import check_english_quality

    blocks: list[dict] = []
    for finding in check_english_quality(text, writing_profile):
        category = str(finding.get("category") or "")
        if finding.get("severity") != "block" or category not in {
            "language_match",
            "word_count_range",
        }:
            continue
        blocks.append(
            {
                "source": "craft",
                "check": category,
                **finding,
            }
        )
    return blocks


def _merge_issues(existing: list[dict], additions: list[dict]) -> list[dict]:
    merged = list(existing)
    seen = {
        (item.get("source"), item.get("check"), item.get("detail") or item.get("issue"))
        for item in merged
    }
    for item in additions:
        key = (item.get("source"), item.get("check"), item.get("detail") or item.get("issue"))
        if key not in seen:
            merged.append(item)
            seen.add(key)
    return merged


def _flip_overdue_foreshadow(conn: sqlite3.Connection, chapter: int) -> None:
    """M5-⑧：把已过期未回收的伏笔翻转为 overdue（此前无任何代码翻转此状态）。"""
    try:
        conn.execute(
            "UPDATE foreshadow SET state='overdue', updated_at=datetime('now')"
            " WHERE state IN ('planted','reinforced','misled')"
            "   AND due_chapter IS NOT NULL AND due_chapter<?",
            (chapter,),
        )
        conn.commit()
    except Exception:
        pass


def _record_patch_stats(workspace: dict, kind: str, result, n_patches: int) -> None:
    """M7：累计补丁应用统计（kind = revise|polish），随 detail_json 落库供观测。"""
    stats = workspace.setdefault("patch_stats", {})
    s = stats.setdefault(kind, {"rounds": 0, "patches": 0, "applied": 0, "failed": 0})
    s["rounds"] += 1
    s["patches"] += n_patches
    s["applied"] += result.applied
    s["failed"] += result.failed


def _volume_progress(conn: sqlite3.Connection, chapter: int) -> float | None:
    """章节在所属卷中的进度 [0,1]；无卷信息或卷未闭区间时返回 None。"""
    try:
        row = conn.execute(
            "SELECT start_chapter, end_chapter FROM volumes"
            " WHERE start_chapter IS NOT NULL AND end_chapter IS NOT NULL"
            "   AND start_chapter<=? AND end_chapter>=?"
            " ORDER BY volume_no LIMIT 1",
            (chapter, chapter),
        ).fetchone()
        if row is None:
            return None
        start, end = row["start_chapter"], row["end_chapter"]
        if end <= start:
            return None
        return (chapter - start) / (end - start)
    except Exception:
        return None


_SUMMARY_SYSTEM = """\
你是 NovelForge 的连续性摘要助手。用不超过 250 字客观记录本章，不用评价性形容词，必须覆盖：
① 按顺序的关键事件；
② 人物状态与关系变化（伤势、代价、持有或藏匿的关键物品、新出场人物的姓名与身份）；
③ 章末场景（地点、时间、在场者、正在发生的事）。
只输出摘要正文，不要标题、不要解释。"""

_SUMMARY_SYSTEM_EN = """\
You are zi's continuity summarizer. In no more than 180 words, objectively
summarize: (1) the chapter's key events, (2) meaningful state or relationship
changes, and (3) the ending question or emotional landing. Write natural
American English. Return only the summary, with no heading or commentary.
"""

_VOLUME_ROLLUP_SYSTEM = (
    "你是 NovelForge 的卷情节梳理助手。把各章摘要压缩成不超过 300 字的本卷剧情概要，"
    "保留主线推进、关键转折与当前悬而未决的冲突。只输出概要正文。"
)

_VOLUME_ROLLUP_SYSTEM_EN = (
    "You are zi's volume summarizer. Compress the chapter summaries into at most "
    "250 English words, retaining main-line movement, key turns, and unresolved "
    "pressures. Return only the summary."
)

_GLOBAL_SYNOPSIS_SYSTEM = (
    "你是 NovelForge 的全书梗概助手。把以下各卷概要与近期章节摘要压缩成"
    "不超过 400 字的全书至此梗概：主线推进、主要人物当前处境、最大的未解冲突。"
    "只输出梗概正文。"
)

_GLOBAL_SYNOPSIS_SYSTEM_EN = (
    "You are zi's whole-story summarizer. Compress the volume summaries and recent "
    "chapters into at most 300 English words covering main-line movement, each major "
    "character's current position, and the largest unresolved pressure. Return only "
    "the synopsis."
)


def _run_l2(conn: sqlite3.Connection, gateway, cfg, chapter: int, draft_text: str) -> None:
    """§06.2.2 L2 场景聚合。触发=每 N 章 或 卷末；聚合当前章 + 回填本窗口缺 L2 的章。

    窗口上界为本章、下界为 chapter-N+1，每次触发处理量有界（≤N 章）。
    enable_vector 时同步建场景向量（scene_vec）。失败由调用方 _step 降级。
    """
    from ..memory.l2_aggregate import (
        aggregate_chapter_scenes,
        pending_l2_chapters,
        should_run_l2,
    )

    mcfg = cfg.memory
    n = max(1, mcfg.l2_every_n_chapters)
    if not (should_run_l2(chapter, every_n=n) or _is_volume_end(conn, chapter)):
        return
    embedder = None
    if getattr(cfg.recall, "enable_vector", False):
        from ..memory.embedding import build_embedder

        embedder = build_embedder(mcfg, dim=mcfg.embedding_dim)

    kw = dict(max_scenes=mcfg.l2_max_scenes_per_chapter, tier=mcfg.l2_tier, embedder=embedder)
    # 当前章用手头正文（可能尚未 flush 到 L0）
    aggregate_chapter_scenes(
        conn,
        gateway,
        chapter,
        draft_text,
        writing_profile=get_project_writing_profile(conn, chapter=chapter),
        **kw,
    )
    # 回填窗口内更早、尚无 L2 的章（从 L0 读回）
    window_start = max(1, chapter - n + 1)
    pending = set(pending_l2_chapters(conn, chapter))
    for ch in range(window_start, chapter):
        if ch not in pending:
            continue
        text = _load_chapter_text(conn, ch)
        if text:
            aggregate_chapter_scenes(
                conn,
                gateway,
                ch,
                text,
                writing_profile=get_project_writing_profile(conn, chapter=ch),
                **kw,
            )


def _run_l3(
    conn: sqlite3.Connection,
    gateway,
    cfg,
    chapter: int,
    draft_text: str,
    *,
    draft_id: str | None = None,
) -> None:
    """§06.2.3 L3 事件驱动 canon 提案。产出的提案进 staging（proposed，人审兜底）。"""
    from ..memory.l3_events import extract_canon_events

    proposals = extract_canon_events(
        conn,
        gateway,
        chapter,
        draft_text,
        tier=cfg.memory.l3_tier,
        writing_profile=get_project_writing_profile(conn, chapter=chapter),
    )
    if proposals:
        _proposals_to_candidates(
            proposals,
            chapter,
            conn,
            source_draft_id=draft_id,
            draft_text=draft_text,
        )


def _is_volume_end(conn: sqlite3.Connection, chapter: int) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM volumes WHERE end_chapter=? LIMIT 1", (chapter,)
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _load_chapter_text(conn: sqlite3.Connection, chapter: int) -> str | None:
    """从 draft_index 最新修订的 L0 文件读回该章正文（读不到返回 None）。"""
    from ..db.l0 import load_latest_draft_text

    return load_latest_draft_text(conn, chapter)


def _persist_chapter_summary(
    conn: sqlite3.Connection,
    gateway,
    chapter: int,
    draft_text: str,
    *,
    redraft: bool = False,
) -> None:
    """M2-②：章摘要 + 每 5 章卷级滚动摘要。失败静默，不阻断主流程。

    redraft=True 表示本稿是换稿（_persist_draft 已清掉本卷滚动摘要与全书梗概）：
    同次结算里立即重建，而不是等下一个 5/10 章节点。只由"换稿"触发，
    不按"摘要缺失"判断。
    """
    from .llm.provider import Message
    from .llm.tiers import ModelTier

    try:
        profile = get_project_writing_profile(conn, chapter=chapter)
        is_english = profile["content_language"].startswith("en")
        resp = gateway.generate(
            ModelTier.FAST,
            [
                Message(
                    role="user",
                    content=(
                        f"Chapter {chapter} text:\n\n{chapter_window(draft_text, english=True)}"
                        if is_english
                        else f"第 {chapter} 章正文：\n\n{chapter_window(draft_text, english=False)}"
                    ),
                )
            ],
            system=compile_system_prompt(
                _SUMMARY_SYSTEM,
                profile,
                english_system=_SUMMARY_SYSTEM_EN,
            ),
            max_tokens=400,
        )
        summary = resp.text.strip()
        if is_english:
            from ..text_metrics import count_words, language_matches

            if not summary or not language_matches(summary, profile["content_language"]):
                words = draft_text.split()
                summary = " ".join(words[: min(180, len(words))])
            elif count_words(summary) > 180:
                summary = " ".join(summary.split()[:180])
        if not summary:
            return

        vol_row = conn.execute(
            "SELECT volume_no FROM volumes"
            " WHERE start_chapter IS NOT NULL AND start_chapter<=?"
            "   AND (end_chapter IS NULL OR end_chapter>=?)"
            " ORDER BY volume_no LIMIT 1",
            (chapter, chapter),
        ).fetchone()
        volume_no = vol_row["volume_no"] if vol_row else None

        conn.execute(
            "INSERT INTO chapter_summaries(id, chapter, summary, volume_no)"
            " VALUES(?,?,?,?)"
            " ON CONFLICT(chapter) DO UPDATE SET"
            "   summary=excluded.summary, volume_no=excluded.volume_no,"
            "   created_at=datetime('now')",
            (new_id("csum"), chapter, summary, volume_no),
        )
        conn.commit()

        # 卷级 rollup：每 5 章或写到卷末时刷新本卷滚动摘要
        at_volume_end = False
        if volume_no is not None:
            vol = conn.execute(
                "SELECT end_chapter FROM volumes WHERE volume_no=?", (volume_no,)
            ).fetchone()
            at_volume_end = bool(vol and vol["end_chapter"] == chapter)
            if chapter % 5 == 0 or at_volume_end or redraft:
                _rollup_volume_summary(conn, gateway, volume_no)

        # 全局梗概：每 10 章或卷末刷新（M2-② 第三层，跨卷长程记忆的地基）
        refresh_synopsis = chapter % 10 == 0 or at_volume_end
        if redraft and not refresh_synopsis:
            # 换稿清掉了梗概；与正常触发同口径：已写到第 10 章，或已有卷在 n 章前结束
            latest_ch = conn.execute("SELECT MAX(chapter) FROM chapter_summaries").fetchone()[0]
            n = max(chapter, int(latest_ch or 0))
            refresh_synopsis = (
                n >= 10
                or conn.execute(
                    "SELECT 1 FROM volumes WHERE end_chapter IS NOT NULL AND end_chapter<=?"
                    " LIMIT 1",
                    (n,),
                ).fetchone()
                is not None
            )
        if refresh_synopsis:
            _update_global_synopsis(conn, gateway, as_of_chapter=chapter)
    except Exception:
        pass


def _rollup_volume_summary(conn: sqlite3.Connection, gateway, volume_no: int) -> None:
    from .llm.provider import Message
    from .llm.tiers import ModelTier

    rows = conn.execute(
        "SELECT chapter, summary FROM chapter_summaries WHERE volume_no=? ORDER BY chapter",
        (volume_no,),
    ).fetchall()
    if not rows:
        return
    as_of_chapter = max(int(row["chapter"]) for row in rows)
    profile = get_project_writing_profile(conn, chapter=as_of_chapter)
    is_english = profile["content_language"].startswith("en")
    joined = "\n".join(
        (
            f"Chapter {r['chapter']}: {r['summary']}"
            if is_english
            else f"第{r['chapter']}章：{r['summary']}"
        )
        for r in rows
    )
    resp = gateway.generate(
        ModelTier.FAST,
        [
            Message(
                role="user",
                content=(
                    f"Chapter summaries for this volume:\n\n{joined[:10000]}"
                    if is_english
                    else f"以下是本卷各章摘要：\n\n{joined[:8000]}"
                ),
            )
        ],
        system=compile_system_prompt(
            _VOLUME_ROLLUP_SYSTEM,
            profile,
            english_system=_VOLUME_ROLLUP_SYSTEM_EN,
        ),
        max_tokens=500,
    )
    summary = resp.text.strip()
    if is_english:
        from ..text_metrics import language_matches

        if not language_matches(summary, profile["content_language"]):
            summary = " ".join(joined.split()[:250])
    if summary:
        conn.execute(
            "UPDATE volumes SET rolling_summary=? WHERE volume_no=?",
            (summary, volume_no),
        )
        conn.commit()


def _update_global_synopsis(
    conn: sqlite3.Connection,
    gateway,
    *,
    as_of_chapter: int | None = None,
) -> None:
    """M2-② 第三层：把各卷滚动摘要 + 近期章摘要压成 ≤400 字全书梗概，存 meta_kv。"""
    from ..db.connection import set_meta
    from .llm.provider import Message
    from .llm.tiers import ModelTier

    vol_rows = conn.execute(
        "SELECT volume_no, title, rolling_summary FROM volumes"
        " WHERE rolling_summary IS NOT NULL ORDER BY volume_no",
    ).fetchall()
    ch_rows = conn.execute(
        "SELECT chapter, summary FROM chapter_summaries ORDER BY chapter DESC LIMIT 5",
    ).fetchall()
    if as_of_chapter is None:
        chapter_values = [int(row["chapter"]) for row in ch_rows]
        if chapter_values:
            as_of_chapter = max(chapter_values)
        else:
            latest = conn.execute("SELECT COALESCE(MAX(chapter), 1) FROM draft_index").fetchone()[0]
            as_of_chapter = int(latest or 1)
    profile = get_project_writing_profile(conn, chapter=as_of_chapter)
    is_english = profile["content_language"].startswith("en")
    parts = [
        (
            f"Volume {r['volume_no']} — {r['title']}: {r['rolling_summary']}"
            if is_english
            else f"第{r['volume_no']}卷《{r['title']}》：{r['rolling_summary']}"
        )
        for r in vol_rows
    ]
    parts += [
        (
            f"Chapter {r['chapter']}: {r['summary']}"
            if is_english
            else f"第{r['chapter']}章：{r['summary']}"
        )
        for r in reversed(ch_rows)
    ]
    if not parts:
        return
    resp = gateway.generate(
        ModelTier.FAST,
        [Message(role="user", content="\n".join(parts)[:8000])],
        system=compile_system_prompt(
            _GLOBAL_SYNOPSIS_SYSTEM,
            profile,
            english_system=_GLOBAL_SYNOPSIS_SYSTEM_EN,
        ),
        max_tokens=600,
    )
    synopsis = resp.text.strip()
    if is_english:
        from ..text_metrics import language_matches

        if not language_matches(synopsis, profile["content_language"]):
            synopsis = " ".join("\n".join(parts).split()[:300])
    if synopsis:
        set_meta(conn, "global_synopsis", synopsis)
        conn.commit()


def _apply_single_chapter_draft_updates(
    conn: sqlite3.Connection,
    *,
    draft_id: str,
    chapter: int,
    revision_round: int,
    relative_path: str,
    sha256: str,
    word_count: int,
    profile: Mapping[str, Any],
    had_prior_revision: bool,
    invalidate_global_synopsis: bool = True,
    supersede_alignment: bool = False,
) -> None:
    """Apply all non-FTS table updates for one newly persisted chapter draft."""
    try:
        conn.execute(
            "INSERT INTO draft_index("
            "id, chapter, revision_round, file_path, sha256, word_count, status,"
            " content_language, writing_profile_id, writing_profile_version, prompt_version)"
            " VALUES(?,?,?,?,?,?,'draft',?,?,?,?)",
            (
                draft_id,
                chapter,
                revision_round,
                relative_path,
                sha256,
                word_count,
                profile["content_language"],
                profile["writing_profile_id"],
                profile["writing_profile_version"],
                profile["prompt_version"],
            ),
        )
    except sqlite3.OperationalError:
        conn.execute(
            "INSERT INTO draft_index(id, chapter, revision_round, file_path, sha256, word_count, status)"
            " VALUES(?,?,?,?,?,?,'draft')",
            (draft_id, chapter, revision_round, relative_path, sha256, word_count),
        )
    # 新修订是新的当前证据源；旧稿原子保留用于审计，但不再声称是当前证据。
    try:
        conn.execute(
            "UPDATE l1_atoms SET status='superseded'"
            " WHERE chapter=? AND status IN ('active','unanchored')"
            " AND (draft_id IS NULL OR draft_id<>?)",
            (chapter, draft_id),
        )
    except sqlite3.Error:
        pass
    # 新修订会使该章旧 L2 场景/向量/词法索引失效；删除派生索引，等待本次 settle
    # 或维护任务重建。L0 历史文件和 draft_index 修订记录仍完整保留。
    try:
        conn.execute(
            "DELETE FROM l2_scenes_fts WHERE CAST(chapter AS INTEGER)=?",
            (int(chapter),),
        )
    except sqlite3.Error:
        pass
    try:
        conn.execute(
            "DELETE FROM scene_vec WHERE scene_id IN (SELECT id FROM l2_scenes WHERE chapter=?)",
            (chapter,),
        )
        conn.execute("DELETE FROM l2_scenes WHERE chapter=?", (chapter,))
    except sqlite3.Error:
        pass
    # 章/卷/全书摘要同样是正文派生快照；换稿后宁可暂缺，也不能继续召回旧稿摘要。
    # 卷摘要与全书梗概只在该章已有旧修订（换稿）时失效：新章首次落盘时它们
    # 汇总的是此前各章，仍然有效，清掉会让长篇多数章节失去超出前情窗口的记忆。
    try:
        conn.execute("DELETE FROM chapter_summaries WHERE chapter=?", (chapter,))
        if had_prior_revision:
            conn.execute(
                "UPDATE volumes SET rolling_summary=NULL"
                " WHERE start_chapter IS NOT NULL AND start_chapter<=?"
                " AND (end_chapter IS NULL OR end_chapter>=?)",
                (chapter, chapter),
            )
            if invalidate_global_synopsis:
                conn.execute("DELETE FROM meta_kv WHERE key='global_synopsis'")
    except sqlite3.Error:
        pass
    # 已选择的章节卡进入 drafted；未来卡仍保持 planned。
    conn.execute(
        "UPDATE chapter_cards SET"
        " status=CASE WHEN status='planned' THEN 'drafted' ELSE status END,"
        " draft_id=?, word_count=? WHERE chapter=?",
        (draft_id, word_count, chapter),
    )
    # The version referenced by the chapter projection is the contract that
    # produced this durable draft.  Mark only active→executed; historical
    # superseded/candidate versions remain untouched and auditable.
    try:
        conn.execute(
            "UPDATE chapter_plan_versions SET status='executed',"
            " activated_at=COALESCE(activated_at, datetime('now'))"
            " WHERE status='active' AND id=("
            " SELECT current_plan_version_id FROM chapter_cards WHERE chapter=?"
            " )",
            (chapter,),
        )
    except sqlite3.Error:
        pass
    if supersede_alignment:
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


def _persist_draft(
    conn: sqlite3.Connection,
    text: str,
    chapter: int,
    project_id: str,
    db_path: str = "novel.db",
    *,
    expected_base_revision_id: Any = _NO_BASE_REVISION_CHECK,
    writing_profile: dict | None = None,
) -> str | None:
    """原子写入 L0 草稿文件并在 draft_index 登记（F7）。

    流程：
    1. temp→fsync→rename 写 l0/ 文件
    2. INSERT draft_index 行（含 sha256）

    Returns:
        draft_id（draft_index.id），失败时返回 None。
    """
    from pathlib import Path

    from ..db.connection import index_draft_fts
    from ..db.l0 import atomic_write_l0, database_file

    final_path = None
    try:
        actual_db = database_file(conn)
        l0_dir = (actual_db.parent if actual_db is not None else Path(db_path).parent) / "l0"

        # revision 分配、文件名、draft_index 与 FTS 必须属于同一个写临界区。
        # BEGIN IMMEDIATE 会在读 MAX(revision_round) 前取得 SQLite 写锁，避免
        # 两个请求同时拿到同一 revision 后造成文件/行/FTS 身份分裂。
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")

        # Compare-and-swap must happen after acquiring the write lock.  A
        # preflight check in an API handler cannot prevent two writers from
        # accepting the same base revision concurrently.
        latest = conn.execute(
            "SELECT id FROM draft_index WHERE chapter=?"
            " ORDER BY revision_round DESC, created_at DESC LIMIT 1",
            (chapter,),
        ).fetchone()
        latest_id = latest["id"] if latest is not None else None
        if (
            expected_base_revision_id is not _NO_BASE_REVISION_CHECK
            and latest_id != expected_base_revision_id
        ):
            conn.rollback()
            raise DraftRevisionConflict(expected_base_revision_id, latest_id, chapter=chapter)

        # 查当前章最大 revision_round，递增
        row = conn.execute(
            "SELECT MAX(revision_round) AS max_r FROM draft_index WHERE chapter=?",
            (chapter,),
        ).fetchone()
        revision_round = (row["max_r"] + 1) if (row and row["max_r"] is not None) else 0

        draft_id = new_id("draft")
        filename = f"ch{chapter:04d}_r{revision_round:02d}_{draft_id[-8:]}.txt"
        relative_path = f"l0/{filename}"

        # 原子写文件
        final_path, sha256 = atomic_write_l0(l0_dir, filename, text)

        # ``word_count`` retains its historical column name, but now stores the
        # language-aware project metric (English words / Chinese characters).
        profile = writing_profile or get_project_writing_profile(
            conn,
            chapter=chapter,
        )
        word_count = _content_units(text, profile["content_language"])
        _apply_single_chapter_draft_updates(
            conn,
            draft_id=draft_id,
            chapter=chapter,
            revision_round=revision_round,
            relative_path=relative_path,
            sha256=sha256,
            word_count=word_count,
            profile=profile,
            had_prior_revision=(latest_id is not None),
            invalidate_global_synopsis=True,
            supersede_alignment=False,
        )
        # L0 FTS 与 draft_index 同事务提交；只索引最新修订。
        index_draft_fts(conn, draft_id, chapter, text)
        conn.commit()
        return draft_id
    except DraftRevisionConflict:
        raise
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        # DB 未登记成功时删除本次新文件，避免产生不可追踪的 L0 孤儿。
        try:
            if final_path is not None and final_path.exists():
                final_path.unlink()
        except OSError:
            pass
        return None


def _persist_drafts_batch(
    conn: sqlite3.Connection,
    items: Sequence[BatchDraftItem],
    project_id: str,
    db_path: str = "novel.db",
    *,
    supersede_alignment: bool = False,
    extra_expected_revisions: Mapping[int, str | None] | None = None,
    max_l0_workers: int = _L0_BATCH_WRITE_WORKERS,
) -> list[BatchDraftResult]:
    """Persist multiple chapter drafts atomically in one SQLite transaction.

    Resolves ``database_file``, ``project_tokenizer_context``, and chapter writing
    profiles once per batch, validates all ``expected_base_revision_id`` checks
    under one ``BEGIN IMMEDIATE`` lock, writes append-only L0 files in parallel
    with bounded concurrency (preserving temp→fsync→rename), applies shared
    per-chapter DB updates and incremental FTS updates, and commits once.
    Rolls back and unlinks every L0 file created in the batch on any error.
    """
    if not items:
        return []

    from pathlib import Path

    from ..db.connection import (
        BatchDraftFtsItem,
        project_tokenizer_context,
        update_drafts_fts_batch,
    )
    from ..db.l0 import atomic_write_l0, database_file

    actual_db = database_file(conn)
    l0_dir = (actual_db.parent if actual_db is not None else Path(db_path).parent) / "l0"

    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")

    written_paths: list[Path] = []
    staged_paths: list[Path] = []
    try:
        target_chapters = [item.chapter for item in items]
        chapters_to_query = sorted(
            set(target_chapters) | set((extra_expected_revisions or {}).keys())
        )

        # Fetch latest draft_id, max revision_round, and fts_indexed_at in batched queries.
        latest_by_chapter: dict[int, tuple[str, int, str | None]] = {}
        chunk_size = 500
        for offset in range(0, len(chapters_to_query), chunk_size):
            batch_chapters = chapters_to_query[offset : offset + chunk_size]
            placeholders = ",".join("?" for _ in batch_chapters)
            try:
                rows = conn.execute(
                    "SELECT di.chapter, di.id, di.revision_round, di.fts_indexed_at"
                    " FROM draft_index di"
                    " JOIN ("
                    "   SELECT chapter, MAX(revision_round) AS max_r"
                    f"   FROM draft_index WHERE chapter IN ({placeholders})"
                    "   GROUP BY chapter"
                    " ) latest"
                    "   ON latest.chapter = di.chapter AND latest.max_r = di.revision_round"
                    " ORDER BY di.chapter ASC, di.created_at DESC",
                    batch_chapters,
                ).fetchall()
            except sqlite3.OperationalError:
                rows = conn.execute(
                    "SELECT di.chapter, di.id, di.revision_round, NULL AS fts_indexed_at"
                    " FROM draft_index di"
                    " JOIN ("
                    "   SELECT chapter, MAX(revision_round) AS max_r"
                    f"   FROM draft_index WHERE chapter IN ({placeholders})"
                    "   GROUP BY chapter"
                    " ) latest"
                    "   ON latest.chapter = di.chapter AND latest.max_r = di.revision_round"
                    " ORDER BY di.chapter ASC, di.created_at DESC",
                    batch_chapters,
                ).fetchall()
            for r in rows:
                ch = int(r["chapter"])
                if ch not in latest_by_chapter:
                    latest_by_chapter[ch] = (
                        str(r["id"]),
                        int(r["revision_round"]),
                        str(r["fts_indexed_at"]) if r["fts_indexed_at"] else None,
                    )

        # Compare-and-swap validation across all chapters under the write lock
        # before any L0 file is written.
        expected_checks: dict[int, str | None] = {}
        if extra_expected_revisions:
            for ch, exp_id in extra_expected_revisions.items():
                expected_checks[int(ch)] = exp_id
        for item in items:
            if item.expected_base_revision_id is not _NO_BASE_REVISION_CHECK:
                expected_checks[item.chapter] = item.expected_base_revision_id

        conflicts: list[dict[str, Any]] = []
        for ch in sorted(expected_checks.keys()):
            expected_id = expected_checks[ch]
            latest_info = latest_by_chapter.get(ch)
            current_id = latest_info[0] if latest_info is not None else None
            if expected_id != current_id:
                conflicts.append(
                    {
                        "chapter": ch,
                        "expected_revision_id": expected_id,
                        "current_revision_id": current_id,
                    }
                )
        if conflicts:
            conn.rollback()
            first = conflicts[0]
            raise DraftRevisionConflict(
                first["expected_revision_id"],
                first["current_revision_id"],
                chapter=first["chapter"],
                conflicts=conflicts,
            )

        # Resolve shared batch metadata once.
        tokenizer_context = project_tokenizer_context(conn)
        profiles_by_chapter = get_project_writing_profiles_for_chapters(conn, target_chapters)

        # Stage per-chapter revision metadata before writing L0 files.
        staged: list[
            tuple[BatchDraftItem, str, int, str, str, str | None, str | None, dict[str, Any], int]
        ] = []
        resolved_l0_dir = l0_dir.resolve()
        for item in items:
            latest_info = latest_by_chapter.get(item.chapter)
            latest_id = latest_info[0] if latest_info is not None else None
            revision_round = (latest_info[1] + 1) if latest_info is not None else 0
            old_fts_indexed_at = latest_info[2] if latest_info is not None else None

            draft_id = new_id("draft")
            filename = f"ch{item.chapter:04d}_r{revision_round:02d}_{draft_id[-8:]}.txt"
            relative_path = f"l0/{filename}"
            profile = profiles_by_chapter[item.chapter]
            word_count = _content_units(item.text, profile["content_language"])

            staged_paths.append(resolved_l0_dir / filename)
            staged.append(
                (
                    item,
                    draft_id,
                    revision_round,
                    filename,
                    relative_path,
                    latest_id,
                    old_fts_indexed_at,
                    profile,
                    word_count,
                )
            )

        # Stage and write L0 files in parallel with bounded concurrency.
        sha256_by_chapter: dict[int, str] = {}
        workers = max(1, min(max_l0_workers, len(staged)))
        if workers == 1:
            for s in staged:
                final_path, sha256 = atomic_write_l0(l0_dir, s[3], s[0].text)
                written_paths.append(final_path)
                sha256_by_chapter[s[0].chapter] = sha256
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    (s[0].chapter, pool.submit(atomic_write_l0, l0_dir, s[3], s[0].text))
                    for s in staged
                ]
                first_exc: BaseException | None = None
                for ch, fut in futures:
                    try:
                        final_path, sha256 = fut.result()
                        written_paths.append(final_path)
                        sha256_by_chapter[ch] = sha256
                    except BaseException as exc:
                        if first_exc is None:
                            first_exc = exc
                if first_exc is not None:
                    raise first_exc

        # Execute all DB updates inside the single transaction.
        any_prior_revision = False
        fts_items: list[BatchDraftFtsItem] = []
        results: list[BatchDraftResult] = []
        for (
            item,
            draft_id,
            revision_round,
            _filename,
            relative_path,
            latest_id,
            old_fts_indexed_at,
            profile,
            word_count,
        ) in staged:
            had_prior = latest_id is not None
            any_prior_revision = any_prior_revision or had_prior
            _apply_single_chapter_draft_updates(
                conn,
                draft_id=draft_id,
                chapter=item.chapter,
                revision_round=revision_round,
                relative_path=relative_path,
                sha256=sha256_by_chapter[item.chapter],
                word_count=word_count,
                profile=profile,
                had_prior_revision=had_prior,
                invalidate_global_synopsis=False,
                supersede_alignment=supersede_alignment,
            )
            fts_items.append(
                BatchDraftFtsItem(
                    draft_id=draft_id,
                    chapter=item.chapter,
                    new_text=item.text,
                    old_draft_id=latest_id,
                    old_text=item.old_text,
                    old_fts_indexed_at=old_fts_indexed_at,
                )
            )
            results.append(
                BatchDraftResult(
                    chapter=item.chapter,
                    draft_id=draft_id,
                    revision_round=revision_round,
                    file_path=relative_path,
                )
            )

        if any_prior_revision:
            try:
                conn.execute("DELETE FROM meta_kv WHERE key='global_synopsis'")
            except sqlite3.Error:
                pass

        update_drafts_fts_batch(conn, fts_items, tokenizer_context=tokenizer_context)
        conn.commit()
        return results
    except DraftRevisionConflict:
        try:
            if conn.in_transaction:
                conn.rollback()
        except Exception:
            pass
        raise
    except Exception:
        try:
            if conn.in_transaction:
                conn.rollback()
        except Exception:
            pass
        for path in dict.fromkeys((*written_paths, *staged_paths)):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
