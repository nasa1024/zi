# db

## Overview

The SQLite persistence layer for a single project database (`novel.db`). It owns connection setup, creation of a new database from `schema.sql`, the startup migration gate, rebuilding of the derived full-text indexes, atomic L0 draft-file writes, startup crash sweeps, and an optimistic-lock retry helper. The database path is always an argument supplied by the caller; this package reads no environment variables. (`novelforge/app/deps.py` derives per-project paths as `<NOVELFORGE_DATA or "data">/<project_id>/novel.db`.) The L0 draft files live in `<db dir>/l0/`.

Schema upgrades for existing databases are in [./migrations/README.md](./migrations/README.md).

## Interface

Re-exported by `__init__.py`: `connect`, `init_db`, `rebuild_facts_fts`, `set_meta`, `get_meta`.

`connection.py`

- `connect(db_path) -> sqlite3.Connection`
- `init_db(db_path) -> sqlite3.Connection`
- `init_db_from_conn(conn) -> sqlite3.Connection`: executes `schema.sql` on an existing connection (in-memory fixtures, project creation).
- `set_meta(conn, key, value)`, `get_meta(conn, key)`: `meta_kv` upsert/read.
- `project_content_language(conn)`, `project_tokenizer_context(conn)`, `project_tokenizer_version(conn)`
- `rebuild_facts_fts(conn) -> int`, `index_draft_fts(conn, draft_id, chapter, text) -> int`, `rebuild_drafts_fts(conn) -> dict[str, int]`

`l0.py`

- `atomic_write_l0(l0_dir, filename, text) -> (Path, sha256)`
- `database_file(conn)`, `resolve_draft_path(conn, file_path, *, db_path=None)`, `load_draft_text_by_id(conn, draft_id, *, db_path=None)`, `load_latest_draft_text(conn, chapter, *, db_path=None)`
- `sweep_orphans(conn, l0_dir)`, `sweep_crashed_runs(conn)`, `sweep_stale_batches(conn)`

`write.py`

- `with_retry(fn, *, max_retries=5, delay_ms=100)`

`schema.sql` is the DDL for the current schema version. Table groups: metadata (`meta_kv`, `writing_profile_versions`); entities and world (`entities`, `entity_aliases`, `power_ranks`, `geo_locations`, `timeline_events`, ...); the canon ledger (`facts`, `fact_revisions`) and projections (`knowledge_edges`, `item_ownership`, `gimmick_rules`, `numeric_facts`, ...); narrative craft (`foreshadow`, `beats`, `chapter_cards`, `style_anchors`, `pacing_state`, `chapter_summaries`); layered text (`draft_index`, `l1_atoms`, `l2_scenes`, `scene_vec`); the candidate/review pipeline (`fact_candidates`, `promotion_log`, `review_queue`, `tool_call_log`); FTS5 tables `facts_fts` and `drafts_fts`; structure (`volumes`, `branches`); runs (`pipeline_run`, `draft_batches`, `draft_batch_chapters`, `autopilot_sessions`); chat (`sessions`, `turns`, `turn_events`); and planning (`story_plans`, `story_arcs`, `decision_sets`, `chapter_plan_versions`, `chapter_actuals`, `plan_alignment_reports`, ...).

Subdirectory: [migrations](./migrations/README.md) - versioned upgrade chain `v3` ... `v22`.

## Invariants

- `connect()` applies on every open: `journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=5000`, `temp_store=MEMORY`, `row_factory=sqlite3.Row`. Connections use `sqlite3.connect` defaults for `check_same_thread`; do not share one connection across threads, open one per thread. `init_db_from_conn` sets no PRAGMAs, so the caller must.
- The schema version is `novelforge.SCHEMA_VERSION` (currently `"22"`), stored as `meta_kv.schema_version`. `init_db` treats a missing or zero-size file as new: it runs `schema.sql` and stamps the version, with no migrations. An existing file goes through `migrations.check_and_migrate`, which fails startup if the database cannot reach the current version.
- `schema.sql` is idempotent (`IF NOT EXISTS`) and must stay equivalent to the end state of the migration chain.
- `writing_profile_versions`, `fact_revisions` and `promotion_log` are append-only; triggers abort `UPDATE` and `DELETE`.
- `facts_fts` and `drafts_fts` are derived and rebuildable. `facts_fts` contains only `status='canon'` facts; `drafts_fts` indexes only the latest `revision_round` per chapter, and `index_draft_fts` removes a chapter's old rows first.
- `atomic_write_l0` rejects an `l0_dir` outside its parent project directory and a filename that escapes `l0_dir` (`ValueError`). It writes a temp file in the same directory, flushes, fsyncs, then `os.replace`s. It is atomic per file only; the `draft_index` row and the file are separate operations, which is why `sweep_orphans` exists. There is no directory fsync.
- `resolve_draft_path` resolves relative `draft_index.file_path` against the database directory, never the process CWD, and rejects results outside `<project>/l0`. The `load_*` helpers swallow errors and return `None`.
- `with_retry` retries on `OptimisticLockError` and any `sqlite3.OperationalError`, sleeping `delay_ms/1000 * 2**attempt`, then re-raises the last error. Other exceptions (for example `ProjectionError`) propagate without retry. `facts.version` is the optimistic-lock cursor; there is no in-process mutex or file lock, so writer exclusion relies on WAL, `busy_timeout`, and this retry.
- The sweeps assume no other live process is using the database: `sweep_crashed_runs` turns every `pipeline_run` row with `status='running'` into `crashed`; `sweep_stale_batches` turns `draft_batches` in `running` into `failed` (`detail_json.failure_reason='interrupted'`) and their `pending` `draft_batch_chapters` into `discarded`.

## Side Effects

- `connect()` creates the database file if missing and switches it to WAL, creating `-wal` and `-shm` sidecar files; the journal mode persists in the file.
- `init_db` on a new file runs the full `schema.sql` and writes `meta_kv` (`schema_version`, `tokenizer_version`); it may load user terms into the global tokenizer dictionary. On an existing file it runs migrations (stderr notice when the version changes), then `sweep_orphans(conn, <db dir>/l0)` (deletes stray `*.tmp` files there), `sweep_crashed_runs` and `sweep_stale_batches` (both commit). Sweeps are not run for newly created databases.
- `set_meta` does not commit; `rebuild_facts_fts`, `rebuild_drafts_fts`, the sweeps and `init_db` do. `rebuild_drafts_fts` clears `draft_index.fts_indexed_at`, rereads L0 files and reindexes them.
- `atomic_write_l0` creates `l0_dir` and writes and replaces files on disk.
- Some callers open connections without `connect()` (for example `ProjectRegistry.open_conn` in `novelforge/app/deps.py`, which sets WAL, `foreign_keys` and `busy_timeout` only); do not assume every connection carries every PRAGMA above.

## Verification

- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_migrations.py tests/test_migration_v22.py tests/test_l0_atomic.py`
- Runtime self-check: `uv run pytest -q tests/test_sqlite_runtime.py` runs a concurrent open/close probe in a subprocess to detect interpreters whose SQLite deadlocks (the project documents using uv-managed Python). This check is a test, not code in this package.
