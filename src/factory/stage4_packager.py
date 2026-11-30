"""Stage 4: Harbor v0.25.x task package emitter and static pre-flight validator."""

from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
import tomllib
import uuid
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from factory.config import FactoryConfig
from factory.stage3_synthesizer import SynthesizedTask

FORBIDDEN_TEST_IMPORTS = frozenset(
    {"urllib", "requests", "httpx", "socket", "http", "aiohttp"}
)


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

    (task_dir / "task.toml").write_text(task_toml, encoding="utf-8")
    (task_dir / "instruction.md").write_text(synthesized.instruction_md, encoding="utf-8")
    (env_dir / "Dockerfile").write_text(dockerfile, encoding="utf-8")

    solve_path = sol_dir / "solve.sh"
    solve_path.write_text(solve_sh, encoding="utf-8")
    os.chmod(solve_path, os.stat(solve_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    (sol_dir / "fix.patch").write_text(synthesized.fix_patch, encoding="utf-8")

    test_sh_path = tests_dir / "test.sh"
    test_sh_path.write_text(test_sh, encoding="utf-8")
    os.chmod(
        test_sh_path,
        os.stat(test_sh_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH,
    )

    # Remove stale test_*.py files from prior generations before writing current test file
    for stale in tests_dir.glob("test_*.py"):
        stale.unlink()
    (tests_dir / synthesized.test_filename).write_text(synthesized.test_code, encoding="utf-8")
    (tests_dir / "fail_to_pass.json").write_text(
        json.dumps(synthesized.fail_to_pass, indent=2) + "\n",
        encoding="utf-8",
    )
    (tests_dir / "pass_to_pass.json").write_text(
        json.dumps(synthesized.pass_to_pass, indent=2) + "\n",
        encoding="utf-8",
    )

    return task_dir


def _extract_patch_paths(patch_text: str) -> list[str]:
    paths: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            paths.append(line.removeprefix("+++ b/"))
    return paths


def _check_test_ast_and_network(test_file: Path) -> None:
    tree = ast.parse(test_file.read_text(encoding="utf-8"), filename=str(test_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in FORBIDDEN_TEST_IMPORTS:
                    raise ValueError(
                        f"Forbidden network import {root_mod!r} in {test_file.name}"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module:
            root_mod = node.module.split(".")[0]
            if root_mod in FORBIDDEN_TEST_IMPORTS:
                raise ValueError(
                    f"Forbidden network import {root_mod!r} in {test_file.name}"
                )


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
            [config.resolve_harbor_bin(), "lint", str(task_dir), "--json"],
            capture_output=True,
            text=True,
        )
        if lint_proc.returncode != 0:
            errors.append(
                f"harbor lint failed (exit {lint_proc.returncode}): "
                f"{lint_proc.stdout.strip()} {lint_proc.stderr.strip()}"
            )

    return errors
