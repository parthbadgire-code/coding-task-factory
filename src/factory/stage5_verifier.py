"""Stage 5: Automated Harbor v0.25.x verifier (nop, oracle, determinism) and bounded self-repair."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field

from factory.config import FactoryConfig
from factory.llm import LLMClient
from factory.stage1_profiler import BaselineTestInventory, RepoProfile
from factory.stage2_planner import TaskBlueprint
from factory.stage3_synthesizer import synthesize_task
from factory.stage4_packager import package_task


class TrialCheckResult(BaseModel):
    """Outcome parsed from a Harbor run output directory."""

    agent: str
    n_attempts: int
    rewards: list[float | None] = Field(default_factory=list)
    passed: bool
    output_dir: str
    details: dict = Field(default_factory=dict)


class TaskValidationResult(BaseModel):
    """Combined validation record for a single generated Harbor task."""

    task_id: str
    task_dir: str
    nop: TrialCheckResult
    oracle: TrialCheckResult
    determinism: TrialCheckResult | None = None
    repair_attempts: int = 0
    passed: bool = False


def extract_harbor_rewards(output_dir: Path) -> list[float | None]:
    """Extract numeric rewards from Harbor job output directory."""
    rewards: list[float | None] = []

    # Primary source: reward.txt files inside trial verifier dirs
    reward_files = sorted(output_dir.rglob("verifier/reward.txt"))
    if reward_files:
        for rf in reward_files:
            raw = rf.read_text(encoding="utf-8").strip()
            try:
                rewards.append(float(raw))
            except ValueError:
                rewards.append(None)
        return rewards

    # Fallback: parse result.json / results.json if reward.txt not written (e.g., crash -> null)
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
) -> TaskValidationResult:
    """Execute nop (0.0), oracle (1.0), and determinism (-k 2) checks with bounded self-repair."""
    harbor_bin = config.resolve_harbor_bin()
    task_evidence_dir = config.evidence_dir / bp.task_id
    repairs = 0

    while True:
        # 1. Baseline nop check -> MUST equal 0.0 and regression_passed == True
        _, nop_rewards, nop_details = run_harbor_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent="nop",
            n_attempts=1,
            output_dir=task_evidence_dir / "nop",
            delete_container=False,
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
            output_dir=str((task_evidence_dir / "nop").relative_to(config.project_root)),
            details=nop_details,
        )

        # 2. Oracle check -> MUST equal 1.0
        _, oracle_rewards, oracle_details = run_harbor_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent="oracle",
            n_attempts=1,
            output_dir=task_evidence_dir / "oracle",
            delete_container=False,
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
            output_dir=str((task_evidence_dir / "oracle").relative_to(config.project_root)),
            details=oracle_details,
        )

        if nop_ok and oracle_ok:
            break

        if repairs >= config.max_repair_retries:
            return TaskValidationResult(
                task_id=bp.task_id,
                task_dir=str(task_dir.relative_to(config.project_root)),
                nop=nop_res,
                oracle=oracle_res,
                repair_attempts=repairs,
                passed=False,
            )

        repairs += 1
        llm.generate_text(
            stage="stage5_self_repair",
            task_id=bp.task_id,
            system_instruction="Repair failing Harbor task patch or test suite.",
            prompt=(
                f"Repair attempt {repairs} for {bp.task_id}: "
                f"nop_rewards={nop_rewards}, oracle_rewards={oracle_rewards}"
            ),
        )
        synthesized = synthesize_task(bp, config, repo_path, profile, baseline, llm)
        task_dir = package_task(synthesized, config)

    # 3. Determinism check (-k 2 on oracle)
    det_res: TrialCheckResult | None = None
    det_ok = True
    if check_determinism:
        _, det_rewards, det_details = run_harbor_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent="oracle",
            n_attempts=2,
            output_dir=task_evidence_dir / "determinism",
            delete_container=True,
        )
        det_ok = len(det_rewards) == 2 and all(r == 1.0 for r in det_rewards)
        det_res = TrialCheckResult(
            agent="oracle",
            n_attempts=2,
            rewards=det_rewards,
            passed=det_ok,
            output_dir=str((task_evidence_dir / "determinism").relative_to(config.project_root)),
            details=det_details,
        )

    return TaskValidationResult(
        task_id=bp.task_id,
        task_dir=str(task_dir.relative_to(config.project_root)),
        nop=nop_res,
        oracle=oracle_res,
        determinism=det_res,
        repair_attempts=repairs,
        passed=nop_res.passed and oracle_res.passed and det_ok,
    )
