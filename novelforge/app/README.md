# novelforge/app

## Overview

FastAPI application of NovelForge, served as `novelforge.app.main:app`. This package owns process wiring (middleware, error shapes, router mounting), the project registry and per-request database connections, the shared pydantic API schemas, and two long-running runtimes: the durable agent state machine and the multi-chapter autopilot manager. HTTP route handlers are in the `api` subpackage; domain logic is in sibling packages such as `novelforge/planning`, `novelforge/memory`, `novelforge/governance`, `novelforge/craft`, and `novelforge/control_plane`.

## Interface

- Subpackage: [`./api/`](./api/README.md) - 16 router modules mounted under `/v1`.
- `main.py`
  - `app` - `FastAPI(title="zi", version="0.3.0")` with a `lifespan` that calls `get_registry()` at startup. Shutdown does nothing, and no static files are mounted.
  - `api_key_middleware` - HTTP middleware that checks the API key for every path outside `_BYPASS_PATHS`; failure returns `401 {"error": {"code": "unauthorized", ...}}`.
  - CORS middleware (added after the key middleware, so it is outermost) with origins from `NOVELFORGE_CORS_ORIGINS`, defaulting to localhost ports 5173 and 4173.
  - Exception handlers: `404` and `409` render `{"error": {...}}`; `RequestValidationError` returns `422 {"detail": [...]}` with input truncated to 200 characters (containers dropped).
  - Router registration: `projects`, `memory`, `governance`, `orchestrator`, `autopilot`, `volumes`, `cold_start`, `craft`, `sessions`, `admin`, `summaries`, `agent`, `planning`, `catalogs`, `writing_profiles`, `reference`, all with `prefix="/v1"`.
  - `GET /health` - returns `{"status": "ok", "version": "0.3.0"}`, outside `/v1` and exempt from auth.
- `security.py`
  - `_BYPASS_PATHS` - `/health`, `/docs`, `/openapi.json`, `/redoc`.
  - `get_required_api_key()` - reads `NOVELFORGE_API_KEY` on every call (empty means unset).
  - `check_api_key(authorization, x_api_key)` - accepts `Authorization: Bearer <key>` or `X-API-Key`; always true when no key is configured.
  - `sanitize_user_text(text, max_length=10000)` - truncates and replaces prompt-injection patterns with `[已净化]`.
- `deps.py`
  - `ProjectMeta` (dataclass) and `ProjectRegistry` (`create`, `get`, `list_all`, `archive`, `open_conn`).
  - `get_registry()` - process-global lazy singleton.
  - `project_conn` / `ProjectConn` - FastAPI dependency yielding a `sqlite3.Connection` for the `project_id` path parameter and closing it afterwards.
- `models.py` - pydantic v2 request and response schemas only (no tables, no DB access): projects and plot settings, memory and governance, pipeline runs and batches, planning and volumes, branches, autopilot (`AutopilotStartRequest`, `AutopilotSessionInfo`), cold start, summaries, sessions, agent (`AgentStartRequest`, `AgentChoiceRequest`, `AgentSessionResponse`), and reference books. Also `GENRE_VALUES` and `GENRE_GENERATABLE`.
- `agent_runtime.py`
  - `AgentRuntime(registry)` with `start`, `resume`, `get`, `list_sessions`.
  - `AgentCheckpointStore(db_path)` with `load` and `save`; `run_agent_session(...)` is the durable node loop (`prepare`, `choose`, `apply`).
  - `AgentState` (TypedDict), `is_running_in_background(session_id)`, `project_has_active_run(project_id)`, `PROJECT_BUSY_ERROR`, `INTERRUPTED_ERROR`.
- `autopilot_manager.py`
  - `AutopilotSession` (dataclass) and `AutopilotManager` with `start`, `get`, `list_for_project`, `degrade`, `cancel`, `cleanup_stale_sessions`, `subscribe`/`unsubscribe` (SSE queues), `load_db_sessions`, `get_db_session_req`.
  - `get_autopilot_manager()` - double-checked-lock singleton.
- `chapter_suggest.py`
  - `next_chapter_no(conn, project_id)` returns `(next_chapter, last_completed_chapter)`.
  - `assemble_chapter_goal(conn, chapter)` returns `(goal, sources)` built from chapter cards, previous hook, volume synopsis, due foreshadow, and planned beats. The language comes from `get_project_writing_profile(conn, chapter=chapter)` (Chinese on error): English projects get English labels (overdue foreshadowing reads `overdue since chapter N`, upcoming `due in chapter N`) and key-form hook names (`new threat`, "within the first ~100 words"); Chinese output is unchanged. The planned previous-chapter hook line is omitted once `draft_index` already has the previous chapter (its real ending is in the recall pack).

## Invariants

- Only `/health`, `/docs`, `/openapi.json`, `/redoc`, and `OPTIONS` requests bypass the API key. When `NOVELFORGE_API_KEY` is unset or empty, all requests pass (development mode). Auth is a single shared static key; there are no users, tokens, or sessions at the HTTP layer.
- Everything except `/health` is under `/v1`.
- One `ProjectRegistry` per process. Each project is a SQLite file at `<NOVELFORGE_DATA>/<project_id>/novel.db` (default root `data`), indexed by `<NOVELFORGE_DATA>/projects.json`. Connections use `sqlite3.Row`, WAL, `foreign_keys=ON`, and `busy_timeout=5000`.
- A project is schema-migrated once per process on its first `open_conn()`; if the schema version still differs from `SCHEMA_VERSION`, the connection is closed and the error is raised, and the project is not cached as migrated. `ProjectRegistry.create` validates the writing selection before creating any directory.
- `project_conn` always closes its connection, including on error.
- Agent runtime: checkpoints are committed synchronously after each `prepare` and `apply` node; a human choice becomes durable together with the `apply` step that consumes it. Only one driving session per project per process (`_ACTIVE_PROJECTS`); a second driver raises `DecisionConflictError` (surfaced as `409`). The loop is capped at 2000 steps. `planning_horizon` is clamped to the project's maximum. Background errors are stored in `state["background_error"]`, not `last_error`. Background state is process-local; after a restart a session is continued with `resume()`.
- Autopilot: session state lives in memory and is written through to the `autopilot_sessions` table. Rows left as `running` or `degraded` are relabelled `interrupted` when `load_db_sessions` runs. `cancel()` is cooperative (checked before each chapter). A session budget cap or `CircuitTripped` ends with `circuit_broken`; other exceptions end with `error`. Stale sessions (heartbeat older than 3600 s) are marked `error` only when `cleanup_stale_sessions()` is called.
- `chapter_suggest.py` is read-only SQL. `models.py` holds validation schemas only.

## Side Effects

- Import time: `deps.py` reads `NOVELFORGE_DATA`; `main.py` reads `NOVELFORGE_CORS_ORIGINS`; `security.py` reads `NOVELFORGE_API_KEY` at call time.
- Startup creates the `ProjectRegistry` and reads `projects.json`; no background threads are started at startup.
- `ProjectRegistry.create` creates `<data>/<project_id>/novel.db`, initializes the schema and writing profile, writes settings to `meta_kv` and `power_ranks`, and rewrites `projects.json` (also on `archive`). The first open of a project per process may run migrations and `sweep_stale_batches`.
- Daemon threads: `agent-<session_id>` (`AgentRuntime` with `background=True`) and `autopilot-<session_id>` (`AutopilotManager.start`).
- `agent_runtime.py` lazily creates and upserts the `agent_checkpoints` table, writes `sessions` and `turns`, and calls `novelforge/planning` repository functions that write decisions and plans. Chapter generation goes through the orchestrator in `app.api.orchestrator`.
- `autopilot_manager.py` writes `autopilot_sessions`, builds an LLM gateway per chapter through `novelforge/control_plane`, and pushes events to per-subscriber `queue.Queue` objects for SSE.
- LLM and network calls happen indirectly through `novelforge/control_plane` gateways and the planning generators; provider selection comes from environment and project configuration applied by `apply_runtime_env` and `apply_provider_env`.

## Verification

- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_security.py tests/test_sessions.py tests/test_admin.py tests/test_autopilot.py tests/test_agent_v16.py`
