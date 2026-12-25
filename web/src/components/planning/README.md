# components/planning

## Overview
UI pieces for the plan workspace and the chapter review panel: chapter-contract inspection, plan-vs-actual alignment reporting, plan version history, future-route ("plan window") generation and the replan dialog. Two components (`PlanWindowBoard`, `ReplanDialog`) call the backend through `api` from `../../api/client`; the rest are pure presentational.

## Interface
- `AlignmentReportPanel.tsx` — default export `AlignmentReportPanel({ report: AlignmentReport | null, loading, onRevise, onReplan, onKeep })`. Shows goal/beat/arc/volume/reveal scores and divergence level; shows an empty-state when `report` is `null` and a spinner when `loading`.
- `ContractInspector.tsx` — default export `ContractInspector({ contract: ChapterContract | null, loading })`. Lists must/forbid/success contract items with status and evidence, beats and target state.
- `PlanVersionTimeline.tsx` — default export `PlanVersionTimeline({ versions: ChapterPlanVersion[] })`. Newest-first list; returns `null` for an empty array.
- `PlanWindowBoard.tsx` — default export `PlanWindowBoard({ projectId, defaultStartChapter, onChanged })`. Calls `api.generatePlanningWindow(projectId, { start_chapter, horizon, hints, candidate_count: 3 })` and `api.approvePlanningWindow(projectId, decision_id, optionId?)`; invokes `onChanged()` after an approval.
- `ReplanDialog.tsx` — default export `ReplanDialog({ projectId, chapter, open, onClose, onApplied })`. Calls `api.replanChapter(projectId, chapter, { mode: 'patch' | 'replan', horizon, preserve_locked: true, reason, apply: false })` and then `api.approvePlanningWindow(...)`; invokes `onApplied()` when the replan is applied (or when the preview returns no window).

## Invariants
- Replanning is two-phase: the dialog always requests `apply: false` first and only applies after the author explicitly approves the recommended option; locked chapters are preserved (`preserve_locked: true`).
- `PlanWindowBoard` clamps `start_chapter` to an integer >= 1 and resets its generated window and error when `defaultStartChapter` or `projectId` changes.
- `AlignmentReportPanel` uses `report.level` when it is one of `normal|minor|major|severe`, otherwise infers it from `divergence_score` (<0.15, <0.3, <=0.5, else severe) and clamps the score to 0-1.
- Error text is produced through `userFacingError` in `../../utils/uiText`; raw backend errors are not shown directly.
- Contract and plan strings are localized through `../../utils/uiText` label helpers; Chinese keys pass through unchanged.

## Side Effects
- `PlanWindowBoard` and `ReplanDialog` issue HTTP requests (LLM-backed planning generation and decision approval) that create durable plan decisions/versions on the backend. All other components have no side effects.

## Verification
- Run: `cd web && npm run check` (no unit tests exist in this directory)
