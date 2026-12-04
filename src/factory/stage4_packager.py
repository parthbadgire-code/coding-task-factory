"""Stage 4: Harbor v0.25.x task package emitter and static pre-flight validator."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tomllib
import uuid
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from factory.config import FactoryConfig
from factory.stage3_synthesizer import (
    FORBIDDEN_TEST_IMPORTS,
    SynthesizedTask,
    validate_feature_test_code,
    write_lf,
)

__all__ = ["FORBIDDEN_TEST_IMPORTS", "package_task", "validate_package_static"]


def package_task(synthesized: SynthesizedTask, config: FactoryConfig) -> Path:
    """Render a complete Harbor v0.25.x task package under tasks/."""
    bp = synthesized.blueprint
    task_dir = config.tasks_dir / f"{bp.task_id}_{bp.slug}"
    env_dir = task_dir / "environment"
    sol_dir = task_dir / "solution"
    tests_dir = task_dir / "tests"

    for d in (env_dir, sol_dir, tests_dir):
        d.mkdir(parents=True, exist_ok=True)

    jinja_env = Environment(
        loader=FileSystemLoader(str(config.templates_dir)),
        keep_trailing_newline=True,
    )

    task_toml = jinja_env.get_template("task.toml.j2").render(
        task_id=f"click_{bp.slug}",
        repository="https://github.com/pallets/click",
        release_tag=config.release_tag,
        base_commit=config.base_commit,
        license=config.repo_license,
        difficulty=bp.complexity,
        subsystem=bp.subsystem,
    )
    dockerfile = jinja_env.get_template("Dockerfile.j2").render(
        docker_base_image=config.docker_base_image,
        repo_url=config.repo_url,
        base_commit=config.base_commit,
        flit_core_version=config.flit_core_version,
        pytest_version=config.pytest_version,
    )
    solve_sh = jinja_env.get_template("solve.sh.j2").render()
    test_sh = jinja_env.get_template("test.sh.j2").render()

    write_lf(task_dir / "task.toml", task_toml)
    write_lf(task_dir / "instruction.md", synthesized.instruction_md)
    write_lf(env_dir / "Dockerfile", dockerfile)

    solve_path = sol_dir / "solve.sh"
    write_lf(solve_path, solve_sh)
    os.chmod(solve_path, os.stat(solve_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    write_lf(sol_dir / "fix.patch", synthesized.fix_patch)

    test_sh_path = tests_dir / "test.sh"
    write_lf(test_sh_path, test_sh)
    os.chmod(
        test_sh_path,
        os.stat(test_sh_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH,
    )

    # Remove stale test_*.py files from prior generations before writing current test file
    for stale in tests_dir.glob("test_*.py"):
        stale.unlink()
    write_lf(tests_dir / synthesized.test_filename, synthesized.test_code)
    write_lf(
        tests_dir / "fail_to_pass.json",
        json.dumps(synthesized.fail_to_pass, indent=2) + "\n",
    )
    write_lf(
        tests_dir / "pass_to_pass.json",
        json.dumps(synthesized.pass_to_pass, indent=2) + "\n",
    )

    return task_dir


def _extract_patch_paths(patch_text: str) -> list[str]:
    paths: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            paths.append(line.removeprefix("+++ b/"))
    return paths


def _check_test_ast_and_network(test_file: Path) -> None:
    validate_feature_test_code(test_file.read_text(encoding="utf-8"), test_file.name)


def validate_package_static(
    task_dir: Path,
    config: FactoryConfig,
    repo_path: Path,
    run_harbor_lint: bool = True,
) -> list[str]:
    """Verify static structural, patch, test, and Harbor lint invariants."""
    errors: list[str] = []
    required = [
        task_dir / "task.toml",
        task_dir / "instruction.md",
        task_dir / "environment" / "Dockerfile",
        task_dir / "solution" / "solve.sh",
        task_dir / "solution" / "fix.patch",
        task_dir / "tests" / "test.sh",
        task_dir / "tests" / "fail_to_pass.json",
        task_dir / "tests" / "pass_to_pass.json",
    ]
    for path in required:
        if not path.is_file():
            errors.append(f"Missing required file: {path}")
    if errors:
        return errors

    toml_data = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))
    meta = toml_data.get("metadata", {})
    sha = str(meta.get("base_commit", ""))
    if len(sha) != 40 or any(ch not in "0123456789abcdef" for ch in sha):
        errors.append(f"Invalid metadata.base_commit SHA: {sha!r}")
    if meta.get("license") != config.repo_license:
        errors.append(f"Unexpected metadata.license: {meta.get('license')!r}")
    if meta.get("harbor", {}).get("lint"):
        errors.append("task.toml must not define metadata.harbor.lint ignores under hardened lint.")
    if toml_data.get("verifier", {}).get("environment_mode") != "separate":
        errors.append("task.toml [verifier].environment_mode must be 'separate'.")
    if not toml_data.get("agent", {}).get("user"):
        errors.append("task.toml [agent].user must specify a non-root user.")
    if "/workspace/click/src/click" not in toml_data.get("artifacts", []):
        errors.append("task.toml artifacts must export '/workspace/click/src/click'.")
    if toml_data.get("environment", {}).get("network_mode") != "no-network":
        errors.append("task.toml [environment].network_mode must be 'no-network'.")

    patch_path = task_dir / "solution" / "fix.patch"
    patch_text = patch_path.read_text(encoding="utf-8")
    if not patch_text.strip():
        errors.append("solution/fix.patch is empty")
    touched = _extract_patch_paths(patch_text)
    if not touched:
        errors.append("solution/fix.patch touches no files")
    for p in touched:
        if p.startswith("tests/") or "/tests/" in p:
            errors.append(f"solution/fix.patch must not modify tests: {p}")

    # Verify patch applies cleanly against base_commit in temporary worktree
    wt = repo_path.parent / f"_wt_static_{uuid.uuid4().hex[:8]}"
    try:
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "add", "--detach", str(wt), sha],
            capture_output=True,
            text=True,
            check=True,
        )
        apply_check = subprocess.run(
            ["git", "-C", str(wt), "apply", "--check", str(patch_path)],
            capture_output=True,
            text=True,
        )
        if apply_check.returncode != 0:
            errors.append(f"git apply --check failed: {apply_check.stderr.strip()}")
    finally:
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(wt)],
            capture_output=True,
            text=True,
        )

    f2p = json.loads((task_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8"))
    p2p = json.loads((task_dir / "tests" / "pass_to_pass.json").read_text(encoding="utf-8"))
    if not isinstance(f2p, list) or not f2p:
        errors.append("tests/fail_to_pass.json must be a non-empty list")
    if not isinstance(p2p, list) or not p2p:
        errors.append("tests/pass_to_pass.json must be a non-empty list")
    if isinstance(f2p, list) and isinstance(p2p, list) and (set(f2p) & set(p2p)):
        errors.append("fail_to_pass.json and pass_to_pass.json must be disjoint")

    test_files = list((task_dir / "tests").glob("test_*.py"))
    if not test_files:
        errors.append("Missing feature test_*.py file under tests/")
    for tf in test_files:
        try:
            _check_test_ast_and_network(tf)
        except Exception as exc:
            errors.append(f"Test AST/network check failed on {tf.name}: {exc}")

    if run_harbor_lint:
        lint_proc = subprocess.run(
            [config.resolve_harbor_bin(), "lint", "--select", "ALL", str(task_dir), "--json"],
            capture_output=True,
            text=True,
        )
        if lint_proc.returncode != 0:
            errors.append(
                f"harbor lint --select ALL failed (exit {lint_proc.returncode}): "
                f"{lint_proc.stdout.strip()} {lint_proc.stderr.strip()}"
            )
        else:
            try:
                findings = json.loads(lint_proc.stdout or "[]")
            except json.JSONDecodeError as exc:
                errors.append(f"harbor lint --select ALL returned invalid JSON: {exc}")
            else:
                if findings:
                    errors.append(f"harbor lint --select ALL reported findings: {findings}")

    return errors
