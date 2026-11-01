# novelforge/app/api

## Overview

HTTP route layer of the NovelForge FastAPI backend. Each module defines one `APIRouter` and is mounted by `novelforge/app/main.py` with `prefix="/v1"`. Only `projects.py` (`/projects`) and `catalogs.py` (`/catalogs`) add their own router prefix; every other router declares paths as `/{project_id}/...`. The handlers are thin: they validate input with the pydantic schemas in `novelforge/app/models.py`, open the per-project SQLite database, and delegate to domain packages (`novelforge/planning`, `novelforge/memory`, `novelforge/governance`, `novelforge/craft`, `novelforge/control_plane`, `novelforge/coldstart`, `novelforge/world`, `novelforge/db`) or to the runtime classes in `novelforge/app/agent_runtime.py` and `novelforge/app/autopilot_manager.py`. Most handlers are synchronous `def` (run in FastAPI's threadpool); the SSE endpoints are `async`.

## Interface

All paths below are relative to `/v1`. Each module exports a module-level `router`.

| Module | Routes |
| --- | --- |
| `projects.py` | `POST /projects` (201), `POST /projects/setup/suggest` (LLM plot-setting candidates, nothing persisted), `GET /projects`, `GET /projects/{project_id}`, `DELETE /projects/{project_id}` (204, archives) |
| `catalogs.py` | `GET /catalogs/writing-profiles`, `GET /catalogs/genres` |
| `writing_profiles.py` | `GET` and `PATCH /{project_id}/writing-profile` |
| `memory.py` | `POST /{project_id}/capture` (202), `POST /{project_id}/recall`, `GET`/`PATCH /{project_id}/memory/settings`, `GET /{project_id}/memory/health`, `POST /{project_id}/memory/rebuild`, `POST /{project_id}/state`, `GET /{project_id}/bible`, `GET /{project_id}/search/facts` |
| `governance.py` | `POST /{project_id}/check/continuity`, `POST /{project_id}/check/craft`, `GET /{project_id}/reviews`, `GET /{project_id}/staging`, `POST /{project_id}/reviews/{candidate_id}/approve`, `.../reject` (204), `POST /{project_id}/reviews/batch_approve`, `POST /{project_id}/facts/{fact_id}/revert` |
| `orchestrator.py` | `POST /{project_id}/pipeline/run` and `/pipeline/run/stream` (SSE), `POST .../pipeline/batch` and `/pipeline/batch/stream` (SSE), `GET .../pipeline/batches[/{batch_id}]`, `GET .../pipeline/next`, `.../pipeline/stats`, `.../pipeline/runs[/{run_id}]`, `POST .../pipeline/runs/{run_id}/select-candidate` |
| `autopilot.py` | `POST /{project_id}/autopilot/start` (202), `GET .../autopilot/status`, `GET .../autopilot/{session_id}`, `GET .../autopilot/{session_id}/events` (SSE), `POST .../autopilot/{session_id}/resume` (202), `.../degrade`, `.../cancel`, `POST .../autopilot/cleanup`, `POST /{project_id}/seed` (202) |
| `agent.py` | `POST /{project_id}/agent/start` (201), `GET .../agent/sessions`, `GET .../agent/{session_id}`, `POST .../agent/{session_id}/choose`, `GET /{project_id}/story-map` |
| `planning.py` | `POST /{project_id}/planning/windows/generate` (201), `POST .../planning/windows/{decision_id}/approve`, `GET .../chapters/{chapter}/contract`, `.../alignment`, `POST .../chapters/{chapter}/replan` (201), `GET .../chapters/{chapter}/plan-versions`, `GET`/`PATCH .../chapters/{chapter}/draft` |
| `volumes.py` | volumes CRUD plus `POST .../volumes/wizard`, `POST .../volumes/{volume_no}/settle-kr`, `POST .../volumes/{volume_no}/plan` (compatibility entry that delegates to `PlanningService`); `GET`/`PATCH .../chapter-cards`; branches CRUD plus `GET .../branches/{id}/world-state`, `.../merge-preview`, `POST .../branches/{id}/merge` (202) |
| `craft.py` | CRUD for `exemptions`, `foreshadow` (plus `/foreshadow/overdue`, `/foreshadow/dormant`, `/foreshadow/health`), `style-anchors`, and `GET /{project_id}/pacing` |
| `summaries.py` | `GET /{project_id}/summaries`, `PATCH .../summaries/global`, `.../summaries/volumes/{volume_no}`, `.../summaries/chapters/{chapter}` |
| `sessions.py` | `POST`/`GET /{project_id}/sessions`, `GET .../sessions/{session_id}`, `POST .../sessions/{session_id}/end`, `POST`/`GET .../sessions/{session_id}/turns`, `GET .../turns/{turn_id}/stream` (SSE with `Last-Event-ID` replay), `GET .../turns/{turn_id}/events` |
| `cold_start.py` | `POST /{project_id}/cold_start/import` (202; `dry_run=true` returns a split preview, otherwise starts a background job), `GET .../cold_start/jobs[/{job_id}]`, `POST /{project_id}/cold_start` (202, synchronous per-chapter extraction) |
| `reference.py` | `POST /{project_id}/reference/analyze` (202), `GET .../reference/blueprint[/{blueprint_id}]`, `POST .../reference/blueprint/{blueprint_id}/adapt`, `.../apply` |
| `admin.py` | `POST /{project_id}/admin/backup`, `.../rebuild_fts`, `.../add_terms` |

Request and response schemas for these routes live in `novelforge/app/models.py`, not in this package. The shared dependencies come from `novelforge/app/deps.py` (`get_registry`, `ProjectConn`, `ProjectRegistry`).

## Invariants

- Authentication is not enforced here. It is the global `api_key_middleware` in `novelforge/app/main.py` (`NOVELFORGE_API_KEY`; unset means open). No router declares its own auth dependency, and `admin.py` has no role check beyond that key.
- Project existence is the only access check. Handlers call `registry.get(project_id)` or `registry.open_conn(project_id)` and respond `404` for an unknown project. Handlers using `ProjectConn` get a connection that is closed after the request; handlers that call `open_conn` directly must close it in `finally`.
- Error shape: `404` and `409` are rendered by `main.py` as `{"error": {"code", "message", ...}}`. `422` keeps FastAPI's `{"detail": [...]}` with echoed input truncated. Other statuses (`400`, `429`, `500`, `503`) use the default `{"detail": str}`.
- Status code conventions: `409` for state conflicts (another agent or analysis already running, wrong session status, `DecisionConflictError`, `WritingProfileConflict`); `422` for business-rule validation; `429` when `CircuitTripped` fires in `/projects/setup/suggest`; `503` when a planning window generation fails; `400` only in `reference.py`. On `/pipeline/run`, `CircuitTripped` is returned as a normal response with zero `budget_spent`, not an HTTP error.
- Free text that reaches prompts (agent `hints`, reference rewrite hints) goes through `novelforge.app.security.sanitize_user_text`.
- Route ordering matters: static paths are declared before dynamic ones (for example `/projects/setup/suggest` before `/projects/{project_id}`, `/agent/sessions` before `/agent/{session_id}`, `/autopilot/status` before `/autopilot/{session_id}`).
- Canon is not written directly by branch merge: `POST .../branches/{id}/merge` turns branch facts into staging proposals for the review queue.
- `reference.py` serializes analysis start with a module-level `_ANALYZE_LOCK` and refuses to start or apply while the agent has an active run (`project_has_active_run`).

## Side Effects

- Direct writes (with explicit `commit()`) to the per-project SQLite database `novel.db`, covering facts, candidates, volumes, chapter cards, branches, foreshadow, summaries, sessions, turns, and `meta_kv`.
- `projects.py` creates and archives projects through `ProjectRegistry`, which rewrites the `projects.json` registry and creates the `data/<project_id>/` directory.
- Filesystem: draft and chapter text under the project's `l0/` directory (`planning.py` draft `PATCH`, `cold_start.py`, `memory.py` capture); `admin.py` backup copies `novel.db` and `l0/` to `data/<project_id>/backups/<timestamp>/`.
- Background threads (daemon, outside the request): agent sessions (`background=true`), autopilot sessions, cold-start import jobs, and reference analysis. Clients poll status endpoints or read SSE streams.
- LLM calls through `novelforge.control_plane.llm.runtime` gateways with budget accounting. With provider `fake` or no API key they degrade to the fake provider.
- `admin.py` mutates the in-process jieba dictionary (`add_terms`, `rebuild_fts`) and rebuilds the FTS tables.
- Server-Sent Events are emitted by the `/pipeline/*/stream`, `/autopilot/{session_id}/events`, and `/sessions/.../turns/{turn_id}/stream` endpoints.

## Verification

- Run: `uv run pytest -q`
- Narrower: `uv run pytest -q tests/test_security.py tests/test_sessions.py tests/test_admin.py tests/test_autopilot.py tests/test_cold_start.py tests/test_craft.py tests/test_volumes.py tests/test_writing_profiles.py tests/test_agent_v16.py tests/test_planning_service_api_v20.py tests/test_reference_blueprint.py`
