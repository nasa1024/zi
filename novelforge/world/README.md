# world

## Overview
The world-state layer: it projects committed canon facts into hard-state `*_log` tables (write side), reads those tables back as of a chapter with optional branch isolation (read side), and turns a side branch into governed proposals for the mainline (branch merge). Facts in `facts` are the source of truth. Every derived row carries a `source_fact_id`, so projections can be dropped and rebuilt from canon facts. The package `__init__.py` holds only a docstring; import from the submodules.

## Interface
- `projection.py` (write side, design sections 16.5 and 16.8)
  - `ProjectionError(Exception)`: a precondition failed (unknown entity or location, unregistered rank, illegal enum value, ambiguous rank name, item double spend). `novelforge/governance/gate.py` catches it and routes the candidate to human review.
  - `resolve_entity_id(ref, conn) -> str`: resolves by `entities.id`, then `canonical_name`, then `entity_aliases.alias`. Raises `ProjectionError` otherwise.
  - `resolve_location_id(ref, conn) -> str`: resolves against `geo_locations` (`id`, then `name`). Locations are not entities.
  - `apply_state_transition(t: StateTransition, source_fact_id, conn) -> str`: dispatches on the facet (`power`, `knowledge`, `item`, `numeric`, `timeline`, `gimmick_rule`, `gimmick_use`), inserts one log row and returns its id. Any other facet raises `ProjectionError`, and so does a payload with a missing or invalid field (`KeyError`/`ValueError`/`TypeError` are re-raised as `ProjectionError`, e.g. an extracted `event` without `story_time_start`), so the gate sends it to review instead of failing the whole settlement.
  - `reproject_affected(entity_id, conn) -> None`: after a retcon or revert, deletes the entity's derived rows (including whole item ledgers it touches) and replays the entity's open canon facts in chapter order.
- `replay.py` (read side, design section 16.9)
  - `get_world_state(as_of_chapter, conn, branch_id=None) -> WorldState`: factory for the lazy `novelforge.validators.types.WorldState`.
  - `replay_power`, `replay_knowledge`, `replay_items`, `replay_numeric`, `replay_gimmick`, each `(conn, N, branch_id=None) -> dict`. Return shapes: power is `{entity_id: rank_order}`, knowledge is `{knower: {secret_key: state}}`, items is `{(owner, item): quantity}`, numeric is `{(entity, metric_key): {value, unit}}`, gimmick is `{name: {id, cooldown, last_use}}`.
  - `branch_world_snapshot(conn, as_of_chapter, branch_id) -> dict`: JSON-serialisable snapshot with entity ids mapped to canonical names and power ranks mapped to rank names. `branch_id=None` gives the mainline view.
  - `load_timeline(conn, N=None, branch_id=None) -> list`: canon `timeline_events` ordered by `story_time_start`.
- `branch.py`
  - `build_branch_filter(conn, branch_id) -> (sql, params)`: an `AND (...)` fragment for queries that alias the log table as `x` and `LEFT JOIN facts f`. It returns `('', ())` when `branch_id` is `None`.
- `branch_merge.py` (carries the POST-v15 P1#3 tag in code comments)
  - `preview_branch_merge(conn, branch_id) -> dict`: read-only list of the branch's open canon facts with the mainline conflict for each (`found: False` if the branch is unknown).
  - `merge_branch_to_mainline(conn, branch_id, *, actor="branch_merge") -> dict`: stages proposals and marks the branch merged. Returns `merged: False` with reason `branch_not_found` or `already_merged` on refusal.
- Callers elsewhere in `novelforge/`: `novelforge/governance/commit.py` and `novelforge/governance/gate.py`, `novelforge/control_plane/orchestrator.py`, `novelforge/control_plane/batch.py`, `novelforge/app/api/orchestrator.py`, `novelforge/app/api/volumes.py`, and `novelforge/validators/types.py`.

## Invariants
- I-PROJ: the `*_log` tables are written only through `apply_state_transition`, and the caller must already be inside the commit transaction. Every row gets `source_fact_id` (and `fact_id`) pointing at the canon fact.
- Projection is fail-fast with no silent skipping. Enum values are checked against fixed sets (`character_power_log.change_type`, `knowledge_edges.knowledge_state` and `secrecy_level`, `item_log.change_type`, `numeric_facts.monotonic`). A rank name that exists in several power systems must be qualified as `system::rank`.
- Consuming, destroying, or losing more of an item than the `item_ownership` row holds raises `ProjectionError("ITEM_DOUBLE_SPEND ...")`.
- Replay is defensive. Each query joins `facts` and keeps a row only if it has no source fact, or its fact is `status='canon'` with `valid_from_chapter <= N` and an open or later `valid_to_chapter`. Stale rows from an interrupted retcon cascade therefore do not appear.
- Branch visibility: mainline facts (`branch_id IS NULL`) are visible up to the root branch's `fork_chapter`, ancestor-branch facts up to the next child's `fork_chapter`, and the leaf branch is fully visible. `branch_id=None` adds no filter.
- Branch merge never writes canon directly. Every branch fact becomes a `fact_candidates` row with `status='pending_review'` plus a `review_queue` row. A branch fact with an open mainline fact of the same subject and predicate but a different object is a conflict: `op='retcon'`, `risk_tier='high'`, `target_fact_id` set, and review priority 1 (otherwise 5). Conflict detection is deterministic and uses no LLM.

## Side Effects
- `projection.py` writes `character_power_log`, `knowledge_edges`, `item_log`, `item_ownership` (upsert on `item_entity_id`), `numeric_facts`, `timeline_events`, `gimmick_rules` (upsert on `gimmick_name`) and `gimmick_usage_log`. `reproject_affected` deletes from these tables (only rows with a `source_fact_id`, plus the item ownership row) and from `timeline_events` rows sourced from the entity's facts. It does not commit; it runs inside the caller's transaction.
- `merge_branch_to_mainline` inserts into `fact_candidates` and `review_queue`, sets `branches.status='merged'`, and calls `conn.commit()` itself.
- `replay.py`, `branch.py` and `preview_branch_merge` are read-only. Nothing in the package does network or file I/O, or keeps module-level state.
- The connection must return `sqlite3.Row`-style rows.

## Verification
- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/world/`
- Branch isolation is also covered by `uv run pytest -q tests/test_branch_isolation.py`.
