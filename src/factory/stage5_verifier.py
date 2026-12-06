"""Stage 5: Automated Harbor v0.25.x verifier (nop, oracle, determinism) and traceback-driven self-repair."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from factory.config import FactoryConfig
from factory.llm import LLMClient
from factory.stage1_profiler import BaselineTestInventory, RepoProfile
from factory.stage2_planner import TaskBlueprint
from factory.stage3_synthesizer import (
    FileEdit,
    _check_local_spec_contract,
    _create_worktree,
    _remove_worktree,
    apply_file_edits_in_worktree,
    format_target_source_context,
    synthesize_task,
    validate_feature_test_code,
    write_lf,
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

    reward_json_files = sorted(output_dir.rglob("verifier/reward.json"))
    if reward_json_files:
        for rjf in reward_json_files:
            try:
                data = json.loads(rjf.read_text(encoding="utf-8"))
                val = data.get("reward") if isinstance(data, dict) else data
                rewards.append(float(val) if val is not None else None)
            except (ValueError, TypeError, json.JSONDecodeError):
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
    try:
        oracle_exit: int | None = int(exit_code_txt) if exit_code_txt else None
    except ValueError:
        oracle_exit = None
    oracle_out = _read_first_matching(oracle_dir, "verifier/test-stdout.txt")
    nop_out = _read_first_matching(nop_dir, "verifier/test-stdout.txt")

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

    if kind == "NOP_UNEXPECTED_PASS" or (
        nop_details.get("regression_passed") is False and ora_r == 1.0
    ):
        verifier_out = nop_out or oracle_out
    elif nop_r != 0.0 and ora_r != 1.0 and nop_out and oracle_out:
        verifier_out = f"[nop]\n{nop_out}\n\n[oracle]\n{oracle_out}"[-4000:]
    else:
        verifier_out = oracle_out or nop_out

    return HarborFailureDiagnosis(
        failure_kind=kind,
        nop_reward=nop_r,
        oracle_reward=ora_r,
        oracle_exit_code=oracle_exit,
        oracle_log_excerpt=oracle_log,
        verifier_stdout_excerpt=verifier_out,
        grading_details=oracle_details or nop_details,
    )


_FILE_URI_REPO_RE = re.compile(
    r"file:///[^\r\n\"'\s]*?/coding-task-factory([/\\][^\r\n\"'\s]*)?",
    re.IGNORECASE,
)
_WIN_REPO_PATH_RE = re.compile(
    r"(?<![A-Za-z])[A-Za-z]:[\\/][^\r\n\"']*?[\\/]coding-task-factory([\\/][^\r\n\"']*)?",
    re.IGNORECASE,
)
_POSIX_REPO_PATH_RE = re.compile(
    r"/(?:Users|home|private/var/folders|var/folders|tmp)/[^\r\n\"']*?/coding-task-factory(/[^\"\r\n'\s]*)?",
)


def scrub_host_paths(text: str) -> str:
    """Replace machine-specific host checkout paths with portable `<repo>` markers."""

    def _norm_uri(match: re.Match[str]) -> str:
        suffix = (match.group(1) or "").replace("\\", "/")
        return f"file:///workspace/coding-task-factory{suffix}"

    def _norm_repo(match: re.Match[str]) -> str:
        suffix = (match.group(1) or "").replace("\\", "/")
        return f"<repo>{suffix}"

    cleaned = _FILE_URI_REPO_RE.sub(_norm_uri, text)
    cleaned = _WIN_REPO_PATH_RE.sub(_norm_repo, cleaned)
    cleaned = _POSIX_REPO_PATH_RE.sub(_norm_repo, cleaned)
    return cleaned


def _scrub_json_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_host_paths(value)
    if isinstance(value, list):
        return [_scrub_json_value(item) for item in value]
    if isinstance(value, dict):
        return {k: _scrub_json_value(v) for k, v in value.items()}
    return value


def sanitize_trial_artifacts(output_dir: Path) -> None:
    """Prune duplicated Click source exports and scrub host paths in Harbor trial logs."""
    if not output_dir.exists():
        return

    # Separate-verifier exports /workspace/click/src/click into each trial's artifacts/;
    # manifest.json preserves the audit inventory without committing 550 KB of Click per trial.
    for artifacts_dir in list(output_dir.rglob("artifacts")):
        if artifacts_dir.is_dir():
            ws_copy = artifacts_dir / "workspace"
            if ws_copy.is_dir():
                shutil.rmtree(ws_copy, ignore_errors=True)

    for file_path in sorted(output_dir.rglob("*")):
        if not file_path.is_file():
            continue
        suffix = file_path.suffix.lower()
        if suffix == ".json":
            try:
                raw = file_path.read_text(encoding="utf-8")
                parsed = json.loads(raw)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            scrubbed = _scrub_json_value(parsed)
            rendered = json.dumps(scrubbed, indent=2) + "\n"
            if rendered != raw.replace("\r\n", "\n"):
                write_lf(file_path, rendered)
        elif suffix in {".txt", ".log"}:
            try:
                raw = file_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            scrubbed_txt = scrub_host_paths(raw).replace("\r\n", "\n")
            if scrubbed_txt != raw.replace("\r\n", "\n"):
                write_lf(file_path, scrubbed_txt)


def ensure_docker_running() -> None:
    """Fail fast with an actionable error when the Docker daemon is unreachable."""
    proc = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "docker info failed").strip()
        raise RuntimeError(
            "Docker daemon is not running or unreachable. Start Docker Desktop before "
            f"running Harbor validation or audits.\nDetails: {detail}"
        )


_DOCKER_NONE_FALLBACK_BINS: set[str] = set()


def _ensure_task_docker_image(task_dir: Path) -> str:
    """Build or reuse the cached Docker environment image for a packaged task."""
    env_dir = task_dir / "environment"
    dockerfile = env_dir / "Dockerfile"
    if not dockerfile.is_file():
        raise FileNotFoundError(f"Missing Dockerfile in {env_dir}")
    digest = hashlib.sha256(dockerfile.read_bytes()).hexdigest()[:12]
    tag = f"ctf-harbor-env:{digest}"
    inspect_proc = subprocess.run(
        ["docker", "image", "inspect", tag],
        capture_output=True,
        text=True,
    )
    if inspect_proc.returncode == 0:
        return tag
    build_proc = subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(env_dir)],
        capture_output=True,
        text=True,
    )
    if build_proc.returncode != 0:
        detail = (build_proc.stderr or build_proc.stdout or "docker build failed").strip()
        raise RuntimeError(f"Docker image build failed for {task_dir.name}: {detail}")
    return tag


def _run_docker_none_isolated_trial(
    *,
    task_dir: Path,
    agent: str,
    n_attempts: int,
    output_dir: Path,
    delete_container: bool = True,
) -> tuple[subprocess.CompletedProcess[str], list[float | None], dict]:
    """Run network-isolated (--network none) separate agent/verifier Docker trials.

    Used automatically on Docker Desktop (macOS LinuxKit) when `harbor run`
    rejects `network_mode='no-network'` due to missing `CONFIG_NFT_FIB_INET`.
    Preserves `task.toml` hardening, `--network none` isolation, `agent` vs
    `root` user split, and `artifacts = ["/workspace/click/src/click"]` export.
    """
    image_tag = _ensure_task_docker_image(task_dir)
    last_ver_proc: subprocess.CompletedProcess[str] | None = None

    for attempt in range(1, max(1, n_attempts) + 1):
        trial_dir = output_dir / "docker_none" / f"{task_dir.name}__attempt_{attempt}"
        agent_dir = trial_dir / "agent"
        verifier_dir = trial_dir / "verifier"
        agent_dir.mkdir(parents=True, exist_ok=True)
        verifier_dir.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="ctf_artifacts_") as art_tmp:
            art_host = Path(art_tmp)
            os.chmod(art_host, 0o777)
            artifacts_mount: list[str] = []

            if agent == "oracle":
                agent_cmd = [
                    "docker",
                    "run",
                    *(["--rm"] if delete_container else []),
                    "--network",
                    "none",
                    "-v",
                    f"{(task_dir / 'solution').resolve()}:/solution:ro",
                    "-v",
                    f"{art_host.resolve()}:/export_artifacts:rw",
                    image_tag,
                    "bash",
                    "-c",
                    (
                        "bash /solution/solve.sh && "
                        "mkdir -p /export_artifacts/workspace/click/src && "
                        "cp -a /workspace/click/src/click /export_artifacts/workspace/click/src/"
                    ),
                ]
                agent_proc = subprocess.run(agent_cmd, capture_output=True, text=True)
                oracle_log = "\n".join(
                    p.strip() for p in (agent_proc.stdout, agent_proc.stderr) if p and p.strip()
                )
                write_lf(agent_dir / "oracle.txt", (oracle_log + "\n") if oracle_log else "")
                write_lf(agent_dir / "exit-code.txt", f"{agent_proc.returncode}\n")
                exported_pkg = art_host / "workspace" / "click" / "src" / "click"
                if agent_proc.returncode == 0 and exported_pkg.is_dir():
                    artifacts_mount = ["-v", f"{art_host.resolve()}:/logs/artifacts:ro"]

            ver_cmd = [
                "docker",
                "run",
                *(["--rm"] if delete_container else []),
                "--network",
                "none",
                "--user",
                "root",
                "-v",
                f"{(task_dir / 'tests').resolve()}:/tests:ro",
                "-v",
                f"{verifier_dir.resolve()}:/logs/verifier:rw",
                *artifacts_mount,
                image_tag,
                "bash",
                "/tests/test.sh",
            ]
            last_ver_proc = subprocess.run(ver_cmd, capture_output=True, text=True)
            ver_out = "\n".join(
                p.strip() for p in (last_ver_proc.stdout, last_ver_proc.stderr) if p and p.strip()
            )
            write_lf(verifier_dir / "test-stdout.txt", (ver_out + "\n") if ver_out else "")

    sanitize_trial_artifacts(output_dir)
    rewards = extract_harbor_rewards(output_dir)
    details = extract_grading_details(output_dir)
    assert last_ver_proc is not None
    return last_ver_proc, rewards, details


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

    if harbor_bin in _DOCKER_NONE_FALLBACK_BINS:
        return _run_docker_none_isolated_trial(
            task_dir=task_dir,
            agent=agent,
            n_attempts=n_attempts,
            output_dir=output_dir,
            delete_container=delete_container,
        )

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
    sanitize_trial_artifacts(output_dir)
    rewards = extract_harbor_rewards(output_dir)
    details = extract_grading_details(output_dir)
    if proc.returncode != 0 and (not rewards or all(r is None for r in rewards)):
        err_text = "\n".join(
            part.strip() for part in (proc.stderr, proc.stdout) if part and part.strip()
        )[-1500:]
        err_l = err_text.lower()
        if "network_mode='no-network' is not supported by" in err_text:
            _DOCKER_NONE_FALLBACK_BINS.add(harbor_bin)
            if output_dir.exists():
                shutil.rmtree(output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)
            return _run_docker_none_isolated_trial(
                task_dir=task_dir,
                agent=agent,
                n_attempts=n_attempts,
                output_dir=output_dir,
                delete_container=delete_container,
            )
        if any(
            tok in err_l
            for tok in ("docker", "daemon", "dockerdesktoplinuxengine", "cannot connect", "npipe")
        ):
            raise RuntimeError(
                f"Harbor aborted due to container/Docker error (no self-repair triggered):\n{err_text}"
            )
        if not details and err_text:
            details = {"error": err_text}
    return proc, rewards, details


def _apply_llm_repair_to_task_dir(
    *,
    bp: TaskBlueprint,
    task_dir: Path,
    diagnosis: HarborFailureDiagnosis,
    config: FactoryConfig,
    repo_path: Path,
    profile: RepoProfile,
    llm: LLMClient,
    attempt: int,
) -> str:
    """Use LLM + real Harbor traceback to repair fix.patch and/or test_<slug>.py in place."""
    spec_text = (task_dir / "instruction.md").read_text(encoding="utf-8")
    current_patch = (task_dir / "solution" / "fix.patch").read_text(encoding="utf-8")
    test_file = next((task_dir / "tests").glob("test_*.py"))
    current_test = test_file.read_text(encoding="utf-8")
    provider_name = llm.resolve_provider()[0]
    compact = provider_name == "groq"
    if compact:
        source_context = format_target_source_context(
            repo_path, bp, max_full_lines=120, max_total_chars=6000
        )
    elif provider_name == "ollama":
        source_context = format_target_source_context(
            repo_path, bp, max_full_lines=900, max_total_chars=24000
        )
    else:
        source_context = format_target_source_context(repo_path, bp)
    stdout_excerpt = (
        diagnosis.verifier_stdout_excerpt[-1500:]
        if compact
        else diagnosis.verifier_stdout_excerpt
    )
    oracle_excerpt = (
        diagnosis.oracle_log_excerpt[-1000:] if compact else diagnosis.oracle_log_excerpt
    )

    base_prompt = (
        f"Harbor verification failed on attempt {attempt} for `{bp.task_id}` "
        f"(failure_kind={diagnosis.failure_kind}, nop={diagnosis.nop_reward}, "
        f"oracle={diagnosis.oracle_reward}).\n\n"
        f"## Specification (`instruction.md` - DO NOT violate)\n{spec_text}\n\n"
        f"## Current `solution/fix.patch`\n```diff\n{current_patch}\n```\n\n"
        f"## Current `tests/{test_file.name}`\n```python\n{current_test}\n```\n\n"
        f"## Harbor Verifier Traceback (`test-stdout.txt`)\n```\n{stdout_excerpt}\n```\n\n"
        f"## Harbor Oracle Agent Log (`oracle.txt`)\n```\n{oracle_excerpt}\n```\n\n"
        f"## Upstream Target Sources @ base_commit\n{source_context}\n\n"
        "Provide complete replacement `edits` against clean upstream `base_commit` files "
        "(so a fresh `git diff` replaces `solution/fix.patch`), and optionally `updated_test_code` "
        "if a test assertion had a bug while keeping 100% alignment with `instruction.md`."
    )

    repair_feedback = ""
    last_err: Exception | None = None
    for local_try in range(2):
        prompt = base_prompt if not repair_feedback else f"{base_prompt}\n\n{repair_feedback}"
        payload = llm.generate_json(
            stage=(
                f"stage5_self_repair_{attempt}"
                if local_try == 0
                else f"stage5_self_repair_{attempt}_local_retry_{local_try}"
            ),
            task_id=bp.task_id,
            system_instruction=(
                "You are an automated Harbor task repair agent. Fix failing patches or tests accurately."
            ),
            prompt=prompt,
            schema_model=RepairPayload,
        )
        assert payload is not None
        new_patch = current_patch.replace("\r\n", "\n")
        new_test_code = (
            payload.updated_test_code.replace("\r\n", "\n")
            if payload.updated_test_code
            else current_test.replace("\r\n", "\n")
        )
        new_f2p: list[str] | None = None

        wt = _create_worktree(repo_path, config.base_commit)
        try:
            if not payload.edits and not payload.updated_test_code:
                raise ValueError("Self-repair returned neither source edits nor updated_test_code.")
            if payload.edits:
                apply_file_edits_in_worktree(wt, payload.edits)
                diff_proc = subprocess.run(
                    ["git", "-C", str(wt), "diff", "--", "src/click/"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                new_patch = diff_proc.stdout.replace("\r\n", "\n")
                if not new_patch.strip():
                    raise ValueError("Self-repair edits produced an empty patch.")
            elif payload.updated_test_code:
                tmp_patch = wt / "_repair_current.patch"
                write_lf(tmp_patch, new_patch)
                subprocess.run(
                    ["git", "-C", str(wt), "apply", str(tmp_patch)],
                    capture_output=True,
                    text=True,
                    check=True,
                )

            if payload.updated_test_code:
                validate_feature_test_code(new_test_code, test_file.name)
                write_lf(wt / "tests" / test_file.name, new_test_code)
                env = {**os.environ, "PYTHONPATH": str(wt / "src")}
                collect_proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "-p",
                        "no:cacheprovider",
                        "--collect-only",
                        "-q",
                        f"tests/{test_file.name}",
                    ],
                    cwd=str(wt),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                new_f2p = [
                    line.strip()
                    for line in collect_proc.stdout.splitlines()
                    if line.strip().startswith(f"tests/{test_file.name}::")
                ]
                if not new_f2p:
                    raise ValueError(f"Repaired test file {test_file.name} collected 0 tests.")

            contract_issues = _check_local_spec_contract(
                spec_text, new_patch, new_test_code, bp, profile
            )
            if contract_issues:
                raise ValueError(
                    "Repaired task violates spec contract: " + "; ".join(contract_issues)
                )

            if payload.edits:
                write_lf(task_dir / "solution" / "fix.patch", new_patch)
            if payload.updated_test_code:
                write_lf(test_file, new_test_code)
            if new_f2p is not None:
                write_lf(
                    task_dir / "tests" / "fail_to_pass.json",
                    json.dumps(new_f2p, indent=2) + "\n",
                )
            return payload.rationale
        except Exception as exc:
            last_err = exc
            repair_feedback = (
                f"Previous repair payload failed local validation:\n{exc}\n"
                "Provide exact verbatim `target` snippets and contract-compliant code."
            )
        finally:
            _remove_worktree(repo_path, wt)

    assert last_err is not None
    raise last_err


RepairHook = Callable[[HarborFailureDiagnosis, Path, int], str]


def _rel_or_abs(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


_BUILTIN_CATALOG_TASKS = frozenset(
    {
        ("task_01", "byte_size_param_type"),
        ("task_02", "option_constraints"),
        ("task_03", "command_json_schema"),
        ("task_04", "group_command_aliases"),
        ("task_05", "clirunner_fs_trace"),
        ("task_06", "shell_completion_policy"),
    }
)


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
        write_lf(patch_snap, (task_dir / "solution" / "fix.patch").read_text(encoding="utf-8"))
        write_lf(
            tb_snap,
            f"failure_kind: {diagnosis.failure_kind}\n"
            f"nop_reward: {diagnosis.nop_reward}\n"
            f"oracle_reward: {diagnosis.oracle_reward}\n"
            f"grading_details: {json.dumps(diagnosis.grading_details)}\n\n"
            f"--- verifier/test-stdout.txt ---\n{diagnosis.verifier_stdout_excerpt}\n\n"
            f"--- agent/oracle.txt ---\n{diagnosis.oracle_log_excerpt}\n",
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
                profile=profile,
                llm=llm,
                attempt=repairs,
            )
        else:
            if (bp.task_id, bp.slug) not in _BUILTIN_CATALOG_TASKS:
                raise RuntimeError(
                    f"Harbor verification failed for live task {bp.task_id} ({bp.slug}) and no "
                    "live LLM provider is configured for traceback self-repair "
                    "(pass e.g. `--provider ollama`)."
                )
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
                write_lf(task_dir / "solution" / "fix.patch", synthesized.fix_patch)
            rationale = (
                f"Restored verified reference implementation for {bp.task_id} after "
                f"{diagnosis.failure_kind} (nop={diagnosis.nop_reward}, oracle={diagnosis.oracle_reward})."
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
    write_lf(repaired_patch, (task_dir / "solution" / "fix.patch").read_text(encoding="utf-8"))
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
    write_lf(summary_path, json.dumps(summary.model_dump(mode="json"), indent=2) + "\n")
    return _rel_or_abs(summary_path, project_root)
