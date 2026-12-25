# memory

## Overview
The layered memory subsystem that feeds chapter generation. L0 is the draft text (files plus the `drafts_fts` full-text index). L1 is a set of traceable "atoms" derived from fact proposals, each anchored to an evidence line in L0. L2 splits each chapter into scenes with short summaries and embeddings. L3 emits canon-type proposals (world rules, new entities, foreshadowing, constraints) from chapter text. On top of these, `recall.py` assembles the prompt context, `bible_render.py` renders canon facts, and `maintenance.py` reports health and rebuilds the derived layers from L0 and the business tables. Canon facts are never written by this package; it only produces proposals and derived indexes.

## Interface
`__init__.py` re-exports the embedding, L2, L3, recall and vector-store symbols below. L1 atoms, `bible_render`, `maintenance` and `pipeline_manager` must be imported from their modules.

- `embedding.py`
  - `Embedder` (runtime-checkable protocol: `dim`, `name`, `version`, `embed(texts)`).
  - `HashEmbedder(dim=256)`: offline, deterministic feature-hashing (md5), L2-normalised.
  - `OpenAIEmbedder(model, *, base_url=None, api_key=None, client=None)`: OpenAI-compatible `/v1/embeddings`; `dim` is 0 until the first response.
  - `cosine(a, b)`, `get_default_embedder(dim=256)`, `build_embedder(cfg, *, dim=None)`. `build_embedder` reads `embedding_provider` (`hash` or `openai`), `embedding_model`, `embedding_base_url`, `embedding_api_key` and `embedding_dim` from the config object; an unknown provider falls back to `hash`.
- `vector_store.py`: `SceneVectorStore(conn, embedder)` with `upsert(scene_id, chapter, text) -> {dim, model, version}` and `search(query, as_of, limit=8) -> [(scene_id, score)]`.
- `l1_atoms.py` (not re-exported)
  - `find_evidence_span(draft_text, proposal)`.
  - `persist_proposal_atoms(conn, *, chapter, draft_id, draft_text, proposals, candidate_ids=None, cold_start_flags=None, extracted_by=..., cold_start=False, commit=True) -> {atoms, anchored, unanchored}`.
  - `rebuild_l1_atoms(conn, *, force=False) -> dict`.
- `l2_aggregate.py`: `split_scenes`, `aggregate_chapter_scenes`, `should_run_l2(chapter, *, every_n=4)`, `pending_l2_chapters`, `run_l2_window`.
- `l3_events.py`: `CANON_TYPES = {world_rule, new_entity, foreshadowing, constraint}`, `scan_canon_signals`, `extract_canon_events(conn, gateway, chapter, draft_text, *, known_entity_names=None, tier="mid", writing_profile=None) -> list[dict]`.
- `recall.py`
  - `RecallPack` dataclass (story bible, entities, power states, knowledge edges, item states, numeric facts, taboos, timeline events, keyword hits, canon facts, recent beats, gimmick rules, chapter summaries, previous-chapter tail, volume summary, global synopsis, similar scenes) with `to_stable_context_str(language)`, `to_dynamic_context_str(language)` and `to_context_str(language)`.
  - `story_bible` holds the author-locked setting read from `meta_kv` in a fixed key order (`premise`, `world_setting`, `protagonist`, `main_conflict`, `power_system`, `tone`, `target_audience`) plus the `power_ranks` ladder (`system_name, rank_order` order, rendered `A < B < C`). It renders first in the stable layer (`## 作品设定…` / `## Story bible…`); empty keys and a missing table render nothing. `opening_hook` is included only when `as_of == 0` (chapter 1).
  - `prev_chapter_tail` is the end of the previous chapter's latest draft (about 1000 characters / 500 words, cut at paragraph boundaries by `text_metrics.tail_paragraphs`; when the last paragraphs are short, a sentence-aligned tail of the previous paragraph fills the budget), filled when `as_of >= 1` and rendered in the dynamic layer right after the chapter summaries.
  - `recent_beats` are planned beats only: chapters that already have a `draft_index` row are excluded, rows are ordered by `chapter, seq`, and the section is titled "planned beats (not yet written)".
  - World-state rows render as natural sentences with entity names (falling back to the ID): power states and numeric facts keep only the latest row per entity (/ metric) as of the chapter; item states fold the as-of `item_log` rows per item the way `world/replay.replay_items` does (acquire/craft add and set the holder, transfer moves it, consume/destroy/lose subtract), render `held by X` with `×qty` when more than one remains, and say consumed/destroyed/lost only when the folded quantity is 0 (items are picked by the recalled entities' links up to `as_of`, canon only); knowledge edges are dropped when the knower is not a character, or when a `knows` edge's whitespace-normalised secret equals a rendered canon object exactly (longer secrets and suspects/unaware/misinformed edges stay); canon facts render as `subject·predicate：object`; entity lines carry aliases and the `detail_json` identity. `canon_facts` with `entity_id IS NULL` (world rules, places, characters first seen in the text with no entity row yet) stay in even when an entity set is given; facts valid from chapter 0 and world rules sort first, then newest first, so the 50-row limit never drops the opening setting as canon grows.
  - `gather_hard_context(entity_ids, as_of, conn, *, keyword_query=None, max_keywords=30, context_window=5, summary_window=5, enable_summaries=True, embedder=None, enable_vector=False, scene_query=None, vector_top_k=8, rrf_k=60) -> RecallPack`.
  - `rrf_fuse(rank_lists, k=60)` and `search_similar_scenes(conn, embedder, query, as_of, *, top_k=8, rrf_k=60) -> [{scene_id, chapter, summary, score}]`.
- `bible_render.py`: `render_bible(conn, *, as_of_chapter=99999, fmt="markdown"|"json") -> (content, stats)`.
- `maintenance.py`: `memory_health(conn, cfg) -> dict` (coverage of `drafts_fts`, L1, L2 and vectors), `rebuild_memory(conn, cfg, *, rebuild_l0=True, rebuild_l1=True, rebuild_l2=True, rebuild_vectors=True, force=False, gateway=None) -> dict`.
- `pipeline_manager.py` (legacy): `PipelineResult`, `PipelineManager(conn)` with `run_l1`, `should_run_l2`, and stub `run_l2` and `run_l3_if_needed`. The module docstring says it is an early stub that the orchestrator does not use.
- Depends on `novelforge/contracts.py`, `novelforge/db/l0.py`, `novelforge/ids.py`, `novelforge/text_metrics.py`, `novelforge/writing_profiles.py`, `novelforge/control_plane/llm/` (`Message`, `ModelTier`).

## Invariants
- Recall is as-of bounded: hard facts are fetched by `as_of` chapter, keyword search and scene search only return chapters `<= as_of`, and the volume summary and global synopsis (which keep only their latest value) are injected only when `as_of` is at least the latest recall chapter, so future chapters do not leak into history queries.
- `RecallPack.to_stable_context_str` (story bible, taboos, gimmick rules, entities, canon facts) is the byte-stable prompt prefix, and `to_dynamic_context_str` holds the per-chapter state. The code relies on ordered SQL for deterministic output so provider prefix caching works.
- Vector recall is off by default and only runs with `enable_vector`, an embedder and a `scene_query`. A failure there yields an empty `similar_scenes` and never breaks the hard-context recall. The keyword path degrades to `[]` when the FTS table is missing.
- `bible_render` reads only `facts` with `status='canon'` that are valid at `as_of_chapter`, and never writes.
- L1 atom ids are `atom_` plus a hash of the draft id (or `chapter:N`) and the canonical proposal JSON, with `ON CONFLICT DO UPDATE`, so persisting is idempotent. Atoms with an evidence anchor are `active`; the rest are `unanchored`. L1 makes no LLM call.
- `rebuild_l1_atoms` skips drafts already marked `l1_status='completed'` unless `force`. Each chapter runs in a SAVEPOINT; a failure rolls that chapter back and marks it `failed`. Legacy candidates without `source_draft_id` are attached only when the chapter has exactly one revision; otherwise they are counted as ambiguous.
- `split_scenes` is deterministic: explicit separator lines win, otherwise blank-line blocks are merged to a minimum size and capped at `max_scenes` by merging the tail, so no text is lost.
- `aggregate_chapter_scenes` runs per chapter in a SAVEPOINT, is idempotent per `(chapter, scene_seq)`, removes surplus scenes left by a longer earlier revision, and on error rolls back, marks the draft `l2_status='failed'` and re-raises. Summaries come from the FAST-tier LLM with a truncation fallback (80 characters, or 80 words for English profiles); a summary in the wrong language is discarded. When text changes without a new embedding, stale vectors are invalidated.
- `SceneVectorStore.search` skips vectors whose dimension, model or version does not match the current embedder, or whose `l2_scenes` embedding metadata is inconsistent. `upsert` raises `ValueError` on an empty embedding and does not commit.
- `extract_canon_events` makes no LLM call when the rule scan finds no signal. The chapter is sent through `text_metrics.chapter_window` (whole chapter up to 24000 en / 12000 zh characters, head and tail beyond that). Its proposals are de-duplicated against the chapter's existing `fact_candidates` and within the batch. The language-specific marker sets come from the writing profile.
- `PipelineManager.run_l1` catches exceptions into `PipelineResult.errors` instead of raising.

## Side Effects
- Writes `l1_atoms`, `l2_scenes`, `scene_vec` (vectors stored as JSON text in `vec_json`), `draft_index` status columns (`l1_status`, `l1_extracted_at`, `l2_status`, `l2_aggregated_at`), and `drafts_fts` (through `rebuild_drafts_fts` in maintenance). `PipelineManager` also writes `drafts` and `fact_candidates`.
- Reads `facts`, `entities`, `draft_index`, `fact_candidates`, `chapter_summaries`, `character_power_log`, `power_ranks`, `knowledge_edges`, `item_log`, `numeric_facts`, `timeline_events`, `taboo_rules`, `gimmick_rules`, `beats`, `volumes`, `meta_kv`, `entity_aliases`. Draft text is read from L0 files via `novelforge/db/l0.py`.
- L2 summarisation calls the LLM gateway (tier from the `tier` argument, default `fast`); L3 normalisation calls it at `mid`. `OpenAIEmbedder.embed` makes network calls to the embeddings endpoint; `HashEmbedder` is local.
- Transactions: L1 and L2 use SAVEPOINTs. Several functions commit internally (`persist_proposal_atoms` with `commit=True`, the L2 and rebuild paths); `SceneVectorStore.upsert` never does.
- No direct environment-variable reads and no on-disk vector store. Module state is constants and compiled regexes only.

## Verification
- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/memory/`
