# db/migrations

## Overview

Versioned schema migrations for a project's `novel.db` (SQLite). Each module `v3.py` ... `v22.py` upgrades a database from the previous version to that version. `__init__.py` holds the registry and the runner. A freshly created database does not use these files: `db/schema.sql` already describes the latest schema and `init_db` stamps `schema_version` directly. Migrations only run against existing databases.

## Interface

- `register(version: str)`: decorator that stores the function in `_MIGRATIONS[version]`. The key is a bare numeric string such as `"22"`.
- `migrate(conn) -> tuple[str, str]`: applies every pending migration and returns `(old_version, new_version)`; equal values mean nothing ran.
- `check_and_migrate(conn) -> None`: startup gate. Returns immediately if `meta_kv.schema_version == novelforge.SCHEMA_VERSION`; otherwise runs `migrate` and raises `RuntimeError` if the result still differs. Prints `[NovelForge] DB 迁移 old → new` to stderr when the version changed.
- `get_db_version(conn) -> str`: reads `schema_version` without migrating (`"1"` if absent).
- `column_exists(conn, table, column)` and `table_exists(conn, table)`: helpers for idempotence guards.
- Per-version contract: every `vN.py` defines `@register("N") def migrate_vN(conn: sqlite3.Connection) -> None`. The return value is ignored.

### Version themes

| Version | Theme |
| --- | --- |
| v3 | `source_fact_id` provenance column and index on world-state projection tables |
| v4 | `pacing_cursor`, `beats` value axis/arc columns, append-only `tool_call_log` |
| v5 | `volumes` and `branches`; `volume_no`/`branch_id` on facts and drafts |
| v6 | `pipeline_run` (crash-recoverable run records) |
| v7 | `sessions`, `turns`, `turn_events` |
| v8 | `autopilot_sessions` (checkpoint resume, heartbeat) |
| v9 | `chapter_summaries`, `volumes.rolling_summary` |
| v10-v11 | `pipeline_run` detail/quality, then token and USD spend columns |
| v12 | foreshadow settlement columns and `foreshadow_log` |
| v13 | `chapter_cards` contract columns and `style_anchors` |
| v14 | `volumes` objective and key results |
| v15 | `scene_vec` JSON-vector fallback table |
| v16 | `sessions.interaction_mode`; planning tables (`story_plans`, `story_arcs`, `arc_milestones`, `decision_sets`, `decision_options`, `plan_revisions`) |
| v17 | `source_decision_id` and replay-lookup indexes |
| v18 | L0/L1/L2 memory lifecycle: draft index, atom evidence columns, status columns |
| v19 | `fact_candidates` provenance (`source_draft_id`); re-runs v18 first |
| v20 | versioned chapter contracts (`chapter_plan_versions`, `chapter_plan_version_beats`, `chapter_actuals`, `plan_alignment_reports`) with backfill |
| v21 | `writing_profile_versions` (append-only), style-anchor rights/language, profile columns on runs and drafts |
| v22 | reader-promise ledger columns on `foreshadow`, `aftermath` beat type and `witnesses_json`, pacing polarity, `draft_batches`/`draft_batch_chapters`, `pipeline_run.batch_id` |

## Invariants

- Registration is by import: `migrate()` lazily runs `from . import v3, ..., v22`, and that list is hard-coded. Adding a version requires a new `vN.py`, an edit to that import line, and bumping `SCHEMA_VERSION` in `novelforge/__init__.py` (currently `"22"`).
- Ordering is numeric (`int(version)`), never lexical. A migration runs only if `int(v) > int(current)`. Each version is committed separately together with its `schema_version` update.
- The version is stored as the string `meta_kv` key `schema_version` (not `PRAGMA user_version`). A missing value is treated as `"1"`.
- Every migration must be idempotent: `CREATE ... IF NOT EXISTS`, `ALTER TABLE ADD COLUMN` only after a `column_exists` check, and `table_exists` guards where a table may be absent. `v18` is deliberately unconditional so it can repair partially built databases, and `v19` re-invokes it. `v22` rebuilds `beats` and `chapter_plan_version_beats` by copy-and-swap and skips a table that is already rebuilt.
- Failure is fail-closed: any exception triggers `conn.rollback()` and `RuntimeError("迁移 →vN 失败: ...")`; `schema_version` stays at the last committed version, and `check_and_migrate` aborts startup. Earlier successful versions remain applied.
- Transaction handling differs by file: `v20` and `v22` open their own `BEGIN IMMEDIATE` (only when not already in a transaction) and avoid `executescript`; `v12`-`v19` use `executescript`, which commits implicitly; `v3`-`v11` and `v21` use plain `execute`. New migrations that need atomic rollback should follow `v20`/`v22`.
- Data-safety defaults: `v21` sets `style_anchors.rights_confirmed` to 0 so legacy anchors are not approved for generation; `v18` marks older `l1_atoms` revisions `superseded` and un-anchorable rows `unanchored`.
- `v22` does not create agent-run or reference-blueprint tables. Those are created lazily outside the migration chain and do not bump `SCHEMA_VERSION`: `agent_checkpoints` by `novelforge/app/agent_runtime.py` and `reference_blueprints` by `novelforge/craft/reference_blueprint.py`.

## Side Effects

- Runs DDL (`CREATE`/`ALTER`/`DROP`/`RENAME`, indexes, triggers) against `novel.db`, plus data updates: `v18` status updates on `l1_atoms`, `v20` backfill of `chapter_plan_versions`/`chapter_plan_version_beats` and `chapter_cards.current_plan_version_id`, `v22` table copy-and-swap.
- Writes `meta_kv.schema_version` and commits after each version.
- Prints a one-line notice to stderr from `check_and_migrate` when the version changed.
- Callers: `novelforge/db/connection.py` `init_db` (existing database files) and `novelforge/app/deps.py` `ProjectRegistry.open_conn` (once per project per process, under a lock, then re-checks `get_db_version`). `db/schema.sql` must be kept equivalent to the end state of this chain.

## Verification

- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_migrations.py tests/test_migration_v22.py`
