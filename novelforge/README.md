# novelforge

## Overview

`novelforge` is the Python backend of zi (the import path keeps its historical
name). It is served by FastAPI from `novelforge.app.main:app` and stores each
project in its own SQLite database (`<NOVELFORGE_DATA>/<project_id>/novel.db`)
plus L0 draft files on disk.

The eight top-level modules are the shared foundation that every subpackage
imports: shared Pydantic/dataclass contracts, runtime configuration, prefixed
IDs, tolerant LLM JSON extraction, language-aware text metrics, FTS5
tokenization, and the writing-profile catalog. The twelve subpackages split the
system by responsibility: HTTP
surface (`app`), chapter pipeline and LLM access (`control_plane`), pipeline
skills (`skills`), future intent (`planning`), layered memory (`memory`),
deterministic checks (`validators`), the canon promotion gate (`governance`),
hard world state (`world`), chapter craft (`craft`), onboarding (`coldstart`),
candidate dedup (`dedup`), and persistence (`db`).

## Interface

### Top-level modules

- `__init__.py`: `__version__ = "0.1.0"`, `SCHEMA_VERSION = "22"`.
- `contracts.py`: `StateTransition`, `BibleChangeProposal` (Pydantic);
  `FactCandidate`, `RunContext` (dataclasses); `OptimisticLockError`;
  `HARD_FACET`, `FACT_TYPE_ALIASES`; `canonical_fact_type()`,
  `normalize_proposal_fact_type()`, `normalize_bible_change_proposal()`.
- `config.py`: `NovelForgeConfig` plus per-feature dataclasses
  (`CanonGovernanceConfig`, `BudgetConfig`, `ProviderConfig`, `RecallConfig`,
  `MemoryConfig`, `DeduplicationConfig`, `CandidateConfig`, `QualityConfig`,
  `SettleConfig`, `PromiseConfig`, `PlausibilityConfig`, `PolarityConfig`,
  `PayoffConfig`, `BatchConfig`); `apply_embedding_env()`,
  `apply_memory_env()`, `apply_runtime_env()`; `load_project_memory_settings()`,
  `save_project_memory_settings()`, `apply_project_memory_settings()`,
  `effective_memory_settings()`, `memory_env_overrides()`;
  `PROJECT_MEMORY_META_KEY`, `DEFAULT_PROJECT_MEMORY_SETTINGS`.
- `ids.py`: `new_id(prefix)`.
- `llm_json.py`: `extract_llm_json(text, expect=list, *, fence_tags=(), scan_prose=True)`
  and `extract_llm_json_array_tolerant(text, *, fence_tags=(), allow_unclosed_fence=True, allow_unclosed_bracket=False, suffixes=..., allow_single_dict=False)`.
- `text_metrics.py`: `count_words()`, `count_characters()`,
  `count_content_units(text, language)`, `language_matches(text, language)`,
  `iter_words()`, `tail_paragraphs(text, *, english, budget=None)` (end of a
  text, about 1000 characters / 500 words, cut at paragraph boundaries),
  `head_tail(text, budget, *, english)` (first 60% + elision
  marker + last 40%, result never longer than `budget`) and
  `chapter_window(text, *, english)` (`head_tail` with `CHAPTER_CHARS_EN=24000`
  / `CHAPTER_CHARS_ZH=12000`, used wherever a whole chapter is fed to a model:
  summary, cold_extract, continuity soft check, L3 canon extraction, patch
  generation).
- `tokenizer.py`: `add_user_terms()`, `cut()`, `tokenize()`,
  `tokenizer_version()`.
- `writing_profiles.py`: `CATALOG_VERSION`, `LEGACY_PROFILE_ID`,
  `DEFAULT_ENGLISH_PROFILE_ID`, `SUPPORTED_CONTENT_LANGUAGES`,
  `SUPPORTED_MARKETS`, `SUPPORTED_FORMATS`; `WritingProfileError`,
  `WritingProfileConflict`; `list_writing_profiles()`, `get_catalog_profile()`,
  `list_genres()`, `normalize_writing_selection()`;
  `initialize_project_writing_profile()`, `get_project_writing_profile()`,
  `update_project_writing_profile()`, `list_project_profile_history()`;
  `profile_prompt_block()`, `compile_system_prompt()`.

### Subpackages

- [`app/`](./app/README.md) — FastAPI app, API-key middleware, `ProjectRegistry`,
  durable agent state machine (`AgentRuntime`), autopilot manager; route
  handlers in [`app/api/`](./app/api/README.md).
- [`control_plane/`](./control_plane/README.md) — `Orchestrator.generate_chapter`,
  batch drafting, `BudgetLedger` / `CircuitBreaker`, skill contracts and
  registry; providers and `LLMGateway` in
  [`control_plane/llm/`](./control_plane/llm/README.md).
- [`skills/`](./skills/README.md) — the eight pipeline skills and
  `register_default_skills()`.
- [`planning/`](./planning/README.md) — decisions, story/volume/chapter plans,
  append-only plan versions, actuals, drift scoring, replanning.
- [`memory/`](./memory/README.md) — L0–L3 memory, as-of recall with RRF,
  embedders, bible rendering, health and rebuild.
- [`validators/`](./validators/README.md) — rule-based claim extraction and
  five deterministic continuity validators.
- [`governance/`](./governance/README.md) — risk/conflict scoring, promotion
  policy, gate routing, `commit_canon`, `revert_fact`.
- [`world/`](./world/README.md) — projection into hard-state logs, as-of
  replay, branch filters and branch merge.
- [`craft/`](./craft/README.md) — hooks, pacing, quality gate, candidate judge,
  patch revision, and importlib-loaded craft extensions.
- [`coldstart/`](./coldstart/README.md) — manuscript import and reference-book
  analysis on background threads.
- [`dedup/`](./dedup/README.md) — FTS plus optional LLM arbiter for duplicate
  fact candidates.
- [`db/`](./db/README.md) — connections, `schema.sql`, atomic L0 writes,
  startup sweeps, FTS rebuilds; versioned migrations in
  [`db/migrations/`](./db/migrations/README.md).

## Invariants

- `SCHEMA_VERSION` (`"22"`) must equal the last registered migration in
  `db/migrations` and the end state of `db/schema.sql`; bump all three together.
- Canon changes only through `governance.commit_canon`. Models, skills,
  planning, cold start and branch merge produce proposals or staged candidates;
  they never write canon facts directly.
- Hard world-state `*_log` tables are written only by
  `world.projection.apply_state_transition` inside the commit transaction.
- Planning data is author intent and is never projected into canon.
- Every LLM call goes through `control_plane.llm.LLMGateway`, which enforces
  the budget ledger and circuit breaker.
- Persistence always uses a caller-supplied `sqlite3` connection; none of the
  top-level modules opens a database or performs network or direct file I/O.
- IDs come from `ids.new_id(prefix)`: `<prefix>_` plus 18 Crockford base32
  characters (9 timestamp, 3 counter, 6 random), monotonic within a process.
- `contracts` maps legacy `fact_type` aliases onto the DDL whitelist (empty
  becomes `misc`) and keeps the original name in `new.canon_kind`.
- Documents and FTS `MATCH` queries must be tokenized with the same
  `tokenizer.tokenize` call. Languages starting with `en` never go through
  jieba; `tokenizer_version()` identifies the index implementation.
- `text_metrics.count_content_units` counts words for `en*` and characters
  (including whitespace) otherwise.
- Supported content languages are `zh-CN` and `en-US`; `en-GB` is listed but
  rejected. Projects without profile metadata resolve to `cn_web_novel_v1` at
  revision 0 without a write. Profile history in `writing_profile_versions` is
  append-only. Changing the content language after any drafted chapter raises
  `WritingProfileConflict("content_language_migration_required")`; changing POV
  or tense after chapters exist requires `confirm_high_risk`.
- `profile_prompt_block` renders the full `prompt_rules`. English: language, POV and
  tense are the hard constraints; it adds genre/tags, the profile description
  (`Genre focus`), progress feedback, and the default chapter ending, which applies
  only when the chapter contract gives no ending beat or hook. Chinese: Chinese
  labels for 视角/节奏/文风/对白/进度反馈/默认章末 plus 题材/标签 (unknown enum
  values verbatim). Neither block prints a cache-identity line; headings, the
  profile id and the JSON-keys sentence stay.
- Configuration precedence: dataclass defaults, then project
  `memory_settings` in `meta_kv`, then environment (`apply_runtime_env`), then
  per-request API fields. Invalid env or settings values are ignored, not
  raised.

## Side Effects

- `config.py` reads `NOVELFORGE_EMBEDDING_*`, `NOVELFORGE_ENABLE_L2`,
  `NOVELFORGE_ENABLE_L3`, `NOVELFORGE_ENABLE_VECTOR`, `NOVELFORGE_L2_EVERY_N`,
  `NOVELFORGE_L2_MAX_SCENES`, `NOVELFORGE_VECTOR_TOP_K`, `NOVELFORGE_RRF_K`
  (with `OPENAI_API_KEY` / `DEEPSEEK_API_KEY` as embedding-key fallbacks), and
  `save_project_memory_settings` upserts `meta_kv` and commits.
- `tokenizer.py` imports jieba at import time if available and mutates the
  process-global jieba dictionary and user-term sets.
- `ids.py` keeps a lock-guarded process-global counter.
- `writing_profiles.py` writes `writing_profile_versions` and `meta_kv` using
  savepoints, and depends on `db.connection` (so `db` and the top-level modules
  import each other).
- Subpackages, in aggregate: SQLite writes to every project table, L0 draft
  files and backups under `NOVELFORGE_DATA`, LLM and embedding network calls,
  the AGY `localharness` subprocess, daemon threads for agent, autopilot, cold
  start and reference analysis, and SSE streams. See each subpackage contract.

## Verification

- Run: `uv run pytest -q`
- Top-level modules: `uv run pytest -q tests/test_writing_profiles.py tests/test_language_isolation_p0.py tests/test_english_memory_profile.py`
