# components/workspace

## Overview
Shared chrome of the per-project workspace route (`/studio/:projectId/*`): the shell with top navigation and health badge, the seven-step story flow rail, and the chapter "story spine" sidebar.

## Interface
- `WorkspaceShell.tsx` — default export `WorkspaceShell()`, the layout element of `Route path="/studio/:projectId"` in `src/App.tsx`. Loads the project with `useProject(projectId)` and engine health with `useHealth()` from `../../api/hooks`, renders the top bar, `StoryFlowRail` and an `<Outlet>`. Also exports `WorkspaceOutletContext { project: ProjectResponse; refetchProjects: () => void }` and the hook `useWorkspaceOutlet()` that child pages use to read it.
- `StoryFlowRail.tsx` — default export `StoryFlowRail({ projectId, currentChapter, workspaceSearch?, currentStep? })`; exports types `StoryFlowStepKey` (`start|direction|future|write|select|proofread|continue`), `StoryFlowStep` (key or zero-based index) and `StoryFlowRailProps`. Accepts English and Chinese step aliases.
- `StorySpine.tsx` — default export `StorySpine({ projectId, chapters: StoryMapChapter[], volumes: VolumeInfo[], currentChapter, workspaceSearch? })`; renders the full scrollable chapter list with collapsible volume groups, a compact jump/filter bar, active-row auto-scroll, and previous/next/latest chapter links.
- `StoryFlowRail.test.ts`, `StorySpine.test.ts` — vitest specs; not part of the public surface.

## Invariants
- The current chapter is resolved from the `:chapter` param or `/write/<n>` in the path; on `/plan` it defaults to `chapter_count + 1`, elsewhere to `max(1, chapter_count)`.
- The current flow step is derived from the pathname plus URL hash (`#candidates`, `#proofread`, `#continue`, `#future`); links and hashes built by the rail and the pages must stay in sync.
- The `?session=<id>` query (unresolved Agent checkpoint) is propagated through all internal links via `workspaceSearch`; new links inside the workspace must keep appending it.
- `StoryFlowRail` normalizes chapters to integers >= 1; the "continue" step links to `write/<chapter + 1>`.
- `StorySpine` injects a synthetic `unplanned` row when the current chapter is missing from `chapters`.
- `WorkspaceShell` must be rendered under a router (uses `Outlet`, `useParams`, `useLocation`).

## Side Effects
- `WorkspaceShell` triggers project and health fetches via the hooks. `StoryFlowRail` scrolls its own list horizontally to center the current step (DOM measurement in `useEffect`) and imports `styles/story-flow.css`. `StorySpine` is purely presentational.

## Verification
- Run: `cd web && npx vitest run src/components/workspace`
- Full gate: `cd web && npm run check`
