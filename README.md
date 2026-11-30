# Coding Task Factory

An automated, closed-loop 6-stage pipeline that generates, validates, and audits **Harbor v0.25.x** feature-development tasks from a pinned upstream repository (`pallets/click` @ `8.5.1`).

## Architecture

```text
[Stage 1: Repo Profiler & Commit Pinner]
   Clone pallets/click -> Checkout 8.5.1 (cf19179e8e2fd54c601378cec9e0d21bb12b6fb1)
   AST module/symbol extraction + baseline pytest inventory
        |
        v
[Stage 2: Diversity-Constrained Feature Planner]
   5 distinct Click subsystems & patterns + automated upstream non-existence check
        |
        v
[Stage 3: Isolated Dual-Track Synthesizer]
   Track A (Spec Author): Public 6-section instruction.md (zero private leaks)
   Track B (Oracle Author): Git worktree reference fix.patch + pytest suite + JSON manifests
        |
        v
[Stage 4: Harbor v0.25.0 Packager & Static Pre-Flight]
   Render task.toml, Dockerfile, solve.sh, test.sh + verify git apply --check & harbor lint
        |
        v
[Stage 5: Harbor Verifier & Bounded Self-Repair]
   harbor run -a nop (0.0) + harbor run -a oracle (1.0) + determinism (-k 2)
        |
        v
[Stage 6: AST Spec-to-Test Contract Linter & Mutation Audit]
   100% tested symbols/exceptions documented; 0% private helper leaks;
   4 AST semantic mutants per task verified against live Harbor oracle runs
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for full details.

---

## Pinned Target Repository

- **Repository**: `https://github.com/pallets/click` (`BSD-3-Clause`)
- **Release Tag**: `8.5.1`
- **Commit SHA (`base_commit`)**: `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`
- **Container Stack**: `python:3.11.11-slim`, `flit-core==3.12.0`, `pytest==9.2.0` (100% offline test execution)

---

## Quickstart

### Prerequisites
- Python 3.11+ (`uv` recommended)
- Running Docker daemon (`docker info`)

### Setup
```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/harbor --version
```

### Run End-to-End Pipeline
```bash
# Built-in deterministic AST synthesis (no external API keys required)
.venv/bin/factory pipeline

# Or run with a live LLM provider (auto-selects GEMINI_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY)
export GEMINI_API_KEY="..."
.venv/bin/factory pipeline --provider gemini
```

### Individual Stage Commands & Direct Harbor Checks
```bash
.venv/bin/factory profile
.venv/bin/factory plan
.venv/bin/factory generate
.venv/bin/factory validate
.venv/bin/factory audit

# Direct Harbor verification on any generated task
.venv/bin/harbor lint tasks/task_01_byte_size_param_type
.venv/bin/harbor run -p tasks/task_01_byte_size_param_type -a nop -k 1 -o jobs/task_01_nop -y
.venv/bin/harbor run -p tasks/task_01_byte_size_param_type -a oracle -k 1 -o jobs/task_01_oracle -y
```

---

## 5-Task Subsystem Diversity Matrix

| Task | Directory | Target Subsystem | Engineering Pattern | Key Public API |
|---|---|---|---|---|
| **Task 1** | `tasks/task_01_byte_size_param_type` | `click.types` | Parsing & bounds validation (`ParamType`) | `click.ByteSize`, `ByteSize.format_bytes` |
| **Task 2** | `tasks/task_02_option_constraints` | `click.core` + `decorators` | Declarative cross-parameter constraint engine | `click.OptionConstraint`, `@click.option_constraint`, `Command(..., constraints=...)` |
| **Task 3** | `tasks/task_03_command_json_schema` | `click.formatting` + `core` | Recursive introspection & JSON Schema Draft 2020-12 | `click.format_json_schema`, `Command.to_json_schema` |
| **Task 4** | `tasks/task_04_group_command_aliases` | `click.core` (`Group`) | Command routing, conflict checks & help integration | `Group.add_command(..., aliases=...)`, `Group.get_aliases`, `@group.command(aliases=...)` |
| **Task 5** | `tasks/task_05_clirunner_fs_trace` | `click.testing` | SHA-256 filesystem diffing & invocation history | `FilesystemDiff`, `CliRunner.track_filesystem`, `record_fs_changes`, `record_history` |

---

## Empirical Validation & Audit Results

All metrics below are archived in `validation_evidence/summary_report.json`, `validation_evidence/contract_lint_report.json`, and `validation_evidence/mutation_report.json` alongside raw Harbor logs under `validation_evidence/task_01..05/`:

| Task | `harbor lint` | `nop` Reward | `oracle` Reward | Determinism (`-k 2`) | Contract Lint | AST Mutants Killed |
|---|---|---|---|---|---|---|
| `task_01` | PASS (0 findings) | `0.0` | `1.0` | `[1.0, 1.0]` | PASS (0 leaks) | `4/4` (`100.0%`) |
| `task_02` | PASS (0 findings) | `0.0` | `1.0` | `[1.0, 1.0]` | PASS (0 leaks) | `4/4` (`100.0%`) |
| `task_03` | PASS (0 findings) | `0.0` | `1.0` | `[1.0, 1.0]` | PASS (0 leaks) | `4/4` (`100.0%`) |
| `task_04` | PASS (0 findings) | `0.0` | `1.0` | `[1.0, 1.0]` | PASS (0 leaks) | `4/4` (`100.0%`) |
| `task_05` | PASS (0 findings) | `0.0` | `1.0` | `[1.0, 1.0]` | PASS (0 leaks) | `4/4` (`100.0%`) |

---

## Testing & Linting

```bash
.venv/bin/ruff check src/ tests/
.venv/bin/pytest tests/ -q
```

## Documentation
- [Architecture Deep Dive](docs/ARCHITECTURE.md)
- [Declared Models & Tooling](docs/DECLARED_MODELS.md)
- [Engineering Failure Log](docs/FAILURE_LOG.md)
