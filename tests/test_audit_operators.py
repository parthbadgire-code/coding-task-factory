"""Unit tests for the M5/M6 AST mutation operators and six-operator task coverage."""

from __future__ import annotations

import ast
from pathlib import Path

from factory.config import FactoryConfig
from factory.stage2_planner import TaskBlueprint
from factory.stage6_auditor import (
    MUTANTS_PER_TASK,
    _generate_ast_mutants_for_file,
    build_task_mutants,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_SAMPLE = '''\
def pick(value, items):
    if value is not None and value.ready:
        return value
    if value == 0 or not items:
        return {"empty": True}
    return [item for item in items]
'''


def _ops(candidates: list[tuple[str, str, str]]) -> dict[str, tuple[str, str]]:
    return {op: (desc, src) for op, desc, src in candidates}


def test_m5_replaces_return_value_with_none_or_empty_container() -> None:
    lines = set(range(1, 7))
    found = _ops(_generate_ast_mutants_for_file("src/click/sample.py", _SAMPLE, lines))
    assert "M5_return_none_or_empty" in found
    desc, src = found["M5_return_none_or_empty"]
    ast.parse(src)
    assert "Return" in desc and "sample.py:" in desc
    assert src != ast.unparse(ast.parse(_SAMPLE)) + "\n"

    dict_only = "def f():\n    return {'a': 'x'}\n"
    _, dict_src = _ops(_generate_ast_mutants_for_file("x.py", dict_only, {2}))["M5_return_none_or_empty"]
    assert "return {}" in dict_src


def test_m6_flips_bool_op_but_skips_null_guards() -> None:
    lines = set(range(1, 7))
    found = _ops(_generate_ast_mutants_for_file("src/click/sample.py", _SAMPLE, lines))
    desc, src = found["M6_boolean_logic_flip"]
    assert desc.startswith("Flip Or->And")
    assert "value == 0 and (not items)" in src or "value == 0 and not items" in src
    assert "value is not None and value.ready" in src

    only_guard = "def f(x):\n    return x is not None and x.ok\n"
    ops = _ops(_generate_ast_mutants_for_file("x.py", only_guard, {2}))
    assert "M6_boolean_logic_flip" not in ops


def test_every_task_gets_six_distinct_operators() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    assert MUTANTS_PER_TASK == 6
    for bp_path in sorted((PROJECT_ROOT / "artifacts" / "blueprints").glob("task_*.json")):
        bp = TaskBlueprint.model_validate_json(bp_path.read_text(encoding="utf-8"))
        task_dir = cfg.tasks_dir / f"{bp.task_id}_{bp.slug}"
        mutants = build_task_mutants(task_dir, cfg, cfg.cache_repo_dir)
        operators = [m[0] for m in mutants]
        assert len(mutants) == MUTANTS_PER_TASK, bp.task_id
        assert len(set(operators)) == MUTANTS_PER_TASK, (bp.task_id, operators)
        assert {"M5_return_none_or_empty", "M6_boolean_logic_flip"} <= set(operators)
