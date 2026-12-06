# Coding Task Factory

[![CI](https://github.com/parthbadgire-code/coding-task-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/parthbadgire-code/coding-task-factory/actions/workflows/ci.yml)

A pipeline that manufactures [Harbor](https://www.harborframework.com/) (`v0.25.x`) **feature-development tasks** from a pinned open-source repository, proves that each task grades correctly, and then attacks its own test suites to show they cannot be gamed.

It is pinned to `pallets/click` **8.5.1** and produces five tasks, each in a different Click subsystem. The five tasks run offline with no API key. An LLM-backed path exists for generating additional tasks.

## Results at a glance

| Check | Result | Evidence |
|---|---|---|
| Feature tests (`fail_to_pass`) | **81** across 5 tasks, every one mapped to a spec requirement | [TRACEABILITY_MATRIX.md](docs/TRACEABILITY_MATRIX.md) |
| `nop` baseline (agent does nothing) | **0.0** on 5/5 | [summary_report.json](validation_evidence/summary_report.json) |
| `oracle` (reference patch applied) | **1.0** on 5/5, and `1.0, 1.0` on a `-k 2` rerun | [summary_report.json](validation_evidence/summary_report.json) |
| `harbor lint --select ALL` | **0 findings**, no rule ignores, on all 6 packages | `tests/test_hardened_sandbox.py` |
| AST mutants (6 per task) | **30/30 caught** | [mutation_report.json](validation_evidence/mutation_report.json) |
| Shortcut patches (1 lazy solution per task) | **5/5 caught** (score < 1.0), 3 of them below 0.5 | [shortcut_audit_report.json](validation_evidence/shortcut_audit_report.json) |
| Spec-to-test contract lint | **5/5 pass**, 0 private helpers leaked into any spec | [contract_lint_report.json](validation_evidence/contract_lint_report.json) |
| Blind-agent calibration | `nop 0.0 < tier 1 0.7422 < tier 2 0.9131 < oracle 1.0` | [calibration_summary.json](validation_evidence/blind_agent/calibration_summary.json) |
| Unit and integration tests | **46 passed**, `ruff` clean | `.venv/bin/pytest tests/ -q` |

All of the Harbor numbers come from real Docker runs; the raw trial output is archived under [`validation_evidence/`](validation_evidence/). Open [`validation_evidence/audit_dashboard.html`](validation_evidence/audit_dashboard.html) in a browser for an interactive view (single file, no external assets).

> **Honest scope notes.** The calibration tiers are scripted reference implementations with known gaps (`calibration_mode: offline_reference`), not live models. The sixth task under `examples/` was verified with the deterministic built-in provider. Both paths can be re-run against a real model by adding an API key; see [Live LLM mode](#live-llm-mode-optional).

## The five tasks

All five start from the same commit, each in its own `git worktree`, and none depends on another.

| Task | Subsystem | What it adds | Tests |
|---|---|---|---|
| [`task_01_byte_size_param_type`](tasks/task_01_byte_size_param_type) | `click.types` | `click.ByteSize` parameter type: unit parsing (SI and IEC), bounds, clamping, `format_bytes` | 17 |
| [`task_02_option_constraints`](tasks/task_02_option_constraints) | `click.core`, `decorators` | `OptionConstraint` and `@click.option_constraint`: mutually exclusive, required together, at least one, requires | 16 |
| [`task_03_command_json_schema`](tasks/task_03_command_json_schema) | `click.formatting`, `core` | `format_json_schema` and `Command.to_json_schema`: JSON Schema 2020-12 export of a command tree | 16 |
| [`task_04_group_command_aliases`](tasks/task_04_group_command_aliases) | `click.core` (`Group`) | Command aliases with conflict checks, canonical resolution, and help output | 15 |
| [`task_05_clirunner_fs_trace`](tasks/task_05_clirunner_fs_trace) | `click.testing` | `FilesystemDiff`, `CliRunner.track_filesystem`, `record_fs_changes`, `record_history` | 17 |

Every feature is verified absent from Click 8.5.1 before it is planned, so these are new features, not bug fixes.

`examples/live_generated_task_06/` holds a sixth task on an untouched module (`click.shell_completion`). It is kept outside `tasks/` on purpose so the submission set stays at exactly five.

## How it works

```text
1. profile    clone pallets/click, check out 8.5.1, index every module with `ast`, inventory 2,459 existing tests
2. plan       pick 5 features in different subsystems; reject any whose symbols already exist upstream
3. generate   Track A writes instruction.md from the public contract only;
              Track B writes fix.patch and tests in an isolated git worktree
4. package    render task.toml, Dockerfile, solve.sh, test.sh; `git apply --check`; `harbor lint --select ALL`
5. validate   harbor run: nop must be 0.0, oracle must be 1.0, oracle -k 2 must repeat; self-repair on failure
6. audit      contract lint, 6 AST mutants per task, 1 shortcut patch per task, blind-agent calibration
7. report     requirement -> test -> "caught by" matrix, Markdown and HTML dashboard
```

Design decisions worth knowing about (details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)):

- **The spec author never sees the patch.** Track A receives only the blueprint and public signatures, so implementation details cannot leak into `instruction.md`. A contract linter then parses the tests and the patch and fails if any tested symbol, argument, or exception is missing from the spec, or if any private helper appears in it.
- **The grader runs in a separate container.** The agent works as a non-root `agent` user with networking disabled (`network_mode = "no-network"`). Only `src/click` is exported to a fresh root verifier container that holds the hidden tests. Before grading, `enforce_source_hygiene()` rejects `conftest.py`, `sitecustomize.py`, `usercustomize.py`, symlinks, and non-`.py` files in the exported tree.
- **Reward math is strict.** Any `pass_to_pass` regression forces `0.0`. Otherwise the reward is `passed / total` over the feature tests, so partial solutions earn partial credit. The verifier writes a finite float even on a crash, never `null`.
- **Tests are audited, not trusted.** Each mutant and shortcut patch is run through the same Harbor grader; a mutant that still scores `1.0` would expose a gap in the tests. The audit found and closed such gaps (see [FAILURE_LOG.md](docs/FAILURE_LOG.md)).
- **Reproducible by construction.** The base image is digest-pinned, all dependencies are installed at build time, and all five tasks use identical Dockerfiles so Docker builds the layers once.

## Quick start

Requires Python 3.11+, [`uv`](https://docs.astral.sh/uv/), and a running Docker daemon for anything that calls `harbor run`.

```bash
git clone https://github.com/parthbadgire-code/coding-task-factory.git
cd coding-task-factory

uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/harbor --version

.venv/bin/factory profile     # once: clones and pins pallets/click into .cache/ (tests need it)
```

On Windows, use `.venv\Scripts\` in place of `.venv/bin/`.

### 1. Check the repo (no Docker, under a minute)

```bash
.venv/bin/ruff check src/ tests/
.venv/bin/pytest tests/ -q                       # 42 passed
.venv/bin/harbor lint --select ALL tasks/task_01_byte_size_param_type   # 0 findings
.venv/bin/factory report                         # rebuilds the matrix and dashboard from archived evidence
open validation_evidence/audit_dashboard.html    # xdg-open on Linux, start on Windows
```

### 2. Grade one task in Docker (about a minute)

```bash
.venv/bin/harbor run -p tasks/task_01_byte_size_param_type -a nop    -k 1 -o jobs/task_01_nop    -y   # reward 0.0
.venv/bin/harbor run -p tasks/task_01_byte_size_param_type -a oracle -k 1 -o jobs/task_01_oracle -y   # reward 1.0
.venv/bin/harbor view jobs/task_01_oracle                                                             # optional: browse the trial
```

### 3. Run the whole pipeline

```bash
.venv/bin/factory pipeline          # stages 1-6 with the built-in generator, no API key
.venv/bin/factory report            # stage 7
```

This regenerates the five tasks, grades each with `nop`, `oracle`, and `-k 2`, then runs 30 mutants and 5 shortcut patches through Harbor. It takes several minutes, mostly Docker time.

Run a stage on its own:

```bash
.venv/bin/factory profile | plan | generate | validate | audit | report
.venv/bin/factory audit --task task_03        # one task
.venv/bin/factory audit --skip-shortcuts      # skip the shortcut red-team
.venv/bin/factory audit --skip-mutations      # contract lint only, no Docker
```

### 4. Blind-agent calibration and the sixth task

```bash
.venv/bin/python -m factory.blind_calibration --mode reference   # offline tiers, no key needed
.venv/bin/python -m factory.live_showcase --run-repair-demo --run-mutations
```

`--run-repair-demo` injects a defective first-draft patch into the sixth task, so you can watch the pipeline read the container traceback and repair it (`oracle` 0.625 to 1.0). The archived trace is in [`validation_evidence/self_repair_traces/`](validation_evidence/self_repair_traces/).

## Live LLM mode (optional, cloud or local Ollama)

No external key is needed for anything above. You can run completely locally with **Ollama** (`qwen3.5`, zero API keys) or use a cloud provider via `.env`:

```bash
# Option A: 100% local Ollama (zero API key required, isolated under examples/live_pipeline)
.venv/bin/factory profile
.venv/bin/factory pipeline --live --provider ollama --model qwen3.5 --num-tasks 2
.venv/bin/python -m factory.live_showcase --provider ollama --model qwen3.5 --validate-harbor --run-mutations

# Option B: Cloud provider (fill one key in .env)
cp .env.example .env            # GEMINI_API_KEY, GROQ_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY
.venv/bin/factory pipeline --provider gemini            # or: groq | openai | anthropic | ollama | auto | builtin
.venv/bin/python -m factory.live_showcase --provider gemini --validate-harbor
.venv/bin/python -m factory.blind_calibration --mode live --provider gemini
```

`--live` tells `plan`, `generate`, and `pipeline` to invent brand-new tasks across distinct Click subsystems in an isolated directory (`examples/live_pipeline` by default, or `--output-dir <path>`) without overwriting the five curated tasks under `tasks/`. `--provider auto` uses whichever key (or `OLLAMA_MODEL` / `OLLAMA_HOST`) is set and falls back to `builtin`. Every model call is logged to [`artifacts/telemetry.jsonl`](artifacts/telemetry.jsonl) with provider, model, tokens, and latency. Generated code and tests are checked in a throwaway `git worktree` (under two seconds) before any Docker run, and a failed Harbor run feeds its real traceback back to the model for a bounded repair loop. `.env` is git-ignored.

## Repository layout

```text
tasks/                    the 5 submitted Harbor task packages
examples/                 the sixth, dynamically planned showcase task (kept out of tasks/)
src/factory/              the pipeline
  stage1_profiler.py        repo pinning, AST profile, test inventory
  stage2_planner.py         diversity-constrained planner, upstream non-existence gate
  stage3_synthesizer.py     dual-track spec / oracle synthesis, worktree gate
  stage4_packager.py        Harbor package renderer and static pre-flight
  stage5_verifier.py        nop / oracle / determinism runs, traceback self-repair
  stage6_auditor.py         contract linter and AST mutation harness
  stage6_redteam.py         shortcut-patch red-team
  stage7_reporter.py        traceability matrix and HTML dashboard
  blind_agent.py            Harbor agent that sees only instruction.md
  blind_calibration.py      two-tier calibration runner
  live_showcase.py          dynamic sixth task and self-repair demo
  llm.py                    Gemini / Groq / OpenAI / Anthropic / Ollama / built-in client, telemetry
templates/                Jinja2 templates for task.toml, Dockerfile, solve.sh, test.sh
tests/                    unit and integration tests
validation_evidence/      archived Harbor output, reports, and the dashboard
docs/                     architecture, declared models, failure log, traceability matrix
.github/workflows/        clean-machine CI
```

Each task package follows the Harbor layout:

```text
task_XX_<slug>/
  task.toml               metadata, 40-character base_commit, license, timeouts, no-network, artifacts
  instruction.md          the only file the evaluated agent sees (6 sections)
  environment/Dockerfile  digest-pinned image, pallets/click checked out at base_commit
  solution/               solve.sh and fix.patch (the oracle)
  tests/                  test.sh, test_<slug>.py, fail_to_pass.json, pass_to_pass.json
```

## Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push to `main` and `feat/**` and on pull requests. On a fresh Ubuntu runner it installs the project, runs `factory profile` (a clean clone of Click), `ruff`, the full `pytest` suite, `harbor lint --select ALL` on every task, a determinism check that `factory report` reproduces the committed matrix and dashboard byte for byte, and a scan for forbidden terms. CI does not run the Docker grading; those results are the archived runs in `validation_evidence/`.

## Declared models and tools

Full inventory in [docs/DECLARED_MODELS.md](docs/DECLARED_MODELS.md). In short: the five submitted tasks were produced by the deterministic built-in generator (`deterministic-ast-synthesizer-v1`), and the optional LLM path supports Gemini, Groq, OpenAI, Anthropic, and local Ollama (`qwen3.5`). Harbor `0.25.0` and Docker run all grading. Nothing in `tasks/` depends on a live model at grading time.

## Documentation

- [ARCHITECTURE.md](docs/ARCHITECTURE.md): stage-by-stage design and guarantees
- [FAILURE_LOG.md](docs/FAILURE_LOG.md): real failures found along the way, with root causes and the safeguard each one added
- [DECLARED_MODELS.md](docs/DECLARED_MODELS.md): every model, SDK, and tool
- [TRACEABILITY_MATRIX.md](docs/TRACEABILITY_MATRIX.md): requirement to test to mutant, generated by `factory report`

## Targeting another repository

The stages share one `FactoryConfig` ([`config.py`](src/factory/config.py)) holding the repo URL, pinned commit, license, base image, and tool versions. The profiler, planner gate, packager, verifier, linter, mutation harness, and reporter are written against Python's `ast` and `pytest`, so pointing the pipeline at another pytest-based Python project is mostly a configuration and template change. The built-in task catalog and the shortcut profiles are specific to Click 8.5.1; a new repo needs its own, or the LLM path. Supporting `zod` or `jsoncpp` would additionally need a different AST adapter and test-runner template.

## License note

The generated tasks build on `pallets/click` (BSD-3-Clause) at the pinned commit, and each `task.toml` records that license.
