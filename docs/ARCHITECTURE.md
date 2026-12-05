# Architecture Overview

The Coding Task Factory is a deterministic, closed-loop 6-stage pipeline that manufactures, verifies, and audits Harbor `v0.25.x` feature-development benchmarks from a pinned upstream repository (`pallets/click` @ `8.5.1`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).

```text
[Stage 1: Repo Profiler & Commit Pinner]
   Clone pallets/click -> Checkout release tag 8.5.1 (40-char commit SHA)
   Parse src/click/*.py via Python AST -> artifacts/repo_profile.json
   Collect baseline pytest node IDs -> artifacts/baseline_tests.json
        |
        v
[Stage 2: Diversity-Constrained Feature Planner]
   Enforce 5 distinct subsystems & 5 distinct engineering patterns
   Verify upstream non-existence via AST profile + git grep -> artifacts/blueprints/
        |
        v
[Stage 3: Isolated Dual-Track Synthesizer]
   Track A (Spec Author): Generates 6-section instruction.md (public contract only)
   Track B (Oracle Author): Implements feature in isolated git worktree, extracts
                            solution/fix.patch, generates test_*.py + JSON manifests
        |
        v
[Stage 4: Harbor v0.25.0 Packager & Static Pre-Flight]
   Render task.toml, environment/Dockerfile, solution/solve.sh, tests/test.sh
   Verify clean git apply --check, disjoint JSON manifests, zero network imports,
   and `harbor lint` (0 findings)
        |
        v
[Stage 5: Automated Harbor Verifier & Bounded Self-Repair]
   harbor run -a nop    -> requires reward == 0.0 (regressions PASS, feature FAIL)
   harbor run -a oracle -> requires reward == 1.0 (all regressions + feature PASS)
   harbor run -a oracle -k 2 -> determinism check (both trials == 1.0)
   On failure, feed trace into bounded Repair loop (up to N=3 retries)
        |
        v
[Stage 6: AST Spec-to-Test Contract Linter & Mutation Audit]
   Contract Linter: 100% tested public symbols & exceptions documented in instruction.md;
                    0% private _helper leaks from solution/fix.patch
   Mutation Harness: 6 AST mutants per task (M1-M6), each run through Harbor oracle;
                     every mutant must score < 1.0
   Shortcut Patches: 1 incomplete solution per task, run the same way; must score < 1.0
        |
        v
[Stage 7: Report]
   Requirement IDs from instruction.md -> tests -> mutants/shortcuts each test caught
   Writes docs/TRACEABILITY_MATRIX.md and validation_evidence/audit_dashboard.html
```

## Key Design Guarantees

### 1. Commit Pinning & Offline-Safe Containers
- Every task records the dereferenced 40-character commit SHA (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) inside `task.toml` under `[metadata].base_commit` and checks out that exact SHA in `environment/Dockerfile`.
- `environment/Dockerfile` pre-installs `flit-core==3.12.0`, `pytest==9.2.0`, and `click` (`pip install --no-build-isolation -e .`) during image build so agent and verifier phases run without network dependencies. All 5 tasks share identical Dockerfiles for BuildKit layer reuse.

### 2. Harbor `v0.25.0` Verifier Mode & Grading Contract
- `task.toml` sets `schema_version = "1.4"`, `[verifier] environment_mode = "separate"` (a fresh root container, so nothing the agent installs or edits outside `src/click` survives), `[agent] user = "agent"` (non-root), and `[environment] network_mode = "no-network"`. Only `/workspace/click/src/click` is exported through `artifacts`, and `/tests/test.sh` restores it into the clean verifier container.
- Before grading, `enforce_source_hygiene()` in `test.sh` rejects `conftest.py`, `sitecustomize.py`, `usercustomize.py`, symlinks, and any non-`.py` file inside `src/click`.
- `tests/test.sh` enforces a strict two-phase grading contract:
  1. **Regression Gate**: Executes `pass_to_pass.json` in a single `pytest` invocation. Any single regression failure immediately writes `0.0` to `/logs/verifier/reward.txt`.
  2. **Feature Evaluation**: Copies `test_*.py` into `/workspace/click/tests/`, runs `fail_to_pass.json` with `--junitxml=/tmp/f2p_junit.xml`, and computes fractional credit `round(passed / total, 4)`.
  3. **Crash Safety**: Top-level Python `try/except` ensures `/logs/verifier/reward.txt` always receives a finite float rather than failing with `null`.

### 3. Isolated Dual-Track Synthesis & Anti-Leak Linting
- Track A (`instruction.md`) receives only the approved `TaskBlueprint` and public API context, never `solution/fix.patch`.
- Stage 6's `lint_spec_contract` parses `tests/test_*.py` and `solution/fix.patch` with Python's `ast` and regex analyzers to guarantee every tested symbol, argument, and `pytest.raises(...)` exception appears in `instruction.md` while private `_helper` symbols added by `fix.patch` never leak into `instruction.md`.

### 4. Worktree-Based AST Semantic Mutation Testing
- Rather than editing unified diffs via brittle string replacement, Stage 6 applies `fix.patch` to a temporary `git worktree`, parses modified files into Python ASTs, applies 6 semantic operators (`M1_boundary_flip`, `M2_error_suppression`, `M3_constant_perturbation`, `M4_branch_omission`, `M5_return_none_or_empty`, `M6_boolean_logic_flip`), validates syntax via `ast.parse()`, and exports valid `git diff` patches executed via live `harbor run -a oracle`.
- `M5_return_none_or_empty` swaps a returned value for `None` (or `{}` / `[]` / `()` when the original was a literal of that kind). `M6_boolean_logic_flip` swaps `and`/`or`, but skips `x is not None and ...` guards because flipping those mostly produced equivalent mutants (FAILURE_LOG §10).

### 5. Shortcut patches
- `src/factory/stage6_redteam.py` has one profile per task. Each one starts from the oracle and removes part of the feature, e.g. `units-lite-parser` only understands B/KB/MB, `name-only-diff` never reports modified files.
- Profiles are lists of exact-match source edits. Every anchor must appear exactly once, so a change to `fix.patch` breaks the build of the shortcut instead of quietly testing something different.
- The audit fails if a shortcut scores 1.0. Scores under 0.5 are reported as "crushed" in `shortcut_audit_report.json` but that isn't enforced.

### 6. Traceability
- `src/factory/traceability.py` parses requirement IDs out of `instruction.md` and holds the test-to-requirement mapping. `factory report` fails on unmapped tests, stale mappings, unknown IDs, or any B/E requirement with no test.
- `src/factory/stage7_reporter.py` reads the archived `verifier/test-stdout.txt` files to see which tests failed for each mutant, shortcut and calibration tier, and writes the Markdown matrix and the HTML dashboard.
