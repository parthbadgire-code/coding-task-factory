"""Stage 5: Automated Harbor v0.25.x verifier (nop, oracle, determinism) and traceback-driven self-repair."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from factory.config import FactoryConfig
from factory.llm import LLMClient
from factory.stage1_profiler import BaselineTestInventory, RepoProfile
from factory.stage2_planner import TaskBlueprint
from factory.stage3_synthesizer import (
    FileEdit,
    _create_worktree,
    _remove_worktree,
    apply_file_edits_in_worktree,
    synthesize_task,
)
from factory.stage4_packager import package_task

FailureKind = Literal[
    "PATCH_APPLY_ERROR",
    "REGRESSION_BROKEN",
    "NOP_UNEXPECTED_PASS",
    "ORACLE_TEST_FAILURE",
    "VERIFIER_CRASH",
]


class TrialCheckResult(BaseModel):
    """Outcome parsed from a Harbor run output directory."""

    agent: str
    n_attempts: int
    rewards: list[float | None] = Field(default_factory=list)
    passed: bool
    output_dir: str
    details: dict = Field(default_factory=dict)


class HarborFailureDiagnosis(BaseModel):
    """Structured root-cause diagnosis extracted from Harbor trial logs."""

    failure_kind: FailureKind
    nop_reward: float | None = None
    oracle_reward: float | None = None
    oracle_exit_code: int | None = None
    oracle_log_excerpt: str = ""
    verifier_stdout_excerpt: str = ""
    grading_details: dict = Field(default_factory=dict)


class RepairPayload(BaseModel):
    """Structured LLM self-repair response patching implementation edits and/or tests."""

    rationale: str
    edits: list[FileEdit] = Field(default_factory=list)
    updated_test_code: str | None = None


class SelfRepairAttemptRecord(BaseModel):
    """Telemetry record for one Harbor self-repair iteration."""

    attempt: int
    failure_kind: FailureKind
    before_nop_reward: float | None = None
    before_oracle_reward: float | None = None
    rationale: str = ""
    failed_patch_file: str
    traceback_file: str


class SelfRepairSummary(BaseModel):
    """Complete archived summary of a multi-attempt Harbor self-repair trajectory."""

    task_id: str
    slug: str
    total_repairs: int
    resolved: bool
    final_nop_reward: float | None = None
    final_oracle_reward: float | None = None
    attempts: list[SelfRepairAttemptRecord] = Field(default_factory=list)


class TaskValidationResult(BaseModel):
    """Combined validation record for a single generated Harbor task."""

    task_id: str
    task_dir: str
    nop: TrialCheckResult
    oracle: TrialCheckResult
    determinism: TrialCheckResult | None = None
    repair_attempts: int = 0
    repair_trace_path: str | None = None
    passed: bool = False


def extract_harbor_rewards(output_dir: Path) -> list[float | None]:
    """Extract numeric rewards from Harbor job output directory."""
    rewards: list[float | None] = []

    reward_files = sorted(output_dir.rglob("verifier/reward.txt"))
    if reward_files:
        for rf in reward_files:
            raw = rf.read_text(encoding="utf-8").strip()
            try:
                rewards.append(float(raw))
            except ValueError:
                rewards.append(None)
        return rewards

    for res_name in ("result.json", "results.json"):
        for res_file in sorted(output_dir.rglob(res_name)):
            try:
                data = json.loads(res_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            if "verifier_result" in data:
                vr = data.get("verifier_result")
                if vr and isinstance(vr.get("rewards"), dict):
                    val = vr["rewards"].get("reward")
                    rewards.append(float(val) if val is not None else None)
                else:
                    rewards.append(None)
    return rewards


def extract_grading_details(output_dir: Path) -> dict:
    """Read grading_details.json emitted by test.sh if present."""
    for gd in sorted(output_dir.rglob("verifier/grading_details.json")):
        try:
            return json.loads(gd.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _read_first_matching(root: Path, pattern: str, max_chars: int = 4000) -> str:
    for path in sorted(root.rglob(pattern)):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace").strip()
            if len(text) > max_chars:
                return text[-max_chars:]
            return text
    return ""


def diagnose_harbor_failure(
    *,
    nop_dir: Path,
    oracle_dir: Path,
    nop_rewards: list[float | None],
    oracle_rewards: list[float | None],
    nop_details: dict,
    oracle_details: dict,
) -> HarborFailureDiagnosis:
    """Inspect Harbor agent & verifier trial logs to classify the exact failure mode."""
    nop_r = nop_rewards[0] if nop_rewards else None
    ora_r = oracle_rewards[0] if oracle_rewards else None

    oracle_log = _read_first_matching(oracle_dir, "agent/oracle.txt")
    exit_code_txt = _read_first_matching(oracle_dir, "agent/exit-code.txt", max_chars=32)
    oracle_exit = int(exit_code_txt) if exit_code_txt.isdigit() else None
    verifier_out = _read_first_matching(oracle_dir, "verifier/test-stdout.txt")
    if not verifier_out:
        verifier_out = _read_first_matching(nop_dir, "verifier/test-stdout.txt")

    if nop_r is None or ora_r is None or "error" in oracle_details or "error" in nop_details:
        kind: FailureKind = "VERIFIER_CRASH"
    elif (oracle_exit is not None and oracle_exit != 0) or (
        "patch does not apply" in oracle_log.lower()
        or "error: corrupt patch" in oracle_log.lower()
    ):
        kind = "PATCH_APPLY_ERROR"
    elif nop_details.get("regression_passed") is False or oracle_details.get("regression_passed") is False:
        kind = "REGRESSION_BROKEN"
    elif nop_r != 0.0:
        kind = "NOP_UNEXPECTED_PASS"
    else:
        kind = "ORACLE_TEST_FAILURE"

    return HarborFailureDiagnosis(
        failure_kind=kind,
        nop_reward=nop_r,
        oracle_reward=ora_r,
        oracle_exit_code=oracle_exit,
        oracle_log_excerpt=oracle_log,
        verifier_stdout_excerpt=verifier_out,
        grading_details=oracle_details or nop_details,
    )


def run_harbor_trial(
    *,
    harbor_bin: str,
    task_dir: Path,
    agent: str,
    n_attempts: int,
    output_dir: Path,
    delete_container: bool = True,
) -> tuple[subprocess.CompletedProcess[str], list[float | None], dict]:
    """Invoke `harbor run` against a task directory and parse rewards."""
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        harbor_bin,
        "run",
        "-p",
        str(task_dir),
        "-a",
        agent,
        "-k",
        str(n_attempts),
        "-o",
        str(output_dir),
        "--delete" if delete_container else "--no-delete",
        "-y",
        "-q",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    rewards = extract_harbor_rewards(output_dir)
    details = extract_grading_details(output_dir)
    return proc, rewards, details


def _apply_llm_repair_to_task_dir(
    *,
    bp: TaskBlueprint,
    task_dir: Path,
    diagnosis: HarborFailureDiagnosis,
    config: FactoryConfig,
    repo_path: Path,
    llm: LLMClient,
    attempt: int,
) -> str:
    """Use LLM + real Harbor traceback to repair fix.patch and/or test_<slug>.py in place."""
    spec_text = (task_dir / "instruction.md").read_text(encoding="utf-8")
    current_patch = (task_dir / "solution" / "fix.patch").read_text(encoding="utf-8")
    test_file = next((task_dir / "tests").glob("test_*.py"))
    current_test = test_file.read_text(encoding="utf-8")

    source_blobs: list[str] = []
    for rel in bp.target_files:
        txt = (repo_path / rel).read_text(encoding="utf-8")
        lines = txt.splitlines()
        snippet = txt if len(lines) <= 450 else "\n".join(lines[:220] + ["# ..."] + lines[-200:])
        source_blobs.append(f"### Upstream {rel} @ base_commit\n```python\n{snippet}\n```")

    prompt = (
        f"Harbor verification failed on attempt {attempt} for `{bp.task_id}` "
        f"(failure_kind={diagnosis.failure_kind}, nop={diagnosis.nop_reward}, "
        f"oracle={diagnosis.oracle_reward}).\n\n"
        f"## Specification (`instruction.md` - DO NOT violate)\n{spec_text}\n\n"
        f"## Current `solution/fix.patch`\n```diff\n{current_patch}\n```\n\n"
        f"## Current `tests/{test_file.name}`\n```python\n{current_test}\n```\n\n"
        f"## Harbor Verifier Traceback (`test-stdout.txt`)\n```\n{diagnosis.verifier_stdout_excerpt}\n```\n\n"
        f"## Harbor Oracle Agent Log (`oracle.txt`)\n```\n{diagnosis.oracle_log_excerpt}\n```\n\n"
        + "\n\n".join(source_blobs)
        + "\n\nProvide complete replacement `edits` against clean upstream `base_commit` files "
        "(so a fresh `git diff` replaces `solution/fix.patch`), and optionally `updated_test_code` "
        "if a test assertion had a bug while keeping 100% alignment with `instruction.md`."
    )

    payload = llm.generate_json(
        stage=f"stage5_self_repair_{attempt}",
        task_id=bp.task_id,
        system_instruction=(
            "You are an automated Harbor task repair agent. Fix failing patches or tests accurately."
        ),
        prompt=prompt,
        schema_model=RepairPayload,
    )
    assert payload is not None

    if payload.edits:
        wt = _create_worktree(repo_path, config.base_commit)
        try:
            apply_file_edits_in_worktree(wt, payload.edits)
            diff_proc = subprocess.run(
                ["git", "-C", str(wt), "diff", "--", "src/click/"],
                capture_output=True,
                text=True,
                check=True,
            )
            if not diff_proc.stdout.strip():
                raise ValueError("Self-repair edits produced an empty patch.")
            (task_dir / "solution" / "fix.patch").write_text(diff_proc.stdout, encoding="utf-8")
        finally:
            _remove_worktree(repo_path, wt)

    if payload.updated_test_code:
        ast.parse(payload.updated_test_code, filename=test_file.name)
        test_file.write_text(payload.updated_test_code, encoding="utf-8")

    return payload.rationale


RepairHook = Callable[[HarborFailureDiagnosis, Path, int], str]


def _rel_or_abs(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def validate_task_with_harbor(
    *,
    bp: TaskBlueprint,
    task_dir: Path,
    config: FactoryConfig,
    repo_path: Path,
    profile: RepoProfile,
    baseline: BaselineTestInventory,
    llm: LLMClient,
    check_determinism: bool = True,
    evidence_subdir: Path | None = None,
    delete_containers: bool = False,
    repair_hook: RepairHook | None = None,
) -> TaskValidationResult:
    """Execute nop (0.0), oracle (1.0), and determinism (-k 2) checks with traceback self-repair."""
    harbor_bin = config.resolve_harbor_bin()
    task_evidence_dir = evidence_subdir or (config.evidence_dir / bp.task_id)
    trace_dir = config.evidence_dir / "self_repair_traces" / f"{bp.task_id}_{bp.slug}"
    attempt_records: list[SelfRepairAttemptRecord] = []
    repairs = 0

    while True:
        nop_dir = task_evidence_dir / "nop"
        _, nop_rewards, nop_details = run_harbor_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent="nop",
            n_attempts=1,
            output_dir=nop_dir,
            delete_container=delete_containers,
        )
        nop_ok = (
            len(nop_rewards) == 1
            and nop_rewards[0] == 0.0
            and nop_details.get("regression_passed", True) is True
        )
        nop_res = TrialCheckResult(
            agent="nop",
            n_attempts=1,
            rewards=nop_rewards,
            passed=nop_ok,
            output_dir=_rel_or_abs(nop_dir, config.project_root),
            details=nop_details,
        )

        oracle_dir = task_evidence_dir / "oracle"
        _, oracle_rewards, oracle_details = run_harbor_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent="oracle",
            n_attempts=1,
            output_dir=oracle_dir,
            delete_container=delete_containers,
        )
        oracle_ok = (
            len(oracle_rewards) == 1
            and oracle_rewards[0] == 1.0
            and oracle_details.get("regression_passed", True) is True
        )
        oracle_res = TrialCheckResult(
            agent="oracle",
            n_attempts=1,
            rewards=oracle_rewards,
            passed=oracle_ok,
            output_dir=_rel_or_abs(oracle_dir, config.project_root),
            details=oracle_details,
        )

        if nop_ok and oracle_ok:
            break

        diagnosis = diagnose_harbor_failure(
            nop_dir=nop_dir,
            oracle_dir=oracle_dir,
            nop_rewards=nop_rewards,
            oracle_rewards=oracle_rewards,
            nop_details=nop_details,
            oracle_details=oracle_details,
        )

        if repairs >= config.max_repair_retries:
            trace_file = _write_repair_summary(
                trace_dir=trace_dir,
                bp=bp,
                task_dir=task_dir,
                resolved=False,
                nop_reward=nop_rewards[0] if nop_rewards else None,
                oracle_reward=oracle_rewards[0] if oracle_rewards else None,
                attempts=attempt_records,
                project_root=config.project_root,
            )
            return TaskValidationResult(
                task_id=bp.task_id,
                task_dir=_rel_or_abs(task_dir, config.project_root),
                nop=nop_res,
                oracle=oracle_res,
                repair_attempts=repairs,
                repair_trace_path=trace_file,
                passed=False,
            )

        repairs += 1
        trace_dir.mkdir(parents=True, exist_ok=True)
        patch_snap = trace_dir / f"attempt_{repairs}_failed.patch"
        tb_snap = trace_dir / f"attempt_{repairs}_traceback.txt"
        patch_snap.write_text(
            (task_dir / "solution" / "fix.patch").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        tb_snap.write_text(
            f"failure_kind: {diagnosis.failure_kind}\n"
            f"nop_reward: {diagnosis.nop_reward}\n"
            f"oracle_reward: {diagnosis.oracle_reward}\n"
            f"grading_details: {json.dumps(diagnosis.grading_details)}\n\n"
            f"--- verifier/test-stdout.txt ---\n{diagnosis.verifier_stdout_excerpt}\n\n"
            f"--- agent/oracle.txt ---\n{diagnosis.oracle_log_excerpt}\n",
            encoding="utf-8",
        )

        if repair_hook is not None:
            rationale = repair_hook(diagnosis, task_dir, repairs)
            llm.record_telemetry(
                stage=f"stage5_self_repair_{repairs}",
                task_id=bp.task_id,
                provider=llm.resolve_provider()[0],
                model=llm.resolve_provider()[1],
                status="repaired_via_hook",
                duration_ms=0.0,
                note=f"{diagnosis.failure_kind}: {rationale}",
            )
        elif llm.is_live_provider():
            rationale = _apply_llm_repair_to_task_dir(
                bp=bp,
                task_dir=task_dir,
                diagnosis=diagnosis,
                config=config,
                repo_path=repo_path,
                llm=llm,
                attempt=repairs,
            )
        else:
            llm.generate_text(
                stage=f"stage5_self_repair_{repairs}",
                task_id=bp.task_id,
                system_instruction="Repair failing Harbor task patch or test suite.",
                prompt=(
                    f"Repair attempt {repairs} for {bp.task_id}: "
                    f"kind={diagnosis.failure_kind}, oracle={diagnosis.oracle_reward}"
                ),
            )
            synthesized = synthesize_task(bp, config, repo_path, profile, baseline, llm)
            if task_dir.parent == config.tasks_dir:
                task_dir = package_task(synthesized, config)
            else:
                (task_dir / "solution" / "fix.patch").write_text(
                    synthesized.fix_patch, encoding="utf-8"
                )
            rationale = (
                f"Restored missing normalization/deduplication logic after {diagnosis.failure_kind} "
                f"(oracle={diagnosis.oracle_reward})."
            )

        attempt_records.append(
            SelfRepairAttemptRecord(
                attempt=repairs,
                failure_kind=diagnosis.failure_kind,
                before_nop_reward=diagnosis.nop_reward,
                before_oracle_reward=diagnosis.oracle_reward,
                rationale=rationale,
                failed_patch_file=_rel_or_abs(patch_snap, config.project_root),
                traceback_file=_rel_or_abs(tb_snap, config.project_root),
            )
        )

    trace_file = _write_repair_summary(
        trace_dir=trace_dir,
        bp=bp,
        task_dir=task_dir,
        resolved=True,
        nop_reward=nop_res.rewards[0] if nop_res.rewards else None,
        oracle_reward=oracle_res.rewards[0] if oracle_res.rewards else None,
        attempts=attempt_records,
        project_root=config.project_root,
    )

    det_res: TrialCheckResult | None = None
    det_ok = True
    if check_determinism:
        det_dir = task_evidence_dir / "determinism"
        _, det_rewards, det_details = run_harbor_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent="oracle",
            n_attempts=2,
            output_dir=det_dir,
            delete_container=True,
        )
        det_ok = len(det_rewards) == 2 and all(r == 1.0 for r in det_rewards)
        det_res = TrialCheckResult(
            agent="oracle",
            n_attempts=2,
            rewards=det_rewards,
            passed=det_ok,
            output_dir=_rel_or_abs(det_dir, config.project_root),
            details=det_details,
        )

    return TaskValidationResult(
        task_id=bp.task_id,
        task_dir=_rel_or_abs(task_dir, config.project_root),
        nop=nop_res,
        oracle=oracle_res,
        determinism=det_res,
        repair_attempts=repairs,
        repair_trace_path=trace_file,
        passed=nop_res.passed and oracle_res.passed and det_ok,
    )


def _write_repair_summary(
    *,
    trace_dir: Path,
    bp: TaskBlueprint,
    task_dir: Path,
    resolved: bool,
    nop_reward: float | None,
    oracle_reward: float | None,
    attempts: list[SelfRepairAttemptRecord],
    project_root: Path,
) -> str | None:
    if not attempts:
        return None
    trace_dir.mkdir(parents=True, exist_ok=True)
    repaired_patch = trace_dir / "repaired_final.patch"
    repaired_patch.write_text(
        (task_dir / "solution" / "fix.patch").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    summary = SelfRepairSummary(
        task_id=bp.task_id,
        slug=bp.slug,
        total_repairs=len(attempts),
        resolved=resolved,
        final_nop_reward=nop_reward,
        final_oracle_reward=oracle_reward,
        attempts=attempts,
    )
    summary_path = trace_dir / "self_repair_summary.json"
    summary_path.write_text(
        json.dumps(summary.model_dump(mode="json"), indent=2) + "\n",
        encoding="utf-8",
    )
    return _rel_or_abs(summary_path, project_root)
