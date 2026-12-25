# control_plane

## Overview

The chapter-generation control plane. `Orchestrator.generate_chapter` runs one synchronous, SQLite-backed pipeline per chapter (recall, plan, draft, check, revise, persist draft, settle, complete). `batch.py` drives multi-chapter windows or sequential chapters on top of it. `budget.py` meters tokens and USD per orchestrator and trips a circuit breaker. `skill_base.py`, `skill_contract.py` and `skill_registry.py` define the plug-in surface the orchestrator uses to call LLM-backed skills. All model access goes through the gateway in `./llm`.

This directory does not contain the durable agent state machine or its `agent_checkpoints` persistence; those live in `novelforge/app/agent_runtime.py`. Crash recovery for this directory comes from the startup sweeps in `novelforge/db/l0.py`, not from resuming a half-finished chapter: a crashed chapter is re-run from scratch with a new `run_id`.

## Interface

Subdirectory: [llm](./llm/README.md) - provider protocol, concrete providers, `LLMGateway`, factory and runtime wiring.

`orchestrator.py`

- `Orchestrator(gateway, registry=None, cfg=None)` with read-only properties `gateway`, `registry`, `config`.
- `Orchestrator.generate_chapter(chapter, conn, *, chapter_goal="", entity_ids=None, keyword_query=None, interaction_mode=None, progress_cb=None, predrafted_text=None, predrafted_beats=None, batch_id=None) -> ChapterOutcome`
- `ChapterOutcome` dataclass: `chapter`, `ok`, `run_id`, `draft_text`, `fact_ids_committed`, `candidates_queued`, `issues`, `gate`, `error`, `usage_tokens`, `usage_usd`, `cache_read_tokens`, `quality_score`, `quality_dimensions`, `state_degraded`, `alignment_report`, `recommended_plan_action`; `summary()`.
- `DraftRevisionConflict(expected_id, current_id)`: raised on a compare-and-swap miss when persisting a draft.
- `validate_final_candidate(skill_ctx, draft_text, *, plan_context=None, proposals=None, registry=None, score_quality=True, judge_tier="mid") -> dict`: runs on a copied workspace.
- `gather_recall_pack(...)`, `compose_stable_context(writing_profile, recall_pack)`: used by `batch.py`.

`batch.py`

- `run_batch(conn, *, start_chapter, count, make_orchestrator, chapter_goals=None, origin="api", progress_cb=None, cancel_cb=None, interaction_mode=None, chapter_cb=None, batch_size=None) -> BatchOutcome`
- `BatchOutcome` (`batch_id`, `mode` `batch|sequential`, `requested`, `accepted`, `rejected`, `outcomes`, `discarded`, `regenerations`, `status` `completed|partial|failed|canceled`, `error`, `error_kind`, usage and capacity fields; `next_chapter`, `to_summary()`), `chapter_summary(outcome, *, batch_id=None)`, `batch_capacity(gateway, cfg, profile)`, `batch_threshold(cfg)`.
- Progress events: `batch_start`, `batch_draft`, `stage`, `chapter_done`, `batch_discarded`, `batch_regenerate`, `batch_done`.

`budget.py`

- `BudgetLedger(max_tokens=200_000, max_usd=2.0, max_revise_rounds=3)`: `charge(usage)`, `charge_revise_round()`, `tokens_spent`, `usd_spent`, `revise_rounds`, `cache_read_tokens`, `remaining_tokens()`.
- `CircuitBreaker(ledger).guard(tokens_in, tokens_out_est, model)`; `CircuitTripped(reason, spent, cap)` with reason `tokens`, `usd` or `revise_rounds`.

Skills

- `skill_base.py`: `SkillContext` (project, chapter, mode `human_gate|auto_promote|hybrid`, `budget`, `llm`, `conn`, shared `workspace` dict, `extra`), `SkillResult`, `DoDOutcome`, and the `Skill` protocol (`contract: SkillContract`, `run(ctx) -> SkillResult`).
- `skill_contract.py`: `SkillTrigger`, `IOSpec`, `DoDCheck`, `SkillContract` (pure metadata, including `model_tier`).
- `skill_registry.py`: `SkillRegistry` (`register`, `get`, `invoke`, `names`) and `get_registry()` returning the module-level default instance.

Skill names the orchestrator invokes (registered elsewhere): `planner`, `chapter_draft`, `chapter_batch_draft`, `cold_extract`, `continuity_check`, `craft_check`.

## Invariants

- `generate_chapter` stage order: begin `pipeline_run` (`running`), recall and pacing, plan, draft (1 to 3 parallel candidates), AI-tone repair, continuity/craft/plan-alignment check, bounded revise loop, optional quality/polish pass, persist draft, settle, complete. It does not raise for ordinary failures; any exception rolls back the connection, marks the run `crashed` (with `detail_json.failure_reason`) and returns `ok=False` carrying the usage consumed.
- The draft is committed before settlement. Settlement failures (including `CircuitTripped` during settle) only set `state_degraded` and are recorded in `detail_json`; the chapter still returns `ok=True`.
- `_persist_draft` runs in `BEGIN IMMEDIATE`: compare-and-swap on `expected_base_revision_id`, next `revision_round`, atomic L0 file write, then `draft_index` and FTS rows. On failure it rolls back and removes the new L0 file. A new revision supersedes the chapter's `l1_atoms`, clears its `l2_scenes`, `scene_vec` and `chapter_summaries` rows, and advances `chapter_cards`/`chapter_plan_versions` status. The volume `rolling_summary` and `meta_kv.global_synopsis` are invalidated only when the chapter already had an earlier revision (a re-draft); the first persist of a new chapter keeps them, since they summarise earlier chapters. `_settle_chapter` passes `redraft=True` to `_persist_chapter_summary` when the saved draft has `revision_round > 0`, which rebuilds the volume summary (and the global synopsis when the same trigger as the normal path holds: the later of this chapter and the latest summarised chapter is at least 10, or a volume ending at or before it exists) in the same settle; a missing summary alone never triggers a rebuild.
- `_proposals_to_candidates(proposals, chapter, conn, *, source_draft_id=None, draft_text="")` writes `fact_candidates.evidence_refs` as a JSON array `[{"chapter", "quote"}]` when the final text supports the proposal: a quote the proposal carries that appears verbatim, else its object/value/statement found verbatim or in one sentence with at least 80% term coverage. Without such a quote `evidence_refs` stays NULL, so `auto_promote` routes it to review. Settlement, L3 staging and the manual replacement API pass the chapter text. Candidate entity resolution matches id, canonical name, then alias.
- `pipeline_run` bookkeeping never aborts a chapter (exceptions are swallowed). Statuses written here are only `running`, `completed`, `crashed`.
- Parallel draft candidates share one lock-protected `BudgetLedger` and must not use the SQLite connection concurrently. `CircuitTripped` in any candidate aborts the chapter.
- Revise iterations are bounded by `cfg.max_revise_loops` (+1 at volume midpoint, progress 0.4-0.6, when `midpoint_boost`) and each calls `charge_revise_round()`. Because `CircuitBreaker.guard` trips on every later call once `revise_rounds >= max_revise_rounds`, the loop is clamped so a chapter never charges more than `max_revise_rounds - 1` rounds (default ledger: 2, so the midpoint +1 has no effect unless the ledger cap is raised). A polish pass also charges a round and is skipped when no round is left. A clamped loop keeps the current draft with its remaining blocks; `detail_json` then records `revise_stopped_early` (`reason` `revise_rounds_cap` or `full_rewrite_skipped`) and, for polish, `polish_skipped`. `CircuitTripped` for tokens/USD is not caught here and still aborts the chapter.
- The revise/polish full-rewrite fallback (used when anchored patches do not apply, or directly for `structural` revise issues) sends the whole draft and replaces the whole chapter. The call uses `max_tokens=8192`; the estimate (about 1.25 tokens per Chinese character, 0.35 per English character) only decides whether the chapter fits. A draft whose estimate exceeds the cap (roughly 6500 Chinese characters or 23000 English characters) is not rewritten, and neither is a truncated (`stop_reason` `"max_tokens"`, or `"length"` as passed through by the OpenAI-compatible `deepseek`/`openai_compat` providers) or empty reply: the current draft is kept and `detail_json.full_rewrite_skipped` records it. A prefix rewrite never replaces the chapter.
- Revise/polish inputs: the soft continuity check, anchored patches (`generate_patches(..., contract_context, english)`) and the full-rewrite revise/polish calls receive the chapter contract block (`chapter_contract_context`, else `future_guardrails`) right after the stable prefix; the soft check also gets `## 世界状态（当前）` / `## Current world state` with `dynamic_context`. The stable prefix and `CacheHint(user_prefix_chars=len(stable))` are unchanged. Full-rewrite replies go through `clean_rewrite_output` (from `skills.chapter_draft_skill`): a ```` ```draft ```` block anywhere in the reply is taken as the text; otherwise the leading fence line and trailing lone fence are stripped, and when the reply starts with a fence it is cut at the first lone fence line (dropping trailing commentary); Chinese replies also lose a leading `第N章 标题` line. A preamble before a reply that has no ```` ```draft ```` block is not removed. English projects pass `english=True` so issue lists and patch prompts use English labels.
- `_infer_entity_ids(conn, chapter, limit, chapter_goal)` (used by `gather_recall_pack` with `cfg.recall.max_entities`) picks entities whose name or alias appears in `chapter_goal` (substring match; pure-ASCII names use word boundaries), then entities with power logs (most recent change first), then the remaining entities in insertion order up to `limit`, and returns the set in insertion order (so the stable prefix stays identical across chapters while the set does).
- `_SUMMARY_SYSTEM` (Chinese) asks for an objective continuity summary of at most 250 characters: ordered key events, character state and relationship changes (including new characters' names and roles), and the closing scene (place, time, who is present, what is happening). The English prompt is unchanged.
- Whole-chapter model inputs use `text_metrics.chapter_window` (24000 characters for en, 12000 for zh; longer chapters keep head and tail): anchored-patch generation in polish/revise and `_persist_chapter_summary`. The chapter summary therefore covers the final scene and hook that the next chapter's context depends on.
- AI-tone repair (`_ai_tone_pass`, step 3b, with `cfg.ai_tone.enabled` and `cfg.ai_tone.repair`) runs after drafting/selection and before final-proposal extraction, so extraction and checks see the repaired text and nothing is re-checked. It calls `craft.ai_tone.repair_ai_tone` with the MID tier, the stable prefix, the contract block, the profile whitelist and `cfg.ai_tone.max_findings`. It makes at most one patch call per chapter, only when a rule is out of band, and charges no revise round. Any exception keeps the draft. `workspace['ai_tone']` records the outcome, `patch_stats['ai_tone']` the patch counts, and a non-`clean` outcome emits progress stage `ai_tone`. Candidate selection passes `ai_tone=cfg.ai_tone.enabled` to `select_best`.
- The polish, revise, volume-rollup and global-synopsis system prompts are module globals (`_POLISH_SYSTEM`, `_REVISE_SYSTEM`, `_VOLUME_ROLLUP_SYSTEM`, `_GLOBAL_SYNOPSIS_SYSTEM`, each with an `_EN` variant, alongside `_SUMMARY_SYSTEM`) read at call time, so tests or callers can override them with `setattr`.
- Every chapter, and every batch window, gets a fresh orchestrator from `make_orchestrator(...)` and therefore a fresh gateway and ledger; the window draft call uses `budget_scale=len(window)`.
- Batch commits are strictly in order. Only the leading contiguous run of parsed chapters is usable; the first gap is `rejected` and later ones `discarded` (`after_rejected:N`). Unaccepted batch text lives only in `draft_batch_chapters` and never enters `draft_index`, so `next_chapter` and autopilot resume stay correct. Consecutive no-progress regenerations are capped by `cfg.batch.max_regenerations` (`error_kind="regenerations"`). Windows are cut where the writing profile `cache_key` changes.
- If a chapter reports failure after its draft was already persisted, the batch forces `ok=True` with `state_degraded=True` and does not regenerate it.
- `batch_capacity` returns 1 when batching is disabled, capabilities are unknown, or the strong model lacks `long_output` while `require_long_output` is set; otherwise `min(cfg.batch.max_chapters, max_tokens_out // per_chapter_output_tokens)`.
- `SkillRegistry.invoke` on an unknown name returns `SkillResult(ok=False, error=...)` instead of raising; re-registering a name overwrites. Contract IO, DoD and `timeout_seconds` are not enforced by the registry.
- `BudgetLedger` cost uses `_PRICING` (USD per 1M tokens); unknown models default to `(3.0, 15.0)` and an `@effort` suffix on the model name is ignored.

## Side Effects

- SQLite writes (orchestrator): `pipeline_run`, `draft_index`, `fact_candidates`, `chapter_cards`, `chapter_plan_versions`, `l1_atoms`, `l2_scenes`, `scene_vec`, `chapter_summaries`, `volumes`, `meta_kv`, `foreshadow`, and the `drafts_fts` index. Delegated settle steps also write plan alignment/actuals, canon facts and pacing state. Batch: `draft_batches`, `draft_batch_chapters`, `pipeline_run` token/USD columns. Batch bookkeeping errors are logged and rolled back rather than raised.
- Files: writes `<db dir>/l0/ch{chapter:04d}_r{revision:02d}_{draft_id[-8:]}.txt` via `db.l0.atomic_write_l0`.
- LLM calls: only through `LLMGateway` (skills, polish, revise, summaries, judge/scoring, optional dedup arbiter, L2/L3 memory aggregation, foreshadow settlement), gated by `cfg` flags.
- Threads: a `ThreadPoolExecutor` named `cand` for multi-candidate drafting; `BudgetLedger` uses a `threading.Lock`. `batch.py` starts no threads.
- Callbacks (`progress_cb`, `cancel_cb`, `chapter_cb`) run synchronously on the calling thread.
- No environment variables are read here; behavior comes from `NovelForgeConfig`. `batch.py` logs through `logging.getLogger(__name__)`.
- The module-level default registry returned by `get_registry()` is shared process state.

## Verification

- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_v22_f6_batch.py tests/test_runtime_gateway.py tests/test_revise_safety.py`
