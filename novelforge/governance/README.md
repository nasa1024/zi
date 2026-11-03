# governance

## Overview
The promotion layer for fact candidates. It scores candidates, detects conflicts and classifies risk (`conflict.py`), decides a route for each candidate with a pure policy function (`promotion_policy.py`), applies those routes (`gate.py`), writes accepted facts to canon with an append-only revision history (`commit.py`), and rolls facts back (`revert.py`). The package does no LLM, file, network or environment access. Every side effect is a SQLite write on the connection passed in. `__init__.py` is a docstring only and exports nothing, so import from the submodules.

## Interface
- `commit.py`
  - `commit_canon(cand, conn, *, policy_mode, actor) -> str`: promotes one candidate atomically (`fact_revisions`, `facts`, `promotion_log`, candidate status, then projection). Handles `add`, `update`, `deprecate` and `retcon`. Returns the new or target `fact_id`.
  - `proposal_to_transition(prop, fact_id, conn) -> StateTransition | None`: facet comes from `new["facet"]` or `HARD_FACET[fact_type]`. Returns `None` for facts with no hard-state facet.
  - `project_to_world_state(fact_id, prop, conn) -> None`: the entry point that writes `*_log` tables, via `novelforge/world/projection.py`.
  - Helpers shared with sibling modules: `_insert_promotion_log` (used by `gate.py` and `revert.py`), `_insert_revision` (used by `revert.py`).
- `conflict.py`
  - `ConflictItem(kind, fact_id, detail, severity)` with `kind` in `same_predicate_diff_value`, `interval_overlap`, `validator` and `severity` in `block`, `warn`.
  - `ConflictSet(items)` with `has_block` and `to_json()`.
  - `detect_conflict(cand, conn) -> ConflictSet`, `score_evidence(cand, conflict_set=None) -> float`, `classify_risk(cand, config=None) -> "low" | "medium" | "high"`.
- `promotion_policy.py`
  - `GateDecision(routes)` with `counts()`.
  - `PromotionPolicy.decide(cand, world, config, conflict_map=None) -> Route` and `PromotionPolicy.decide_batch(...) -> GateDecision`, both static.
- `gate.py`
  - `Route` enum: `COMMIT`, `REVIEW`, `HOLD`, `REJECT`.
  - `GateOutcome(committed, queued, held, rejected)`.
  - `apply_gate_routes(ctx, gate, chapter_meta) -> GateOutcome`. `ctx` supplies `conn`, `policy_mode` and `actor`.
- `revert.py`
  - `revert_fact(fact_id, conn, *, actor, reason, revert_to_revision_id=None) -> dict` returning `fact_id`, `reverted_to`, `promotion_log_id`.
- Collaborators in other packages: `novelforge/contracts.py`, `novelforge/ids.py`, `novelforge/world/projection.py`, `novelforge/db/write.py` (`with_retry`), `novelforge/validators/`.

## Invariants
- `commit_canon` runs inside one `with conn:` transaction. Any failure (`OptimisticLockError`, `ProjectionError`, `ValueError`) rolls back all of its writes.
- Insert order for a new fact: `facts` row with `current_revision_id='pending'`, then the `fact_revisions` row (revision 1), then `facts.current_revision_id` is updated to the real revision id. `revision_no` is `MAX(revision_no)+1` per fact; `facts` has no such column.
- Op semantics. `add` creates a canon fact at version 0. `update` writes a new revision, replaces the object and detail, increments `version`, and projects a new `*_log` row. `deprecate` sets `valid_to_chapter` and re-projects the entity. `retcon` marks the old fact `retconned`, appends a new fact, and calls `reproject_affected` for the entity.
- `update` is version-guarded and raises `OptimisticLockError` when no row matches. `deprecate`, `retcon` and `revert_fact` use the same guard in their UPDATE but do not check the row count.
- `apply_gate_routes` skips candidates whose status is not `proposed`, so a batch can be re-run. `COMMIT` is wrapped in `with_retry`. A `ProjectionError` from commit sends the candidate to review with reason `projection_failed: ...`; other exceptions propagate. `HOLD` leaves the candidate as `proposed` and writes a `hold_staging` log row every time it is applied.
- `PromotionPolicy.decide` is pure and checks in order: `governance.require_human_for` gives `REVIEW`; a `block` conflict gives `HOLD`; then the mode. `human_gate` gives `REVIEW`, `auto_promote` gives `COMMIT` only for strong evidence (never for `risk_tier='high'`; `score_evidence` needs non-empty `evidence_refs`, and counts a JSON array by its entries, a legacy string by comma-separated parts), and any other mode behaves as hybrid (`COMMIT` only for low-risk, non-sensitive candidates, else `REVIEW`). Config keys read: `governance.mode` (default `human_gate`), `require_human_for`, `evidence_threshold` (0.7), `auto_promote_max_risk` (`low`).
- Evidence score is `round(0.6*verifiable + 0.2*min(ref_count/3, 1) + 0.2*consistency, 4)`. LLM confidence is not used.
- `classify_risk` is first-match: high for `world_rule`, `power_system`, `power_rank`, `numeric`, `item` or anything in `require_human_for`; medium for relationship or knowledge types and `retcon`; low for style, misc and appearance; otherwise medium.
- `detect_conflict` returns an empty set if `proposal_json` cannot be parsed, and validator failures are swallowed rather than raised. Interval overlap is only a `warn`. Only a different-object clash on the same entity, fact type and predicate, or a power-monotonicity violation, produces a `block`.
- `revert_fact` is append-only. It adds a `revert` revision and a `promotion_log` row (decision `revert`, `policy_mode='human_gate'`) and deletes nothing. It raises `ValueError` if the fact or the named revision does not exist, or if there is no earlier revision to return to. It opens no transaction of its own, so the caller must commit.

## Side Effects
- Writes `fact_revisions`, `facts`, `promotion_log`, `fact_candidates` (status `promoted`, `rejected` or `pending_review`) and `review_queue` (priority 10, 50 or 100 for high, medium and low risk).
- Writes the world-state `*_log` tables through `novelforge/world/projection.py` (`apply_state_transition`, `reproject_affected`).
- Reads `facts`, `fact_revisions` and `promotion_log`, plus world-state tables through the validators.
- Uses SQL `datetime('now')` for `decided_at` and `updated_at`.
- No file I/O, network, LLM calls or environment variables. Module-level state is limited to constants.

## Verification
- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_mvp2.py tests/test_mvp1.py tests/test_soft_conflict.py tests/test_auto_promote_evidence.py tests/world/`
