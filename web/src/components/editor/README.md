# components/editor

## Overview
Presentational building blocks of the writing workspace: the chapter manuscript editor with its generation-progress panel, and the candidate-draft comparison list. Neither component talks to the backend; the owning page (`pages/workspace/WritingWorkspacePage.tsx`) supplies all state and callbacks.

## Interface
- `ChapterEditor.tsx` — default export `ChapterEditor(props: ChapterEditorProps)`. Controlled textarea editor (`text`, `onChange`, `onSave`, `onGenerate`, `textareaRef`) plus status flags (`dirty`, `canSave`, `saving`, `saveMessage`, `generating`, `awaitingGenerationSettlement`, `generationFinished`, `canEdit`, `canContinue`) and optional `generationStages: SSEStageEvent[]`, `generationError`, `onCancelGeneration`, `onContinue`, `targetWords`, `goal`, `contentLanguage`. Derives a progress percentage, ETA and per-stage rows from the latest `SSEStageEvent.detail` (`progress*`, `eta_seconds`, ...) or, when absent, from the count of `ok`/`completed` stages over the known stage list (`recall`, `plan`, `candidates`, `draft`, `check`, `plan_alignment`, `gate`, `plan_reconcile`, `settle`, `quality`). Word/character count comes from `countContentUnits` in `../../utils/contentCount`.
- `CandidateProofs.tsx` — default export `CandidateProofs({ detail, contentLanguage, selecting, onSelect, readOnlyReason })`. Renders the candidates of a `PipelineRunDetail` as "Version A/B/..." cards with ratio/quality scores and expandable excerpts; calls `onSelect(index)` when an author picks a candidate.
- `ChapterEditor.test.ts`, `CandidateProofs.test.ts` — vitest specs (static-markup rendering); not part of the public surface.

## Invariants
- Both components are controlled and stateless with respect to persisted data; `ChapterEditor` has no local text state, `text` is always the caller's value.
- `CandidateProofs` returns `null` unless `detail` has more than one candidate; its expanded-set resets whenever `detail.run_id` changes. `readOnlyReason` (non-blank) is expected to disable selection.
- `onCancelGeneration` only stops waiting for the SSE stream; the page keeps generation locked until the backend run settles (`awaitingGenerationSettlement` expresses that state).
- Stage names unknown to the local label table fall back to `agentStageLabel` in `../../utils/uiText`.
- Scores are treated as ratios (0-1, shown as percent) for alignment-style values and 0-10 for quality values; non-finite values render as a dash.

## Side Effects
- None on the network or storage. Imports `styles/writing-redesign.css` for styling. `ChapterEditor` binds a keyboard save shortcut inside its textarea handler that invokes `onSave`.

## Verification
- Run: `cd web && npx vitest run src/components/editor`
- Full gate: `cd web && npm run check`
