# Coding Task Factory

[![CI](https://github.com/parthbadgire-code/coding-task-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/parthbadgire-code/coding-task-factory/actions/workflows/ci.yml)
[![Pages](https://github.com/parthbadgire-code/coding-task-factory/actions/workflows/pages.yml/badge.svg)](https://parthbadgire-code.github.io/coding-task-factory/)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/parthbadgire-code/coding-task-factory?quickstart=1)

Project page: **https://parthbadgire-code.github.io/coding-task-factory/** (results, live dashboard, and a fresh Harbor run from the last deploy).

An automated, closed-loop pipeline that manufactures [Harbor](https://www.harborframework.com/) (`v0.25.x`) **feature-development benchmarks** from a pinned open-source repository (`pallets/click` **8.5.1**, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`), grades them inside hardened offline Docker containers, repairs failing drafts from real verifier tracebacks, and stress-tests every test suite against AST mutations, shortcut patches, and blind-agent calibration.

The project supports two first-class workflows:
- **Zero-key reproducible baseline (`--provider builtin`)**: builds, verifies, and audits five Click tasks (`tasks/`) plus a sixth showcase task (`examples/live_generated_task_06/`) completely offline with no API keys.
- **Autonomous local or cloud generation (`--live`)**: lets a local **Ollama** model (default `qwen3.5`, zero external keys) or cloud LLM invent brand-new tasks across distinct subsystems, write specs/patches/tests, self-repair via `git worktree` and Docker tracebacks, and run full Harbor + mutation audits in an isolated workspace (`examples/live_pipeline/`).

---

## Results at a glance

| Gate / Artifact | Verified Result | Source / Evidence |
|---|---|---|
| Feature tests (`fail_to_pass`) | **81** atomic tests across 5 tasks + **279** `pass_to_pass` regression checks | [TRACEABILITY_MATRIX.md](docs/TRACEABILITY_MATRIX.md) |
| `nop` baseline (agent does nothing) | **0.0** on 5/5 tasks | [summary_report.json](validation_evidence/summary_report.json) |
| `oracle` (reference patch applied) | **1.0** on 5/5 tasks, and **`[1.0, 1.0]`** on `-k 2` determinism reruns | [summary_report.json](validation_evidence/summary_report.json) |
| `harbor lint --select ALL` | **0 findings**, zero rule ignores across all 6 packages | [test_hardened_sandbox.py](tests/test_hardened_sandbox.py) |
| AST mutation audit (`M1`–`M6`) | **30/30 killed** (`100.0%`, 6 semantic mutants per task) | [mutation_report.json](validation_evidence/mutation_report.json) |
| Shortcut patch red-team | **5/5 caught** (`reward < 1.0`; 3/5 below `0.5`) | [shortcut_audit_report.json](validation_evidence/shortcut_audit_report.json) |
| Spec-to-test contract lint | **5/5 pass**, `0` leaked private helpers in any `instruction.md` | [contract_lint_report.json](validation_evidence/contract_lint_report.json) |
| Blind-agent 4-point calibration | `nop 0.0 < tier1 0.7422 < tier2 0.9131 < oracle 1.0` | [calibration_summary.json](validation_evidence/blind_agent/calibration_summary.json) |
| Task 06 showcase & self-repair | Defective patch (`0.625`) repaired to `1.0`; `4/4` mutants killed | [showcase_report.json](validation_evidence/live_task_06/showcase_report.json) |
| Test suite & linter | **48 passed**, `ruff` clean | `.venv/bin/pytest tests/ -q` |

All Harbor verification, mutation, shortcut, and calibration rewards come from real Docker runs archived under [`validation_evidence/`](validation_evidence/). Open [`validation_evidence/audit_dashboard.html`](validation_evidence/audit_dashboard.html) in a browser for an interactive single-file report.

> **Honest scope notes.** The archived 4-point calibration tiers use scripted reference implementations with deliberate capability gaps (`calibration_mode: offline_reference`), and `examples/live_generated_task_06/` was archived using `deterministic-ast-synthesizer-v1`. Both paths, plus autonomous multi-task synthesis (`--live`), can run against local Ollama (`qwen3.5`) or cloud APIs; see [Autonomous live mode](#3-autonomous-live-mode-local-ollama-qwen35-or-cloud-llms).

---

## The benchmark tasks (`pallets/click` @ `8.5.1`)

Every task branches cleanly from commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` in its own `git worktree`, targets a distinct Click subsystem and engineering pattern, and is verified absent from Click `8.5.1` before synthesis.

| Task | Subsystem | Public API Added | `fail_to_pass` | `pass_to_pass` | Shortcut Caught At |
|---|---|---|---:|---:|---:|
| [`task_01_byte_size_param_type`](tasks/task_01_byte_size_param_type) | `click.types` | `click.ByteSize` / `click.types.ByteSize`: SI (`KB`–`PB`) & IEC (`KiB`–`PiB`) parsing, bounds, `clamp`, `format_bytes` | 17 | 76 | `0.2941` (`units-lite-parser`) |
| [`task_02_option_constraints`](tasks/task_02_option_constraints) | `click.core`, `click.decorators` | `OptionConstraint`, `@click.option_constraint`, `Command(..., constraints=...)` across `COMMANDLINE` / `ENVIRONMENT` | 16 | 60 | `0.375` (`non-none-params-check`) |
| [`task_03_command_json_schema`](tasks/task_03_command_json_schema) | `click.formatting`, `click.core` | `format_json_schema(cmd, *, include_hidden=False)` & `Command.to_json_schema` (Draft 2020-12) | 16 | 51 | `0.5` (`flat-string-schema`) |
| [`task_04_group_command_aliases`](tasks/task_04_group_command_aliases) | `click.core` (`Group`) | `aliases` on `add_command` / `command` / `group`, conflict validation, `get_aliases`, canonical resolution, help rendering | 15 | 66 | `0.4` (`lookup-only-aliases`) |
| [`task_05_clirunner_fs_trace`](tasks/task_05_clirunner_fs_trace) | `click.testing` | `FilesystemDiff`, `CliRunner.track_filesystem`, `Result.fs_diff`, `record_fs_changes`, `record_history` | 17 | 26 | `0.6471` (`name-only-diff`) |

A sixth task, [`examples/live_generated_task_06/task_06_shell_completion_policy`](examples/live_generated_task_06/task_06_shell_completion_policy) (`click.shell_completion`: `CompletionPolicy`, `filter_completions`, `ShellComplete(..., policy=...)`; 8 `fail_to_pass` tests, 26 `pass_to_pass` tests, 4/4 mutants killed), lives outside `tasks/` so the curated submission directory remains strictly five tasks.

---

## End-to-end 7-stage pipeline

```text
  [1. Profile]       Clone pallets/click, dereference 8.5.1^{commit}, AST-index 17 modules,
        │            collect 2,459 baseline pytest node IDs
        ▼
  [2. Plan]          Select distinct subsystems/patterns; reject any symbol/method/kwarg
        │            present in upstream AST or `git grep` (auto-retry in --live mode)
        ▼
  [3. Synthesize]    Track A: 6-section instruction.md (public contract only, zero patch view)
        │            Track B: git worktree edits -> solution/fix.patch + test_<slug>.py + p2p
        │            Local gate: verify nop fails, oracle passes, contract lints cleanly
        ▼
  [4. Package]       Render templates/ -> task.toml, Dockerfile, solve.sh, test.sh
        │            Static pre-flight: `git apply --check`, disjoint JSONs, `harbor lint --select ALL`
        ▼
  [5. Verify]        Harbor Docker runs: nop == 0.0, oracle == 1.0, oracle -k 2 == [1.0, 1.0]
        │            Bounded traceback self-repair loop (up to 3 retries) on failure
        ▼
  [6. Audit]         Contract Linter (100% tested API in spec, 0 private _helper leaks)
        │            6 AST Mutants/task (M1-M6) + 5 Shortcut Patches + Blind-Agent Calibration
        ▼
  [7. Report]        Map instruction.md requirements -> tests -> mutant/shortcut/tier catchers
                     Emit docs/TRACEABILITY_MATRIX.md & validation_evidence/audit_dashboard.html
```

### How each stage guarantees benchmark quality

1. **Stage 1 — Repository Profiling & Commit Pinning ([`stage1_profiler.py`](src/factory/stage1_profiler.py))**
   - Clones `pallets/click` into `.cache/repos/click` and dereferences tag `8.5.1^{commit}` via `git rev-parse` + `git cat-file -t` to confirm a 40-character commit object (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).
   - Parses every module in `src/click/` with Python `ast` into [`artifacts/repo_profile.json`](artifacts/repo_profile.json) (17 modules) and runs `pytest --collect-only` to catalog all `2,459` baseline node IDs in [`artifacts/baseline_tests.json`](artifacts/baseline_tests.json).
2. **Stage 2 — Diversity & Non-Existence Gate ([`stage2_planner.py`](src/factory/stage2_planner.py))**
   - Enforces non-overlapping subsystems and patterns across tasks (`run_stage2_plan` for the curated 5-task matrix; `plan_live_blueprints` / `plan_live_blueprint` for autonomous LLM planning).
   - Verifies that `new_symbols` do not appear anywhere in the full Click AST or `git grep`, and `new_methods_or_kwargs` do not exist inside modules derived from `target_files`. In `--live` mode, enforces bare Python identifiers across blueprint symbol/kwarg/exception fields (`str.isidentifier()`) and feeds real file/test lists plus collision diagnostics back for retries.
3. **Stage 3 — Isolated Dual-Track Synthesis ([`stage3_synthesizer.py`](src/factory/stage3_synthesizer.py))**
   - **Track A** authors the 6-section specification (`instruction.md`) from the `TaskBlueprint` and public AST signatures only—never seeing the oracle implementation—and in `--live` mode retries once if any required blueprint identifier is omitted.
   - **Track B** applies source changes inside a temporary `git worktree`, extracts `solution/fix.patch`, validates against forbidden network imports and Click's `ALLOWED_IMPORTS` (`tests/test_imports.py`) / zero-warning rules, and enforces locally before packaging that **0%** of `fail_to_pass` tests pass on unpatched `base_commit` and `pytest` exits `0` (`returncode == 0`) across `fail_to_pass` + `pass_to_pass` after patching (with up to 3 local self-repair retries in live mode; individual test outcomes are graded in Harbor via JUnit XML).
4. **Stage 4 — Packaging & Static Pre-Flight ([`stage4_packager.py`](src/factory/stage4_packager.py))**
   - Renders [`templates/`](templates/) into each Harbor package (`task.toml`, `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh`), checks clean `git apply --check`, enforces disjoint `fail_to_pass.json` / `pass_to_pass.json`, and runs `harbor lint --select ALL` (`0` findings).
5. **Stage 5 — Harbor Docker Verification & Traceback Self-Repair ([`stage5_verifier.py`](src/factory/stage5_verifier.py))**
   - Runs real Harbor trials (`nop`, `oracle`, and `oracle -k 2` determinism). If a trial fails, diagnoses the failure kind and sends `verifier/test-stdout.txt` + `agent/oracle.txt` tracebacks back into a bounded self-repair loop (`max_repair_retries = 3`), archiving patches and tracebacks under `validation_evidence/self_repair_traces/` and sanitizing host paths via `sanitize_trial_artifacts()`.
6. **Stage 6 — Anti-Leak, Semantic Mutation, Shortcut & Blind-Agent Audits**
   - **Contract Linter ([`stage6_auditor.py`](src/factory/stage6_auditor.py))**: AST-parses `test_*.py` and `solution/fix.patch` to ensure every tested symbol, kwarg, and `pytest.raises(...)` exception appears in `instruction.md`, while zero private `_helper` symbols leak into `instruction.md`.
   - **AST Mutation Harness ([`stage6_auditor.py`](src/factory/stage6_auditor.py))**: Applies `fix.patch` in a worktree and injects 6 syntactic/semantic mutants per task (`M1_boundary_flip`, `M2_error_suppression`, `M3_constant_perturbation`, `M4_branch_omission`, `M5_return_none_or_empty`, `M6_boolean_logic_flip`, skipping equivalent `is None` guards), grading each mutant via `harbor run -a oracle` (`reward < 1.0` required).
   - **Shortcut Red-Team ([`stage6_redteam.py`](src/factory/stage6_redteam.py))**: Grades one deliberately lazy/incomplete solution per curated task in Harbor to verify shortcuts cannot score `1.0`.
   - **Blind Calibration ([`blind_agent.py`](src/factory/blind_agent.py), [`blind_calibration.py`](src/factory/blind_calibration.py))**: Runs `FactoryBlindAgent`—which verifies `test ! -e /solution && test ! -e /tests` inside the agent container—across 4 curve points (`nop < tier1 < tier2 < oracle`).
7. **Stage 7 — Traceability & Monochrome Audit Dashboard ([`traceability.py`](src/factory/traceability.py), [`stage7_reporter.py`](src/factory/stage7_reporter.py))**
   - Validates that every `B*`/`E*` requirement ID in `instruction.md` maps to at least one test and every test maps back cleanly, correlates which mutants/shortcuts/calibration tiers each test caught from archived `verifier/test-stdout.txt` logs, and renders [`docs/TRACEABILITY_MATRIX.md`](docs/TRACEABILITY_MATRIX.md) and [`validation_evidence/audit_dashboard.html`](validation_evidence/audit_dashboard.html).

---

## Container hardening & grading contract

- **Reproducible image ([`Dockerfile.j2`](templates/Dockerfile.j2))**: Digest-pinned `python:3.11.11-slim@sha256:081075da...` base, pre-installed `flit-core==3.12.0` and `pytest==9.2.0`, Click installed editable during image build so runtime containers need zero network access.
- **Isolated `separate` verifier ([`task.toml.j2`](templates/task.toml.j2))**: Agent runs as non-root `user = "agent"` with `network_mode = "no-network"`. Only `artifacts = ["/workspace/click/src/click"]` is exported to a fresh `environment_mode = "separate"` root verifier container containing the hidden tests.
  - **Platform note on `no-network`**: Harbor `0.25.0` checks the Docker host VM kernel for `CONFIG_NFT_FIB_INET` (`docker.py`). On Linux / Windows WSL2 kernels with that option enabled, `harbor run` boots containers offline; on **macOS Docker Desktop** (LinuxKit, where `# CONFIG_NFT_FIB_INET is not set`), Harbor `0.25.0` rejects `harbor run` for `network_mode = "no-network"` while `harbor lint`, Stage 1–4 `git worktree` verification, contract lint, and AST mutant generation run normally.
- **Anti-tamper & two-phase scoring ([`test.sh.j2`](templates/test.sh.j2))**:
  1. `enforce_source_hygiene()` rejects symlinks, `conftest.py`, `sitecustomize.py`, `usercustomize.py`, `.pth` files, and non-`.py` artifacts (other than `py.typed`) in the exported `src/click/` tree.
  2. **Regression gate**: runs `pass_to_pass.json` first; any failure writes `0.0` immediately.
  3. **Feature grading**: runs `fail_to_pass.json` with `--junitxml` and writes `round(passed / total, 4)` (wrapped in `try/except` so `/logs/verifier/reward.txt` always receives a finite float).

---

## Quick start

**No local setup:** click the Codespaces badge above. The [devcontainer](.devcontainer/devcontainer.json) installs everything (Python 3.12, Harbor, Docker-in-Docker) and profiles Click, so `pytest`, `factory report` and `harbor run` work as soon as setup finishes. No API keys are needed.

**Locally:** requires Python 3.11+, [`uv`](https://docs.astral.sh/uv/), and a running Docker daemon for `harbor run` validation/audit commands.

```bash
git clone https://github.com/parthbadgire-code/coding-task-factory.git
cd coding-task-factory

uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/harbor --version

# Run once on a fresh clone (clones Click 8.5.1 into .cache/ and indexes AST/tests)
.venv/bin/factory profile
```

*(On Windows, use `.venv\Scripts\` instead of `.venv/bin/`.)*

### 1. Verify tests, lint, and reports locally (no Docker, < 1 min)

```bash
.venv/bin/ruff check src/ tests/
.venv/bin/pytest tests/ -q
.venv/bin/harbor lint --select ALL tasks/task_01_byte_size_param_type
.venv/bin/factory report
open validation_evidence/audit_dashboard.html   # xdg-open on Linux, start on Windows
```

### 2. Run the offline deterministic pipeline (zero API keys)

```bash
# Stages 1-6 across tasks/task_01..05 (Harbor Docker nop/oracle/-k 2, 30 mutants, 5 shortcuts)
.venv/bin/factory pipeline --provider builtin

# Offline 4-point blind-agent calibration + Stage 7 matrix/dashboard
.venv/bin/python -m factory.blind_calibration --mode reference
.venv/bin/factory report

# Dynamic 6th task showcase + live Harbor traceback self-repair demo
.venv/bin/python -m factory.live_showcase --provider builtin --run-repair-demo --run-mutations
```

Individual stages can also be run standalone:

```bash
.venv/bin/factory profile | plan | generate | validate | audit | report
.venv/bin/factory audit --task task_03        # single task
.venv/bin/factory audit --skip-shortcuts      # skip shortcut red-team
.venv/bin/factory audit --skip-mutations      # contract lint only, no Docker
```

### 3. Autonomous `--live` mode (local Ollama `qwen3.5` or cloud LLMs)

Pass `--live` to let an LLM autonomously invent new tasks across distinct Click subsystems, implement patches and pytest suites, verify locally in `git worktree`s, and run Docker Harbor + AST mutation audits in an isolated directory (`examples/live_pipeline/` by default, leaving `tasks/` intact).

#### Option A — 100% local Ollama (`qwen3.5`, zero external API keys)

Make sure `ollama serve` (plus Docker on a Linux/WSL2 host for `harbor run` stages) is running:

```bash
ollama list                         # confirm exact local tag, e.g. qwen3.5 or qwen3.5:9b
.venv/bin/factory profile

# Use Ollama ONLY to generate new tasks, and run the rest of the pipeline as before:
.venv/bin/factory plan --live --provider ollama --model qwen3.5 --num-tasks 2 --subsystems click.formatting,click.exceptions
.venv/bin/factory generate --live --provider ollama --model qwen3.5
.venv/bin/factory validate --live --provider builtin   # Docker Harbor check without LLM repair
.venv/bin/factory audit --live

# Or run Stages 1-6 together in one command:
.venv/bin/factory pipeline \
  --live \
  --provider ollama \
  --model qwen3.5 \
  --num-tasks 2 \
  --subsystems click.formatting,click.exceptions

# Single-task dynamic showcase (add --validate-harbor --run-mutations on Linux/WSL2 Docker):
.venv/bin/python -m factory.live_showcase --provider ollama --model qwen3.5

# Local blind-agent grading with Ollama qwen3.5 (isolated output preserves archived evidence):
.venv/bin/python -m factory.blind_calibration --tasks task_01 --provider ollama --tier1-model ollama/qwen3.5 --tier2-model ollama/qwen3.5 --output-dir examples/live_pipeline/blind_agent
```

#### Option B — Cloud providers (`.env`)

```bash
cp .env.example .env                # set GEMINI_API_KEY, GROQ_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY

.venv/bin/factory pipeline --live --provider gemini --num-tasks 3
.venv/bin/python -m factory.live_showcase --provider gemini --validate-harbor --run-mutations
.venv/bin/python -m factory.blind_calibration --mode live --provider gemini
```

---

## LLM providers & configuration

Implemented in [`llm.py`](src/factory/llm.py) and [`config.py`](src/factory/config.py). Every call logs model, stage, latency, status, and token usage to [`artifacts/telemetry.jsonl`](artifacts/telemetry.jsonl). Leading `<think>...</think>` reasoning preambles and markdown fences are stripped automatically before JSON schema validation (while `<think>` literals inside payload strings are preserved). For Ollama, `generate_json` inlines `$defs`, sends strict `response_format={"type": "json_schema", ...}` constraints (with `json_object` fallback on HTTP 400), and hints explicitly on retry if a model echoes schema metadata instead of data.

| Provider (`--provider`) | Default Model | Env Config | API Key Required? |
|---|---|---|---|
| `ollama` | `qwen3.5` | `OLLAMA_MODEL`, `OLLAMA_BASE_URL` / `OLLAMA_HOST` (default `http://localhost:11434/v1`), `OLLAMA_TIMEOUT_SEC` (`600s`) | **No** |
| `gemini` | `gemini-4-hydrogen` | `GEMINI_API_KEY` or `GOOGLE_API_KEY`, `GEMINI_MODEL`, `GEMINI_THINKING_LEVEL` | Yes |
| `groq` | `openai/gpt-oss-120b` | `GROQ_API_KEY`, `GROQ_MODEL` | Yes |
| `openai` | `gpt-4.1` | `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_BASE_URL` | Yes |
| `anthropic` | `claude-sonnet-4-20250514` | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Yes |
| `builtin` | `deterministic-ast-synthesizer-v1` | None (100% offline reproducible catalog) | **No** |
| `auto` | Auto-selected | Uses first configured cloud key (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `ANTHROPIC_API_KEY`), else falls back to `builtin` | Depends |

Global timeout override for any provider: `LLM_TIMEOUT_SEC=<seconds>`.

---

## Repository layout

```text
tasks/                       5 curated Harbor tasks (81 fail_to_pass, 279 pass_to_pass)
examples/                    task_06 showcase + default --live workspace (examples/live_pipeline/)
src/factory/
  config.py                  Central FactoryConfig, LLMConfig, pinned SHA & image digest
  cli.py                     `factory` CLI (profile, plan, generate, validate, audit, report, pipeline)
  stage1_profiler.py         Repo clone, tag dereferencing, AST indexing, baseline test discovery
  stage2_planner.py          Curated 5-task matrix + live multi-task AST planner & non-existence gate
  stage3_synthesizer.py      Dual-track Track A/B synthesis, worktree runner, local self-repair
  stage4_packager.py         Jinja2 task rendering, patch check, `harbor lint --select ALL`
  stage5_verifier.py         Harbor nop/oracle/determinism verification & traceback repair loop
  stage6_auditor.py          Spec-to-test AST contract linter & 6-operator mutation harness
  stage6_redteam.py          Curated lazy-shortcut patch evaluator
  stage7_reporter.py         Markdown traceability matrix & single-file HTML audit dashboard
  traceability.py            Requirement ID parser & coverage invariant validator
  blind_agent.py             Harbor BaseAgent seeing strictly instruction.md & /workspace/click
  blind_calibration.py       4-point calibration runner (`offline_reference` and `live_llm`)
  live_showcase.py           Single-task live synthesis + repair demo CLI
  llm.py                     Unified Gemini / Groq / OpenAI / Anthropic / Ollama / builtin client
templates/                   Jinja2 templates (task.toml, Dockerfile, solve.sh, test.sh)
tests/                       48 unit & integration tests
validation_evidence/         Archived Harbor trials, JSON reports, repair traces & audit_dashboard.html
docs/                        ARCHITECTURE.md, FAILURE_LOG.md, DECLARED_MODELS.md, TRACEABILITY_MATRIX.md
.github/workflows/ci.yml     Clean-machine Ubuntu QA workflow
.github/workflows/pages.yml  Project page deploy + live Harbor run
.devcontainer/               Codespaces setup (Docker-in-Docker)
site/                        Project page source
scripts/cloud_check.py       nop/oracle check used by the Pages workflow
```

Each packaged task follows the Harbor `v0.25.0` structure:

```text
task_XX_<slug>/
  task.toml                  metadata, base_commit, license, separate verifier, no-network, artifacts
  instruction.md             6-section agent specification (zero private helper leaks)
  environment/Dockerfile     digest-pinned image + Click base_commit + non-root USER agent
  solution/                  solve.sh + solution/fix.patch
  tests/                     test.sh + test_<slug>.py + fail_to_pass.json + pass_to_pass.json
```

---

## Continuous integration & documentation

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on pushes to `main` and `feat/**` and on pull requests: it installs the package cleanly on Ubuntu, executes `factory profile`, runs `ruff check` and all `48` `pytest` tests, validates every packaged task with `harbor lint --select ALL --json`, verifies `factory report` reproduces [`TRACEABILITY_MATRIX.md`](docs/TRACEABILITY_MATRIX.md) and [`audit_dashboard.html`](validation_evidence/audit_dashboard.html) byte for byte, and scans for disallowed strings. Containerized `harbor run` grading results are archived under [`validation_evidence/`](validation_evidence/).

[`.github/workflows/pages.yml`](.github/workflows/pages.yml) publishes the project page from [`site/`](site/) on every push to `main`. Before deploying it runs `nop` and `oracle` on one task through Harbor on a fresh runner ([`scripts/cloud_check.py`](scripts/cloud_check.py)) and shows the result on the page. Run it by hand from the Actions tab to check any of the five tasks.

Supporting project docs:
- [ARCHITECTURE.md](docs/ARCHITECTURE.md) — stage-by-stage guarantees and verifier design
- [FAILURE_LOG.md](docs/FAILURE_LOG.md) — 12 real failures diagnosed during engineering and the safeguards added for each
- [DECLARED_MODELS.md](docs/DECLARED_MODELS.md) — full model, SDK, and tooling inventory
- [TRACEABILITY_MATRIX.md](docs/TRACEABILITY_MATRIX.md) — requirement-to-test-to-mutant traceability table

## Targeting another repository

`FactoryConfig` ([`config.py`](src/factory/config.py)) centralizes repository URL, release tag, pinned SHA, license, Docker base image, and tool pins. Stages 1–7 operate on Python `ast` and `pytest`, so adapting the pipeline to another pytest-based Python codebase is primarily configuration + template updates alongside either new curated blueprints or `--live` LLM synthesis. Supporting non-Python repositories (`zod`, `jsoncpp`) would require swapping the AST profiler/mutant adapter and container test runner template.

## License note

Generated tasks derive from `pallets/click` (`BSD-3-Clause`) at commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`, recorded in each package's `task.toml`.
