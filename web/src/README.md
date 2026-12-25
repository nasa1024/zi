# web/src

## Overview
Source of the zi web app (React + TypeScript + Vite + react-router-dom). `main.tsx` mounts a data router around `App`, which declares the route table: a marketing landing page, the project shelf, and a per-project workspace with nested pages. All backend communication goes through `api/`; Chinese UI copy is centralized in `utils/uiText.ts`. Stylesheets in `styles/` and Playwright specs in `web/e2e` are outside this contract.

## Interface
- `main.tsx` — creates `createBrowserRouter([{ path: '*', element: <App /> }])` and renders it in `React.StrictMode`, importing `styles/global.css`. A data router is used (instead of `BrowserRouter`) so pages can use navigation blockers (`useBlocker`) for unsaved manuscript edits; keep it a data router.
- `App.tsx` — default `App()` with the route table:

  | Path | Element |
  | --- | --- |
  | `/` | `LandingPage` |
  | `/studio` | `StudioPage` |
  | `/studio/:projectId` | `StudioWorkspacePage` (layout) |
  | `/studio/:projectId` (index) | redirect to `plan` |
  | `/studio/:projectId/write/:chapter` | `WritingWorkspacePage` |
  | `/studio/:projectId/plan` | `PlanWorkspacePage` |
  | `/studio/:projectId/world` | `WorldWorkspacePage` |
  | `/studio/:projectId/review` | `ReviewWorkspacePage` |
  | `/studio/:projectId/settings` | `SettingsWorkspacePage` |
  | `*` | redirect to `/` |

- `vite-env.d.ts` — `vite/client` type reference (enables `import.meta.env`, e.g. `VITE_API_BASE`).

### Subdirectories
- api: [./api/README.md](./api/README.md) - typed REST/SSE client, contract types and data hooks.
- components: [./components/README.md](./components/README.md) - landing sections plus editor, planning, studio and workspace component groups.
- pages: [./pages/README.md](./pages/README.md) - landing page, project shelf and workspace shell page; contains the nested workspace pages ([./pages/workspace/README.md](./pages/workspace/README.md)).
- utils: [./utils/README.md](./utils/README.md) - content counting and Chinese UI label/error mapping.
- `styles/` - CSS only; no contract file.

## Invariants
- Dependency direction is `pages` -> `components` -> `api` / `utils`. The one cycle is deliberate: `api/hooks.ts` uses `userFacingError` from `utils/uiText.ts`, and `utils/uiText.ts` imports `ApiError` from `api/client.ts` only for `instanceof` checks.
- Workspace pages are children of `WorkspaceShell` and read the project via `useWorkspaceOutlet()`; the `?session=` query (unresolved Agent checkpoint) and URL hashes (`#reference`, `#direction`, `#future`, `#candidates`, `#proofread`, `#continue`) are shared state between the shell, flow rail and pages.
- User-visible errors are produced with `userFacingError`; raw backend messages are not shown directly.
- Unsaved edits and in-flight generation block navigation in the writing page; do not bypass the blocker when adding links that leave it.

## Side Effects
- HTTP and SSE traffic to the backend (`VITE_API_BASE`, default relative URL with the Vite dev/preview proxy) and a `localStorage` entry `nf_api_key` for the optional bearer key.
- Browser APIs used by components: `IntersectionObserver`, `scroll` and `keydown`/`beforeunload` listeners, timers for polling, `window.confirm`.

## Verification
- Run: `cd web && npm run check` (typecheck, lint, vitest, build)
