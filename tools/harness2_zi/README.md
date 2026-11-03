# tools/harness2_zi

## Overview
Offline optimisation of the system prompts in zi's chapter pipeline, using a vendored copy of [Harness²](https://github.com/google-research/harness2) (Google LLC, Apache-2.0) in [`third_party/harness2/`](../../third_party/harness2/NOTICE.md). Nothing here is imported by the `novelforge` runtime. Changes reach zi only when a person copies an adopted prompt into the `novelforge` source by hand.

Data flow:

1. `run.py optimize` calls `harness2.core.schedule.run_sweep` (library on) or `run_task` (library off) with a `ZiAdapter`, `ZiSubstrate` / `ZI_SURFACE` and one `CodexProposer`. The same proposer serves as the selector.
2. Every rollout is a separate `runner.py` subprocess with its own `NOVELFORGE_DATA` and project DB. The runner applies the harness overrides with `sites.apply_overrides` (a `setattr` on each module constant) and writes the chapters you asked for under locked contracts, using the cost-capped `PROBE` config. It records `events.jsonl`, `trajectory.md`, `chapter_<n>.md` and `run.json`.
3. Harness² builds evidence contexts. `codex exec` edits `context/harness/prompts/<pid>.md`, and `ZiAdapter.validate_tree` accepts or rejects each proposal. The accepted trees are rolled out. With k>1 a blind selector picks among the k finals. With the library on, an experience session writes `EXPERIENCE.md`.
4. You review the selected harness with `adopt-preview` (a diff against the live defaults). Then `eval-aa` measures noise and `eval-ab` runs the frozen A/B in `evaluate.py`, which decides adoption. Both run on the held-out tasks in `tasks_heldout/` by default; the improver never sees those. Harness² itself never compares a harness against base.

## Interface
- CLI `uv run python -m tools.harness2_zi.run <cmd>` ([`run.py`](run.py)):
  - `export-base [--out DIR]`: writes the 16 live default prompts as `DIR/prompts/<pid>.md`. The default directory is `data/harness2/base_harness`.
  - `smoke [--task zh_xuanhuan] [--k 1] [--modes agg] [--chapters 2] [--root DIR] [--keep] [--no-library] [--json]`: a zero-cost end-to-end run through Harness² core, with a fake runner and `smoke.ScriptedProposer`. It exits 0 only when all of the following hold:
    - the selected harness passes `validate_tree` and differs from base;
    - the ledger shows R=4k and P=3k;
    - the selected rollout's `run.json` lists exactly the changed pids;
    - `EXPERIENCE.md` and `INDEX.md` exist.

    Without `--root` it uses a temp dir and deletes it afterwards. It refuses a `--root` that already holds `runs/`.
  - `optimize [--tasks all|zh|en|id,..] [--domains zh,en] [--k 1] [--modes agg[,seq]] [--library on|off] [--chapters 2] [--seed N] [--tag T] [--model M] [--effort high] [--root data/harness2] [--dry-run] [--yes]`: a real run with codex sessions and live AGY rollouts. When it finishes it prints each task's selected harness directory.
  - `eval-aa [--experiment aa]` and `eval-ab --candidate DIR [--experiment ab-<hash>] [--aa-experiment aa] [--min-decided 8] [--min-tasks 3] [--comparisons 1] [--allow-in-sample] [--no-require-aa]` share these flags: `--task-set auto|heldout|train` (`auto` means `tasks_heldout/` when it has tasks), `--tasks`, `--domains`, `--repeats 3`, `--chapters 2`, `--concurrency 2`, `--judge-*`, `--no-judge`, `--fake`, `--eval-root`, `--force`, `--dry-run`, `--yes`. Before it spends anything, `eval-ab` validates the candidate and refuses a task selection that cannot exercise a changed file (an `_EN` file needs an en task).
  - `adopt-preview --candidate DIR`: prints a unified diff of each changed prompt against the live default, with its source location (`novelforge/<module>.py :: ATTR`) and any rule violations. It writes nothing.
  - Exit codes: 0 means ok or dry-run, 1 means a check failed or the candidate is invalid, 2 means a spending command ran without `--yes`.
- [`sites.py`](sites.py) is the single source for prompt sites:
  - `PROMPT_SITES` (60 pids), `EDITABLE_PIDS` (16) and `EVALUATOR_PIDS`; `EVALUATOR_PIDS` never overlaps `EDITABLE_PIDS`.
  - `PROTECTED_TOKENS` with `missing_tokens` / `token_regex` (bare identifiers match on word boundaries, `"key":"a|b"` templates tolerate spaces around `:` and `|`), `base_value`, `export_base`, `read_overrides`, `apply_overrides` and `SiteMatcher`.
  - A pid is `<module under novelforge>.<ATTR>`, and its harness file is `prompts/<pid>.md`.
- [`surface.py`](surface.py) defines `ZI_SURFACE` (`SurfaceSpec(name="zi")`, which selects the zi texts in the vendored `prompts.py`) and `ZiSubstrate`.
- [`adapter.py`](adapter.py) provides `ZiAdapter(root=None, fake=False, chapters=2, timeout=3600, channel=None, ...)`, a `BenchmarkAdapter`. Its methods are `tasks`, `domain_of`, `task_prompt`, `task_files`, `base_harness`, `validate_tree` / `tree_problems`, `execute`, `delivered`, `trajectory`, `deliverable_files` / `deliverable_text`, `score` (structural, bookkeeping only) and `artifacts_intact`. The module also exports `make_bench_spec`, `zi_prompts`, `length_bounds`, `leaked_facts`, `infra_failure`, `base_tree_sha` and `code_sha`.
- [`runner.py`](runner.py) runs one rollout: `python -m tools.harness2_zi.runner --task T --out D [--harness-dir H] [--chapters 2] [--fake]`.
  - Exit 0 means `complete` or `chapter_failed`. Exit 2 means fatal, and `run.json` is still written.
  - `run.json` has `task_id`, `domain`, `mode`, `status`, `ok`, `harness{dir,fingerprint,applied_pids,changed_pids}`, `probe`, `models` and `totals`. Each entry in `chapters[]` has `length{unit,value,target,chars,words,target_range,ratio}`, `language_ok`, `continuity|craft|plan{block,warn}`, `dod`, `revise_*`, `patch_stats`, `tokens`, `usd`, `wall_s`, `llm_calls`, `provider_error_count`, `provider_retry_count`, `budget_trips`, `check_unparseable` and `sites`.
  - `provider_error_count` counts only exceptions that escape `gw.generate` after the gateway's retries. A 429 or 503 that a retry absorbed goes to `provider_retry_count`, which is for reference only. `budget_trips` counts `CircuitTripped`. `check_unparseable` counts continuity or flat-character replies that zi's own `extract_llm_json` cannot read. zi treats both of those as "no findings".
- [`proposer.py`](proposer.py) provides `make_channel()`, which returns `ChannelSpec("opencode", "codex/<model>")`. `CodexProposer` overrides only `_opencode` and runs `codex exec -s workspace-write --ephemeral --ignore-user-config`. Effort is `high` for edit sessions and `medium` for select and experience sessions. `ZI_H2_CODEX_MODEL` and `ZI_H2_CODEX_EFFORT` override them.
- [`evaluate.py`](evaluate.py) is the frozen evaluator: `run_arms`, `aa`, `ab`, `judge_pairs`, `summarize`, `read_rollout`, `adoption_decision`, `aa_calibration`, `changed_pid_coverage`, `task_level_stats`, plus the statistics helpers. `runner_command(task, out, harness, chapters=, fake=)` uses the same runner CLI as the adapter.
- [`tasks/`](tasks) holds the 6 optimisation tasks (copied into every improver context). [`tasks_heldout/`](tasks_heldout) holds 6 different held-out tasks (3 zh, 3 en) that only the A/B uses.
- [`smoke.py`](smoke.py) provides `run_smoke(root, ...)`, which returns a report dict, plus `ScriptedProposer`, `edits_for` and `format_report`.
- Run-dir layout (everything under `data/harness2/`, which is gitignored):
  - `base_harness/prompts/<pid>.md` and `task_sources/<task>/task.json` (copied into every session's `context/source/`).
  - `runs/zi-zi-<mode><k>[-s<seed>][-<tag>]/<task>/`:
    - `summary.json` lives only in the `agg` namespace and holds the status, per-mode `ledger` / `stages`, and `selections`. Next to it, `zi_optimize.json` records the improver identity (`<model>-<effort>`, chapters). When that identity changes, `optimize` renames the old summary to `summary.stale-<time>.json` so the task runs again.
    - `harnesses/<label>/prompts/` and `context/<label>/`.
    - `executions/<label>/` holds `chapter_<n>.md`, `run.json`, `events.jsonl`, `trajectory.md`, `runner.log`, `zi_data/` and the `.adapt_complete` marker.
    - `selection/<mode><k>/selection.json` and `reflection/<mode><k>[.experience]/`.
    - The shared `base<i>` rollouts live in the `agg` namespace.
  - `library/zi/k<k>-<modes>[-s<seed>]` (or `library/zi/<tag>`), then `/<mode>/<domain>/` holding `INDEX.md` and `harnesses/<task>/{harness/,EXPERIENCE.md}`.
  - `audit/<model>-<effort>/<label>.<hash>.{mission,response}.md`, `.meta.json` and `.workspace/`. This is the Proposer cache and audit trail.
  - `eval/<experiment>/`:
    - `experiment.json`, `report.json`, `report.md` and `judge/<left>__<right>.json`;
    - `<arm>/arm.json`;
    - `<arm>/<task>/r<i>/` with the runner outputs plus `_eval_meta.json`.

    The judge cache is `eval/_judge_cache/`.

## Invariants
- **Fixed editable surface.** `validate_tree` rejects proposals that break any of these rules, and lists every problem back to the improver:
  - the harness is exactly the 16 `prompts/<pid>.md` files of `EDITABLE_PIDS`, with nothing added, deleted, emptied or renamed;
  - every `PROTECTED_TOKENS` entry (fence labels, JSON keys, chapter markers, and enum templates as whole lines such as `"severity":"warn|block"`, `"repair_scope":"local|structural"` and `"action":"mention|advance|payoff"`) is kept verbatim. A file that keeps the bare word `block` but rewrites the template as `minor|major` is rejected;
  - no file adds a project fact: an entity name or alias, 12 consecutive CJK characters, or 8 consecutive English words from any task in `tasks/` or `tasks_heldout/` (title, setting, seeded facts, contract text). Text that is already in the default prompt does not count;
  - English-profile files (any attribute segment `EN` or `ENGLISH`, so `_EN_SYSTEM` counts) contain no CJK;
  - each file stays between 0.3x and 2x its default length, and the whole set stays at or under 2x (`ALWAYS_ON_MAX`).

  The zi surface text in `prompts.py` gives the same rule to the improver, because the prompts are shared by every novel.
- **Frozen evaluator (Goodhart boundary).**
  - What stays frozen:
    - `EVALUATOR_PIDS` (the candidate judge and scorer, and the dedup arbiter) are never editable, and the runner fails fatally if a harness overrides one.
    - The probe turns off the quality judge, the dedup LLM arbiter, L2/L3 memory, vector recall and midpoint boost, and sets `n_candidates=1` and `max_revise_loops=1`.
    - `evaluate.py` never imports Harness², `sites` or any editable prompt. Harness overrides exist only inside runner subprocesses, and the judge prompt (codex, read-only sandbox, two orderings) is hard-coded.
  - How a candidate is measured:
    - Deterministic metrics are recomputed with baseline zi code: length deviation in characters for zh and words for en, taken from the task's `writing.content_language`; `language_matches`; and plan alignment against the task contract.
    - AI tone (`novelforge.craft.ai_tone.scan_ai_tone`): `ai_tone` (out-of-band rules per chapter) and `ai_tone_hits` (raw hits over all rules), both lower-is-better, reported but not gated, because the pipeline itself repairs against the same detector.
    - Length is not a quality criterion. `length_dev` is reported but not gated, and the judge prompt (`JUDGE_VERSION` `zi-pairwise-v2`) shows no target or measured length; its seventh dimension is `language` only.
    - The runner's block counts are measured with the candidate's own prompts. `continuity_block` depends on the soft-check and extraction prompts, and `craft_block` on the flat-character prompts. When the candidate changes one of those files, that metric leaves the gate and is only reported. The report warns that checker strictness is then judged only indirectly, through the pairwise judge.
    - `state_degraded` (the settlement block failed) and `extraction_empty` (the final extraction returned no proposals, which leaves the hard validators nothing to check) are gated metrics too.
    - A rollout is invalid as a whole if it has any of these: a provider error that survived the retries, a budget trip, an unparseable check reply, a failed or missing chapter, or a missing `provider_error_count`.
  - Adoption rules:
    - Adoption needs every condition in `adoption_decision`:
      - net chapter wins;
      - task-level significance: tasks won > tasks lost, and a sign test over tasks with p < 0.1 / comparisons. Chapters and repeats within one task are not independent, so the per-chapter Wilson interval and sign test are only descriptive. With 6 tasks the smallest p is 0.031 (6:0), and 5:0 gives 0.0625;
      - `comparisons` is at least the number of real (non-fake) A/B experiments that reference the same A/A (Bonferroni);
      - at least `min_tasks` tasks won (3 in the CLI) and `min_decided` decided pairs (8 in the CLI);
      - no regression beyond the A/A noise band on the gated metrics;
      - a candidate invalid rate no higher than base + max(1 rollout, 5%);
      - a usable A/A: not fake, judged (at least one judged pair), with the same tasks and task contents, chapters, repeats, judge model/effort and judge version as the A/B, and `judge_false_positive` False. A/A reports `judge_false_positive` as None when nothing was judged;
      - every changed pid was called in a valid candidate rollout of the language it needs;
      - no task in the A/B was an optimisation task (same id or same content), unless `--allow-in-sample` is given.
    - Experiments run with `--fake` never adopt.
    - `ZiAdapter.score` is structural bookkeeping and never feeds selection.
- **No grader leaks.** Every text artifact in a run dir passes through `runner.scrub`, which rewrites Harness²'s grader-verdict marker strings and redacts secret values. Harness²'s own tripwires (`assert_no_grader_verdicts`) run on every context it builds.
- **Wiring.** Use one `ChannelSpec` for proposer and selector, or pass `selector_prop`. Otherwise `schedule._selector_for` builds a plain `Proposer` that needs OpenCode. Always `import tools.harness2_zi._h2` before `harness2`.
- **Resume and cache identity.**
  - Harness² resumes a task from `summary.json`.
  - `ZiAdapter.execute` reuses a rollout only when all of these match: the harness fingerprint, mode, chapters, task sha, output fingerprint, `base_tree_sha` (the live defaults of the 16 prompts) and `code_sha` (every `.py`/`.sql` under `novelforge/` plus `runner.py` and `sites.py`, uncommitted edits included). `artifacts_intact` checks the same identity, so the task-level resume from `summary.json` (which calls only `artifacts_intact`) also re-runs after any of them change.
  - A rollout whose `run.json` shows a provider error after retries is never marked complete. `execute` raises (a dead rollout, kept out of the evidence), and the next run re-rolls it. Harness-caused failures, budget trips included, are cached as usual.
  - `optimize` keeps a per-task improver identity in `zi_optimize.json`, and its "skipped on resume" list checks that identity and `artifacts_intact` for each selected rollout.
  - The Proposer cache key is (label, mission, context). It does not include the model or effort, so `optimize` keys `audit/` by `<model>-<effort>`.
  - An eval rollout with `_eval_meta.json` is never re-run, failed ones included, unless `--force` is given. An arm that changes its harness, chapters or fake flag is refused.
- **Cost controls.**
  - `optimize`, `eval-aa` and `eval-ab` print the planned rollouts, chapters, LLM calls, codex sessions (with worst-case retries) and estimated USD, then stop unless `--yes` is given.
  - The USD figure is the mean of earlier live `run.json` files under `data/harness2`. Until those exist it is a rough 0.15 USD per chapter.
  - The hard bound is the per-chapter circuit breaker: `PROBE["max_usd_per_chapter"]` = 0.5 and 150k tokens.
  - Codex runs on the local ChatGPT login and is not billed in USD.
- **Vendoring.** Harness² is vendored from upstream commit `1cfe254` under Apache-2.0, with its `LICENSE` and original headers kept. Only `harness2/core/prompts.py` is modified, and each change is marked `# zi:` and listed in `third_party/harness2/NOTICE.md`. No third-party dependency was added; `_h2.py` puts the source on `sys.path`.

## Side Effects
- Writes go only under `data/harness2/` (or `--root` / `--eval-root`). Each rollout creates a fresh SQLite project DB under `executions/<label>/zi_data/` or `eval/.../r<i>/zi_data/`.
- Temporary files, all removed when the step finishes:
  - the Proposer session dirs (`harness2-prop-*`);
  - the codex `-o` reply files;
  - the judge sandboxes (`h2zi-judge-*`);
  - the default smoke dir (`zi-h2-smoke-*`, kept with `--keep`).
- Subprocesses:
  - one runner per rollout, run in its own process group and killed as a group on timeout (3600 s by default);
  - one `codex exec` per improver or judge session, with a 1800 s or 900 s timeout; a timed-out session's orphaned native codex is reaped with `pkill`.
- Network, only for commands run with `--yes`: live rollouts call the zi provider (AGY / Gemini), and the runner reads `.env` in its own process. Improver and judge sessions call codex (ChatGPT). `smoke`, `export-base`, `adopt-preview`, `--dry-run` and `--fake --no-judge` make no network calls.
- Environment:
  - `_h2` does `setdefault` on `HARNESS2_RUNS_DIR` (to `data/harness2/runs`) and then removes every variable that `harness2.config` loaded from `.env`, so importing this package never switches zi to a real provider.
  - Codex child processes get an environment scrubbed of keys and project variables.
  - Fake runners drop every secret-named variable and force `NOVELFORGE_PROVIDER=fake`.

## Verification
- Run all the harness tests: `uv run pytest -q tests/test_harness2_zi_sites.py tests/test_harness2_zi_runner.py tests/test_harness2_zi_proposer.py tests/test_harness2_zi_evaluate.py tests/test_harness2_zi_smoke.py`. They run offline in about 30 s.
- Zero-cost checks:
  - `uv run python -m tools.harness2_zi.run smoke` runs the full Harness² loop with fake rollouts.
  - `uv run python -m tools.harness2_zi.run eval-aa --fake --no-judge --tasks zh_lishi --repeats 1 --eval-root /tmp/x` runs runner → evaluator on a held-out task with no spending. It reports `judge_false_positive: None`, and a later live A/B will not accept it as calibration.
- Before spending:
  - Run `optimize --dry-run` and `eval-aa --dry-run` and read the plan.
  - Run the real codex smoke once: `ZI_H2_CODEX_SMOKE=1 uv run pytest -q tests/test_harness2_zi_proposer.py -k smoke`.
  - Call `evaluate.judge_pair` once on two short texts to check the strict `--output-schema` path.
- Full suite: `uv run pytest -q`.
