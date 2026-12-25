<div align="center">

# zi

### An AI writing engine that remembers every choice—and turns it into a better next chapter

Local-first infrastructure for long-form fiction, combining **hierarchical memory**, **deterministic continuity**, and **narrative craft** in one auditable writing loop.

[![OpenAI Build Week](https://img.shields.io/badge/OpenAI-Build%20Week%202026-000000)](BUILD_WEEK.md)
[![CI](https://github.com/nasa1024/zi/actions/workflows/ci.yml/badge.svg)](https://github.com/nasa1024/zi/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.136+-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=111)
![Tests](https://img.shields.io/badge/tests-726%20passed-C6F500)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[中文](README.zh-CN.md) · [Build Week evidence](BUILD_WEEK.md) · [Quick start](#quick-start) · [Architecture](#architecture) · [Judge testing guide](docs/submission/JUDGE_TESTING.md)

![zi product home](docs/assets/zi-home.png)

</div>

## The 30-second pitch

Most AI writing tools optimize a single prompt. Long-form fiction is a different systems problem: after dozens of chapters, the model must remember what happened, respect hard world rules, preserve future plans, and still produce a chapter readers want to continue.

zi separates those responsibilities instead of asking one opaque model call to solve everything:

| Long-form failure | zi's response |
|---|---|
| Character powers, possessions, or knowledge drift | Append-only Canon ledger, chapter-time world-state projection, deterministic validators |
| Important events disappear from context | L0 evidence, L1 fact atoms, L2 scenes, entity-first hybrid recall |
| A chapter is consistent but dull | Independent scoring for hooks, pacing, payoff, value shift, and voice |
| Autonomous writing becomes uncontrollable | Durable checkpoints, multi-candidate selection, budget breakers, human/automatic governance |
| The model silently rewrites the world | Models only propose changes; one promotion gate decides what becomes Canon |

The result is an **outline → draft → verify → observe → realign** loop in which every important decision remains inspectable and reversible.

> **Naming note:** the project and submission name is **zi**. The existing Python import path `novelforge`, `NOVELFORGE_*` environment variables, and historical architecture directory are retained for backward compatibility.

## OpenAI Build Week 2026

zi entered Build Week as an existing project and was meaningfully extended during the submission period with Codex and GPT-5.6. The Build Week release closes the outline-driven writing loop across the backend, database, tests, and product UI.

### What was added during Build Week

- A unified planning service for whole-book, volume, and chapter decisions.
- Complete, versioned chapter contracts instead of loose prompt hints.
- Final-draft `actuals` extraction with evidence spans.
- Weighted drift scoring between the plan and the finished chapter.
- Transactional future-window replanning that never mutates Canon.
- Runtime capability negotiation and graceful model fallback.
- A full writing workspace for contracts, candidates, alignment evidence, plan versions, and replan previews.
- 1,500+ lines of focused planning and API tests inside the larger 726-test suite.

| Evidence | Value |
|---|---|
| Build Week commit | [`f8761e6`](https://github.com/nasa1024/zi/commit/f8761e69e16f2525f5c62dd404b45200c3487b34) |
| Commit time | July 16, 2026, 01:54 CST / July 15, 2026, 10:54 PDT |
| Functional delta | 70 files; 11,669 additions; 765 deletions |
| Codex model | `gpt-5.6-sol` |
| Core Codex session | `019f664f-c328-7453-8550-f664e6eead64` |
| Track | Apps for Your Life |

The exact pre-existing/new-work boundary, human decisions, Codex contributions, and commit-SHA mapping are documented in [BUILD_WEEK.md](BUILD_WEEK.md).

## Why it is different

- **Deterministic continuity, not another LLM opinion.** Hard state lives in relational tables and is replayed as of a chapter. Rule violations such as impossible power progression, knowledge without presence, or conflicting item ownership are testable code paths.
- **Memory with provenance.** A promoted fact can be traced back through its candidate, final draft, L0 source, and evidence lines. Derived memory can be rebuilt without rewriting Canon.
- **Plans are hypotheses, not facts.** Future chapter plans are append-only versions. The finished prose produces actuals; drift is measured; only future plans are revised.
- **Local-first by default.** SQLite and the filesystem are enough for the deterministic core and complete UI. External model keys are only needed for live generation.
- **Models are replaceable.** The runtime supports Google Gemini 4 (default when `GEMINI_API_KEY` is set), DeepSeek, Anthropic, OpenAI-compatible services, a deterministic fake provider, and offline hash embeddings.
- **Failure is recoverable.** Atomic draft writes, CAS revisions, durable agent checkpoints, hot backups, SSE replay, and circuit breakers are built in.

## Quick start

### Requirements

- Python 3.13 (uv-managed, via [uv](https://docs.astral.sh/uv/))
- Node.js 22.13+ or 24+
- Git

### 1. Install

```bash
git clone https://github.com/nasa1024/zi.git
cd zi

uv python install 3.13
uv venv --managed-python --python 3.13
uv sync --all-groups
cd web && npm ci && cd ..
```

Use a uv-managed Python. Miniconda/Anaconda's CPython 3.13.12 (SQLite 3.51.1) deadlocks when several threads open and close the same database at once, which freezes the backend under concurrent requests or background agent runs. `tests/test_sqlite_runtime.py` fails on such an interpreter.

### 2. Start the API (port 8787)

Without a model, for the deterministic core:

```bash
uv run uvicorn novelforge.app.main:app --host 127.0.0.1 --port 8787 --reload
```

With a model: copy the template to `.env`, fill in a key (see [Configure a live model](#configure-a-live-model)), and let uv load it. The backend never reads `.env` by itself.

```bash
cp .env.example .env
uv run --env-file .env uvicorn novelforge.app.main:app --host 127.0.0.1 --port 8787 --reload
```

On Windows PowerShell, the bundled script loads `.env` into the process environment and starts the server:

```powershell
.venv\Scripts\Activate.ps1
.\run-backend.ps1
```

Open [http://127.0.0.1:8787/docs](http://127.0.0.1:8787/docs) for interactive API documentation. Verify the service with:

```bash
curl http://127.0.0.1:8787/health
```

`--reload` restarts the process whenever code changes, which interrupts running background agent runs and reference-book analyses. Drop it for long unattended runs.

### 3. Start the Studio (second terminal)

```bash
cd web
npm run dev        # http://127.0.0.1:5173
```

Or build and preview the production bundle:

```bash
cd web
npm run build
npm run preview    # http://127.0.0.1:4173
```

Both proxy `/v1` and `/health` to `127.0.0.1:8787`, so start the API first.

Useful startup variables:

| Variable | Purpose |
|---|---|
| `NOVELFORGE_DATA` | Project data directory, default `./data` (one SQLite database and draft folder per project) |
| `NOVELFORGE_PROVIDER` | `gemini`, `agy`, `deepseek`, `anthropic`, `openai_compat`; `fake` only echoes placeholder text for UI work |
| `NOVELFORGE_API_KEY` | Protects zi's own REST API (not an LLM key). When set, run `localStorage.setItem('nf_api_key', '<key>')` in the browser console and reload the Studio |

With `NOVELFORGE_PROVIDER=agy` on macOS behind a system SOCKS proxy (for example Clash "set system proxy"), set `NO_PROXY=localhost,127.0.0.1` and an explicit `HTTPS_PROXY`. If `.venv` lives on a USB or network disk, copy the harness binary to an internal disk and point `ANTIGRAVITY_HARNESS_PATH` at it to cut the per-call cold start. See the AGY section of [.env.example](.env.example).

### 4. Try the deterministic core without an API key

```bash
curl -s -X POST http://127.0.0.1:8787/v1/projects \
  -H 'Content-Type: application/json' \
  -d '{}'
```

Then use the Studio to load sample world rules, inspect the rendered World Bible, query world state, search facts, review proposals, and explore the planning workspace. Project management, Canon, projections, review, search, and memory health work offline. Live prose generation is the only path that requires an external LLM.

For a focused evaluation path, see the [judge testing guide](docs/submission/JUDGE_TESTING.md).

## Architecture

```mermaid
flowchart LR
    UI["Web Studio / REST / SSE"] --> API["FastAPI"]
    API --> Agent["Durable Agent / Orchestrator"]
    Agent --> Plan["Future routes + chapter contracts"]
    Agent --> Recall["L0 / L1 / L2 hybrid recall"]
    Agent --> Draft["Multi-candidate generation"]
    Draft --> Check["Deterministic validators + craft checks"]
    Check --> Gate{"Single promotion gate"}
    Gate -->|auto / hybrid| Canon["Append-only Canon"]
    Gate -->|human| Review["Review queue"]
    Canon --> State["As-of world state"]
    State --> Recall
    Plan --> Actuals["Actuals / drift / replan"]
    Actuals --> Plan
    Canon --> DB[("SQLite")]
    Recall --> DB
    Plan --> DB
```

### The chapter loop

1. Assemble a stable context from the current contract, as-of Canon state, and layered memory.
2. Generate multiple candidates and score contract adherence, arc progress, prose quality, and cost.
3. Block hard continuity failures; locally revise soft failures; escalate model capability when needed.
4. Atomically save the selected draft. Fact proposals enter governance and cannot directly mutate Canon.
5. Extract evidence-backed actuals from the final draft, score drift, and optionally replan future chapters.

## Implemented capabilities

| Area | Capabilities |
|---|---|
| Planning | Book/volume/chapter route candidates, full contracts, append-only versions, drift scoring, replanning |
| Generation | Multi-candidate drafting, funnel selection, model escalation, quality gates, anchored patch revision |
| Continuity | Power, knowledge, item, numeric, presence validators; branch isolation; as-of replay |
| Memory | L0 evidence, L1 atoms, L2 scenes, chapter/volume/book summaries, FTS5 + BM25 + vector RRF |
| Governance | Auto/human/hybrid promotion, review queue, conflicts, revert, provenance |
| Long tasks | Autopilot, live SSE progress, cancel/resume, checkpoints, automatic degradation |
| Operations | Schema v22 migrations, hot backups, memory/FTS rebuilds, orphan and crashed-run recovery |
| Product | Landing page, writing, planning, world, review, and settings workspaces plus REST API |

## Configure a live model

Copy the placeholder-only environment template:

```bash
cp .env.example .env
```

Example:

```ini
NOVELFORGE_PROVIDER=gemini
GEMINI_API_KEY=your-key-here
```

The Gemini provider targets `gemini-4-argon` through the Gemini API's REST/SSE endpoint with no extra SDK. All three tiers use Gemini 4 and differ by thinking level (`fast=low`, `mid=medium`, `strong=high`). Outputs beyond the 64K per-request cap are continued transparently (long decode), so a single volume-planning call can cover 30 chapters instead of 10. Override any tier with `NOVELFORGE_*_MODEL=model@level`. See [Gemini 4 integration notes](docs/NovelForge/22-Gemini4接入与长输出改造.md).

DeepSeek, Anthropic, and OpenAI-compatible endpoints are also supported. Vector recall uses the offline `HashEmbedder` by default; external embeddings are opt-in through `NOVELFORGE_EMBEDDING_*`. See [.env.example](.env.example) for every setting.

> `NOVELFORGE_API_KEY` is the compatibility name for the variable that protects zi's own REST API. It is not an LLM credential. Never place a real key in source, examples, fixtures, logs, screenshots, or commit messages.

## Core API

All business routes use the `/v1` prefix.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/projects` | Create a project |
| `POST` | `/{pid}/agent/start` | Start the choice-driven creation agent |
| `POST` | `/{pid}/planning/windows/generate` | Generate future route candidates |
| `POST` | `/{pid}/pipeline/run` | Run the full chapter pipeline |
| `GET` | `/{pid}/chapters/{chapter}/alignment` | Inspect actuals, evidence, and drift |
| `POST` | `/{pid}/chapters/{chapter}/replan` | Preview or apply a future replan |
| `GET` | `/{pid}/bible` | Deterministically render the World Bible |
| `POST` | `/{pid}/state` | Query world state at a chapter |
| `POST` | `/{pid}/reviews/{candidate_id}/approve` | Approve a fact proposal (`/reject` rejects it) |
| `GET` | `/{pid}/memory/health` | Inspect memory coverage and alerts |
| `POST` | `/{pid}/memory/rebuild` | Rebuild FTS, L1, L2, and vectors |
| `POST` | `/{pid}/admin/backup` | Create an online backup |

The running `/docs` endpoint is the source of truth for the complete API.

## Subdirectories & System Boundaries

Each code directory carries its own contract (`README.md` with Interface, Invariants, Side Effects, Verification). Start from the package contract and follow its links down.

- **novelforge**: [`novelforge/README.md`](novelforge/README.md) - Python backend (the import path is retained for compatibility); top-level shared contracts, config, IDs, tokenizer and writing profiles, plus:
  - [`app/`](novelforge/app/README.md) - FastAPI app, API-key middleware, `ProjectRegistry`, durable agent state machine, autopilot; routes in [`app/api/`](novelforge/app/api/README.md)
  - [`control_plane/`](novelforge/control_plane/README.md) - chapter orchestrator, batch drafting, budgets and circuit breaker, skill registry; providers and `LLMGateway` in [`control_plane/llm/`](novelforge/control_plane/llm/README.md)
  - [`skills/`](novelforge/skills/README.md) - planning, drafting, checking, extraction, volume-plan and setting skills
  - [`planning/`](novelforge/planning/README.md) - routes, contracts, append-only plan versions, actuals, drift, replan
  - [`memory/`](novelforge/memory/README.md) - L0–L3 memory, as-of recall, embeddings, bible rendering, rebuilds
  - [`validators/`](novelforge/validators/README.md) - deterministic continuity rules
  - [`governance/`](novelforge/governance/README.md) - risk, conflict, promotion gate, commit, revert
  - [`world/`](novelforge/world/README.md) - projections, as-of replay, branches and branch merge
  - [`craft/`](novelforge/craft/README.md) - pacing, hooks, payoff, voice, judging, craft extensions
  - [`coldstart/`](novelforge/coldstart/README.md) - manuscript import and reference-book analysis
  - [`dedup/`](novelforge/dedup/README.md) - duplicate fact-candidate detection
  - [`db/`](novelforge/db/README.md) - SQLite connections, schema, atomic L0 writes, sweeps; migrations in [`db/migrations/`](novelforge/db/migrations/README.md)
- **web**: [`web/README.md`](web/README.md) - React + TypeScript + Vite Studio and landing page; app source in [`web/src/`](web/src/README.md)
- **tools/harness2_zi**: [`tools/harness2_zi/README.md`](tools/harness2_zi/README.md) - offline Harness² optimisation of the chapter pipeline's system prompts: driver CLI, zi adapter and rollout runner, codex improver, frozen A/B evaluator; never imported by `novelforge`
- `third_party/harness2/` - vendored Harness² core (Google LLC, Apache-2.0; only `harness2/core/prompts.py` is modified, see [`NOTICE.md`](third_party/harness2/NOTICE.md)); no contract
- `tests/` - backend pytest suite (no contract; tests only)
- `docs/NovelForge/` - architecture and implementation specs; `docs/submission/` - Build Week submission materials
- `config/` - `bible_seed.yaml` sample world rules (no code)

## Global Invariants

- **Single promotion gate.** Only `novelforge/governance` (`commit_canon`) writes canon facts. LLM output, skills, cold start, branch merge and planning only produce proposals or staged candidates.
- **Deterministic world state.** Hard-state `*_log` tables are written only by `world.projection.apply_state_transition` inside the commit transaction, and are replayed as of a chapter with branch isolation.
- **Plans are not canon.** Planning writes append-only plan versions and never projects into canon; applying a plan window skips drafted or locked chapters.
- **Every model call is metered.** All LLM calls go through `control_plane.llm.LLMGateway`, which enforces the budget ledger and circuit breaker. Provider auto-detection never selects `agy`; it must be chosen with `NOVELFORGE_PROVIDER`.
- **One database per project.** Each project is `<NOVELFORGE_DATA>/<project_id>/novel.db`; `SCHEMA_VERSION` (`"22"`), the migration chain and `db/schema.sql` must agree, and migrations run on first open per process and fail closed.
- **Optimistic draft saves.** Drafts are saved with an atomic L0 file write plus a compare-and-swap on the base revision; the Studio sends `revision_id` and keeps the editor text on `409`.
- **One agent driver per project per process.** Agent checkpoints are committed synchronously; background run state is process-local and sessions resume through the API.
- **API surface.** Every business route is under `/v1`; only `/health` and the docs endpoints sit outside it. When `NOVELFORGE_API_KEY` is set, all other requests (except `OPTIONS`) need `Authorization: Bearer <key>` or `X-API-Key: <key>`; the Studio sends the Bearer form, reading the key from `localStorage` key `nf_api_key`.
- **URL is the Studio's source of truth** for the current project, chapter and workspace view.
- **Language isolation.** The project's writing profile fixes the content language for prompts, tokenization and counting; English text never goes through jieba, and the language cannot change after chapters are drafted.
- **The backend never reads `.env` itself**; settings must be in the process environment (for example `uv run --env-file .env`).

## Global Side Effects

- `NOVELFORGE_DATA` (default `./data`): `projects.json`, per-project `novel.db` with WAL sidecars, L0 draft files and backups.
- Network calls to the configured LLM vendor (Gemini, DeepSeek, Anthropic or an OpenAI-compatible endpoint) and, when opted in, an embeddings endpoint. The `agy` provider starts an Antigravity `localharness` subprocess per call and uses `~/.cache/novelforge/agy_home`.
- Daemon threads for agent runs, autopilot, cold-start imports and reference analysis; `uvicorn --reload` restarts interrupt them.
- SSE streams for pipeline runs, batches, autopilot events and session turns.
- Process-global state: the jieba user dictionary, the ID counter, the default skill registry, `ProjectRegistry` and the autopilot manager.
- Studio: browser `localStorage` (`nf_api_key`), and the Vite dev/preview servers proxy `/v1` and `/health` to `127.0.0.1:8787`.

## System Verification

```bash
# Backend
uv run pytest -q
# 726 passed

# Frontend: types, lint, unit tests, production build
cd web && npm run check
```

The suite covers migrations, atomic writes, branch isolation, state replay, planning transactions, agent checkpoints, memory rebuilds, governance, authentication, SSE, Autopilot, and end-to-end pipelines. GitHub Actions runs the same backend and frontend checks on pushes and pull requests.

## Documentation

Start with [docs/NovelForge/00-总览与阅读指南.md](docs/NovelForge/00-总览与阅读指南.md). Deeper references include the [architecture](docs/NovelForge/01-总体架构.md), [data model](docs/NovelForge/02-存储与数据模型.md), [Canon governance](docs/NovelForge/03-Canon治理与双模式.md), [craft layer](docs/NovelForge/05-网文工艺层.md), [memory pipeline](docs/NovelForge/06-记忆管线与召回.md), and [agent design](docs/NovelForge/21-选择式创作Agent与框架选型.md).

## Security and license

Local `.env` files, databases, drafts, vector indexes, and backups are ignored by Git. Report vulnerabilities according to [SECURITY.md](SECURITY.md). zi is released under the [MIT License](LICENSE).

---

<div align="center">

**Consistency prevents disappointment. Narrative momentum earns the next chapter.**

</div>
