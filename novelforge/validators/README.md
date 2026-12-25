# validators

## Overview
Deterministic, rule-based consistency checks for chapter drafts (MVP0). `extract_claims_rule` pulls structured `Claim` objects out of draft text with regexes and word lists. Five validators then compare hard claims against the SQLite world ledger through a read-only `WorldState` and return `Issue` objects. There is no LLM, no network and no randomness. The same claims and database state give the same issues.

## Interface
- `types.py`
  - `ClaimType` (str enum): `power_level`, `knowledge`, `timeline`, `location_move`, `numeric`, `item_ownership`, `gimmick`, `foreshadow`, `tone`, `motivation`, `setting_fuzzy`. `HARD_CLAIM_TYPES` is the set of the hard ones (the last three are soft).
  - `Claim` (pydantic): `claim_id`, `chapter`, `ctype`, `subject_entity`, `object_entity`, `span`, `span_offset`, `payload`, `exempt_tags`.
  - `Issue` (pydantic): `code`, `severity` (`critical`, `major`, `minor`, `info`), `kind` (`hard`, `soft`), `claim_id`, `chapter`, `message`, `evidence_refs`, `suggested_fix`.
  - `WorldState(as_of, conn, branch_id=None)`: `rank_order_map`, `power_history(entity_id)`, `knowledge_set(entity_id, chapter)`, `is_public(secret_key, chapter)`, `numeric_state(entity_id, metric_key)`, `item_qty(owner, item)`, `ever_owned(owner, item)`. `PowerEntry`, `KnowledgeEntry`, `NumericEntry` and `ItemOwnershipEntry` are row models defined here but not exported.
- Validators, each `(claims, world, conn) -> list[Issue]`:
  - `power.validate_power_monotonicity`: `POWER_UNKNOWN_RANK`, `POWER_REGRESSION` (critical), `POWER_LEVEL_SKIP`.
  - `knowledge.validate_knowledge_edges`: `KNOWLEDGE_LEAK` (critical).
  - `numeric.validate_numeric_conservation`: `NUMERIC_UNIT_MISMATCH`, `NUMERIC_CONTRADICTION`, `NUMERIC_NEGATIVE_BALANCE`.
  - `items.validate_item_inventory`: `ITEM_NOT_OWNED`, `ITEM_DOUBLE_SPEND`.
  - `presence.validate_event_visibility`: `KNOWLEDGE_NO_PRESENCE`.
- `presence.refine_knowledge_claims(claims, conn) -> list[Claim]`: keeps only `KNOWLEDGE` claims whose subject resolves to an entity and whose `info_key` matches an existing `knowledge_edges.secret_key`. It returns copies and does not modify the input.
- `claims.extract_claims_rule(draft_text, chapter, conn=None) -> list[Claim]`: extracts power-level, numeric, timeline, location-move and knowledge claims. Power-level extraction needs `conn` and a non-empty `power_ranks`.
- `__init__.py` exports `ALL_VALIDATORS` (power, knowledge, numeric, item, event visibility, in that order) and `run_all_validators(claims, world, conn) -> list[Issue]`, plus the names above via `__all__`.
- Used by `novelforge/governance/conflict.py`, `novelforge/skills/continuity_check_skill.py`, `novelforge/craft/candidate_judge.py` and `novelforge/world/replay.py` (which builds `WorldState`).

## Invariants
- Validators are read-only: only `SELECT` is issued, and the inputs are never mutated.
- Each validator looks only at its own claim types. Missing or malformed data (absent rank label, info key or item, non-numeric value, bad participants JSON, no power history) is skipped rather than raised.
- All emitted issues are `kind='hard'`. `soft` and `info` exist in the type but are not produced here.
- Power ranks are compared within one `system_name`. A rank label is matched by `rank_name` across systems and the first match wins. A "big boundary" is `rank_order // 100`. Drops are legal for `reason_tag` in `injury_drop`, `seal`, `self_cripple`; exempt tags `intentional_power_drop` and `intentional_leap` suppress regression and skip issues. A skip is also excused by a same-chapter `gimmick_usage_log` row or an `item_log` consume or destroy row.
- Knowledge checks are skipped when `exempt_tags` includes `planted_misdirection` or `unreliable_narrator`. `validate_event_visibility` only fires when a `timeline_events` title matches the info key; otherwise `KNOWLEDGE_LEAK` covers the case, so the two do not double-report.
- Branch isolation: `WorldState` applies the filter from `novelforge/world/branch.py` to `power_history`, `knowledge_set`, `numeric_state` and `ever_owned`. It does not apply to `is_public`, `item_qty` or `rank_order_map`.
- `WorldState` reads rows by column name, so the connection needs `row_factory = sqlite3.Row`.
- `extract_claims_rule` favours recall and may produce duplicate or false-positive claims. `refine_knowledge_claims` is not part of `run_all_validators`. Call it before validation, otherwise noisy knowledge claims cause `KNOWLEDGE_LEAK` false positives.
- `TIMELINE` and `LOCATION_MOVE` claims are extracted but no validator here checks them.
- Unit conversion in `numeric.py` is limited to a small factor table (`里`, `公里`, `km`). Unknown units are treated as not convertible.

## Side Effects
- Database reads only, on the caller's connection: `power_ranks`, `character_power_log`, `facts`, `knowledge_edges`, `numeric_facts`, `item_ownership`, `item_log`, `entities`, `entity_aliases`, `timeline_events`, `gimmick_usage_log`.
- `extract_claims_rule` calls `novelforge.ids.new_id` to mint claim ids.
- No writes, file I/O, network, logging or environment variables. Module state is constants and compiled regexes; `WorldState` keeps per-instance caches only.

## Verification
- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/validators/`
