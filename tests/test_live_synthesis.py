"""Unit and integration tests for Member 1 live LLM synthesis and traceback self-repair."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from pydantic import BaseModel

from factory.config import FactoryConfig, LLMConfig
from factory.llm import LLMClient, _inline_json_schema, strip_code_fences
from factory.stage1_profiler import BaselineTestInventory, RepoProfile
from factory.stage2_planner import (
    TaskBlueprint,
    UpstreamConflictError,
    plan_live_blueprint,
)
from factory.stage3_synthesizer import (
    FileEdit,
    OracleSynthesisPayload,
    _create_worktree,
    _remove_worktree,
    apply_file_edits_in_worktree,
    format_target_source_context,
    synthesize_live_task,
    synthesize_task,
)
from factory.stage4_packager import package_task, validate_package_static
from factory.stage5_verifier import (
    _apply_llm_repair_to_task_dir,
    diagnose_harbor_failure,
)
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
    assert strip_code_fences('```JSON {"title": "one_line", "count": 1}```') == (
        '{"title": "one_line", "count": 1}'
    )
    assert strip_code_fences(
        'Here is the output:\n```json\n{"title": "prose", "count": 3}\n```\nDone.'
    ) == '{"title": "prose", "count": 3}'
    md_with_inner_fence = (
        "# Spec\n\n## 2. Public API Specification\n```python\ndef f(): pass\n```"
    )
    assert (
        strip_code_fences(f"```markdown\n{md_with_inner_fence}\n```", search_fallback=False)
        == md_with_inner_fence
    )
    assert strip_code_fences(md_with_inner_fence, search_fallback=False) == md_with_inner_fence

    inlined = _inline_json_schema(OracleSynthesisPayload.model_json_schema())
    assert "$defs" not in inlined
    assert "$ref" not in json.dumps(inlined)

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


def test_plan_live_blueprint_auto_subsystem_and_validation(tmp_path: Path) -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    profile, _ = _load_profile_and_baseline()
    repo_path = cfg.cache_repo_dir

    # Builtin with target_subsystem=None auto-picks unused click.shell_completion
    builtin_llm = LLMClient(LLMConfig(provider="builtin"), tmp_path / "builtin_tel.jsonl")
    auto_bp = plan_live_blueprint(cfg, profile, repo_path, builtin_llm, target_subsystem=None)
    assert auto_bp.subsystem == "click.shell_completion"

    calls = 0

    def responder(_stage: str, _sys: str, prompt: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            # Invalid target_files + overlapping symbol ByteSize + nonexistent regression file
            return json.dumps(
                {
                    "slug": "Bad Slug!",
                    "target_files": ["src/click/does_not_exist.py"],
                    "pattern": "bad_pattern",
                    "complexity": "medium",
                    "title": "Bad Proposal",
                    "summary": "Should be rejected by path and overlap validation.",
                    "new_symbols": ["ByteSize"],
                    "new_methods_or_kwargs": [],
                    "new_class_kwargs": [],
                    "expected_exceptions": ["ValueError"],
                    "behavioral_requirements": ["Req"],
                    "regression_test_files": ["tests/test_missing_file.py"],
                }
            )
        assert "Attempt 1 REJECTED" in prompt
        assert "src/click/does_not_exist.py" in prompt
        return json.dumps(
            {
                "slug": "term_banner_box",
                "target_files": ["src/click/termui.py"],
                "pattern": "boxed_terminal_panel",
                "complexity": "medium",
                "title": "Render Boxed Panel",
                "summary": "Add echo_panel helper.",
                "new_symbols": ["echo_panel"],
                "new_methods_or_kwargs": [],
                "new_class_kwargs": ["padding"],
                "expected_exceptions": ["ValueError"],
                "behavioral_requirements": ["Render padded box."],
                "regression_test_files": ["tests/test_termui.py"],
            }
        )

    live_llm = LLMClient(
        LLMConfig(provider="gemini"),
        tmp_path / "live_plan.jsonl",
        custom_responder=responder,
    )
    bp = plan_live_blueprint(
        cfg,
        profile,
        repo_path,
        live_llm,
        task_id="task_term",
        target_subsystem="click.termui",
    )
    assert calls == 2
    assert bp.slug == "term_banner_box"
    assert "tests/test_imports.py" in bp.regression_test_files


def test_apply_file_edits_and_source_context_safety() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    repo_path = cfg.cache_repo_dir
    bp = TaskBlueprint(
        task_id="task_ctx",
        slug="group_ctx",
        subsystem="click.core",
        target_files=["src/click/core.py"],
        pattern="context_check",
        complexity="medium",
        title="Inspect Group Context",
        summary="Extend Group command lookup.",
        new_symbols=[],
        new_methods_or_kwargs=["lookup_extra"],
    )
    ctx = format_target_source_context(repo_path, bp)
    assert "class Group(" in ctx

    wt = _create_worktree(repo_path, cfg.base_commit)
    try:
        with pytest.raises(ValueError, match="empty"):
            apply_file_edits_in_worktree(
                wt,
                [FileEdit(rel_path="src/click/utils.py", target="", replacement="x")],
            )
        with pytest.raises(ValueError, match="matched"):
            apply_file_edits_in_worktree(
                wt,
                [FileEdit(rel_path="src/click/utils.py", target="return", replacement="return")],
            )
    finally:
        _remove_worktree(repo_path, wt)


def test_synthesize_live_task_rejects_network_import_and_partial_nop_pass(tmp_path: Path) -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    profile, baseline = _load_profile_and_baseline()
    repo_path = cfg.cache_repo_dir

    bp = TaskBlueprint(
        task_id="task_06",
        slug="echo_tag_helper",
        subsystem="click.utils",
        target_files=["src/click/utils.py"],
        pattern="tag_helper",
        complexity="low",
        title="Echo Tag Helper",
        summary="Add format_tag(label) to click.utils.",
        new_symbols=["format_tag"],
        expected_exceptions=["ValueError"],
        behavioral_requirements=["Return '[' + label + ']' and raise ValueError on empty label."],
        regression_test_files=["tests/test_imports.py"],
        non_existence_verified=True,
    )
    spec_md = """# Task: `click.utils.format_tag`

## 1. Context & Motivation
Format tags.

## 2. Public API Specification
- `click.utils.format_tag(label: str) -> str`

## 3. Behavioral Requirements
1. Return `f"[{label}]"`.

## 4. Error Handling & Edge Cases
- Raise `ValueError` on empty label.

## 5. Backward Compatibility Constraints
- Preserve light imports.

## 6. Scope Boundaries & Non-Goals
- Pure stdlib only.
"""
    good_edit = FileEdit(
        rel_path="src/click/utils.py",
        target="def make_str(value: t.Any) -> str:",
        replacement=(
            "def format_tag(label: str) -> str:\n"
            "    if not label:\n"
            "        raise ValueError('empty')\n"
            "    return f'[{label}]'\n\n\n"
            "def make_str(value: t.Any) -> str:"
        ),
    )

    oracle_calls = 0

    def responder(stage: str, _sys: str, prompt: str) -> str:
        nonlocal oracle_calls
        if stage == "stage3_track_a_live_spec":
            return spec_md
        oracle_calls += 1
        if oracle_calls == 1:
            return OracleSynthesisPayload(
                edits=[good_edit],
                test_filename="test_echo_tag_helper.py",
                test_code="import requests\nfrom click.utils import format_tag\ndef test_x():\n    assert format_tag('a') == '[a]'\n",
            ).model_dump_json()
        if oracle_calls == 2:
            assert "Forbidden network import" in prompt
            # One test passes on unpatched base_commit -> partial nop > 0.0 must be rejected!
            return OracleSynthesisPayload(
                edits=[good_edit],
                test_filename="test_echo_tag_helper.py",
                test_code=(
                    "import pytest\n"
                    "import click\n"
                    "def test_passes_on_base():\n"
                    "    assert click is not None\n"
                    "def test_requires_feature():\n"
                    "    from click.utils import format_tag\n"
                    "    assert format_tag('a') == '[a]'\n"
                    "    with pytest.raises(ValueError):\n"
                    "        format_tag('')\n"
                ),
            ).model_dump_json()
        assert "nop > 0.0" in prompt
        return OracleSynthesisPayload(
            edits=[good_edit],
            test_filename="test_echo_tag_helper.py",
            test_code=(
                "import pytest\n"
                "from click.utils import format_tag\n"
                "def test_valid():\n"
                "    assert format_tag('a') == '[a]'\n"
                "def test_err():\n"
                "    with pytest.raises(ValueError):\n"
                "        format_tag('')\n"
            ),
        ).model_dump_json()

    llm = LLMClient(
        LLMConfig(provider="gemini"),
        tmp_path / "tel.jsonl",
        custom_responder=responder,
    )
    # Even for task_id="task_06", force_live=True must synthesize dynamically rather than using catalog!
    synthesized = synthesize_task(
        bp,
        cfg,
        repo_path,
        profile,
        baseline,
        llm,
        force_live=True,
    )
    assert oracle_calls == 3
    assert "def format_tag" in synthesized.fix_patch

    # Packaging with tasks_dir_override keeps tasks/ untouched
    out_root = tmp_path / "custom_out"
    pkg_cfg = cfg.model_copy(update={"tasks_dir_override": out_root})
    pkg_dir = package_task(synthesized, pkg_cfg)
    assert pkg_dir.parent == out_root
    assert (pkg_dir / "solution" / "fix.patch").is_file()


def test_diagnose_harbor_failure_nop_reads_nop_stdout(tmp_path: Path) -> None:
    nop_dir = tmp_path / "nop" / "job1" / "trial1"
    ora_dir = tmp_path / "oracle" / "job1" / "trial1"
    (nop_dir / "verifier").mkdir(parents=True)
    (ora_dir / "verifier").mkdir(parents=True)
    (ora_dir / "agent").mkdir(parents=True)

    (nop_dir / "verifier" / "test-stdout.txt").write_text("NOP_STDOUT_DIAGNOSTIC", encoding="utf-8")
    (ora_dir / "verifier" / "test-stdout.txt").write_text("ORACLE_ALL_PASS", encoding="utf-8")
    (ora_dir / "agent" / "exit-code.txt").write_text("0", encoding="utf-8")

    diag = diagnose_harbor_failure(
        nop_dir=nop_dir,
        oracle_dir=ora_dir,
        nop_rewards=[0.25],
        oracle_rewards=[1.0],
        nop_details={"regression_passed": True},
        oracle_details={"regression_passed": True},
    )
    assert diag.failure_kind == "NOP_UNEXPECTED_PASS"
    assert "NOP_STDOUT_DIAGNOSTIC" in diag.verifier_stdout_excerpt


def test_apply_llm_repair_updates_fail_to_pass_json(tmp_path: Path) -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    profile, _ = _load_profile_and_baseline()
    repo_path = cfg.cache_repo_dir

    from factory.stage2_planner import _showcase_task_06_blueprint

    bp6 = _showcase_task_06_blueprint()
    src_task_dir = (
        PROJECT_ROOT / "examples" / "live_generated_task_06" / "task_06_shell_completion_policy"
    )
    task_copy = tmp_path / "task_06_shell_completion_policy"
    shutil.copytree(src_task_dir, task_copy)

    # Simulate a broken test file & patch and let _apply_llm_repair_to_task_dir fix both
    orig_test = (task_copy / "tests" / "test_shell_completion_policy.py").read_text(encoding="utf-8")
    updated_test = (
        orig_test
        + "\n\ndef test_repair_added_edge_case():\n    assert CompletionPolicy(limit=1).limit == 1\n"
    )

    repair_calls = 0

    def repair_responder(_stage: str, _sys: str, prompt: str) -> str:
        nonlocal repair_calls
        repair_calls += 1
        if repair_calls == 1:
            assert "ORACLE_TEST_FAILURE" in prompt
            return json.dumps(
                {
                    "rationale": "Empty no-op payload to exercise local retry.",
                    "edits": [],
                    "updated_test_code": None,
                }
            )
        assert "Previous repair payload failed local validation" in prompt
        return json.dumps(
            {
                "rationale": "Updated test suite with additional edge case check.",
                "edits": [],
                "updated_test_code": updated_test,
            }
        )

    llm = LLMClient(
        LLMConfig(provider="gemini"),
        tmp_path / "repair_tel.jsonl",
        custom_responder=repair_responder,
    )
    nop_dir = tmp_path / "nop"
    ora_dir = tmp_path / "ora"
    nop_dir.mkdir()
    ora_dir.mkdir()
    diag = diagnose_harbor_failure(
        nop_dir=nop_dir,
        oracle_dir=ora_dir,
        nop_rewards=[0.0],
        oracle_rewards=[0.875],
        nop_details={"regression_passed": True},
        oracle_details={"regression_passed": True},
    )
    rationale = _apply_llm_repair_to_task_dir(
        bp=bp6,
        task_dir=task_copy,
        diagnosis=diag,
        config=cfg,
        repo_path=repo_path,
        profile=profile,
        llm=llm,
        attempt=1,
    )
    assert repair_calls == 2
    assert "edge case" in rationale
    f2p = json.loads((task_copy / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))
    assert "tests/test_shell_completion_policy.py::test_repair_added_edge_case" in f2p
    assert lint_spec_contract(task_copy, bp6, profile).passed is True


def test_live_showcase_main_uses_force_live_without_touching_tasks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import factory.live_showcase as live_showcase

    def fake_responder(stage: str, _sys: str, _prompt: str) -> str:
        if stage == "stage2_live_planner":
            return json.dumps(
                {
                    "slug": "term_badge_helper",
                    "target_files": ["src/click/termui.py"],
                    "pattern": "badge_formatter",
                    "complexity": "low",
                    "title": "Badge Formatter",
                    "summary": "Add format_badge(text) to click.termui.",
                    "new_symbols": ["format_badge"],
                    "new_methods_or_kwargs": [],
                    "new_class_kwargs": [],
                    "expected_exceptions": ["ValueError"],
                    "behavioral_requirements": ["Return '<text>' and raise ValueError on blank."],
                    "regression_test_files": ["tests/test_termui.py", "tests/test_imports.py"],
                }
            )
        if stage == "stage3_track_a_live_spec":
            return (
                "# Task: `click.termui.format_badge`\n\n"
                "## 1. Context & Motivation\nFormat badges.\n\n"
                "## 2. Public API Specification\n- `click.termui.format_badge(text: str) -> str`\n\n"
                "## 3. Behavioral Requirements\n1. Return `f'<{text}>'`.\n\n"
                "## 4. Error Handling & Edge Cases\n- Raise `ValueError` on blank.\n\n"
                "## 5. Backward Compatibility Constraints\n- Keep light imports.\n\n"
                "## 6. Scope Boundaries & Non-Goals\n- Plain ASCII brackets.\n"
            )
        return OracleSynthesisPayload(
            edits=[
                FileEdit(
                    rel_path="src/click/termui.py",
                    target="def pause(info: str | None = None, err: bool = False) -> None:",
                    replacement=(
                        "def format_badge(text: str) -> str:\n"
                        "    if not text.strip():\n"
                        "        raise ValueError('blank')\n"
                        "    return f'<{text}>'\n\n\n"
                        "def pause(info: str | None = None, err: bool = False) -> None:"
                    ),
                )
            ],
            test_filename="test_term_badge_helper.py",
            test_code=(
                "import pytest\n"
                "from click.termui import format_badge\n"
                "def test_badge():\n"
                "    assert format_badge('ok') == '<ok>'\n"
                "def test_badge_err():\n"
                "    with pytest.raises(ValueError):\n"
                "        format_badge('   ')\n"
            ),
        ).model_dump_json()

    class _MockLLMClient(LLMClient):
        def __init__(self, llm_config: LLMConfig, telemetry_path: Path) -> None:
            super().__init__(
                llm_config,
                tmp_path / "showcase_tel.jsonl",
                custom_responder=fake_responder,
            )

    monkeypatch.setattr(live_showcase, "LLMClient", _MockLLMClient)
    out_rel = Path("tmp") / f"live_test_{tmp_path.name}"
    out_abs = PROJECT_ROOT / out_rel
    try:
        rc = live_showcase.main(
            [
                "--root",
                str(PROJECT_ROOT),
                "--subsystem",
                "click.termui",
                "--task-id",
                "task_06",
                "--output-dir",
                str(out_rel),
                "--provider",
                "gemini",
            ]
        )
        assert rc == 0
        generated_dir = out_abs / "task_06_term_badge_helper"
        assert generated_dir.is_dir()
        assert "format_badge" in (generated_dir / "instruction.md").read_text(encoding="utf-8")
        assert len(sorted((PROJECT_ROOT / "tasks").glob("task_*"))) == 5
        assert not (PROJECT_ROOT / "tasks" / "task_06_term_badge_helper").exists()
    finally:
        if out_abs.exists():
            shutil.rmtree(out_abs, ignore_errors=True)
