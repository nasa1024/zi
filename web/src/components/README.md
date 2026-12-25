# components

## Overview
React components of the web app. The `.tsx` files directly in this directory are the static marketing sections of the landing page (`pages/LandingPage.tsx`); the subdirectories hold the authoring-studio components used by `/studio` and the per-project workspace routes.

## Interface
Landing sections (no backend calls except `Nav`, which reads engine health through `useHealth` from `../api/hooks`):
- `Nav.tsx` — default `Nav({ onStart })`; anchor links (`#saga`, `#pillars`, `#pipeline`, `#genres`, `#docs`), a `Link` to `/studio` and an engine-online indicator.
- `Hero.tsx` — default `Hero({ onStart })`, exports `HeroProps`.
- `CTA.tsx` — default `CTA({ onStart })`.
- `Footer.tsx`, `Marquee.tsx`, `Pillars.tsx`, `Saga.tsx`, `Stats.tsx` — default exports, no props.
- `Genres.tsx` (`Genres`), `Modes.tsx` (`Modes`), `Pipeline.tsx` (`Pipeline`) — named exports, no props.

Subdirectories:
- [editor](./editor/README.md) — chapter editor with generation progress, and candidate-draft comparison.
- [planning](./planning/README.md) — chapter contract, alignment report, plan version timeline, plan-window board and replan dialog.
- [studio](./studio/README.md) — project shelf and workspace panels (create-project modal, agent panel, memory, volumes, summaries, reference workbench, batch drafting).
- [workspace](./workspace/README.md) — workspace shell, story flow rail and story spine.

## Invariants
- Landing sections are presentational: `onStart` is the only way they open the create-project flow (the modal itself lives in `studio/CreateProjectModal`, mounted by `LandingPage`).
- `Saga` (scroll listener) and `Stats` (`IntersectionObserver` plus counting `setInterval`) must clean up their listeners/timers on unmount; keep that when editing.
- The `.reveal` class used by landing sections is activated by `LandingPage` through an `IntersectionObserver`; sections do not observe themselves.
- Components receive data and callbacks through props or the `useWorkspaceOutlet()` context; they import the API client only where documented in each subdirectory README.

## Side Effects
- `Nav` triggers a `/health` fetch via `useHealth`. `Saga` registers a passive `scroll` listener on `window`; `Stats` starts timers when counters enter the viewport. Everything else is pure rendering.

## Verification
- Run: `cd web && npm run check` (typecheck, lint, vitest, build)
