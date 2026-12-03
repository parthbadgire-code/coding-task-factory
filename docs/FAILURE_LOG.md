# Engineering Failure Log & Safeguards Added

This log documents real failures encountered during development and verification of the Coding Task Factory, along with the root causes and permanent pipeline safeguards implemented.

---

## 1. Harbor `0.25.0` Isolated `separate` Verifier & Anti-Tamper Artifact Transfer
- **Symptom**: Initial Harbor `task.toml` drafts using `version = "1.0"` and `environment_mode = "shared"` required `[metadata.harbor.lint] ignore = ["shared-verifier", "root-agent"]` and left `/workspace/click/tests` inside the same container as the agent, while naive `environment_mode = "separate"` runs saw `oracle = 0.0` until `artifacts` were configured.
- **Root Cause**: Inspected `harbor/models/task/config.py`, `harbor/trial/trial.py`, and `harbor/cli/lint.py`. Under `environment_mode = "separate"`, Harbor boots a clean fresh container for `/tests/test.sh` and only transfers paths explicitly declared in `artifacts = [...]`. In addition, if an alternate `/logs/artifacts/...` staging directory is used, `test.sh` must overwrite baseline `/workspace/click/src/click/*.py` files rather than skipping when baseline `.py` files exist.
- **Safeguard Added**: Hardened `templates/Dockerfile.j2` (digest-pinned base image + non-root `USER agent`), `templates/task.toml.j2` (`environment_mode = "separate"`, `user = "root"` verifier, `artifacts = ["/workspace/click/src/click"]`, zero lint ignores), and `templates/test.sh.j2` (`enforce_source_hygiene()` blocking `conftest.py`, `sitecustomize.py`, `.pth`, and symlinks), and enforced `harbor lint --select ALL --json` (`0` findings) in Stage 4 (`validate_package_static`).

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

## 8. Blind-Agent Credential Exit `41` & Host Path Sanitization in Harbor Evidence
- **Symptom**:
  1. An early Windows run of `blind_calibration` with `-a gemini-cli` and an empty `GEMINI_API_KEY` in `.env` exited immediately with code `41` (`Please set an Auth method...`), causing the unedited container to grade as `0.0` instead of failing fast.
  2. Harbor writes absolute host checkout paths into trial `config.json`, `lock.json`, `result.json`, and `exception.txt`, and `artifacts = ["/workspace/click/src/click"]` copies all 16 Click `.py` files (`~550 KB` per trial) into host evidence directories.
- **Root Cause**: Missing pre-flight credential verification before `harbor run`, silent exit-code handling when `exception.txt` was present, and raw host path serialization by Harbor's trial logger.
- **Safeguard Added**: Added `verify_agent_credentials()` and `check_trial_agent_crash()` in `src/factory/blind_calibration.py`, built `FactoryBlindAgent` (`src/factory/blind_agent.py`) with runtime container blindness checks (`test ! -e /solution && test ! -e /tests`), and added `sanitize_trial_artifacts()` in `src/factory/stage5_verifier.py` (backed by unit tests in `tests/test_hardened_sandbox.py`) to prune duplicated `artifacts/workspace` trees and rewrite host paths to portable `<repo>/...` POSIX paths.

## 9. `task_03` spec said `nargs > 1` is always an array, tests said otherwise for `Tuple`
- **Symptom**: The new `test_tuple_uses_prefix_items_without_outer_array` passed on the oracle, but `instruction.md` still said every parameter with `nargs > 1` gets wrapped in an array. Someone following the spec literally would wrap `Tuple` and fail the test.
- **Root Cause**: The oracle was fixed for `Tuple` back in §6, the spec text never was.
- **Safeguard Added**: Spec now calls out the `Tuple` exception, and also says non-`Group` commands have no `"x-click-subcommands"` key. `factory report` now fails if a test isn't mapped to a requirement or a requirement has no test, which should catch this kind of drift earlier.

## 10. M6 produced an equivalent mutant on `task_02`
- **Symptom**: The first M6 mutant on `task_02` survived with reward 1.0. It changed `param is not None and param.opts` to `param is not None or param.opts`.
- **Root Cause**: `param` is never `None` on that path, so `and` and `or` give the same result. No test could kill it.
- **Safeguard Added**: M6 skips bool expressions that contain an `is None` / `is not None` check and uses the next one instead (`_is_null_guard` in `stage6_auditor.py`). Covered in `tests/test_audit_operators.py`. All 30 mutants are killed now.

## 11. Shortcut patches: caught vs. crushed
- **Symptom**: All 5 shortcut patches scored below 1.0, but `task_03` (`flat-string-schema`, 0.5) and `task_05` (`name-only-diff`, 0.6471) didn't go below 0.5.
- **Root Cause**: Both shortcuts still do most of the work. `flat-string-schema` gets the schema structure and parameter list right and only skips type mapping. `name-only-diff` handles created/deleted files and history, and only misses content changes. Partial credit is the expected result.
- **Safeguard Added**: The audit only requires reward < 1.0. We decided not to add duplicate assertions just to push these two under 0.5, since that would also lower the score of honest partial solutions. Per-test failures for each shortcut are in `validation_evidence/shortcut_audit/`.

## 12. Unit tests fail on a fresh clone
- **Symptom**: 11 tests failed the first time `pytest tests/` ran on a fresh clone, and passed after `factory profile`.
- **Root Cause**: The mutation, shortcut and synthesis tests create `git worktree`s from the Click checkout in `.cache/`, which is git-ignored and only created by `factory profile`.
- **Safeguard Added**: README now says to run `factory profile` once before the tests.
