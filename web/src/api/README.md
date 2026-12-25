# api

## Overview
Typed HTTP/SSE client for the NovelForge backend REST API (`/v1/...`, `/health`), the TypeScript contract types that mirror its payloads, and React hooks for the data every screen needs (health, project list, one project). The backend side of these contracts lives in the Python package `novelforge/`.

## Interface
- `client.ts`
  - `api` — object of async methods, one per endpoint, grouped by area:
    - Health and projects: `health`, `listProjects`, `createProject`, `getProject`, `archiveProject`, `suggestSetting`.
    - Catalogs and writing profile: `listWritingProfiles`, `listGenres`, `getWritingProfile`, `updateWritingProfile`.
    - Agent: `startAgent`, `listAgentSessions`, `getAgentSession`, `chooseAgent`, `storyMap`.
    - Reference books: `analyzeReferences`, `getReferenceBlueprint` (returns `null` on error), `adaptReferenceBlueprint`, `applyReferenceBlueprint`.
    - Planning and chapters: `generatePlanningWindow`, `approvePlanningWindow`, `getChapterContract`, `getChapterAlignment`, `replanChapter`, `getChapterDraft`, `updateChapterDraft`, `getChapterPlanVersions`, `listChapterCards`, `updateChapterCard`.
    - Volumes and summaries: `listVolumes`, `createVolume`, `updateVolume`, `settleVolumeKr`, `volumeWizard`, `planVolume`, `summaryBoard`, `updateChapterSummary`, `updateVolumeSummary`, `updateGlobalSynopsis`.
    - Memory and world state: `seed`, `bible`, `searchFacts`, `state`, `getMemorySettings`, `updateMemorySettings`, `getMemoryHealth`, `rebuildMemory`, `foreshadowHealth`.
    - Pipeline: `runPipeline`, `runPipelineStream` (SSE), `runBatch`, `runBatchStream` (SSE), `listDraftBatches`, `getDraftBatch`, `pipelineNext`, `pipelineStats`, `listPipelineRuns`, `getPipelineRun`, `selectCandidate`.
    - Autopilot: `autopilotStart`, `autopilotStatus`, `autopilotCancel`, `autopilotResume`, `autopilotEvents` (SSE over GET).
    - Review queue: `reviews`, `staging`, `approve`, `reject`.
  - `ApiError` (`status`, optional `code`, `details`), `setApiKey` / `getApiKey`.
  - SSE helpers: `parseSSEBuffer`, `dispatchBatchEvent`.
  - Normalizers for loosely-shaped payloads: `normalizeWritingProfileCatalog`, `normalizeGenreCatalog`, `normalizeProjectWritingProfile`, `normalizePlanningWindow`, `normalizeChapterContract`, `normalizeAlignmentReport`, `normalizeReferenceBlueprint`.
  - Reference-book helpers: `REFERENCE_LIMITS`, `decodeReferenceText`, `referenceEncodingIssue`, `referenceTextLength`.
- `hooks.ts` — `useHealth()` -> `{ online, version, loading, refetch }`; `useProject(projectId)` -> `{ project, loading, error, refetch }`; `useProjects()` -> `{ projects, loading, error, refetch, addProject }`; plus result interfaces `UseHealthResult`, `UseProjectResult`, `UseProjectsResult`.
- `types.ts` — type-only module (no runtime code): request/response interfaces and unions for projects and writing profiles, seed/bible/state, pipeline runs and SSE events (`SSEStageEvent`, `PipelineStreamHandlers`), batch drafting (`BatchStreamHandlers`, `DraftBatch*`), agent sessions and story map, reference blueprints, volumes/summaries, memory, planning (`ChapterContract`, `AlignmentReport`, `ChapterPlanVersion`, `GeneratedPlanWindow`), autopilot and review queue.
- `client.test.ts`, `batchStream.test.ts` — vitest specs; not part of the public surface.

## Invariants
- All JSON calls go through one internal `request<T>()`; any non-2xx response throws `ApiError`. Error bodies are parsed in this order: `{ error: { message, code, details|params } }`, `{ message, code }`, FastAPI `{ detail }` (string, validation array or object), raw text, then `statusText`. A 204/empty body resolves to `undefined`.
- Path segments built from user input are wrapped in `encodeURIComponent`; the project id is the first segment of project-scoped routes.
- The base URL is `import.meta.env.VITE_API_BASE ?? ''` (relative by default, relying on the Vite proxy in dev/preview). When an API key is stored it is sent as `Authorization: Bearer <key>`.
- Streaming methods use `fetch` with `Accept: text/event-stream` and read `data: ` lines only; `: ping` comments and malformed JSON lines are dropped. Cancellation is only through the caller's `AbortSignal` (the client creates none). Stream methods throw a plain `ApiError(statusText, status)` on non-2xx without structured `code`/`details`. `autopilotEvents` resolves when the stream ends and rejects on transport errors so callers can fall back to polling.
- `normalize*` functions accept legacy or partial shapes (including `{ items: [] }` envelopes) and always return the typed shape; keep them in sync with `novelforge/` response models when payloads change.
- `REFERENCE_LIMITS` mirrors backend limits (max 3 books, 2,000-3,000,000 characters each, 5-30 chapters, 12,000,000 bytes per file); text length is counted by code point.
- Hooks guard against state updates after unmount or superseded requests with a `cancelled` flag; `useHealth` treats any failure as `online = false`; `useProjects().addProject` upserts by `project_id` and is reconciled by the next `refetch`.

## Side Effects
- Network: `fetch` to the backend for every method; SSE streams for pipeline, batch and autopilot.
- Storage: reads/writes/removes `localStorage` key `nf_api_key` (failures swallowed).
- Hooks fire `health`, `getProject` or `listProjects` on mount and on `refetch`; error text is produced through `userFacingError` from `../utils/uiText`, which in turn imports `ApiError` from here.

## Verification
- Run: `cd web && npx vitest run src/api`
- Full gate: `cd web && npm run check`
