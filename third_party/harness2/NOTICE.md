# Harness² (vendored) — NOTICE

This directory contains a partial copy of **Harness²**, by Google LLC.

- Upstream: https://github.com/google-research/harness2
- Commit: `1cfe254e8d25b15f37048c3730134686abe60335` (2026-10-13)
- License: Apache License 2.0, full text in [`LICENSE`](LICENSE). Upstream ships no `NOTICE` file.
- Copyright 2026 Google LLC. Every vendored source file keeps its original license header.

zi uses it offline only, under `tools/harness2_zi/`, to propose changes to the system prompts of
zi's chapter-generation pipeline. It is not imported by the `novelforge` runtime.
It is not installed as a package: `tools/harness2_zi/_h2.py` puts this directory on `sys.path`,
and also removes the `.env` variables that `harness2/config.py` loads into the environment at import.

## Vendored files

Copied from the upstream commit above. Only `harness2/core/prompts.py` is modified; every other
file is byte-identical to upstream.

| path | status |
|---|---|
| `LICENSE` | unmodified |
| `harness2/__init__.py` | unmodified |
| `harness2/config.py` | unmodified |
| `harness2/core/__init__.py` | unmodified |
| `harness2/core/context.py` | unmodified |
| `harness2/core/judge.py` | unmodified |
| `harness2/core/ledger.py` | unmodified |
| `harness2/core/library.py` | unmodified |
| `harness2/core/prompts.py` | **modified by zi** (see below) |
| `harness2/core/proposer.py` | unmodified |
| `harness2/core/recursion.py` | unmodified |
| `harness2/core/report.py` | unmodified |
| `harness2/core/runmark.py` | unmodified |
| `harness2/core/schedule.py` | unmodified |
| `harness2/core/selection.py` | unmodified |
| `harness2/core/spec.py` | unmodified |
| `harness2/core/tree.py` | unmodified |

Not vendored: `harness2/cli/`, `harness2/substrate/`, `harness2/benchmarks/`, `demo.py`,
`install.py`, `preflight.py`, `scripts/`, `tests/`, `docs/`, `assets/`, `dependencies/`,
`third_party/`, `pyproject.toml`.

## Modifications (Apache-2.0 §4(b))

All in `harness2/core/prompts.py`. Each change is marked with a `# zi:` comment, and a notice was
added below the license header. The `opencode` and `codex` surfaces render the same prompts as
upstream: every output of `propose` / `aggregate` / `compose_round` / `select` / `experience`
was checked to be byte-identical for both surfaces and both prompt packs (`adapt`, `tts`).

1. **New `zi` prompt surface.** Added the module constants `_ZI_FRAME`, `_SURFACE_ZI`,
   `_ZI_INV`, `_ZI_DOM`, `_ZI_GENERALIZE`, `_ZI_TTS_HOW`, `_ZI_AGG_DIMS`, `_ZI_TTS_AGG_JOB`,
   and registered them as `_SURFACE_TEXTS["zi"]`, picked when `SurfaceSpec.name == "zi"`. They
   describe zi's harness: a flat set of `prompts/<pid>.md` files, one system prompt per LLM
   stage. The texts set these rules: the file set stays fixed (no new, deleted, emptied or
   renamed files); `_EN` / `.en` files stay English and the others stay Chinese; output-protocol
   lines (fence labels, JSON keys, chapter markers, placeholders) are kept verbatim; and no
   project-specific names, settings, plot facts or chapter text go into a prompt. The INV levers
   are stage process, output-protocol robustness, length discipline, revision strategy, check
   strictness and use of the contract. The DOM levers are serial-fiction craft: hooks,
   pacing and value shifts, reader promises and payoff, character voice, scene construction
   and genre conventions.
2. **`_SurfaceText` gained optional override fields:** `frame`, `generalize`, `agg_dims`,
   `tts_inv`, `tts_dom`, `tts_generalize`, `tts_how` and `tts_agg_job`, all defaulting to `None`.
   `None` means "use the upstream text", so the `opencode` and `codex` entries are unchanged.
3. **`propose()` (adapt pack).** The opening line ("You are adapting an autonomous agent's
   harness.") and `GENERALIZE` now come from `st.frame` / `st.generalize` when set. Upstream
   `GENERALIZE` asks for workspace facts to be written into the harness. zi's replacement
   forbids that, because zi's prompts are shared by every novel.
4. **`aggregate()` (adapt pack).** The two dimension descriptions ("how the agent works", "what
   a practitioner knows") now come from `st.agg_dims` when set.
5. **`_tts_propose()` (tts pack).** `_TTS_INV`, `_TTS_DOM`, `_TTS_GENERALIZE` and `_TTS_HOW`
   now come from `st.tts_inv` / `st.tts_dom` / `st.tts_generalize` / `st.tts_how` when set. The
   zi variants drop the tool, script, sub-agent and plugin instructions.
6. **`_tts_aggregate()` (tts pack).** The dimension descriptions now come from `st.agg_dims`. The
   inline "YOUR JOB" block moved into a local variable with unchanged wording, and
   `st.tts_agg_job` replaces it when set. The zi variant has no skill or trigger-line wording.

`compose_round()`, `select()` and `experience()` are unchanged. `compose_round()` picks up the
zi rules through the surface block. `select()` and `experience()` take no surface argument, so a
zi adapter steers them through `BenchPrompts` fields.
