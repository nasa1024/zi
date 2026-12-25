# pages

## Overview
Top-level routed pages of the web app. `src/App.tsx` maps `/` to `LandingPage`, `/studio` to `StudioPage` and `/studio/:projectId` to `StudioWorkspacePage`, whose nested routes are the pages in [workspace](./workspace/README.md).

## Interface
- `LandingPage.tsx` — default `LandingPage()`. Marketing page composed of `Nav`, `Hero`, `Marquee`, `Saga`, `Pillars`, `Pipeline`, `Modes`, `Genres`, `Stats`, `CTA`, `Footer` from `../components`, plus `CreateProjectModal`. After creation it navigates to `/studio/<id>/plan` (with `#reference` when the reference option was chosen).
- `StudioPage.tsx` — default `StudioPage()`. Project shelf at `/studio`: uses `useProjects()` and `useHealth()` from `../api/hooks`, `CreateProjectModal`, and `api.listAgentSessions` per project to compute a shelf status (filters: all, needs_decision, ready_to_write, new; sorts: recent, progress, title). Cards link to the project's resume path or `/studio/<id>/plan`.
- `StudioWorkspacePage.tsx` — default `StudioWorkspacePage()`. Renders `WorkspaceShell` and imports `studio.css` and `workspace.css`; requires the `:projectId` route param.
- [workspace](./workspace/README.md) — the five workspace pages (plan, write, world, review, settings).

## Invariants
- Project creation always navigates with `encodeURIComponent(project_id)`; `StudioPage` also calls `addProject` (optimistic insert) and `refetch` to reconcile with the backend.
- Shelf session lookup fails closed: 404/405/501 mean "no session"; any other error marks the session state unknown and no resume path is offered. Stale async results are dropped via an alive flag; the lookup re-runs when `projects` or the refresh key change.
- `LandingPage` activates `.reveal` elements through a single `IntersectionObserver` (threshold 0.16) and disconnects it on unmount.

## Side Effects
- `StudioPage` fetches the project list, health and one agent-session list per project. `LandingPage` and `StudioPage` use `useNavigate`/`Link` only for navigation; no `localStorage`, timers or polling in these three files. They import global stylesheets (`studio.css`, `studio-page.css`, `workspace.css`, `studio-redesign.css`).

## Verification
- Run: `cd web && npm run check` (no unit tests exist in this directory)
