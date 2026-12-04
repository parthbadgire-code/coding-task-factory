# Coding Task Factory

[![CI](https://github.com/parthbadgire-code/coding-task-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/parthbadgire-code/coding-task-factory/actions/workflows/ci.yml)

A pipeline that generates Harbor (v0.25.x) feature tasks from `pallets/click` 8.5.1, checks that each one actually grades correctly, and audits the tests against broken implementations.

## How it works

```text
1. profile    clone pallets/click, check out 8.5.1, index modules and existing tests
2. plan       pick 5 features in different Click subsystems, check none exist upstream
3. generate   write instruction.md (spec) and, separately, fix.patch + tests (oracle)
4. package    render task.toml, Dockerfile, solve.sh, test.sh; git apply --check, harbor lint
5. validate   harbor run with nop (must be 0.0), oracle (must be 1.0), oracle -k 2
6. audit      contract lint, 6 AST mutants per task, 1 shortcut patch per task
7. report     requirement -> test -> caught-by matrix and HTML dashboard
```

More detail in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Target repo

- `https://github.com/pallets/click` (BSD-3-Clause), tag `8.5.1`
- base commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`
- containers use `python:3.11.11-slim`, `flit-core==3.12.0`, `pytest==9.2.0`; tests run offline

## Setup

Needs Python 3.11+ and a running Docker daemon.

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/harbor --version
```

## Usage

Run everything:

```bash
.venv/bin/factory pipeline                      # built-in generator, no API key needed
GEMINI_API_KEY=... .venv/bin/factory pipeline --provider gemini
```

`--provider auto` picks whichever of `GEMINI_API_KEY` / `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` is set.

Or one stage at a time:

```bash
.venv/bin/factory profile
.venv/bin/factory plan
.venv/bin/factory generate
.venv/bin/factory validate
.venv/bin/factory audit                    # contract lint, mutants, shortcut patches
.venv/bin/factory audit --skip-shortcuts   # skip the shortcut patches
.venv/bin/factory report                   # matrix + dashboard, no Docker needed
```

Running Harbor directly on a task:

```bash
.venv/bin/harbor lint tasks/task_01_byte_size_param_type
.venv/bin/harbor run -p tasks/task_01_byte_size_param_type -a nop -k 1 -o jobs/task_01_nop -y
.venv/bin/harbor run -p tasks/task_01_byte_size_param_type -a oracle -k 1 -o jobs/task_01_oracle -y
```

## Tasks

| Task | Subsystem | What it adds | Public API |
|---|---|---|---|
| `task_01_byte_size_param_type` | `click.types` | parameter type with unit parsing and bounds | `click.ByteSize`, `ByteSize.format_bytes` |
| `task_02_option_constraints` | `click.core`, `decorators` | cross-option constraints | `click.OptionConstraint`, `@click.option_constraint`, `Command(..., constraints=...)` |
| `task_03_command_json_schema` | `click.formatting`, `core` | JSON Schema (2020-12) export for commands | `click.format_json_schema`, `Command.to_json_schema` |
| `task_04_group_command_aliases` | `click.core` (`Group`) | command aliases, with conflict checks and help output | `Group.add_command(..., aliases=...)`, `Group.get_aliases`, `@group.command(aliases=...)` |
| `task_05_clirunner_fs_trace` | `click.testing` | filesystem diffs and invocation history for `CliRunner` | `FilesystemDiff`, `CliRunner.track_filesystem`, `record_fs_changes`, `record_history` |

## Results

From the latest run. Raw Harbor output is under `validation_evidence/`; the summaries are in `summary_report.json`, `contract_lint_report.json`, `mutation_report.json` and `shortcut_audit_report.json`.

| Task | Tests | harbor lint | nop | oracle | `-k 2` | Contract lint | Mutants killed | Shortcut reward |
|---|---|---|---|---|---|---|---|---|
| task_01 | 17 | 0 findings | 0.0 | 1.0 | 1.0, 1.0 | pass | 6/6 | 0.2941 |
| task_02 | 16 | 0 findings | 0.0 | 1.0 | 1.0, 1.0 | pass | 6/6 | 0.375 |
| task_03 | 16 | 0 findings | 0.0 | 1.0 | 1.0, 1.0 | pass | 6/6 | 0.5 |
| task_04 | 15 | 0 findings | 0.0 | 1.0 | 1.0, 1.0 | pass | 6/6 | 0.4 |
| task_05 | 17 | 0 findings | 0.0 | 1.0 | 1.0, 1.0 | pass | 6/6 | 0.6471 |

A shortcut patch passes the audit as long as it scores below 1.0. See [FAILURE_LOG.md](docs/FAILURE_LOG.md#11-shortcut-patches-caught-vs-crushed) for why task_03 and task_05 are allowed to stay at or above 0.5.

Which test covers which spec requirement, and which mutants each test caught, is in [docs/TRACEABILITY_MATRIX.md](docs/TRACEABILITY_MATRIX.md). The same data is in `validation_evidence/audit_dashboard.html` (open it in a browser).

## Development

```bash
.venv/bin/factory profile    # first time only, tests need the Click checkout in .cache/
.venv/bin/ruff check src/ tests/
.venv/bin/pytest tests/ -q
```

## Docs

- [ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [DECLARED_MODELS.md](docs/DECLARED_MODELS.md)
- [FAILURE_LOG.md](docs/FAILURE_LOG.md)
- [TRACEABILITY_MATRIX.md](docs/TRACEABILITY_MATRIX.md) (generated)
