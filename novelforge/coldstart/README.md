# coldstart

## Overview
Two onboarding pipelines for projects that start from existing text. `batch.py` imports a whole manuscript: it splits the text into chapters, extracts fact proposals per chapter with `ColdExtractSkill`, removes duplicates, and routes the proposals by risk tier into staging, the review queue, or canon. `reference_analysis.py` analyses one to three uploaded reference books (structure, style, character archetype) and generates three adaptation plans. It keeps source text in memory only, masks proper names locally, and falls back to deterministic output when the model fails. Both pipelines run on background threads.

## Interface
`__init__.py` re-exports from `batch.py` only: `ColdStartJobManager`, `dedup_proposals`, `get_cold_start_manager`, `split_manuscript`, `tier_route_proposals`. Import `reference_analysis` as a module (`novelforge.coldstart.reference_analysis`).

- `batch.py`
  - `split_manuscript(text, *, fallback_chunk_chars=3000, max_chapters=500) -> list[{chapter_no, title, text}]`: splits on Chinese (第N章/回/节/卷) or English (Chapter N, Prologue, Epilogue, Interlude) headings, else into fixed chunks titled `自动分块 N`.
  - `dedup_proposals(proposals, conn=None, *, near_threshold=0.6, language="zh-CN") -> (kept, dropped_count)`.
  - `tier_route_proposals(conn, proposals, *, auto_promote_low_risk=False, actor="cold_start", source_draft_ids=None) -> {candidate_ids, auto_promoted, staged_low, queued_review, errors, candidate_links}`.
  - `ColdStartJob` dataclass (progress counters, `status`, `error`, `started_at`, `finished_at`, `snapshot()`).
  - `ColdStartJobManager`: `start(project_id, chapters, registry, *, auto_promote_low_risk=False, max_concurrency=4, api_key=None) -> ColdStartJob`, `get(job_id)`, `list_for_project(project_id)`.
  - `get_cold_start_manager()`: process-wide singleton.
- `reference_analysis.py`
  - Limits: `MAX_BOOKS=3`, `MIN_BOOK_CHARS=2000`, `MAX_BOOK_CHARS=3_000_000`, `MIN_CHAPTERS=5`, `MAX_CHAPTERS=30`, `ROLES=("all","structure","style","setting")`.
  - `validate_books(books)` (raises `ValueError`), `is_analysis_running(blueprint_id)`, `start_analysis(registry_or_db, project_id, db_path, blueprint_id, books, blueprint_chapters, content_language) -> Thread`, `run_analysis(...)` (synchronous worker body).
  - `generate_adaptations(conn, project_id, db_path, blueprint, *, rewrite_hints, content_language, gateway=...) -> (adaptations, meta)` and `fallback_adaptations(...)`.
  - Text helpers: `compute_metrics`, `structure_excerpt`, `style_sample_positions`, `numbered_paragraphs`, `excerpt_paragraphs`; normalisers `normalize_names`, `normalize_style_profile`, `normalize_slots`, `normalize_archetype`; fallbacks `fallback_chapter`, `fallback_style_profile`, `fallback_archetype`.
  - `Desensitizer`: replaces proper names with stable placeholders locally.
- Callers: `novelforge/app/api/cold_start.py`, `novelforge/app/api/reference.py`, `novelforge/craft/reference_blueprint.py` (storage of the blueprint), and `novelforge/skills/chapter_batch_draft_skill.py` (imports `_cn_to_int` from `batch.py`).
- Collaborators: `novelforge/skills/cold_extract_skill.py`, `novelforge/governance/commit.py`, `novelforge/memory/l1_atoms.py`, `novelforge/control_plane/` (orchestrator draft persistence, budget, LLM runtime), `novelforge/craft/reference_blueprint.py`.

## Invariants
- `split_manuscript` returns `[]` for blank text, skips empty chapters, renumbers missing, non-positive or duplicate chapter numbers, and returns at most `max_chapters` chapters. The heading regex consumes only in-line whitespace to avoid quadratic backtracking.
- `dedup_proposals` drops, in order: a key already seen in the batch, an exact match with a canon fact, and a near-duplicate (Jaccard similarity at or above `near_threshold` within the same entity and fact type). The earliest proposal for a key wins. A database error during the canon lookup counts as "no match".
- `tier_route_proposals` treats an unknown `risk_tier` as `low`. Medium and high risk candidates become `pending_review` with a `review_queue` row (priority 5 and 2) and are never auto-promoted. Low-risk candidates stay `proposed` unless `auto_promote_low_risk=True`, in which case `commit_canon` is called with `policy_mode='human_gate'`. A failed promotion falls back to staged-low and is recorded in `errors`.
- Routing is idempotent when `source_draft_ids` covers the chapter: the candidate id is `cand_` plus a hash of the draft id and proposal JSON, inserted with `INSERT OR IGNORE`, and an existing candidate gets neither a second review row nor a second commit. The function commits once at the end.
- Job state: `running`, then `completed` or `error` (error text cut to 500 characters); `finished_at` is always set. Jobs live in memory and are never evicted, so they are lost on restart.
- Extraction is parallel (workers clamped to 1 to 8) but database writes are serial on one connection in the job thread. Chapter text is first stored as an L0 draft (reused when the latest draft has the same hash) and one `cold_start_source` L1 atom is upserted per draft. If no API key is available the job switches to the `fake` provider.
- Reference analysis never stores source text. Text sent to the model is wrapped in marker lines with `<<<`/`>>>` neutralised, and the system prompt tells the model to ignore instructions inside the markers. Excerpts are cut locally by paragraph number, and source names are masked or scrubbed locally from the model output.
- Each analysis stage (structure in groups of 5 chapters, style, archetype, adaptations) degrades independently to a deterministic fallback in the project's language. The blueprint still ends as `analyzed`; only an unexpected exception sets `failed` with a fixed message. The `_ACTIVE` registration is always cleared in `finally`.
- English projects require mostly English model output (`text_metrics.language_matches`); Chinese projects get no such check.
- Prompts keep the JSON schema in the system prompt only, because the fake provider echoes user-message examples back.

## Side Effects
- Database writes in `batch.py`: `fact_candidates` (`INSERT OR IGNORE`, `source_skill='cold_extract'`), `review_queue`, `l1_atoms`, `draft_index` and L0 draft files (through the orchestrator's `_persist_draft`), canon facts through `commit_canon` on auto-promotion, and more `l1_atoms` rows via `persist_proposal_atoms`.
- `reference_analysis.py` opens its own connection from `db_path` and writes the reference-blueprint table (created on demand) through `novelforge/craft/reference_blueprint.py`: status `analyzing`, `analyzed` or `failed`, plus the analysis data.
- LLM calls: `ColdExtractSkill` per chapter (with a `BudgetLedger`), and in reference analysis `generate_validated` at `ModelTier.MID` escalating to `STRONG` for each stage.
- Threads: a daemon thread `coldstart-<job_id>` plus a `ThreadPoolExecutor` for extraction, and a daemon thread `reference-analysis-<blueprint_id>`.
- Module-level state, all per-process: the `_manager` singleton (with lock), `ColdStartJobManager._jobs`, and the `_ACTIVE` blueprint set (with lock).
- Reads the system clock for job timestamps. Logs through `logging.getLogger(__name__)` in `reference_analysis.py`. No direct environment-variable or file access; provider credentials are handled in `novelforge/control_plane/llm/runtime.py`.

## Verification
- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_cold_start.py tests/test_reference_blueprint.py tests/test_reference_adaptation.py`
