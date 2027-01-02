# Agent workflow

## Python package management

Use **uv** as the only Python package manager for this repository.

- Source dependencies are declared in `pyproject.toml`; the resolved environment is pinned in `uv.lock`.
- Do not run `pip install`, manually edit `.venv`, or create a second virtual environment.
- Add or change runtime dependencies with `uv add <package>`.
- Add or change test/development dependencies with `uv add --dev <package>`.
- After dependency changes, commit both `pyproject.toml` and `uv.lock`.

## Commands

```powershell
# Create/update the locked Python environment
uv sync --all-groups

# Lint, format-check, and type-check backend Python code
uv run ruff check novelforge tests tools/harness2_zi
uv run ruff format --check novelforge tests tools/harness2_zi
uv run mypy novelforge tools/harness2_zi

# Auto-format backend Python code
uv run ruff format novelforge tests tools/harness2_zi

# Run the backend test suite
uv run pytest -q

# Run the API locally
uv run uvicorn novelforge.app.main:app --host 127.0.0.1 --port 8787
```

## Frontend

The frontend is managed separately with npm from `web/`:

```powershell
cd web
npm ci
npm run typecheck
npm run lint
npm run check
# First-time setup if Chromium is not installed: npx playwright install chromium
# CI runs `npm run build` before `npm run test:e2e` (which serves `dist/` via `vite preview` when `CI` is set)
npm run build
npm run test:e2e
```

## Pre-commit hooks

Install the repository git hooks to run Ruff, mypy, frontend ESLint, and frontend TypeScript type checking on staged changes before committing:

```powershell
uvx pre-commit install

# Run all configured hooks across the repository
uvx pre-commit run --all-files
```
