"""Unit tests for spec traceability and the stage-7 reporter (no Docker required)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from factory.config import FactoryConfig
from factory.stage2_planner import TaskBlueprint
from factory.stage7_reporter import (
    collect_task_reports,
    parse_failed_tests,
    render_html,
    run_report,
)
from factory.traceability import (
    TEST_REQUIREMENTS,
    check_traceability,
    extract_requirements,
    load_task_requirements,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_SPEC = """\
# Demo

## 1. Overview
Text.

## 2. Public API
- `demo.thing()`

## 3. Behavioral Requirements
1. **Parsing:** inputs are parsed.
2. **Units:**
   - `"KB"` is 1000.
   - `"KiB"` is 1024.

## 4. Error Handling & Edge Cases
- Bad input raises `ValueError`.
- Booleans are rejected.

## 5. Backward Compatibility
Nothing changes.
"""


def test_extract_requirements_ids_and_sub_bullets() -> None:
    reqs = extract_requirements(_SPEC)
    assert [r.req_id for r in reqs] == ["API", "B1", "B2.1", "B2.2", "E1", "E2", "COMPAT"]
    by_id = {r.req_id: r for r in reqs}
    assert by_id["B1"].text.startswith("Parsing: inputs")
    assert by_id["B2.2"].text.startswith("Units: ")
    assert "1024" in by_id["B2.2"].text


def test_check_traceability_reports_every_gap() -> None:
    reqs = extract_requirements(_SPEC)
    mapping = {"test_a": ("B1", "B2.1"), "test_b": ("E1", "B9"), "test_gone": ("E2",)}
    check = check_traceability("demo", reqs, ["test_a", "test_b", "test_new"], mapping)
    assert check.unmapped_tests == ["test_new"]
    assert check.stale_mappings == ["test_gone"]
    assert check.unknown_requirement_ids == ["B9"]
    assert check.uncovered_requirements == ["B2.2", "E2"]
    assert not check.passed

    full = {"test_a": ("B1", "B2.1", "B2.2"), "test_b": ("E1", "E2")}
    assert check_traceability("demo", reqs, ["test_a", "test_b"], full).passed


def test_every_generated_task_is_fully_traced() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    for bp_path in sorted(cfg.blueprints_dir.glob("task_*.json")):
        bp = TaskBlueprint.model_validate_json(bp_path.read_text(encoding="utf-8"))
        task_dir = cfg.tasks_dir / f"{bp.task_id}_{bp.slug}"
        f2p = json.loads((task_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))
        tests = [node.split("::", 1)[1] for node in f2p]
        check = check_traceability(bp.task_id, load_task_requirements(task_dir), tests)
        assert check.passed, check
        assert 12 <= len(tests) <= 17, (bp.task_id, len(tests))
        assert set(TEST_REQUIREMENTS[bp.task_id]) == set(tests)


def test_parse_failed_tests_reads_stdout_and_grading(tmp_path: Path) -> None:
    verifier = tmp_path / "trial_x" / "verifier"
    verifier.mkdir(parents=True)
    (verifier / "test-stdout.txt").write_text(
        "FAILED tests/test_feature.py::test_alpha - assert 1 == 2\n"
        "FAILED tests/test_feature.py::test_beta\n"
        "FAILED tests/test_feature.py::test_alpha - dup\n",
        encoding="utf-8",
    )
    (verifier / "grading_details.json").write_text(json.dumps({"regression_passed": False}), encoding="utf-8")
    failed, regression = parse_failed_tests(tmp_path)
    assert failed == ["test_alpha", "test_beta"]
    assert regression is True
    assert parse_failed_tests(tmp_path / "missing") == ([], False)


def test_run_report_writes_matrix_and_dashboard_without_evidence(tmp_path: Path) -> None:
    for name in ("artifacts/blueprints", "tasks"):
        shutil.copytree(PROJECT_ROOT / name, tmp_path / name)
    cfg = FactoryConfig(project_root=tmp_path)
    md_path, html_path, reports = run_report(cfg)
    assert len(reports) == len(list(cfg.blueprints_dir.glob("task_*.json")))
    assert all(r.check.passed for r in reports)
    md = md_path.read_text(encoding="utf-8")
    assert "# Traceability Matrix" in md
    for r in reports:
        assert r.blueprint.task_id in md
    html = html_path.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>")
    assert "prefers-color-scheme:dark" in html
    assert html == render_html(collect_task_reports(cfg), cfg)
