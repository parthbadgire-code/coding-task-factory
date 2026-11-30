# Engineering Failure Log & Safeguards Added

This log documents real failures encountered during development and verification of the Coding Task Factory, along with the root causes and permanent pipeline safeguards implemented.

---

## 1. Harbor `0.25.0` Verifier Mode & Schema Field Validation
- **Symptom**: Initial Harbor `task.toml` drafts using `version = "1.0"` and `environment_mode = "separate"` had two subtle issues when checked against installed `harbor==0.25.0`:
  1. `harbor tasks init` defaults to `schema_version = "1.4"` and `environment_mode = "separate"`, which boots an isolated fresh container for verification where edits made in `/workspace/click` by `solution/solve.sh` are absent unless exported via explicit `artifacts`.
  2. `harbor lint` checks `shared-verifier` and `root-agent` rules by default unless configured.
- **Root Cause**: Inspected `harbor/models/task/config.py`, `harbor/trial/trial.py`, and `harbor/cli/lint.py` directly. `VerifierEnvironmentMode.SHARED` executes `/tests/test.sh` inside the agent-modified container, and `[metadata.harbor.lint]` natively supports per-task rule ignores.
- **Safeguard Added**: Updated `templates/task.toml.j2` to emit `schema_version = "1.4"`, `[verifier] environment_mode = "shared"`, and `[metadata.harbor.lint] ignore = ["shared-verifier", "root-agent"]`, and wired `harbor lint --json` directly into Stage 4 (`validate_package_static`).

## 2. Annotated Git Tag Hash vs. Dereferenced Commit SHA
- **Symptom**: Running `git rev-parse 8.5.1` on an annotated git tag returns the tag object's SHA rather than the underlying commit SHA if not dereferenced.
- **Root Cause**: Annotated tags in git are separate objects pointing to a commit.
- **Safeguard Added**: Stage 1 (`ensure_pinned_repo`) runs `git rev-parse <tag>^{commit}` and asserts `git cat-file -t <sha> == "commit"`, and Stage 4 validates `metadata.base_commit` is a 40-character commit SHA checked out cleanly in `git worktree`.

## 3. Upstream Attribute Name Collision in Stage 2 (`task_01`)
- **Symptom**: `run_stage2_plan` raised `UpstreamConflictError: Blueprint task_01 conflicts with upstream symbols: ['clamp']`.
- **Root Cause**: `clamp` already exists in `src/click/types.py` on `_NumberRangeBase` / `IntRange` / `FloatRange`. Reusing Click's `clamp` convention on a brand-new `ByteSize` class is valid, whereas adding an already-existing top-level class or method name on an existing class is an upstream collision.
- **Safeguard Added**: Split `TaskBlueprint` fields into `new_symbols` (must not exist anywhere in `src/click/`), `new_methods_or_kwargs` (new methods/kwargs on existing classes, must not exist in target module), and `new_class_kwargs` (constructor kwargs on brand-new classes, audited by Stage 6 Contract Linter).

## 4. `pallets/click` `tests/test_types/` Directory Layout
- **Symptom**: Early `task_01` regression lookup referenced `tests/test_types.py`, which does not exist in Click `8.5.1`.
- **Root Cause**: Click `8.5.1` organizes type tests into a package directory (`tests/test_types/test_Choice.py`, `test_IntRange.py`, etc.).
- **Safeguard Added**: Added an explicit assertion in Stage 3 (`_select_pass_to_pass`) verifying every `regression_test_files` entry resolves to `>= 1` node ID in `artifacts/baseline_tests.json`.

## 5. Click `ALLOWED_IMPORTS` Gate & `filterwarnings = ["error"]`
- **Symptom**: Click's `tests/test_imports.py::test_light_imports` fails if importing `click` loads stdlib modules outside `ALLOWED_IMPORTS` (such as `math` or `json`), and Click's `pyproject.toml` treats all Python warnings (such as deprecated `CliRunner.isolated_filesystem()`) as hard test failures.
- **Root Cause**: Baseline test inspection revealed `ALLOWED_IMPORTS` in `tests/test_imports.py` and `filterwarnings = ["error"]` in `pyproject.toml`.
- **Safeguard Added**: Kept heavy stdlib imports (`math`) local inside `ByteSize._parse_raw_bytes`, included `tests/test_imports.py` in regression `pass_to_pass.json` gates, and used pytest's `tmp_path` + `monkeypatch.chdir` instead of `isolated_filesystem()` in generated feature tests.

## 6. Composite `click.Tuple` Setting `param.nargs = arity` (`task_03`)
- **Symptom**: During Stage 3 fast local worktree verification on `task_03`, `test_tuple_multiple_and_nargs_arrays_and_callable_default` failed with `KeyError: 'prefixItems'`.
- **Root Cause**: In Click, `Tuple` sets `is_composite = True` and `arity = len(types)`, causing `Parameter.__init__` to set `param.nargs = 2`. The initial `if param.multiple or param.nargs > 1` branch wrapped `Tuple` in an outer array schema.
- **Safeguard Added**: Updated `format_json_schema` to exclude composite `Tuple` parameters from array wrapping unless `param.multiple=True`.

## 7. Escaped Newline & Complete 4-Operator AST Mutation Coverage (`task_04`)
- **Symptom**:
  1. `test_group_command_aliases.py` hit a `SyntaxError` on an unescaped `"\n"` inside a triple-quoted test template string.
  2. Previewing AST mutants showed `task_04` produced 3 mutants instead of 4 because `Group` alias routing had no numeric/boolean literal matching `M3_constant_perturbation`.
- **Root Cause**: String-level diff generation and missing `In`/`NotIn` membership mutation fallback.
- **Safeguard Added**: Fixed the escaped `"\\n"` assertion and added an `In <-> NotIn` AST membership flip fallback to `M3_constant_perturbation` in `src/factory/stage6_auditor.py`, ensuring all 5 tasks yield 4 syntactically valid AST mutants (`20/20` total) verified via `git worktree` + `ast.parse()`.
