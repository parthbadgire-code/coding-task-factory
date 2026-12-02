"""Stage 1: Repository commit pinner, AST symbol profiler, and baseline test indexer."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from pydantic import BaseModel, Field

from factory.config import FactoryConfig


class FunctionSignatureInfo(BaseModel):
    """AST-extracted function or method signature."""

    name: str
    args: list[str] = Field(default_factory=list)
    kwonly_args: list[str] = Field(default_factory=list)
    docstring: str | None = None
    is_public: bool = True


class ClassInfo(BaseModel):
    """AST-extracted class metadata."""

    name: str
    bases: list[str] = Field(default_factory=list)
    methods: list[FunctionSignatureInfo] = Field(default_factory=list)
    docstring: str | None = None
    is_public: bool = True


class ModuleProfile(BaseModel):
    """AST profile for a single Python module under src/click."""

    module: str
    rel_path: str
    exports: list[str] = Field(default_factory=list)
    classes: list[ClassInfo] = Field(default_factory=list)
    functions: list[FunctionSignatureInfo] = Field(default_factory=list)
    all_defined_names: list[str] = Field(default_factory=list)


class RepoProfile(BaseModel):
    """Complete AST profile of the pinned starter repository."""

    repo_name: str
    release_tag: str
    base_commit: str
    modules: list[ModuleProfile] = Field(default_factory=list)

    def all_public_symbols(self) -> set[str]:
        names: set[str] = set()
        for mod in self.modules:
            names.update(mod.exports)
            for cls in mod.classes:
                if cls.is_public:
                    names.add(cls.name)
                for m in cls.methods:
                    if m.is_public:
                        names.add(m.name)
            for fn in mod.functions:
                if fn.is_public:
                    names.add(fn.name)
        return names

    def module_by_name(self, module_name: str) -> ModuleProfile | None:
        for mod in self.modules:
            if mod.module == module_name:
                return mod
        return None


class BaselineTestInventory(BaseModel):
    """Collected baseline pytest node IDs grouped by test file."""

    base_commit: str
    total_count: int
    by_file: dict[str, list[str]] = Field(default_factory=dict)


def _run_git(repo_path: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def ensure_pinned_repo(config: FactoryConfig) -> Path:
    """Ensure the starter repository is cloned and checked out at base_commit."""
    repo_path = config.cache_repo_dir
    if not (repo_path / ".git").exists():
        repo_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", config.repo_url, str(repo_path)],
            capture_output=True,
            text=True,
            check=True,
        )

    _run_git(repo_path, "checkout", "--force", config.base_commit)
    head_sha = _run_git(repo_path, "rev-parse", "HEAD")
    obj_type = _run_git(repo_path, "cat-file", "-t", head_sha)
    if head_sha != config.base_commit or obj_type != "commit":
        raise RuntimeError(
            f"Pinned commit verification failed: expected {config.base_commit} (commit), "
            f"got {head_sha} ({obj_type})"
        )
    return repo_path


def _extract_func_sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> FunctionSignatureInfo:
    pos_args = [a.arg for a in node.args.posonlyargs] + [a.arg for a in node.args.args]
    kw_args = [a.arg for a in node.args.kwonlyargs]
    doc = ast.get_docstring(node)
    first_line = doc.strip().splitlines()[0] if doc and doc.strip() else None
    return FunctionSignatureInfo(
        name=node.name,
        args=pos_args,
        kwonly_args=kw_args,
        docstring=first_line,
        is_public=not node.name.startswith("_"),
    )


def _extract_exports(tree: ast.Module) -> list[str]:
    exports: list[str] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    if isinstance(stmt.value, (ast.List, ast.Tuple)):
                        for elt in stmt.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                exports.append(elt.value)
        elif isinstance(stmt, ast.ImportFrom) and stmt.module:
            for alias in stmt.names:
                exported_name = alias.asname or alias.name
                if not exported_name.startswith("_"):
                    exports.append(exported_name)
    return sorted(set(exports))


def build_ast_profile(repo_path: Path, config: FactoryConfig) -> RepoProfile:
    """Parse every module under src/click with Python AST and build RepoProfile."""
    src_dir = repo_path / "src" / "click"
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Expected source directory not found: {src_dir}")

    modules: list[ModuleProfile] = []
    for py_file in sorted(src_dir.glob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))

        mod_stem = py_file.stem
        module_name = "click" if mod_stem == "__init__" else f"click.{mod_stem}"

        classes: list[ClassInfo] = []
        functions: list[FunctionSignatureInfo] = []
        defined_names: set[str] = set()

        for stmt in tree.body:
            if isinstance(stmt, ast.ClassDef):
                defined_names.add(stmt.name)
                bases = [ast.unparse(b) for b in stmt.bases]
                methods = [
                    _extract_func_sig(item)
                    for item in stmt.body
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
                doc = ast.get_docstring(stmt)
                first_line = doc.strip().splitlines()[0] if doc and doc.strip() else None
                classes.append(
                    ClassInfo(
                        name=stmt.name,
                        bases=bases,
                        methods=methods,
                        docstring=first_line,
                        is_public=not stmt.name.startswith("_"),
                    )
                )
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defined_names.add(stmt.name)
                functions.append(_extract_func_sig(stmt))
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        defined_names.add(target.id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                defined_names.add(stmt.target.id)

        modules.append(
            ModuleProfile(
                module=module_name,
                rel_path=py_file.relative_to(repo_path).as_posix(),
                exports=_extract_exports(tree),
                classes=classes,
                functions=functions,
                all_defined_names=sorted(defined_names),
            )
        )

    return RepoProfile(
        repo_name=config.repo_name,
        release_tag=config.release_tag,
        base_commit=config.base_commit,
        modules=modules,
    )


def collect_baseline_tests(
    repo_path: Path,
    config: FactoryConfig,
    python_bin: str | None = None,
) -> BaselineTestInventory:
    """Collect pytest node IDs from the pinned repository's baseline test suite."""
    py = python_bin or sys.executable
    env = {**os.environ, "PYTHONPATH": str(repo_path / "src")}
    proc = subprocess.run(
        [py, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q", "tests"],
        cwd=str(repo_path),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    by_file: dict[str, list[str]] = {}
    total = 0
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line or "::" not in line or not line.startswith("tests/"):
            continue
        file_part = line.split("::", 1)[0]
        if (
            os.name == "nt"
            and file_part == "tests/test_utils/test__detect_program_name.py"
            and "[" in line
            and "\\\\" in line
        ):
            line = re.sub(
                r"\[([^\]]+)\]",
                lambda m: "[" + m.group(1).replace("\\\\", "/") + "]",
                line,
            )
        by_file.setdefault(file_part, []).append(line)
        total += 1

    return BaselineTestInventory(
        base_commit=config.base_commit,
        total_count=total,
        by_file=dict(sorted(by_file.items())),
    )


def run_stage1_profile(config: FactoryConfig) -> tuple[Path, RepoProfile, BaselineTestInventory]:
    """Execute Stage 1 end-to-end and persist repo_profile.json and baseline_tests.json."""
    repo_path = ensure_pinned_repo(config)
    profile = build_ast_profile(repo_path, config)
    baseline = collect_baseline_tests(repo_path, config)

    config.artifacts_dir.mkdir(parents=True, exist_ok=True)
    with (config.artifacts_dir / "repo_profile.json").open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(profile.model_dump(mode="json"), indent=2) + "\n")
    with (config.artifacts_dir / "baseline_tests.json").open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(baseline.model_dump(mode="json"), indent=2) + "\n")
    return repo_path, profile, baseline
