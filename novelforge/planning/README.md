# novelforge/planning

## Overview
`planning` stores and evaluates author-only future intent: story plans, volume plans, chapter contracts and routes, plus the comparison of a finished chapter against its plan. Planning data is kept separate from canon: `memory.recall` is the as-of history view, while `gather_plan_context(N)` is intent for chapter N.

Flow: the generation layer proposes decision options (LLM with deterministic fallbacks); `repository` persists decisions and projects the selected option into `chapter_cards`, `beats` and append-only `chapter_plan_versions`; `PlanningService` wraps generation and application in one transaction boundary (shared by the legacy volume endpoint and the choice-driven agent); after drafting, `actuals` extracts what happened, `scoring` compares it with the plan, and `alignment` persists results and reconciles milestones. `replanner` builds the inputs for replanning a future window.

`__init__.py` re-exports `PlanContext`, `gather_plan_context`, `recommend_decision_option`, `apply_chapter_route`, `apply_story_plan`, `apply_volume_plan`, `create_decision`, `load_decision`, `resolve_decision`, `story_map`. It imports `context`, `generation` and `repository` eagerly. Other callers import by submodule path (`novelforge.planning.service`, `.models`, `.alignment`, ...).

## Interface

### `contract_fields.py` (leaf, stdlib only)
`Polarity`, `TurningPoint`, `PromiseActionKind` types; `POLARITY_VALUES`, `TURNING_POINT_VALUES`, `PROMISE_ACTION_VALUES`, `BEAT_TYPES`; `normalize_polarity`, `normalize_turning_point`, `normalize_promise_action_kind`, `normalize_promise_actions`, `normalize_witnesses(raw, *, limit=8)`.

### `models.py` (pydantic contracts)
- Aliases: `OpeningHookType`, `EndingHookType`, `PlanAction` (`keep|patch|replan|pause`), `DivergenceLevel` (`normal|minor|major|severe`).
- Plan side: `MilestoneDraft`, `StoryArcDraft`, `StoryPlanPayload`, `VolumePlanPayload`, `BeatDraft`, `PromiseAction`, `ChapterPlanDraft`, `ChapterRoutePayload`.
- Actuals side: `EvidenceSpan`, `ActualEvent`, `StateChange`, `BeatEvidence`, `ArcProgress`, `RevealEvidence`, `ReactionEvidence`, `ChapterActuals`.
- Alignment and decisions: `AlignmentFinding`, `PlanAlignmentReport`, `DecisionOptionDraft`, `DecisionRecommendation`, `DecisionEnvelope`.

### `context.py`
`PlanContext` (fields `target_chapter`, `story_plan`, `current_volume`, `current_contract`, `lookahead`, `active_arcs`, `due_milestones`, `forbidden_reveals`; `has_locked_contract`, `selected_beats`, `to_dict()`, `render_for_planner(language)`, `render_contract_for_draft(language)`, `render_guardrails_for_draft(language)`) and `gather_plan_context(conn, chapter, *, lookahead_chapters=5)`.

`PlanContext.render_contract_for_draft` renders the chapter's `hook_text` as an ending beat to land in the chapter's own POV, tense and voice (not a sentence to paste verbatim), in both languages. `PlanContext.pov` (not exported by `to_dict()`) is filled in `gather_plan_context` from `get_project_writing_profile(conn, chapter=chapter)` (any error means no note); for `first_person` the ending-beat line gets a note that the POV character narrates in first person.

### `generation.py`
`generate_story_options`, `generate_volume_options`, `generate_chapter_route_options(conn, *, project_id, db_path, start_chapter, horizon=5, plan_context=None, history_context=None, hints=None)`, each returning `(list[DecisionOptionDraft], meta)`; `recommend_decision_option(decision, *, project_id, db_path, state_context=None, judge_both_orders=True) -> (option_id, meta)`.

### `repository.py`
`DecisionConflictError`, `AppliedPlanWindow(planned, skipped, version_ids)`, `create_decision`, `patch_decision_context`, `load_decision`, `resolve_decision(conn, decision_id, option_id, *, auto=False, commit=True)`, `supersede_decision`, `selected_option`, `apply_story_plan`, `apply_volume_plan`, `apply_plan_window(conn, chapters, *, decision_id, lock, replace_policy='preserve_locked', ...)`, `apply_chapter_route` (compat wrapper over `PlanningService.apply_decision`), `story_map`.

### `service.py`
`GeneratedPlanWindow` and `PlanningService(*, db_path=None, route_generator=None)` with `generate_window`, `apply_window`, `apply_decision`, `create_compatibility_decision`, `create_pending_decision`. `_planning_entity_ids` is imported privately by `novelforge/app/api/orchestrator.py`.

### Plan-versus-actual evaluation
- `actuals.py`: `ActualsExtraction` (frozen), `EXTRACTOR_VERSION='deterministic-v1'`, `text_match_score`, `find_evidence_span` (also used by `craft.payoff_reactions` and `craft.polarity`), `extract_chapter_actuals`, `persist_chapter_actuals`.
- `scoring.py`: `EVALUATOR_VERSION='weighted-evidence-v1'`, `evaluate_candidate_against_plan`, `divergence_level`, `recommend_plan_action`, `score_plan_alignment`, `persist_alignment_report`.
- `alignment.py`: `AlignmentEvaluation` (frozen), `check_plan_alignment`, `evaluate_and_persist_alignment`, `reconcile_plan`.
- `replanner.py`: `build_replan_context(conn, *, source_chapter, horizon, reason)`, `render_replan_hints(context)`.

## Invariants
- Planning is never projected into canon. Dependency direction: `contract_fields` imports nothing in-package; `models` imports only `contract_fields` and `craft.hooks`; `repository` reaches `service` only through a lazy import in `apply_chapter_route` to avoid a cycle. `generation` reaches `craft.reference_blueprint` lazily and swallows every error from it, so bad blueprint data cannot fail planning.
- Contract normalisers never raise; unknown input becomes `None` or `[]`. Witnesses default to a cap of 8.
- `resolve_decision` is idempotent and race-safe: the UPDATE is conditional on `status='awaiting_choice'` with a rowcount check. Re-selecting the same option returns the decision; a different option raises `DecisionConflictError`; unknown ids raise `KeyError`. `create_decision` reuses an existing awaiting decision for the same `(session_id, stage, scope_type)`.
- `apply_story_plan` and `apply_volume_plan` are idempotent per `source_decision_id`; applying a story plan supersedes the previous active plan with `version = MAX + 1`.
- `apply_plan_window` never commits and is append-only: each chapter gets a new `chapter_plan_versions` row (older rows become `superseded`), while `chapter_cards` and `beats` are the current projection. Chapters are skipped, not overwritten, when already drafted (`draft_index`), when `chapter_cards.status != 'planned'`, or when locked under `preserve_locked`/`unlocked_only`. Only beats with `status='planned'` are deleted on re-projection.
- `PlanningService.apply_window` validates the whole window before writing, then runs `BEGIN IMMEDIATE` and commits when no transaction is open, or uses a uniquely named SAVEPOINT inside the caller's transaction; any exception rolls back. `generate_window` requires `start_chapter >= 1`, clamps `horizon` (to `DEFAULT_PLANNING_HORIZON`, or `max_planning_horizon(config)` for sources `volume_api` and `agent`), and does not mutate planning tables.
- Generation degrades instead of failing: no gateway, invalid output, a language mismatch or any exception yields `(None, {'degraded': True, 'reason': ...})` and deterministic fallbacks. With `NOVELFORGE_PROVIDER=fake` the decision judge uses the deterministic recommendation. With `judge_both_orders=True` a choice is accepted only if both orders agree; otherwise the fallback is used and `judge_disagreement` is recorded. A decision with no options raises `ValueError`.
- Extraction is deterministic. Rows carry `extractor_version`/`evaluator_version`; only one current row per chapter exists, older ones become `superseded`. Persisters use a named SAVEPOINT, never commit, return `None` when the parent id is missing, and tolerate old databases lacking the tables (`no such table`).
- Alignment weights sum to 1.0: goal 0.30, beat 0.25, volume 0.15, arc 0.15, reveal 0.15. `divergence_level` cuts at 0.15, 0.30 and 0.50. Guided mode: keep <= 0.15, patch <= 0.30, replan <= 0.50, else pause. Copilot/hybrid: keep < 0.15, patch <= 0.30, else replan. Autonomous/auto_promote: keep < 0.20, replan < 0.40, else pause. A hard forbidden reveal always yields `pause`. Hard blocks require exact evidence.
- `PlanContext.has_locked_contract` requires the locked flag and non-empty beats.
- `build_replan_context` lists `immutable_chapters`; the rendered hints forbid rewriting them or canon.

## Side Effects
- `repository.py` writes `decision_sets`, `decision_options`, `story_plans`, `story_arcs`, `arc_milestones`, `volumes`, `chapter_cards`, `chapter_plan_versions`, `chapter_plan_version_beats` and `beats`; it reads `draft_index` and `plan_alignment_reports`. It commits inside `create_decision`, `patch_decision_context`, `resolve_decision` (when `commit=True`), `supersede_decision`, `apply_story_plan` and `apply_volume_plan`; `apply_plan_window` does not commit.
- `actuals.persist_chapter_actuals` writes `chapter_actuals`; `scoring.persist_alignment_report` writes `plan_alignment_reports` (both savepoint, no commit). `actuals.extract_chapter_actuals` calls `craft.extensions.enrich_actuals`, which mutates the actuals in place.
- `alignment.reconcile_plan` updates `arc_milestones` (completed or deferred), inserts `plan_revisions`, and commits when `commit=True`; `evaluate_and_persist_alignment` never commits.
- `generation.py` calls the LLM through `build_project_gateway` (`ModelTier.MID` with max tier `STRONG` for options; a fast tier for the decision judge), reads `draft_index`, `volumes` and `NOVELFORGE_PROVIDER`.
- `service.py` inserts a `sessions` row in `create_pending_decision`, runs skills through `SkillRegistry`/`SkillContext` for volume windows, and reads `volumes`, `story_arcs`, `chapter_summaries`, `foreshadow`, `entities` and `facts`; it lazily uses `memory.recall` and `memory.embedding.build_embedder`.
- `context.py` and `replanner.py` are read-only (the latter also reads `facts` with `status='canon'`). `models.py` and `contract_fields.py` are pure.
- Importing the package eagerly loads `context`, `generation` and `repository`, and transitively `control_plane.llm`, `craft.hooks`, `craft.volume_kr`, `db.connection` and `writing_profiles`.

## Verification
- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_planning_v20.py tests/test_planning_service_api_v20.py tests/test_planning_alignment_closed_loop.py`
