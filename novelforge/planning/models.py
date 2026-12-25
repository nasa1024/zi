"""Typed contracts used by planning generators and the Agent decision graph."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .contract_fields import (
    Polarity,
    PromiseActionKind,
    TurningPoint,
    normalize_polarity,
    normalize_promise_actions,
    normalize_turning_point,
    normalize_witnesses,
)

OpeningHookType = Literal[
    "suspense",
    "conflict",
    "dialogue",
    "action",
    "anomaly",
    "crisis",
    "flashback",
    "other",
]
EndingHookType = Literal[
    "cliffhanger",
    "reversal",
    "reveal",
    "new_threat",
    "mystery",
    "promise",
    "arrival",
    "decision",
    "countdown",
    "loss",
    "power_tease",
    "relationship",
    "humiliation",
    "other",
]
PlanAction = Literal["keep", "patch", "replan", "pause"]
DivergenceLevel = Literal["normal", "minor", "major", "severe"]


class MilestoneDraft(BaseModel):
    title: str
    summary: str
    due_start_chapter: int | None = None
    due_end_chapter: int | None = None
    not_before_chapter: int | None = None
    target_state: dict[str, Any] = Field(default_factory=dict)


class StoryArcDraft(BaseModel):
    arc_type: Literal["main", "character", "mystery", "romance", "foreshadow", "world", "other"] = (
        "main"
    )
    title: str
    summary: str
    objective: str | None = None
    start_chapter: int = 1
    end_chapter: int | None = None
    priority: int = Field(default=3, ge=1, le=5)
    constraints: dict[str, Any] = Field(default_factory=dict)
    milestones: list[MilestoneDraft] = Field(default_factory=list)


class StoryPlanPayload(BaseModel):
    title: str
    premise: str | None = None
    ending_direction: str | None = None
    phase_summary: str | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    arcs: list[StoryArcDraft] = Field(default_factory=list)


class VolumePlanPayload(BaseModel):
    title: str
    synopsis: str
    objective: str | None = None
    key_results: list[str] = Field(default_factory=list)
    start_chapter: int
    end_chapter: int


class BeatDraft(BaseModel):
    seq: int
    # v22: aftermath = 高潮后的平复/余韵（猫腻"小高潮、平复期和余韵"）
    beat_type: Literal[
        "setup",
        "turn",
        "payoff_beat",
        "tension_point",
        "aftermath",
        "hook",
    ]
    summary: str
    value_axis: str | None = None
    arc_id: str | None = None
    constraint_level: Literal["soft", "hard"] = "soft"
    # v22: 必须对本 beat 作出可见反应的非主角角色（爽点三段式：动作→反应→收获展示）
    witnesses: list[str] = Field(default_factory=list)

    @field_validator("witnesses", mode="before")
    @classmethod
    def _coerce_witnesses(cls, value):
        return normalize_witnesses(value)


class PromiseAction(BaseModel):
    """v22: the chapter's planned operation on one reader promise (foreshadow row)."""

    promise_id: str | None = None
    label: str | None = None
    action: PromiseActionKind
    note: str | None = None

    @model_validator(mode="after")
    def require_reference(self):
        if not self.promise_id and not self.label:
            raise ValueError("promise action requires promise_id or label")
        return self


class ChapterPlanDraft(BaseModel):
    chapter: int
    title: str | None = None
    goal: str
    arc_targets: list[str] = Field(default_factory=list)
    volume_kr_targets: list[str] = Field(default_factory=list)
    milestone_targets: list[str] = Field(default_factory=list)
    must_advance: list[str] = Field(default_factory=list)
    must_resolve: list[str] = Field(default_factory=list)
    must_include_entities: list[str] = Field(default_factory=list)
    must_not_reveal: list[str] = Field(default_factory=list)
    must_not_resolve: list[str] = Field(default_factory=list)
    forbidden_state_changes: list[str] = Field(default_factory=list)
    target_state: dict[str, Any] = Field(default_factory=dict)
    success_criteria: list[str] = Field(default_factory=list)
    hook_text: str | None = None
    target_emotion: str | None = None
    opening_hook_type: OpeningHookType | None = None
    hook_type: EndingHookType | None = None
    expectation_score: int | None = Field(default=None, ge=1, le=5)
    beats: list[BeatDraft] = Field(default_factory=list)
    # v22: Story Grid 式"每章必须转"——转向（+ 趋近目标 / - 远离目标 / ± 得失参半）与转折类型
    polarity: Polarity | None = None
    turning_point: TurningPoint | None = None
    # v22: 读者承诺账本——本章对伏笔/承诺的计划操作（plant/remind/advance/payoff）
    promise_actions: list[PromiseAction] = Field(default_factory=list)

    @field_validator("polarity", mode="before")
    @classmethod
    def _coerce_polarity(cls, value):
        return normalize_polarity(value)

    @field_validator("turning_point", mode="before")
    @classmethod
    def _coerce_turning_point(cls, value):
        return normalize_turning_point(value)

    @field_validator("promise_actions", mode="before")
    @classmethod
    def _coerce_promise_actions(cls, value):
        return normalize_promise_actions(value)

    @model_validator(mode="after")
    def validate_target_state(self):
        if self.target_state and not self.success_criteria:
            raise ValueError("target_state requires at least one success criterion")
        return self


class ChapterRoutePayload(BaseModel):
    route_title: str
    route_summary: str
    chapters: list[ChapterPlanDraft]

    @model_validator(mode="after")
    def validate_route(self):
        if not self.chapters:
            raise ValueError("route must contain chapters")

        numbers = [item.chapter for item in self.chapters]
        if len(numbers) != len(set(numbers)):
            raise ValueError("duplicate chapters")
        if numbers != list(range(numbers[0], numbers[0] + len(numbers))):
            raise ValueError("chapters must be consecutive and ordered")

        for chapter in self.chapters:
            if not chapter.beats:
                raise ValueError(f"chapter {chapter.chapter} must contain beats")
            if chapter.beats[-1].beat_type != "hook":
                raise ValueError(f"chapter {chapter.chapter} last beat must be hook")
            if not any(beat.constraint_level == "hard" for beat in chapter.beats):
                raise ValueError(f"chapter {chapter.chapter} must contain a hard beat")
        return self


class EvidenceSpan(BaseModel):
    """Character offsets and the supporting verbatim excerpt in the final draft."""

    start_char: int = Field(ge=0)
    end_char: int = Field(ge=0)
    text: str
    label: str | None = None

    @model_validator(mode="after")
    def validate_offsets(self):
        if self.end_char < self.start_char:
            raise ValueError("end_char must be greater than or equal to start_char")
        return self


class ActualEvent(BaseModel):
    summary: str
    event_type: str = "other"
    involved_entities: list[str] = Field(default_factory=list)
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class StateChange(BaseModel):
    subject: str
    field: str
    before: Any = None
    after: Any = None
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class BeatEvidence(BaseModel):
    beat_seq: int = Field(ge=1)
    completed: bool
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class ArcProgress(BaseModel):
    arc_id: str
    summary: str
    progress_score: float = Field(ge=0.0, le=1.0)
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class RevealEvidence(BaseModel):
    information: str
    forbidden: bool = False
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class ReactionEvidence(BaseModel):
    """v22: a non-protagonist's visible reaction to an action/payoff in the draft."""

    reactor: str
    target: str | None = None
    reaction: str = ""
    attitude_shift: str | None = None
    beat_seq: int | None = Field(default=None, ge=1)
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class ChapterActuals(BaseModel):
    chapter: int = Field(ge=1)
    draft_id: str | None = None
    events: list[ActualEvent] = Field(default_factory=list)
    state_changes: list[StateChange] = Field(default_factory=list)
    completed_beats: list[BeatEvidence] = Field(default_factory=list)
    arc_progress: list[ArcProgress] = Field(default_factory=list)
    revealed_information: list[RevealEvidence] = Field(default_factory=list)
    unresolved_promises: list[str] = Field(default_factory=list)
    involved_entities: list[str] = Field(default_factory=list)
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    extractor_version: str | None = None
    # v22: 实际转向/转折（由 enrich_actuals 扩展回填）与非主角反应证据
    polarity: Polarity | None = None
    turning_point: TurningPoint | None = None
    reactions: list[ReactionEvidence] = Field(default_factory=list)

    @field_validator("polarity", mode="before")
    @classmethod
    def _coerce_polarity(cls, value):
        return normalize_polarity(value)

    @field_validator("turning_point", mode="before")
    @classmethod
    def _coerce_turning_point(cls, value):
        return normalize_turning_point(value)


class AlignmentFinding(BaseModel):
    category: Literal["goal", "beat", "arc", "volume", "reveal"]
    target: str
    matched: bool
    score: float = Field(ge=0.0, le=1.0)
    explanation: str = ""
    evidence_spans: list[EvidenceSpan] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class PlanAlignmentReport(BaseModel):
    chapter: int = Field(ge=1)
    plan_version_id: str | None = None
    actuals_id: str | None = None
    goal_score: float = Field(ge=0.0, le=1.0)
    beat_score: float = Field(ge=0.0, le=1.0)
    arc_score: float = Field(ge=0.0, le=1.0)
    volume_score: float = Field(ge=0.0, le=1.0)
    reveal_score: float = Field(ge=0.0, le=1.0)
    divergence_score: float = Field(ge=0.0, le=1.0)
    divergence_level: DivergenceLevel
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    decision: PlanAction | None = None
    findings: list[AlignmentFinding] = Field(default_factory=list)
    detail: dict[str, Any] = Field(default_factory=dict)
    evaluator_version: str | None = None


class DecisionOptionDraft(BaseModel):
    title: str
    summary: str
    payload: dict[str, Any]
    rationale: str | None = None
    impact: dict[str, Any] = Field(default_factory=dict)
    score: float | None = None


class DecisionRecommendation(BaseModel):
    """Structured result returned by the optional AI option judge."""

    option_index: int = Field(ge=0)
    reason: str


class DecisionEnvelope(BaseModel):
    decision_id: str
    stage: str
    scope_type: str
    scope_id: str | None = None
    question: str
    status: str
    recommended_option_id: str | None = None
    selected_option_id: str | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    options: list[dict[str, Any]] = Field(default_factory=list)
