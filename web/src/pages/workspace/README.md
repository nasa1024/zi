# pages/workspace

## Overview
Route-level pages rendered inside `WorkspaceShell` (`../../components/workspace/WorkspaceShell.tsx`) for `/studio/:projectId/*`, wired in `src/App.tsx`. Each page reads `{ project, refetchProjects }` from `useWorkspaceOutlet()` and composes panels from `../../components`.

## Interface
Default exports (no props), with their routes:
- `PlanWorkspacePage.tsx` — `plan`. Composes `ReferenceWorkbench`, `AgentPanel`, `PlanWindowBoard` and `VolumesPanel`; passes `projectId` and `onChanged={refetchProjects}`.
- `WritingWorkspacePage.tsx` — `write/:chapter`. Chapter editor, candidate generation and selection, contract/alignment inspector, plan versions, replan dialog and story spine. Composes `ChapterEditor`, `CandidateProofs`, `StorySpine`, `ContractInspector`, `AlignmentReportPanel`, `PlanVersionTimeline`, `ReplanDialog`.
- `WorldWorkspacePage.tsx` — `world`. Story bible, world-state snapshot and fact search at a chosen chapter. Also exports `localizedBibleContent(content, fallbackChapter): string`.
- `ReviewWorkspacePage.tsx` — `review`. Merged review queue and staging list with approve/reject.
- `SettingsWorkspacePage.tsx` — `settings`. Writing-profile editor and `MemoryPanel`.

## Invariants
- Pages must be rendered under `WorkspaceShell`; outside it `useWorkspaceOutlet()` has no context.
- Plan: the reference workbench is open when the hash is `#reference`, or when the book has no chapters, the hash is not `#direction` and no `?session=` is present; `#reference` and `#direction` scroll their sections into view.
- Writing: the chapter comes from the `:chapter` param; `?session=` is preserved on in-app navigation; hashes `#candidates`, `#proofread`, `#continue` select the flow stage (kept in sync with `StoryFlowRail`).
- Writing: navigation is blocked (`useBlocker` plus `useBeforeUnload`) while the draft is dirty, generating, settling, or a candidate is being selected. Generation needs a clean editor; candidate selection is disabled while dirty, viewing history, generating or settling.
- Writing: saves use optimistic locking on `draft.revision_id`; a 409 keeps the editor text and refetches the latest draft. Generation runs `runPipelineStream` with `mode: 'human_gate'`, 3 candidates and quality check on. After a stream is cancelled or ends, the page reconciles by polling `listPipelineRuns` (1500 ms) until a run reaches a terminal state, and keeps the chapter locked until then.
- Writing: contract, alignment and plan-version fetches treat 404/405/501 as "absent" (`null`) and fall back to a contract built from the chapter card and story map.
- Review: queue and staging are loaded in parallel and merged by `candidate_id`; decisions are recorded with actor `web-author`.
- Settings: changes to narrative perspective or tense require `window.confirm` and are re-sent with `confirm_high_risk`; profile and genre catalogs reload when language, format or market change.
- World: `asOf` defaults to `max(1, chapter_count || 1)`; fact search is trimmed and capped at 12 results.

## Side Effects
- Backend reads/writes through `api`: `storyMap`, `listChapterCards`, `getChapterDraft`, `updateChapterDraft`, `getChapterContract`, `getChapterAlignment`, `getChapterPlanVersions`, `listPipelineRuns`, `getPipelineRun`, `runPipelineStream`, `selectCandidate`, `reviews`, `staging`, `approve`, `reject`, `bible`, `state`, `searchFacts`, `getWritingProfile`, `listWritingProfiles`, `listGenres`, `updateWritingProfile`. Review and settings changes call `refetchProjects`.
- Writing attaches a `beforeunload` handler and, while a navigation is blocked, a window `keydown` listener (Escape resets the blocker); it holds an `AbortController` for the generation stream and a polling loop for run reconciliation.
- `scrollIntoView` in the plan page; `window.confirm` in the settings page. No `localStorage` use.

## Verification
- Run: `cd web && npm run check` (no unit tests exist in this directory; end-to-end specs live in `web/e2e`)
