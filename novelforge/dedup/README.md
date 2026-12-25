# dedup

## Overview
Near-neighbour deduplication for newly proposed fact candidates (design section 11.5). `DeduplicationEngine` looks for an existing canon fact or a sibling `proposed` candidate that resembles a `FactCandidate`, optionally asks an LLM arbiter (FAST tier) to classify the pair, and returns a `DedupVerdict`. The engine never mutates the database; the caller (`_apply_dedup` in `novelforge/control_plane/orchestrator.py`) acts on the verdict. `__init__.py` is empty, so import from `novelforge.dedup.dedup_engine`.

## Interface
- `DedupVerdict` (dataclass): `action: str` (`"store"`, `"merge"` or `"conflict"`), `target_id: Optional[str]` (the fact id or candidate id that was hit), `reason: str`.
- `DeduplicationEngine(bm25_gap_min: float = 2.0, llm_gateway=None)`.
- `DeduplicationEngine.check(cand: FactCandidate, conn: sqlite3.Connection) -> DedupVerdict`: the only public method.
  1. Build a query from `proposal_json` (`new.subject`, `new.predicate` or `fact_type`, `new.object` or `new.rank_name`). An empty query returns `store` with reason `no_query_text`.
  2. Query `facts_fts` (FTS5, `bm25`) for the top two canon hits. Escape FTS special characters with `_fts_escape`.
  3. Query `fact_candidates` where `status='proposed'` and `candidate_id` differs from the current one, using a `LIKE` on the first 20 characters of the query.
  4. Each hit goes to the arbiter. The first non-`store` verdict is returned; otherwise the result is `store` with reason `no_near_neighbor`.
- Collaborators from other packages: `novelforge/contracts.py` (`FactCandidate`), `novelforge/control_plane/llm/provider.py` (`Message`), `novelforge/control_plane/llm/tiers.py` (`ModelTier`) and `novelforge/skills/continuity_check_skill.py` (`extract_llm_json`), the last three imported lazily inside the arbiter.

## Invariants
- Fail-open: every error path (unparseable arbiter output, SQL error, arbiter exception, missing LLM gateway) yields `store`, or "no hit". Dedup never blocks a candidate on its own failure.
- Without a gateway (`llm_gateway=None`) the arbiter is skipped and the verdict is `store` with reason `no_llm_arbiter`. In that mode `check` can only ever return `store`.
- The FTS hit on `facts_fts` is discarded when the top score and the runner-up score are too close: `abs(top / second) < bm25_gap_min` means "not decisive" and no hit is reported.
- The arbiter is asked for strict JSON `{"action", "reason"}`, but parsing is tolerant: `extract_llm_json(text, dict)` strips a ```` ```json ```` / ```` ``` ```` fence and otherwise takes the first balanced top-level JSON object in the text. When no object can be parsed the verdict is `store` with reason `arbiter_error:unparseable`, and non-empty output logs a warning. It is called with `ModelTier.FAST` and `max_tokens=1024`, because reasoning tokens count against the budget and smaller budgets truncated the JSON. The returned `action` is not validated against the three allowed values; the caller treats only `store`, `merge` and `conflict` specially.
- `merge` means the new candidate is a duplicate or supplement of the hit. `conflict` means the pair contradicts and goes to human handling. The semantics are applied by the caller, not here.

## Side Effects
- Read-only SQL on `facts_fts`, `facts`, and `fact_candidates` through the supplied connection. The connection must return `sqlite3.Row`-style rows (columns are accessed by name).
- One LLM call per non-empty hit when a gateway is configured (`gateway.generate(ModelTier.FAST, ...)`).
- A `logging` warning when the arbiter returns non-empty output with no parseable JSON object.
- No writes, no files, no module-level state. On the caller side, `merge` results in `fact_candidates.status='superseded'` and `conflict` keeps the candidate in the pipeline.

## Verification
- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_mvp2.py` (`TestDeduplicationEngine`, no LLM arbiter)
