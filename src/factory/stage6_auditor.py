"""Stage 6: AST Spec-to-Test Contract Linter and AST-grounded Harbor Mutation Harness."""

from __future__ import annotations

import ast
import copy
import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

from factory.config import FactoryConfig
from factory.stage1_profiler import RepoProfile
from factory.stage2_planner import TaskBlueprint
from factory.stage3_synthesizer import write_lf
from factory.stage5_verifier import (
    TaskValidationResult,
    ensure_docker_running,
    run_harbor_trial,
)


class ContractLintResult(BaseModel):
    """Result of static AST spec-to-test contract and anti-leak checks."""

    task_id: str
    passed: bool
    checked_symbols: list[str] = Field(default_factory=list)
    checked_exceptions: list[str] = Field(default_factory=list)
    missing_from_spec: list[str] = Field(default_factory=list)
    private_symbols_in_patch: list[str] = Field(default_factory=list)
    leaked_private_symbols: list[str] = Field(default_factory=list)


class MutantResult(BaseModel):
    """Outcome of executing Harbor oracle against one AST-mutated patch."""

    mutant_id: str
    operator: str
    target_file: str
    description: str
    reward: float | None = None
    killed: bool = False


class TaskMutationAudit(BaseModel):
    """Mutation testing summary for a single task."""

    task_id: str
    total_mutants: int
    killed_mutants: int
    kill_rate: float
    mutants: list[MutantResult] = Field(default_factory=list)


MUTANTS_PER_TASK = 6  # one per operator, M1-M6

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _extract_test_contract_elements(
    test_code: str,
    baseline_public_symbols: set[str],
) -> tuple[set[str], set[str]]:
    """Extract newly tested Click symbols and asserted exception names via Python AST."""
    tree = ast.parse(test_code)
    new_imports: set[str] = set()
    raised_exceptions: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("click"):
            for alias in node.names:
                name = alias.name
                if name != "*" and name not in baseline_public_symbols:
                    new_imports.add(name)
        elif isinstance(node, ast.Call):
            # Detect pytest.raises(ExcType)
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "raises"
                and isinstance(func.value, ast.Name)
                and func.value.id == "pytest"
                and node.args
            ):
                exc_arg = node.args[0]
                if isinstance(exc_arg, ast.Name):
                    raised_exceptions.add(exc_arg.id)
                elif isinstance(exc_arg, ast.Attribute):
                    raised_exceptions.add(exc_arg.attr)

    return new_imports, raised_exceptions


def _extract_private_symbols_from_patch(patch_text: str) -> set[str]:
    """Extract newly added private function/class/helper names from unified diff."""
    private_names: set[str] = set()
    def_re = re.compile(r"^\+\s*(?:async\s+)?(?:def|class)\s+(_[A-Za-z0-9_]+)\b")
    for line in patch_text.splitlines():
        m = def_re.match(line)
        if m:
            name = m.group(1)
            # Exclude Python dunder methods such as __init__
            if not (name.startswith("__") and name.endswith("__")):
                private_names.add(name)
    return private_names


def lint_spec_contract(
    task_dir: Path,
    bp: TaskBlueprint,
    repo_profile: RepoProfile,
) -> ContractLintResult:
    """Verify 100% spec-to-test symbol coverage and 0% private helper leaks."""
    spec_text = (task_dir / "instruction.md").read_text(encoding="utf-8")
    patch_text = (task_dir / "solution" / "fix.patch").read_text(encoding="utf-8")
    test_files = list((task_dir / "tests").glob("test_*.py"))
    if not test_files:
        raise FileNotFoundError(f"No feature test_*.py found in {task_dir / 'tests'}")

    test_code = test_files[0].read_text(encoding="utf-8")
    baseline_symbols = repo_profile.all_public_symbols()
    imported_new, raised_excs = _extract_test_contract_elements(test_code, baseline_symbols)

    expected_symbols = sorted(
        set(bp.new_symbols)
        | set(bp.new_methods_or_kwargs)
        | set(bp.new_class_kwargs)
        | imported_new
    )
    expected_exceptions = sorted(set(bp.expected_exceptions) | raised_excs)

    missing: list[str] = []
    for sym in [*expected_symbols, *expected_exceptions]:
        if not re.search(rf"\b{re.escape(sym)}\b", spec_text):
            missing.append(sym)

    private_syms = sorted(_extract_private_symbols_from_patch(patch_text))
    leaked = [
        sym for sym in private_syms if re.search(rf"\b{re.escape(sym)}\b", spec_text)
    ]

    return ContractLintResult(
        task_id=bp.task_id,
        passed=(len(missing) == 0 and len(leaked) == 0),
        checked_symbols=expected_symbols,
        checked_exceptions=expected_exceptions,
        missing_from_spec=missing,
        private_symbols_in_patch=private_syms,
        leaked_private_symbols=leaked,
    )


def _parse_added_line_ranges(patch_text: str) -> dict[str, set[int]]:
    """Map modified relative file paths to added/changed line numbers in the patched file."""
    by_file: dict[str, set[int]] = {}
    current_file: str | None = None
    cur_line = 0

    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line.removeprefix("+++ b/")
            by_file.setdefault(current_file, set())
            continue
        m = _HUNK_RE.match(line)
        if m and current_file is not None:
            cur_line = int(m.group(1))
            continue
        if current_file is None or cur_line == 0:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            by_file[current_file].add(cur_line)
            cur_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
        else:
            cur_line += 1
    return by_file


def _node_in_lines(node: ast.AST, lines: set[int]) -> bool:
    lineno = getattr(node, "lineno", None)
    return lineno is not None and lineno in lines


def _generate_ast_mutants_for_file(
    rel_path: str,
    source_code: str,
    changed_lines: set[int],
) -> list[tuple[str, str, str]]:
    """Return candidate (operator, description, mutated_source) tuples using Python AST."""
    tree = ast.parse(source_code)
    candidates: list[tuple[str, str, str]] = []

    # 1. M1_boundary_flip: flip comparison operators in changed lines
    flip_map: dict[type[ast.cmpop], type[ast.cmpop]] = {
        ast.Lt: ast.LtE,
        ast.LtE: ast.Lt,
        ast.Gt: ast.GtE,
        ast.GtE: ast.Gt,
        ast.Eq: ast.NotEq,
        ast.NotEq: ast.Eq,
    }
    for idx, node in enumerate(ast.walk(tree)):
        if (
            isinstance(node, ast.Compare)
            and _node_in_lines(node, changed_lines)
            and len(node.ops) == 1
            and type(node.ops[0]) in flip_map
        ):
            mut_tree = copy.deepcopy(tree)
            target = list(ast.walk(mut_tree))[idx]
            assert isinstance(target, ast.Compare)
            old_op = type(target.ops[0]).__name__
            new_op_cls = flip_map[type(target.ops[0])]
            target.ops[0] = new_op_cls()
            mut_src = ast.unparse(mut_tree) + "\n"
            ast.parse(mut_src)
            candidates.append(
                (
                    "M1_boundary_flip",
                    f"Flip {old_op}->{new_op_cls.__name__} at {rel_path}:{node.lineno}",
                    mut_src,
                )
            )
            break

    # 2. M2_error_suppression: bypass raise or self.fail(...) in changed lines
    for node in ast.walk(tree):
        if not _node_in_lines(node, changed_lines):
            continue
        is_raise = isinstance(node, ast.Raise)
        is_self_fail = (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "fail"
        )
        if is_raise or is_self_fail:
            mut_tree = copy.deepcopy(tree)
            for parent in ast.walk(mut_tree):
                for attr in ("body", "orelse", "finalbody"):
                    stmts = getattr(parent, attr, None)
                    if not isinstance(stmts, list):
                        continue
                    for s_i, stmt in enumerate(stmts):
                        if getattr(stmt, "lineno", None) == node.lineno and (
                            isinstance(stmt, ast.Raise)
                            or (
                                isinstance(stmt, ast.Expr)
                                and isinstance(stmt.value, ast.Call)
                                and isinstance(stmt.value.func, ast.Attribute)
                                and stmt.value.func.attr == "fail"
                            )
                        ):
                            stmts[s_i] = ast.Pass()
                            mut_src = ast.unparse(mut_tree) + "\n"
                            ast.parse(mut_src)
                            candidates.append(
                                (
                                    "M2_error_suppression",
                                    f"Suppress error raise/fail at {rel_path}:{node.lineno}",
                                    mut_src,
                                )
                            )
                            break
                    else:
                        continue
                    break
            if len(candidates) >= 2:
                break

    # 3. M3_default_or_multiplier_perturbation: alter numeric/boolean/string constant in logic
    for idx, node in enumerate(ast.walk(tree)):
        if not _node_in_lines(node, changed_lines):
            continue
        if isinstance(node, ast.Constant) and not isinstance(node.value, bool):
            val = node.value
            new_val = None
            if val == 1000:
                new_val = 1024
            elif val == 1024:
                new_val = 1000
            elif val == "object":
                new_val = "array"
            elif val == "mutually_exclusive":
                new_val = "noop_exclusive"
            elif isinstance(val, int) and val in (1, 2, 3, 4, 5):
                new_val = val + 1
            if new_val is not None:
                mut_tree = copy.deepcopy(tree)
                target = list(ast.walk(mut_tree))[idx]
                assert isinstance(target, ast.Constant)
                target.value = new_val
                mut_src = ast.unparse(mut_tree) + "\n"
                ast.parse(mut_src)
                candidates.append(
                    (
                        "M3_constant_perturbation",
                        f"Mutate constant {val!r}->{new_val!r} at {rel_path}:{node.lineno}",
                        mut_src,
                    )
                )
                break

    # Fallback M3: flip a boolean constant in changed lines (e.g. clamp/hidden/hash/record)
    if not any(op == "M3_constant_perturbation" for op, _, _ in candidates):
        for idx, node in enumerate(ast.walk(tree)):
            if _node_in_lines(node, changed_lines) and isinstance(node, ast.Constant) and isinstance(node.value, bool):
                mut_tree = copy.deepcopy(tree)
                target = list(ast.walk(mut_tree))[idx]
                assert isinstance(target, ast.Constant)
                old_b = target.value
                target.value = not old_b
                mut_src = ast.unparse(mut_tree) + "\n"
                ast.parse(mut_src)
                candidates.append(
                    (
                        "M3_constant_perturbation",
                        f"Flip boolean {old_b!r}->{not old_b!r} at {rel_path}:{node.lineno}",
                        mut_src,
                    )
                )
                break

    # Fallback M3: flip In <-> NotIn in a Compare node on an unused line
    if not any(op == "M3_constant_perturbation" for op, _, _ in candidates):
        used_m3 = {
            int(desc.rsplit(":", 1)[1])
            for _, desc, _ in candidates
            if ":" in desc and desc.rsplit(":", 1)[1].isdigit()
        }
        in_flip = {ast.In: ast.NotIn, ast.NotIn: ast.In}
        for idx, node in enumerate(ast.walk(tree)):
            if (
                isinstance(node, ast.Compare)
                and _node_in_lines(node, changed_lines)
                and node.lineno not in used_m3
                and len(node.ops) == 1
                and type(node.ops[0]) in in_flip
            ):
                mut_tree = copy.deepcopy(tree)
                target = list(ast.walk(mut_tree))[idx]
                assert isinstance(target, ast.Compare)
                old_op = type(target.ops[0]).__name__
                new_op_cls = in_flip[type(target.ops[0])]
                target.ops[0] = new_op_cls()
                mut_src = ast.unparse(mut_tree) + "\n"
                ast.parse(mut_src)
                candidates.append(
                    (
                        "M3_constant_perturbation",
                        f"Flip {old_op}->{new_op_cls.__name__} at {rel_path}:{node.lineno}",
                        mut_src,
                    )
                )
                break

    # 4. M4_secondary_branch_omission: disable a distinct `if` branch in changed lines
    used_lines = {
        int(desc.rsplit(":", 1)[1])
        for _, desc, _ in candidates
        if ":" in desc and desc.rsplit(":", 1)[1].isdigit()
    }
    if_nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and _node_in_lines(node, changed_lines)
        and node.lineno not in used_lines
    ]
    # Prefer a secondary `if` (middle/later in the patched block) rather than the very first guard
    if if_nodes:
        chosen = if_nodes[-1] if len(if_nodes) > 1 else if_nodes[0]
        mut_tree = copy.deepcopy(tree)
        for node in ast.walk(mut_tree):
            if isinstance(node, ast.If) and node.lineno == chosen.lineno:
                node.test = ast.Constant(value=False)
                mut_src = ast.unparse(mut_tree) + "\n"
                ast.parse(mut_src)
                candidates.append(
                    (
                        "M4_branch_omission",
                        f"Disable conditional branch at {rel_path}:{chosen.lineno}",
                        mut_src,
                    )
                )
                break

    # 5. M5_return_none_or_empty: return None / {} / [] / () instead of the real value.
    #    Skip lines another operator already mutated.
    used_lines = {
        int(desc.rsplit(":", 1)[1])
        for _, desc, _ in candidates
        if ":" in desc and desc.rsplit(":", 1)[1].isdigit()
    }
    for idx, node in enumerate(ast.walk(tree)):
        if not (
            isinstance(node, ast.Return)
            and node.value is not None
            and _node_in_lines(node, changed_lines)
            and node.lineno not in used_lines
        ):
            continue
        if isinstance(node.value, ast.Constant) and node.value.value is None:
            continue
        mut_tree = copy.deepcopy(tree)
        target = list(ast.walk(mut_tree))[idx]
        assert isinstance(target, ast.Return) and target.value is not None
        replacement: ast.expr
        if isinstance(target.value, (ast.Dict, ast.DictComp)):
            replacement, label = ast.Dict(keys=[], values=[]), "{}"
        elif isinstance(target.value, (ast.List, ast.ListComp)):
            replacement, label = ast.List(elts=[], ctx=ast.Load()), "[]"
        elif isinstance(target.value, ast.Tuple):
            replacement, label = ast.Tuple(elts=[], ctx=ast.Load()), "()"
        else:
            replacement, label = ast.Constant(value=None), "None"
        target.value = replacement
        mut_src = ast.unparse(mut_tree) + "\n"
        ast.parse(mut_src)
        candidates.append(
            (
                "M5_return_none_or_empty",
                f"Return {label} instead of computed value at {rel_path}:{node.lineno}",
                mut_src,
            )
        )
        break

    # 6. M6_boolean_logic_flip: swap and/or. Skip `x is not None and ...` guards, flipping
    #    those usually gives an equivalent mutant (x is never None there anyway).
    def _is_null_guard(expr: ast.expr) -> bool:
        return (
            isinstance(expr, ast.Compare)
            and len(expr.ops) == 1
            and isinstance(expr.ops[0], (ast.Is, ast.IsNot))
            and isinstance(expr.comparators[0], ast.Constant)
            and expr.comparators[0].value is None
        )

    for idx, node in enumerate(ast.walk(tree)):
        if not (isinstance(node, ast.BoolOp) and _node_in_lines(node, changed_lines)):
            continue
        if any(_is_null_guard(operand) for operand in node.values):
            continue
        mut_tree = copy.deepcopy(tree)
        target = list(ast.walk(mut_tree))[idx]
        assert isinstance(target, ast.BoolOp)
        old_name = type(target.op).__name__
        target.op = ast.Or() if isinstance(target.op, ast.And) else ast.And()
        mut_src = ast.unparse(mut_tree) + "\n"
        ast.parse(mut_src)
        candidates.append(
            (
                "M6_boolean_logic_flip",
                f"Flip {old_name}->{type(target.op).__name__} at {rel_path}:{node.lineno}",
                mut_src,
            )
        )
        break

    return candidates


def build_task_mutants(
    task_dir: Path,
    config: FactoryConfig,
    repo_path: Path,
    limit: int = MUTANTS_PER_TASK,
) -> list[tuple[str, str, str, str]]:
    """Generate up to `limit` valid unified-diff mutant patches for a task."""
    patch_path = task_dir / "solution" / "fix.patch"
    patch_text = patch_path.read_text(encoding="utf-8")
    added_lines = _parse_added_line_ranges(patch_text)

    wt = repo_path.parent / f"_wt_mut_{uuid.uuid4().hex[:8]}"
    mutants: list[tuple[str, str, str, str]] = []
    try:
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "add", "--detach", str(wt), config.base_commit],
            capture_output=True,
            text=True,
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(wt), "apply", str(patch_path)],
            capture_output=True,
            text=True,
            check=True,
        )

        raw_candidates: list[tuple[str, str, str, str]] = []
        for rel_path, lines in added_lines.items():
            if rel_path == "src/click/__init__.py" or not lines:
                continue
            target_file = wt / rel_path
            if not target_file.is_file():
                continue
            orig_src = target_file.read_text(encoding="utf-8")
            for operator, desc, mut_src in _generate_ast_mutants_for_file(
                rel_path, orig_src, lines
            ):
                target_file.write_text(mut_src, encoding="utf-8")
                diff_proc = subprocess.run(
                    ["git", "-C", str(wt), "diff", "--", "src/click/"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                target_file.write_text(orig_src, encoding="utf-8")
                if diff_proc.stdout.strip():
                    raw_candidates.append((operator, rel_path, desc, diff_proc.stdout))

        # Select up to `limit` distinct operators first
        seen_ops: set[str] = set()
        for cand in raw_candidates:
            if cand[0] not in seen_ops:
                seen_ops.add(cand[0])
                mutants.append(cand)
                if len(mutants) >= limit:
                    break
        if len(mutants) < limit:
            for cand in raw_candidates:
                if cand not in mutants:
                    mutants.append(cand)
                    if len(mutants) >= limit:
                        break
    finally:
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(wt)],
            capture_output=True,
            text=True,
        )
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)

    return mutants


def run_mutation_audit(
    bp: TaskBlueprint,
    task_dir: Path,
    config: FactoryConfig,
    repo_path: Path,
    limit: int = MUTANTS_PER_TASK,
) -> TaskMutationAudit:
    """Run Harbor oracle against each AST mutant and measure kill rate."""
    ensure_docker_running()
    harbor_bin = config.resolve_harbor_bin()
    mutants_spec = build_task_mutants(task_dir, config, repo_path, limit=limit)
    results: list[MutantResult] = []

    tmp_root = config.project_root / ".cache" / "mutants" / bp.task_id
    tmp_root.mkdir(parents=True, exist_ok=True)

    try:
        for idx, (operator, rel_path, desc, mut_patch) in enumerate(mutants_spec, start=1):
            mutant_id = f"{bp.task_id}_m{idx}"
            mut_task_dir = tmp_root / mutant_id
            if mut_task_dir.exists():
                shutil.rmtree(mut_task_dir)
            shutil.copytree(task_dir, mut_task_dir)
            write_lf(mut_task_dir / "solution" / "fix.patch", mut_patch)

            out_dir = config.evidence_dir / bp.task_id / "mutants" / mutant_id
            _, rewards, _ = run_harbor_trial(
                harbor_bin=harbor_bin,
                task_dir=mut_task_dir,
                agent="oracle",
                n_attempts=1,
                output_dir=out_dir,
                delete_container=True,
            )
            reward = rewards[0] if rewards else None
            killed = reward is not None and reward < 1.0
            results.append(
                MutantResult(
                    mutant_id=mutant_id,
                    operator=operator,
                    target_file=rel_path,
                    description=desc,
                    reward=reward,
                    killed=killed,
                )
            )
    finally:
        if tmp_root.exists():
            shutil.rmtree(tmp_root, ignore_errors=True)

    killed_count = sum(1 for r in results if r.killed)
    total = len(results)
    kill_rate = round((killed_count / total) * 100.0, 2) if total else 0.0
    return TaskMutationAudit(
        task_id=bp.task_id,
        total_mutants=total,
        killed_mutants=killed_count,
        kill_rate=kill_rate,
        mutants=results,
    )


def _load_existing_json_list(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def write_audit_reports(
    *,
    config: FactoryConfig,
    validations: list[TaskValidationResult],
    contract_lints: list[ContractLintResult],
    mutation_audits: list[TaskMutationAudit],
) -> None:
    """Persist structured contract lint, mutation, and consolidated summary JSON reports."""
    config.evidence_dir.mkdir(parents=True, exist_ok=True)

    lint_path = config.evidence_dir / "contract_lint_report.json"
    mut_path = config.evidence_dir / "mutation_report.json"
    summary_path = config.evidence_dir / "summary_report.json"

    merged_lints: dict[str, dict] = {
        row["task_id"]: row
        for row in _load_existing_json_list(lint_path)
        if isinstance(row, dict) and "task_id" in row
    }
    for c in contract_lints:
        merged_lints[c.task_id] = c.model_dump(mode="json")

    merged_muts: dict[str, dict] = {
        row["task_id"]: row
        for row in _load_existing_json_list(mut_path)
        if isinstance(row, dict) and "task_id" in row
    }
    for m in mutation_audits:
        merged_muts[m.task_id] = m.model_dump(mode="json")

    existing_summary: dict[str, dict] = {}
    if summary_path.is_file():
        try:
            raw_sum = json.loads(summary_path.read_text(encoding="utf-8"))
            existing_summary = {
                row["task_id"]: row
                for row in raw_sum.get("tasks", [])
                if isinstance(row, dict) and "task_id" in row
            }
        except Exception:
            existing_summary = {}

    if contract_lints or not lint_path.is_file():
        write_lf(
            lint_path,
            json.dumps([merged_lints[k] for k in sorted(merged_lints)], indent=2) + "\n",
        )
    if mutation_audits:
        write_lf(
            mut_path,
            json.dumps([merged_muts[k] for k in sorted(merged_muts)], indent=2) + "\n",
        )

    val_by_id = {v.task_id: v for v in validations}
    all_task_ids = sorted(
        set(existing_summary) | set(merged_lints) | set(merged_muts) | set(val_by_id)
    )

    summary_rows: list[dict] = []
    for task_id in all_task_ids:
        prev = existing_summary.get(task_id, {})
        v = val_by_id.get(task_id)
        c_dict = merged_lints.get(task_id)
        m_dict = merged_muts.get(task_id)

        if v is not None:
            nop_reward = v.nop.rewards[0] if v.nop.rewards else None
            oracle_reward = v.oracle.rewards[0] if v.oracle.rewards else None
            det_rewards = v.determinism.rewards if v.determinism else []
            repair_attempts = v.repair_attempts
        else:
            nop_reward = prev.get("nop_reward")
            oracle_reward = prev.get("oracle_reward")
            det_rewards = prev.get("determinism_rewards", [])
            repair_attempts = prev.get("repair_attempts", 0)

        summary_rows.append(
            {
                "task_id": task_id,
                "nop_reward": nop_reward,
                "oracle_reward": oracle_reward,
                "determinism_rewards": det_rewards,
                "repair_attempts": repair_attempts,
                "contract_lint_passed": (
                    bool(c_dict["passed"])
                    if c_dict is not None
                    else bool(prev.get("contract_lint_passed", False))
                ),
                "leaked_private_symbols": (
                    len(c_dict.get("leaked_private_symbols", []))
                    if c_dict is not None
                    else int(prev.get("leaked_private_symbols", 0))
                ),
                "mutants_killed": (
                    int(m_dict["killed_mutants"])
                    if m_dict is not None
                    else int(prev.get("mutants_killed", 0))
                ),
                "mutants_total": (
                    int(m_dict["total_mutants"])
                    if m_dict is not None
                    else int(prev.get("mutants_total", 0))
                ),
                "mutation_kill_rate_pct": (
                    float(m_dict["kill_rate"])
                    if m_dict is not None
                    else float(prev.get("mutation_kill_rate_pct", 0.0))
                ),
            }
        )

    write_lf(
        summary_path,
        json.dumps(
            {
                "repository": config.repo_name,
                "release_tag": config.release_tag,
                "base_commit": config.base_commit,
                "tasks": summary_rows,
            },
            indent=2,
        )
        + "\n",
    )
