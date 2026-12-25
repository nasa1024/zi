# novelforge/craft

## Overview
`craft` holds chapter-quality logic for the drafting pipeline: rule checks on a draft, candidate selection, revision patches, foreshadow and volume settlement, pacing/polarity tracking, and the reference-book blueprint. `__init__.py` is empty, so callers import submodules directly (for example `from novelforge.craft.quality_gate import evaluate_quality`).

Modules fall into four groups:

- **Pure rule modules (no IO):** `hooks`, `findings`, `quality_gate`, `language_quality`, `voice`, `ai_tone_zh`, `ai_tone_en` (+ data `_ai_tone_en_phrases`), `payoff_binding` (read-only SELECTs on `conn`).
- **AI tone (`ai_tone`):** shared types, dispatch and the one-round patch repair; the Chinese and English rules live in separate modules because the two languages have different AI habits. Third-party sources and licenses: [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- **Gateway (LLM) modules:** `candidate_judge`, `patch_revise`, `foreshadow_settle`, `volume_kr`.
- **Extension modules** loaded by `extensions.py` through `importlib`: `promise_ledger`, `deus_ex_machina`, `polarity`, `payoff_reactions`, `reference_blueprint`. Each may expose any of the four hooks below.
- **Support:** `pacing` (`PacingController`, owns the `pacing_cursor` row) and `style_anchor`.

Main callers outside this package: `novelforge/control_plane/orchestrator.py` and `novelforge/control_plane/batch.py` (draft briefs, settle steps, candidate judging, quality gate, patch revise, foreshadow settle, pacing), `novelforge/skills/craft_check_skill.py` and `continuity_check_skill.py` (checks, findings), `novelforge/app/autopilot_manager.py` (quality gate), `novelforge/app/api/craft.py` (promise ledger, pacing), `novelforge/planning/` (`hooks`, `volume_kr.normalize_key_results`, `extensions.enrich_actuals`, lazy `reference_blueprint`) and `novelforge/coldstart/reference_analysis.py` (`reference_blueprint` storage, `hooks.hook_menu`).

## Interface

### Extension registry (`extensions.py`)
- `EXTENSION_MODULES = ("promise_ledger", "deus_ex_machina", "polarity", "payoff_reactions", "reference_blueprint")`.
- `run_craft_checks(ctx) -> list[dict]`, `build_draft_briefs(conn, chapter, workspace, *, language, cfg) -> str`, `enrich_actuals(actuals, draft_text, plan_context) -> None`, `settle_steps() -> list[tuple[str, Callable]]`, `normalize_issue(raw, *, module) -> dict | None`.
- Hook protocol an extension module may implement: `craft_checks(ctx) -> list[dict]`, `draft_brief(conn, chapter, workspace, *, language, cfg) -> str`, `enrich_actuals(actuals, draft_text, plan_context) -> None`, `settle(conn, chapter, workspace, *, gateway, cfg) -> dict`.

### Checks and gates
- `quality_gate`: `QualityVerdict` (frozen), `gate_mode`, `dimension_thresholds`, `evaluate_quality(score, dimensions, qcfg)`, `verdict_detail`, `is_improvement`; modes `dimensions`, `total`, `total_fallback`, `unscored`.
- `language_quality`: `WordLimits` (frozen), `english_word_limits(profile)`, `check_english_quality(text, profile) -> list[dict]`, `profile_adherence_score(findings)`.
- `voice`: `VoiceIssue`, `check_voice_distinctness(draft_text, entities, *, language=None)`.
- `payoff_binding`: `PayoffIssue`, `check_payoff_binding(beats, proposals, chapter, conn, *, language=None)`.
- `findings`: `normalize_findings(raw, draft_text, source)`, `findings_to_issues_str(findings, english=False)`.
- `ai_tone`: `ToneHit`, `ToneReport` (frozen; `out_of_band`), `scan_ai_tone(text, language, *, whitelist=())`, `profile_whitelist(profile)` (`quality_rules.ai_tone_whitelist`), `ai_tone_findings(report, *, limit=6)` (check `ai_tone`, category = rule id, severity `warn`), `repair_accepted(before, after, old_text, new_text)`, `repair_ai_tone(gateway, tier, draft_text, language, *, stable_context='', contract_context='', writing_profile=None, whitelist=(), max_findings=6) -> (text, info)`.
- `ai_tone_zh.scan(text, *, whitelist=())` / `ai_tone_en.scan(text, *, whitelist=())` -> `ToneReport`; rule ids are prefixed `zh.` / `en.`.
- `hooks`: `OPENING_HOOK_TYPES`, `ENDING_HOOK_TYPES`, `normalize_hook_type(raw, kind)`, `hook_label(key)`, `hook_menu(kind)`.

### Candidate selection and revision
- `candidate_judge`: `select_best(candidates, *, world=None, chapter_goal='', chapter_contract=None, plan_context=None, gateway=None, judge_tier='mid', writing_profile=None, judge_both_orders=True, ai_tone=True)`, `score_chapter(...)`, `score_chapter_detailed(...)` (dimensions `hook`, `pacing`, `character`, `prose`).
- `patch_revise`: `PatchResult`, `generate_patches(gateway, tier, *, stable_context, draft_text, issues_str, task_label, writing_profile=None, contract_context='', english=False)`, `parse_patches(text)`, `apply_patches(draft_text, patches)`.
- `style_anchor`: `pick_style_anchors(conn, emotion, limit=2, *, language=None, profile_tags=None)`, `render_anchor_block(...)`.

### Settlement and pacing
- `foreshadow_settle.settle_foreshadow(gateway, tier, conn, chapter, draft_text, *, max_new_hooks=2) -> dict`.
  - It picks `_SETTLE_SYSTEM` (zh) or `_SETTLE_SYSTEM_EN` (en) and the matching user headings and line labels from `get_project_writing_profile(conn, chapter=chapter)` (any error means zh). The two prompts share the JSON keys and the action enum. The chapter text is `text_metrics.chapter_window`.
- `volume_kr`: `normalize_key_results(raw)`, `settle_volume_kr(gateway, conn, volume_no, *, tier='fast')`.
- `pacing`: `PacingState`, `PacingController` (`get_state`, `update`, `recompute_polarity_streaks`), `trailing_polarities`, `leading_run`.

### Extension modules
- `promise_ledger` (reader promise ledger): `OPEN_STATES`, `LINE_TYPES`, `PROMISE_KINDS`, `resolve_config`, `short_line_limit`, `normalize_promise_kind`, `last_touch_chapter`, `is_dormant`, `is_due_for_reminder`, `DraftMatcher`, `fetch_promises`, `fetch_open_promises`, `dormant_promises`, `overdue_short_lines`, `contract_promise_actions`, `resolve_action`, plus hooks `craft_checks`, `draft_brief`, `settle`.
- `deus_ex_machina`: `craft_checks(ctx)` only; check ids `newcomer_resolver`, `undemonstrated_ability`, `unpaid_cost`, `late_newcomer`, `new_ability_ratio`.
- `polarity`: `PolaritySettings` (frozen), `state_value`, `axis_polarity`, `aggregate_turns`, `infer_turning_point`, `infer_polarity`, `tension_level`, hooks `enrich_actuals`, `settle`, `craft_checks`, `draft_brief`; `SETTINGS_KEY='polarity_settings'` carries settings from `draft_brief` to `craft_checks` through the workspace dict.
- `payoff_reactions`: `PayoffBeat`, `Protagonist` (frozen), `payoff_beats`, `detect_reactions`, `detect_for_payoff_beats`, `resolve_protagonist`, `info_gap_opportunities`, `is_crowd_reactor`, `infer_language`, hooks `craft_checks`, `enrich_actuals`, `draft_brief`, `settle`.
- `reference_blueprint`: `BlueprintStateError`, `BlueprintNotFoundError`, `STATUSES = ('analyzing','analyzed','failed','applied')`, pydantic models `AdaptationSetting`, `AdaptationCharacter`, `ChapterGoal`, `Adaptation`; storage `ensure_table`, `create_blueprint`, `get_blueprint`, `latest_blueprint`, `raw_blueprint_data`, `update_blueprint`; `apply_blueprint`, `load_applied_blueprint`; consumer reads `blueprint_window`, `story_context`, `render_volume_block`, `render_route_block`, `fallback_route_chapters`; hook `draft_brief`.

## Invariants
- Extension hooks are called only through `extensions.py`. Each call is wrapped in try/except and logged; a failing or unimportable extension (cached in `_BROKEN`) never breaks the chapter.
- `normalize_issue` restricts `severity` to `{'warn','block'}` and `repair_scope` to `{'local','structural'}`. Extension checks prefer `warn`.
- `craft_checks`, `draft_brief` and `enrich_actuals` are deterministic and read-only, and must tolerate missing workspace keys and old databases. `draft_brief` output belongs in the dynamic prompt section, not the cached stable prefix. `deus_ex_machina`, `polarity`, `payoff_reactions` and `promise_ledger` make no LLM calls and err toward silence rather than false positives.
- Heavy dependencies (orchestrator, skills, app, writing profiles, planning context) are imported lazily inside functions. Module-level cross-imports inside the package are only `polarity -> pacing` and `reference_blueprint -> hooks`. `reference_blueprint` must not be imported back by `planning.generation` at module level.
- `candidate_judge.select_best` runs a cost-ordered funnel: length, world-state hard checks, future-plan conflicts, contract/arc progress, English profile fit, AI tone (with `ai_tone=True`, a candidate with 2 or more out-of-band rules above the fewest is dropped; `ai_tone_out_of_band` in the report), then the LLM pairwise judge. The pairwise judge runs in both orders and its verdict is adopted only if both agree; otherwise a deterministic fallback applies and `judge_disagreement` is recorded.
- `candidate_judge` prompt budgets (characters): 2500 per candidate in the pairwise judge, 4000 for the draft in `score_chapter(_detailed)`, 5000 for the contract and English profile summary. Text over budget is cut by `text_metrics.head_tail` (imported as `_head_tail`) to the first 60% and last 40% of the budget, with a marker on its own line in between (`…[中略 N 字]…` for zh, `…[N chars omitted]…` for en). The marker counts toward the budget, so prompt size does not grow, and the chapter ending (hook) stays visible to the judge. Text within budget is passed unchanged.
- `check_english_quality` returns `[]` for non-English profiles, leaving Chinese behaviour unchanged.
- AI tone reports only rules outside the human range: `pattern` rules (essentially absent from human fiction) on one hit, `density` rules only when both the hit count and the per-1000 rate (汉字 for zh, words for en) pass their thresholds. Prose rules scan narration only (dialogue in quotes is masked); meta-leak and degeneration rules scan the whole text. Em dashes are not a rule in either language. `examples` are verbatim substrings of the text, so a patch can anchor on them; whitelisted strings suppress a hit.
- `repair_ai_tone` makes one `generate_patches` call and keeps the patched text only if `repair_accepted` holds: no new out-of-band rule, fewer hits on the targeted rules, fewer hits over all rules, at most one extra exclamation mark, and at most 5% longer. Otherwise, and on any error, the original text is returned with `info['status']` (`clean`, `no_patches`, `not_applied`, `rejected`, `applied`).
- `quality_gate`: with no score and no dimensions the mode is `unscored` and no low-quality verdict is produced. `is_improvement` prefers fewer failing reasons, then a non-decreasing total score.
- `payoff_reactions.draft_brief` has no slogan line, only the header and one line per payoff beat. A beat with no witnesses and no audience wording (`PayoffBeat.audience`) is told to show the gain through consequences instead of adding onlookers. A pending aftermath with no named witnesses quotes the earlier payoff summary. Summaries are cut at a clause or word boundary with an ellipsis. With no named witnesses, `_pending_payoffs` and `craft_checks` detect reactions by the named characters (names and aliases, protagonist excluded) that appear in the chapter text being checked, plus the crowd words; the roster is built from all project characters (no cap) and cached per chapter. Reaction cues include behavioural reactions written without stock body language (an action halted in mid-air, words swallowed, nobody speaking up, `cup stopped halfway`, `words died on her lips`), so de-AI'd prose is not reported as reactionless. When every payoff line is a solo beat and no aftermath is pending, the header is `## 爽点（动作→收获重要性展示）` / `## Payoff beats (action → why the gain matters)` instead of the three-step header.
- `generate_patches` puts `contract_context` (the chapter contract block) between the stable prefix and `## {task_label}`, so the cached prefix is unchanged. With `english=True` the patch prompt uses `Issues to fix:` / `Full draft:` and `findings_to_issues_str` uses `Excerpt:` / `Fix:`; the Chinese labels are the default.
- `promise_ledger.draft_brief` and `promise_ledger.craft_checks` both drop open rows whose label and description fail `language_matches` for an English project, through the shared `_rows_in_language` (old Chinese rows stay in the ledger and are still settled).
- `foreshadow_settle`: `advance` or `payoff` without verbatim evidence in the final draft is downgraded to `mention`. A new hook is created only at similarity <= 0.25 (`origin='settle'`), mapped to an existing hook at >= 0.5, and rejected in between. Similarity is character-bigram Jaccard for zh and word-level content-token Jaccard (`promise_ledger._content_tokens` + `_stem`) for English projects.
- `promise_ledger.settle` is idempotent: it skips a chapter that already has a `foreshadow_log` row with action `mention`/`advance`/`payoff`. It uses a SAVEPOINT when `conn.in_transaction`; it never commits.
- `polarity.settle` recomputes streaks from the full `pacing_state` history, so rewrites are idempotent. With `polarity.enabled=False` it only zeroes the three counters.
- `reference_blueprint`: original book text is never stored. Planning and drafting read only `meta_kv['reference_blueprint_json']`. The `reference_blueprints` table is created lazily with `CREATE TABLE IF NOT EXISTS` and does not bump `SCHEMA_VERSION`. Style anchors are written only when rights are confirmed.
- Severity strings are `'warn'` and `'block'`; polarity values are `'+'`, `'-'`, `'±'`; volume KR statuses are `pending`, `met`, `partial`, `missed`.

## Side Effects
- LLM calls through a `gateway`: `candidate_judge` (pairwise judge and chapter scoring), `patch_revise.generate_patches` (also via `ai_tone.repair_ai_tone`), `foreshadow_settle`, `volume_kr.settle_volume_kr`.
- `foreshadow_settle` updates `foreshadow`, inserts `foreshadow_log` and new `foreshadow` rows, and calls `conn.commit()`.
- `volume_kr.settle_volume_kr` updates `volumes.key_results` and calls `conn.commit()`.
- `pacing` upserts `pacing_cursor`; `polarity.settle` also upserts `pacing_state` (the caller commits).
- `promise_ledger.settle` updates `foreshadow` and inserts `foreshadow_log` (no commit).
- `reference_blueprint` creates and writes `reference_blueprints`, rewrites `power_ranks`, `entities`, `character_cards` and `style_anchors` (tagged by `source_note`) when applying a blueprint, writes `meta_kv`, and commits at several points. Its `draft_brief` and consumer reads are read-only.
- `payoff_reactions` reads earlier chapters' L0 draft files through `db.l0.database_file` and `resolve_draft_path`.
- `deus_ex_machina`, `payoff_binding`, `style_anchor`: read-only SQLite queries. `extensions` calls `importlib.import_module` and logs failures.
- Other modules (`hooks`, `findings`, `quality_gate`, `language_quality`, `voice`, `ai_tone_zh`, `ai_tone_en`, `scan_ai_tone`, `apply_patches`) are pure.

## Verification
- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_craft.py`, `uv run pytest -q tests/test_v22_f1_promise_ledger.py tests/test_v22_f2_deus_ex_machina.py tests/test_v22_f3_polarity.py tests/test_v22_f4_judge.py tests/test_v22_f5_payoff_reactions.py`, `uv run pytest -q tests/test_ctx_craft.py`, `uv run pytest -q tests/test_ai_tone_zh.py tests/test_ai_tone_en.py tests/test_ai_tone_pipeline.py`, `uv run pytest -q tests/test_reference_blueprint.py tests/test_english_quality.py tests/test_p2_volume_kr.py`
