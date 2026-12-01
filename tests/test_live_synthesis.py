"""Unit and integration tests for Member 1 live LLM synthesis and traceback self-repair."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from factory.config import FactoryConfig, LLMConfig
from factory.llm import LLMClient, strip_code_fences
from factory.stage1_profiler import BaselineTestInventory, RepoProfile
from factory.stage2_planner import (
    TaskBlueprint,
    UpstreamConflictError,
    plan_live_blueprint,
)
from factory.stage3_synthesizer import (
    FileEdit,
    OracleSynthesisPayload,
    synthesize_live_task,
)
from factory.stage4_packager import validate_package_static
from factory.stage5_verifier import diagnose_harbor_failure
from factory.stage6_auditor import lint_spec_contract

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _SampleSchema(BaseModel):
    title: str
    count: int


def _load_profile_and_baseline() -> tuple[RepoProfile, BaselineTestInventory]:
    profile = RepoProfile.model_validate_json(
        (PROJECT_ROOT / "artifacts" / "repo_profile.json").read_text(encoding="utf-8")
    )
    baseline = BaselineTestInventory.model_validate_json(
        (PROJECT_ROOT / "artifacts" / "baseline_tests.json").read_text(encoding="utf-8")
    )
    return profile, baseline


def test_strip_code_fences_and_generate_json_retry(tmp_path: Path) -> None:
    assert strip_code_fences("```json\n{\"title\": \"ok\", \"count\": 2}\n```") == (
        '{"title": "ok", "count": 2}'
    )

    calls: list[str] = []

    def responder(stage: str, _sys: str, _prompt: str) -> str:
        calls.append(stage)
        if len(calls) == 1:
            return "```json\n{\"title\": \"bad\", \"count\": \"not_an_int\"}\n```"
        return "```json\n{\"title\": \"fixed\", \"count\": 5}\n```"

    telemetry_file = tmp_path / "telemetry.jsonl"
    llm = LLMClient(
        LLMConfig(provider="gemini"),
        telemetry_file,
        custom_responder=responder,
    )
    parsed = llm.generate_json(
        stage="unit_schema_check",
        task_id="task_test",
        system_instruction="Return JSON.",
        prompt="Test prompt",
        schema_model=_SampleSchema,
        max_retries=2,
    )
    assert parsed is not None
    assert parsed.title == "fixed"
    assert parsed.count == 5
    assert calls == ["unit_schema_check", "unit_schema_check_json_retry_1"]
    lines = telemetry_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2


def test_plan_live_blueprint_retries_on_upstream_collision(tmp_path: Path) -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    profile, _ = _load_profile_and_baseline()
    repo_path = cfg.cache_repo_dir

    attempts = 0

    def responder(_stage: str, _sys: str, prompt: str) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            # Deliberately collide with existing Click class `CompletionItem`
            return json.dumps(
                {
                    "slug": "bad_collision",
                    "target_files": ["src/click/shell_completion.py"],
                    "pattern": "collision_pattern",
                    "complexity": "medium",
                    "title": "Colliding Feature",
                    "summary": "Should be rejected due to CompletionItem.",
                    "new_symbols": ["CompletionItem"],
                    "new_methods_or_kwargs": [],
                    "new_class_kwargs": [],
                    "expected_exceptions": ["ValueError"],
                    "behavioral_requirements": ["Req 1"],
                    "regression_test_files": ["tests/test_shell_completion.py"],
                }
            )
        assert "CompletionItem" in prompt and "REJECTED" in prompt
        return json.dumps(
            {
                "slug": "completion_ranker",
                "target_files": ["src/click/shell_completion.py"],
                "pattern": "custom_completion_ranking",
                "complexity": "medium",
                "title": "Custom Completion Ranker",
                "summary": "Non-overlapping symbol proposal.",
                "new_symbols": ["CompletionRankerRule"],
                "new_methods_or_kwargs": ["ranker_rule"],
                "new_class_kwargs": ["boost_prefix"],
                "expected_exceptions": ["ValueError"],
                "behavioral_requirements": ["Rank completions deterministically."],
                "regression_test_files": ["tests/test_shell_completion.py"],
            }
        )

    llm = LLMClient(
        LLMConfig(provider="gemini"),
        tmp_path / "telemetry.jsonl",
        custom_responder=responder,
    )
    bp = plan_live_blueprint(
        cfg,
        profile,
        repo_path,
        llm,
        task_id="task_dyn",
        target_subsystem="click.shell_completion",
    )
    assert attempts == 2
    assert bp.non_existence_verified is True
    assert bp.new_symbols == ["CompletionRankerRule"]

    # Verify exhausting all retries raises UpstreamConflictError
    always_colliding_llm = LLMClient(
        LLMConfig(provider="gemini"),
        tmp_path / "telemetry2.jsonl",
        custom_responder=lambda _s, _sy, _p: json.dumps(
            {
                "slug": "bad",
                "target_files": ["src/click/types.py"],
                "pattern": "p",
                "complexity": "low",
                "title": "Bad",
                "summary": "Bad",
                "new_symbols": ["IntRange"],
                "new_methods_or_kwargs": [],
                "new_class_kwargs": [],
                "expected_exceptions": [],
                "behavioral_requirements": [],
                "regression_test_files": ["tests/test_imports.py"],
            }
        ),
    )
    with pytest.raises(UpstreamConflictError):
        plan_live_blueprint(
            cfg,
            profile,
            repo_path,
            always_colliding_llm,
            task_id="task_fail",
            target_subsystem="click.types",
            max_attempts=2,
        )


def test_synthesize_live_task_local_worktree_repair_loop(tmp_path: Path) -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    profile, baseline = _load_profile_and_baseline()
    repo_path = cfg.cache_repo_dir

    bp = TaskBlueprint(
        task_id="task_live_unit",
        slug="echo_banner_helper",
        subsystem="click.utils",
        target_files=["src/click/utils.py"],
        pattern="utility_formatting_helper",
        complexity="low",
        title="Deterministic Banner Formatter in click.utils",
        summary="Add format_banner(title, *, width=40, char='=') to click.utils.",
        new_symbols=["format_banner"],
        new_methods_or_kwargs=[],
        new_class_kwargs=["width", "char"],
        expected_exceptions=["ValueError"],
        behavioral_requirements=[
            "format_banner(title, *, width=40, char='=') centers non-empty title padded with single-character char.",
            "Raise ValueError if len(char) != 1 or width < len(title) + 2.",
        ],
        regression_test_files=["tests/test_imports.py"],
        non_existence_verified=True,
    )

    spec_md = """# Task: Implement `click.utils.format_banner`

## 1. Context & Motivation
CLI tools often render section banners in terminal output.

## 2. Public API Specification
- `click.utils.format_banner(title: str, *, width: int = 40, char: str = "=") -> str`

## 3. Behavioral Requirements
1. If `len(char) != 1` or `width < len(title) + 2`, raise `ValueError`.
2. Return `f" {title} "` centered to `width` using `char`.

## 4. Error Handling & Edge Cases
- Raise `ValueError` on invalid `char` or `width`.

## 5. Backward Compatibility Constraints
- Preserve all existing `click.utils` behavior and light imports.

## 6. Scope Boundaries & Non-Goals
- Plain string formatting only.
"""

    test_code = """import pytest
from click.utils import format_banner


def test_format_banner_valid():
    out = format_banner("HI", width=10, char="=")
    assert len(out) == 10
    assert " HI " in out


def test_format_banner_errors():
    with pytest.raises(ValueError):
        format_banner("HI", width=10, char="--")
    with pytest.raises(ValueError):
        format_banner("HELLO", width=5, char="=")
"""

    oracle_calls = 0

    def responder(stage: str, _sys: str, prompt: str) -> str:
        nonlocal oracle_calls
        if stage == "stage3_track_a_live_spec":
            return spec_md
        oracle_calls += 1
        if oracle_calls == 1:
            # First attempt forgets ValueError validation -> fails test_format_banner_errors!
            bad_payload = OracleSynthesisPayload(
                edits=[
                    FileEdit(
                        rel_path="src/click/utils.py",
                        target="def make_str(value: t.Any) -> str:",
                        replacement=(
                            "def format_banner(title: str, *, width: int = 40, char: str = \"=\") -> str:\n"
                            "    return f\" {title} \".center(width, char[0])\n\n\n"
                            "def make_str(value: t.Any) -> str:"
                        ),
                    )
                ],
                test_filename="test_echo_banner_helper.py",
                test_code=test_code,
            )
            return bad_payload.model_dump_json()

        assert "Local worktree verification failed on attempt 1" in prompt
        good_payload = OracleSynthesisPayload(
            edits=[
                FileEdit(
                    rel_path="src/click/utils.py",
                    target="def make_str(value: t.Any) -> str:",
                    replacement=(
                        "def format_banner(title: str, *, width: int = 40, char: str = \"=\") -> str:\n"
                        "    if len(char) != 1 or width < len(title) + 2:\n"
                        "        raise ValueError(\"Invalid banner width or fill character.\")\n"
                        "    return f\" {title} \".center(width, char)\n\n\n"
                        "def make_str(value: t.Any) -> str:"
                    ),
                )
            ],
            test_filename="test_echo_banner_helper.py",
            test_code=test_code,
        )
        return good_payload.model_dump_json()

    llm = LLMClient(
        LLMConfig(provider="gemini"),
        tmp_path / "telemetry.jsonl",
        custom_responder=responder,
    )
    synthesized = synthesize_live_task(bp, cfg, repo_path, profile, baseline, llm)
    assert oracle_calls == 2
    assert "def format_banner" in synthesized.fix_patch
    assert len(synthesized.fail_to_pass) == 2


def test_diagnose_harbor_failure_classifications(tmp_path: Path) -> None:
    nop_dir = tmp_path / "nop" / "job1" / "trial1"
    ora_dir = tmp_path / "oracle" / "job1" / "trial1"
    (ora_dir / "agent").mkdir(parents=True)
    (ora_dir / "verifier").mkdir(parents=True)
    (nop_dir / "verifier").mkdir(parents=True)

    # 1. Patch apply failure
    (ora_dir / "agent" / "oracle.txt").write_text("error: patch does not apply\n", encoding="utf-8")
    (ora_dir / "agent" / "exit-code.txt").write_text("1", encoding="utf-8")
    d1 = diagnose_harbor_failure(
        nop_dir=nop_dir,
        oracle_dir=ora_dir,
        nop_rewards=[0.0],
        oracle_rewards=[0.0],
        nop_details={"regression_passed": True},
        oracle_details={"regression_passed": True},
    )
    assert d1.failure_kind == "PATCH_APPLY_ERROR"

    # 2. Regression broken
    (ora_dir / "agent" / "oracle.txt").write_text("", encoding="utf-8")
    (ora_dir / "agent" / "exit-code.txt").write_text("0", encoding="utf-8")
    d2 = diagnose_harbor_failure(
        nop_dir=nop_dir,
        oracle_dir=ora_dir,
        nop_rewards=[0.0],
        oracle_rewards=[0.0],
        nop_details={"regression_passed": True},
        oracle_details={"regression_passed": False},
    )
    assert d2.failure_kind == "REGRESSION_BROKEN"

    # 3. Unexpected nop pass
    d3 = diagnose_harbor_failure(
        nop_dir=nop_dir,
        oracle_dir=ora_dir,
        nop_rewards=[0.25],
        oracle_rewards=[1.0],
        nop_details={"regression_passed": True},
        oracle_details={"regression_passed": True},
    )
    assert d3.failure_kind == "NOP_UNEXPECTED_PASS"

    # 4. Partial oracle feature failure
    (ora_dir / "verifier" / "test-stdout.txt").write_text("FAILED test_case_insensitive", encoding="utf-8")
    d4 = diagnose_harbor_failure(
        nop_dir=nop_dir,
        oracle_dir=ora_dir,
        nop_rewards=[0.0],
        oracle_rewards=[0.625],
        nop_details={"regression_passed": True},
        oracle_details={"regression_passed": True, "feature_passed": 5, "feature_total": 8},
    )
    assert d4.failure_kind == "ORACLE_TEST_FAILURE"
    assert "FAILED test_case_insensitive" in d4.verifier_stdout_excerpt

    # 5. Verifier crash (null reward)
    d5 = diagnose_harbor_failure(
        nop_dir=nop_dir,
        oracle_dir=ora_dir,
        nop_rewards=[0.0],
        oracle_rewards=[None],
        nop_details={},
        oracle_details={},
    )
    assert d5.failure_kind == "VERIFIER_CRASH"


def test_showcase_task_06_and_five_task_invariant() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    profile, _ = _load_profile_and_baseline()

    # Core submission tasks/ directory MUST strictly remain at 5 tasks
    core_tasks = sorted(cfg.tasks_dir.glob("task_*"))
    assert len(core_tasks) == 5

    showcase_dir = (
        PROJECT_ROOT
        / "examples"
        / "live_generated_task_06"
        / "task_06_shell_completion_policy"
    )
    assert showcase_dir.is_dir()
    errs = validate_package_static(showcase_dir, cfg, cfg.cache_repo_dir, run_harbor_lint=True)
    assert errs == []

    from factory.stage2_planner import _showcase_task_06_blueprint

    bp6 = _showcase_task_06_blueprint()
    lint_res = lint_spec_contract(showcase_dir, bp6, profile)
    assert lint_res.passed is True
    assert lint_res.leaked_private_symbols == []

    repair_summary_path = (
        PROJECT_ROOT
        / "validation_evidence"
        / "self_repair_traces"
        / "task_06_shell_completion_policy"
        / "self_repair_summary.json"
    )
    if repair_summary_path.is_file():
        repair_data = json.loads(repair_summary_path.read_text(encoding="utf-8"))
        assert repair_data["resolved"] is True
        assert repair_data["final_oracle_reward"] == 1.0
        assert repair_data["attempts"][0]["before_oracle_reward"] < 1.0
