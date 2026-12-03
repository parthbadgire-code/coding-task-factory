"""Unit tests for the shortcut-patch red-team (no Docker required)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from factory.config import FactoryConfig
from factory.stage2_planner import TaskBlueprint
from factory.stage6_redteam import (
    SHORTCUT_PROFILES,
    ShortcutResult,
    SourceEdit,
    apply_source_edits,
    build_shortcut_patch,
    write_shortcut_report,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _blueprints() -> list[TaskBlueprint]:
    return [
        TaskBlueprint.model_validate_json(p.read_text(encoding="utf-8"))
        for p in sorted((PROJECT_ROOT / "artifacts" / "blueprints").glob("task_*.json"))
    ]


def test_apply_source_edits_exact_and_block_replacement() -> None:
    src = "a = 1\ndef f():\n    x = 1\n    return x\nb = 2\n"
    out = apply_source_edits(
        src,
        (
            SourceEdit(old="a = 1\n", new="a = 9\n"),
            SourceEdit(old="def f():\n", end="    return x\n", new="def f():\n    return 0\n"),
        ),
        "demo",
    )
    assert out == "a = 9\ndef f():\n    return 0\nb = 2\n"


def test_apply_source_edits_rejects_missing_or_ambiguous_anchor() -> None:
    with pytest.raises(ValueError, match="found 0 times"):
        apply_source_edits("x = 1\n", (SourceEdit(old="y = 2\n", new=""),), "demo")
    with pytest.raises(ValueError, match="found 2 times"):
        apply_source_edits("x\nx\n", (SourceEdit(old="x\n", new=""),), "demo")


def test_every_task_has_a_documented_profile() -> None:
    task_ids = {bp.task_id for bp in _blueprints()}
    assert task_ids == set(SHORTCUT_PROFILES)
    for profile in SHORTCUT_PROFILES.values():
        assert profile.summary
        assert profile.corners_cut
        assert profile.target_file.startswith("src/click/")


def test_shortcut_patches_build_cleanly_and_differ_from_oracle() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    for bp in _blueprints():
        task_dir = cfg.tasks_dir / f"{bp.task_id}_{bp.slug}"
        profile = SHORTCUT_PROFILES[bp.task_id]
        patch = build_shortcut_patch(task_dir, profile, cfg, cfg.cache_repo_dir)
        oracle = (task_dir / "solution" / "fix.patch").read_text(encoding="utf-8")
        assert patch.strip() and patch != oracle
        assert "tests/" not in patch
        assert f"+++ b/{profile.target_file}" in patch


def test_write_shortcut_report_merges_and_counts(tmp_path: Path) -> None:
    cfg = FactoryConfig(project_root=tmp_path)
    rows = [
        ShortcutResult(task_id="task_02", profile="p", summary="s", target_file="f", reward=0.3, caught=True, crushed=True),
        ShortcutResult(task_id="task_01", profile="p", summary="s", target_file="f", reward=0.7, caught=True),
    ]
    path = write_shortcut_report(cfg, rows)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert [r["task_id"] for r in data["tasks"]] == ["task_01", "task_02"]
    assert data["caught"] == 2
    assert data["crushed"] == 1
    assert data["threshold"] == 0.5
