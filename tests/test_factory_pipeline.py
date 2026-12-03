"""Unit tests for the Coding Task Factory pipeline stages and audit gates."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from factory.config import DEFAULT_BASE_COMMIT, FactoryConfig
from factory.stage1_profiler import RepoProfile
from factory.stage2_planner import (
    TaskBlueprint,
    UpstreamConflictError,
    validate_diversity_matrix,
    verify_non_existence,
)
from factory.stage4_packager import validate_package_static
from factory.stage6_auditor import MUTANTS_PER_TASK, build_task_mutants, lint_spec_contract

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_profile() -> RepoProfile:
    path = PROJECT_ROOT / "artifacts" / "repo_profile.json"
    return RepoProfile.model_validate_json(path.read_text(encoding="utf-8"))


def _load_blueprints() -> list[TaskBlueprint]:
    return [
        TaskBlueprint.model_validate_json(p.read_text(encoding="utf-8"))
        for p in sorted((PROJECT_ROOT / "artifacts" / "blueprints").glob("task_*.json"))
    ]


def test_config_sha_validation() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    assert cfg.base_commit == DEFAULT_BASE_COMMIT
    assert len(cfg.base_commit) == 40

    with pytest.raises(ValueError):
        FactoryConfig(project_root=PROJECT_ROOT, base_commit="8.5.1")

    with pytest.raises(ValueError):
        FactoryConfig(project_root=PROJECT_ROOT, base_commit="z" * 40)


def test_stage1_ast_profile_and_commit_pin() -> None:
    profile = _load_profile()
    assert profile.base_commit == DEFAULT_BASE_COMMIT
    module_names = {m.module for m in profile.modules}
    assert {
        "click",
        "click.core",
        "click.types",
        "click.formatting",
        "click.decorators",
        "click.testing",
    }.issubset(module_names)


def test_stage2_diversity_and_upstream_conflict_rejection() -> None:
    profile = _load_profile()
    repo_path = PROJECT_ROOT / ".cache" / "repos" / "click"
    blueprints = _load_blueprints()
    assert len(blueprints) == 5
    validate_diversity_matrix(blueprints)

    for bp in blueprints:
        assert verify_non_existence(bp, profile, repo_path) == []

    conflicting = TaskBlueprint(
        task_id="task_bad",
        slug="conflict",
        subsystem="click.types",
        target_files=["src/click/types.py"],
        pattern="conflict_test",
        complexity="low",
        title="Existing Symbol Check",
        summary="Verify existing symbols are rejected.",
        new_symbols=["IntRange", "Choice"],
        new_methods_or_kwargs=["to_info_dict"],
    )
    collisions = verify_non_existence(conflicting, profile, repo_path)
    assert set(collisions) >= {"IntRange", "Choice", "to_info_dict"}

    with pytest.raises(UpstreamConflictError):
        if collisions:
            raise UpstreamConflictError(str(collisions))


def test_stage4_static_validation_all_five_packages() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    repo_path = cfg.cache_repo_dir
    blueprints = _load_blueprints()
    for bp in blueprints:
        task_dir = cfg.tasks_dir / f"{bp.task_id}_{bp.slug}"
        errors = validate_package_static(task_dir, cfg, repo_path, run_harbor_lint=True)
        assert errors == [], f"{bp.task_id} failed static checks: {errors}"


def test_stage6_contract_linter_catches_missing_spec_and_private_leaks(tmp_path: Path) -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    profile = _load_profile()
    blueprints = _load_blueprints()

    for bp in blueprints:
        task_dir = cfg.tasks_dir / f"{bp.task_id}_{bp.slug}"
        res = lint_spec_contract(task_dir, bp, profile)
        assert res.passed, f"{bp.task_id} contract lint failed: {res}"
        assert res.leaked_private_symbols == []

    # Synthetic negative test: missing symbol + leaked private helper
    bp0 = blueprints[0]
    src_dir = cfg.tasks_dir / f"{bp0.task_id}_{bp0.slug}"
    fake_dir = tmp_path / "fake_task"
    shutil.copytree(src_dir, fake_dir)

    spec_path = fake_dir / "instruction.md"
    spec_text = spec_path.read_text(encoding="utf-8")
    spec_text = spec_text.replace("format_bytes", "removed_method_name")
    spec_text += "\nInternal helper: _secret_helper_fn\n"
    spec_path.write_text(spec_text, encoding="utf-8")

    patch_path = fake_dir / "solution" / "fix.patch"
    patch_path.write_text(
        patch_path.read_text(encoding="utf-8") + "\n+def _secret_helper_fn():\n+    return 1\n",
        encoding="utf-8",
    )

    bad_res = lint_spec_contract(fake_dir, bp0, profile)
    assert bad_res.passed is False
    assert "format_bytes" in bad_res.missing_from_spec
    assert "_secret_helper_fn" in bad_res.leaked_private_symbols


def test_stage6_ast_mutant_generation_syntactic_validity() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    blueprints = _load_blueprints()
    for bp in blueprints:
        task_dir = cfg.tasks_dir / f"{bp.task_id}_{bp.slug}"
        mutants = build_task_mutants(task_dir, cfg, cfg.cache_repo_dir, limit=MUTANTS_PER_TASK)
        assert len(mutants) == MUTANTS_PER_TASK, f"Expected {MUTANTS_PER_TASK} mutants for {bp.task_id}, got {len(mutants)}"
        for operator, rel_path, desc, diff_text in mutants:
            assert operator
            assert rel_path.startswith("src/click/")
            assert desc
            assert diff_text.strip()
            assert "tests/" not in diff_text

    # Verify fail_to_pass and pass_to_pass JSON manifests are valid non-empty arrays
    for bp in blueprints:
        tdir = cfg.tasks_dir / f"{bp.task_id}_{bp.slug}" / "tests"
        f2p = json.loads((tdir / "fail_to_pass.json").read_text(encoding="utf-8"))
        p2p = json.loads((tdir / "pass_to_pass.json").read_text(encoding="utf-8"))
        assert len(f2p) >= 4
        assert len(p2p) >= 20
