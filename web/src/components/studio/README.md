# components/studio

## Overview
Authoring-studio panels that talk to the backend through `api` from `../../api/client`. Most are mounted by the workspace route pages (`pages/workspace/*`) or the project shelf (`pages/StudioPage.tsx`); `Studio.tsx` is a legacy tabbed workbench that composes several panels but is not imported by any route, page or `src/App.tsx` at the time of writing.

## Interface
Used by routed pages:
- `CreateProjectModal.tsx` — default `CreateProjectModal({ open, onClose, onCreated })`; exports `CreateProjectModalProps` and `CreateProjectCreatedOptions { reference?: boolean }`. Three-step wizard (modes: manual, generate, reference) over `api.listWritingProfiles`, `api.listGenres`, `api.suggestSetting` and `api.createProject`. Used by `pages/LandingPage.tsx` and `pages/StudioPage.tsx`; `onCreated(project, options)` receives `{ reference: true }` in reference mode.
- `ReferenceWorkbench.tsx` — default `ReferenceWorkbench({ projectId, contentLanguage?, onChanged })`. Upload 1-3 `.txt` reference books, background analysis, blueprint preview, adaptation, apply, then start the agent (`getReferenceBlueprint`, `analyzeReferences`, `adaptReferenceBlueprint`, `applyReferenceBlueprint`, `startAgent`, `listAgentSessions`). Used by `pages/workspace/PlanWorkspacePage.tsx`.
- `AgentPanel.tsx` — default `AgentPanel({ projectId, contentLanguage?, onChanged })`. Starts and recovers agent sessions, shows the story map and decision options (`listAgentSessions`, `storyMap`, `getAgentSession`, `startAgent`, `chooseAgent`). Session identity lives in the `?session=` URL query.
- `VolumesPanel.tsx` — default `VolumesPanel({ projectId, onChanged })`. Volume/OKR management (`listVolumes`, `createVolume`, `updateVolume`, `settleVolumeKr`, `volumeWizard`).
- `MemoryPanel.tsx` — default `MemoryPanel({ projectId })`. Memory settings, health and rebuild (`getMemorySettings`, `getMemoryHealth`, `updateMemorySettings`, `rebuildMemory`). Used by `pages/workspace/SettingsWorkspacePage.tsx`.
- `SettingOptionCards.tsx` — default `SettingOptionCards({ candidates: PlotSetting[], selectedIdx, onPick })`; pure presentation, used by `CreateProjectModal`.

Legacy workbench (only referenced by `Studio.tsx`):
- `Studio.tsx` — default `Studio(StudioProps)`; exports `StudioProps { activeProjectId, onSelectProject, onRequestCreate, projects, projectsLoading, projectsError, onRefetchProjects }`. Ten tabs (agent, seed, bible, state, search, reviews, volumes, summaries, memory, pipeline); only the active tab is mounted.
- `BatchDraftPanel.tsx` — default `BatchDraftPanel`; exports `BatchDraftPanelProps { projectId, mode, nCandidates, qualityCheck, disabled, onBusyChange, onChanged }`. Multi-chapter batch drafting over `api.runBatchStream`.
- `SummariesPanel.tsx` — default `SummariesPanel({ projectId })`. Editable global synopsis, volume and chapter summaries (`summaryBoard`, `updateChapterSummary`, `updateVolumeSummary`, `updateGlobalSynopsis`).

## Invariants
- Every panel requires a non-empty `projectId`; panels signal server-side changes through `onChanged`, and the parent decides how to refetch (project data is owned by the route shell, not by the panels).
- `AgentPanel` and `ReferenceWorkbench` use `navigate({ search, hash }, { replace: true })` rather than `setSearchParams`, because the latter would drop the `#direction` hash; `?session=` is the session-recovery key.
- Polling is cooperative and cancelled on unmount (alive flag plus `clearTimeout`): `AgentPanel` every 3000 ms while the session has `running_in_background`; `ReferenceWorkbench` every 2500 ms while the blueprint status is `analyzing`.
- `ReferenceWorkbench` apply-then-start is non-atomic: if apply succeeds and the agent start fails, the message states that the plan was applied. The start action is blocked while any session runs in the background; a 409 triggers a session re-query.
- `CreateProjectModal` submits only on step 2 with a ready catalog and no pending request; changing language resets market, format and genre to defaults; in reference mode only the genre is submitted. Edits are guarded with `window.confirm` before being discarded.
- `MemoryPanel` discards stale responses via a request sequence counter plus the active project id.
- In `Studio.tsx`, single-chapter runs, autopilot and batch drafting are mutually exclusive (`busy`, `apActive`, `batchBusy`); a new run aborts the previous `AbortController`, and `AbortError` is not reported as a failure.
- Reference-book limits come from `REFERENCE_LIMITS` in `../../api/client` (max 3 books); uploaded text is decoded in the browser and sent to the API, not persisted locally.

## Side Effects
- HTTP requests through `api`, including writes (create project, seed, volume updates, memory settings and rebuild, summary edits, agent start/choose, reference analyze/adapt/apply) and fetch-based SSE streams (`runPipelineStream`, `autopilotEvents`, `runBatchStream`) in the legacy workbench.
- Timers and polling as listed above; `Studio.tsx` additionally falls back to a 3000 ms `autopilotStatus` poll when its SSE stream drops.
- `CreateProjectModal` registers a window `keydown` listener (Escape closes) while open.
- `window.confirm` dialogs in `CreateProjectModal`, `ReferenceWorkbench` and `MemoryPanel`.
- Imports global CSS from `../../styles` (`studio.css`, `reference-workbench.css`). No `localStorage` use in this directory.

## Verification
- Run: `cd web && npm run check` (no unit tests exist in this directory)
