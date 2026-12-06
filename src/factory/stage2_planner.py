"""Stage 2: Diversity-constrained 5-task planner and upstream non-existence verifier."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field

from factory.config import FactoryConfig
from factory.llm import LLMClient
from factory.stage1_profiler import RepoProfile


class UpstreamConflictError(ValueError):
    """Raised when a proposed feature symbol already exists upstream."""


class TaskBlueprint(BaseModel):
    """Structured blueprint for a single generated feature-development task."""

    task_id: str
    slug: str
    subsystem: str
    target_files: list[str]
    pattern: str
    complexity: str
    title: str
    summary: str
    new_symbols: list[str] = Field(default_factory=list)
    new_methods_or_kwargs: list[str] = Field(default_factory=list)
    new_class_kwargs: list[str] = Field(default_factory=list)
    expected_exceptions: list[str] = Field(default_factory=list)
    behavioral_requirements: list[str] = Field(default_factory=list)
    regression_test_files: list[str] = Field(default_factory=list)
    non_existence_verified: bool = False


def _default_blueprints() -> list[TaskBlueprint]:
    return [
        TaskBlueprint(
            task_id="task_01",
            slug="byte_size_param_type",
            subsystem="click.types",
            target_files=["src/click/types.py", "src/click/__init__.py"],
            pattern="parsing_and_range_validation",
            complexity="medium",
            title="Human-Readable ByteSize Parameter Type",
            summary=(
                "Add click.types.ByteSize (re-exported as click.ByteSize), a ParamType that parses "
                "integers and human-readable byte strings with SI and IEC suffixes, enforces optional "
                "min/max bounds and clamping, and formats byte counts cleanly."
            ),
            new_symbols=["ByteSize"],
            new_methods_or_kwargs=["format_bytes"],
            new_class_kwargs=["min", "max", "binary", "clamp"],
            expected_exceptions=["BadParameter", "ValueError"],
            behavioral_requirements=[
                "Support integer inputs (e.g. 1024, 0) and string inputs with optional whitespace and units.",
                "Support SI decimal units (B, KB, MB, GB, TB, PB -> powers of 1000) and IEC binary units (KiB, MiB, GiB, TiB, PiB -> powers of 1024), case-insensitively.",
                "Support shorthand single-letter units (K, M, G, T, P) using 1024 when binary=True and 1000 when binary=False.",
                "Support decimal magnitudes such as '1.5MiB' by converting to integer bytes via round() (non-negative finite values only; negative values or NaN/inf fail with BadParameter).",
                "Accept int or byte-size strings for min/max bounds in __init__; validate min <= max raising ValueError if inverted.",
                "Support clamp=True to clamp out-of-range values to min/max instead of failing; otherwise call self.fail(...) raising click.BadParameter.",
                "Implement get_metavar() returning 'BYTES', to_info_dict() exposing min/max/binary/clamp, and ByteSize.format_bytes(num_bytes, binary=False) static/class helper.",
            ],
            regression_test_files=[
                "tests/test_types/test_Choice.py",
                "tests/test_types/test_FloatRange.py",
                "tests/test_types/test_IntRange.py",
                "tests/test_types/test_ParamType.py",
                "tests/test_types/test_convert_type.py",
                "tests/test_info_dict.py",
                "tests/test_imports.py",
            ],
        ),
        TaskBlueprint(
            task_id="task_02",
            slug="option_constraints",
            subsystem="click.core+decorators",
            target_files=[
                "src/click/core.py",
                "src/click/decorators.py",
                "src/click/__init__.py",
            ],
            pattern="declarative_cross_parameter_constraints",
            complexity="medium-hard",
            title="Declarative Cross-Option Constraint Engine",
            summary=(
                "Add OptionConstraint, @click.option_constraint, and Command(..., constraints=...) "
                "supporting mutually_exclusive, required_together, at_least_one, and requires rules "
                "across CLI flags and environment variables."
            ),
            new_symbols=["OptionConstraint", "option_constraint"],
            new_methods_or_kwargs=["constraints"],
            new_class_kwargs=["mode", "params", "message"],
            expected_exceptions=["UsageError", "ValueError"],
            behavioral_requirements=[
                "OptionConstraint(mode, params, *, message=None) validates mode in {'mutually_exclusive', 'required_together', 'at_least_one', 'requires'} and len(params) >= 2 (raising ValueError otherwise).",
                "Command.__init__ accepts constraints: Sequence[OptionConstraint] | None = None and validates referenced param names exist on the command (raising ValueError on unknown names).",
                "Provide @click.option_constraint(mode, *param_names, message=None) usable both above/below @click.command and @click.option/@click.argument decorators.",
                "Determine whether a parameter was explicitly supplied using ctx.get_parameter_source(name) in (ParameterSource.COMMANDLINE, ParameterSource.ENVIRONMENT), ignoring defaults.",
                "Enforce all four constraint modes after parameter parsing (skipping during ctx.resilient_parsing or after eager options like --help exit).",
                "Raise click.UsageError (with custom message if given, or clear default message naming the conflicting/missing options) on violation.",
            ],
            regression_test_files=[
                "tests/test_options.py",
                "tests/test_commands.py",
                "tests/test_command_decorators.py",
                "tests/test_imports.py",
            ],
        ),
        TaskBlueprint(
            task_id="task_03",
            slug="command_json_schema",
            subsystem="click.formatting",
            target_files=[
                "src/click/formatting.py",
                "src/click/core.py",
                "src/click/__init__.py",
            ],
            pattern="introspection_and_schema_serialization",
            complexity="medium",
            title="Structured JSON Schema Introspection for Commands",
            summary=(
                "Add click.formatting.format_json_schema(cmd, *, include_hidden=False) and "
                "Command.to_json_schema(*, include_hidden=False) returning a deterministic JSON Schema "
                "Draft 2020-12 dictionary describing parameters and nested subcommands."
            ),
            new_symbols=["format_json_schema"],
            new_methods_or_kwargs=["to_json_schema", "include_hidden"],
            expected_exceptions=["TypeError"],
            behavioral_requirements=[
                "format_json_schema(cmd, *, include_hidden=False) validates cmd is a Command (raising TypeError otherwise) and returns a JSON-serializable dict.",
                "Emit Draft 2020-12 metadata ('$schema': 'https://json-schema.org/draft/2020-12/schema', 'title': cmd.name or '', 'type': 'object', 'properties': ..., 'required': ...).",
                "Exclude synthetic automatic help option ('_click_default_help') and hidden options/subcommands unless include_hidden=True.",
                "Map STRING -> string, INT -> integer, FLOAT -> number, BOOL -> boolean, UUID -> string+format:uuid, DateTime -> string+format:date-time, Choice -> enum, IntRange/FloatRange -> integer/number with minimum/maximum/exclusiveMinimum/exclusiveMaximum, Tuple -> array with prefixItems/minItems/maxItems.",
                "Wrap multiple=True or nargs > 1 or nargs == -1 parameters as {'type': 'array', 'items': ...} (and exact minItems/maxItems when nargs > 1).",
                "Attach 'x-click-kind' ('option' or 'argument'), 'x-click-opts' (for options), 'x-click-envvar' (when set), JSON-safe 'default' (omitting UNSET and callables), and recursively serialize Group subcommands under 'x-click-subcommands'.",
            ],
            regression_test_files=[
                "tests/test_formatting.py",
                "tests/test_info_dict.py",
                "tests/test_imports.py",
            ],
        ),
        TaskBlueprint(
            task_id="task_04",
            slug="group_command_aliases",
            subsystem="click.core.group",
            target_files=["src/click/core.py"],
            pattern="command_routing_and_help_integration",
            complexity="medium-hard",
            title="Native Command Aliases on Group",
            summary=(
                "Extend click.Group with first-class command alias registration, conflict validation, "
                "canonical command resolution, and help listing integration."
            ),
            new_symbols=[],
            new_methods_or_kwargs=["aliases", "get_aliases"],
            expected_exceptions=["ValueError"],
            behavioral_requirements=[
                "Group.add_command(cmd, name=None, aliases=None), Group.command(*args, aliases=None, **kwargs), and Group.group(*args, aliases=None, **kwargs) accept optional aliases: Sequence[str] | None.",
                "Validate aliases: reject empty/whitespace strings, alias equal to canonical name, alias colliding with existing command or existing alias, and canonical name colliding with an existing alias (raising ValueError).",
                "Add Group.get_aliases(cmd_name: str) -> tuple[str, ...] returning registered aliases in registration order (or () if none).",
                "Group.get_command(ctx, cmd_name) resolves aliases to the registered Command; Group.resolve_command(ctx, args) returns the canonical command name so ctx.info_name and ctx.invoked_subcommand use canonical names.",
                "Group.list_commands(ctx) continues returning canonical command names only; Group.format_commands(ctx, formatter) renders 'name (a1, a2)' in the Commands help table for aliased commands.",
            ],
            regression_test_files=[
                "tests/test_commands.py",
                "tests/test_chain.py",
                "tests/test_formatting.py",
            ],
        ),
        TaskBlueprint(
            task_id="task_05",
            slug="clirunner_fs_trace",
            subsystem="click.testing",
            target_files=["src/click/testing.py"],
            pattern="test_harness_instrumentation_and_diffing",
            complexity="medium",
            title="CliRunner Filesystem Diff Tracking and Invocation History",
            summary=(
                "Extend click.testing with FilesystemDiff, CliRunner.track_filesystem(), "
                "record_fs_changes/fs_root/elapsed_seconds on invoke/Result, and opt-in runner.history."
            ),
            new_symbols=["FilesystemDiff"],
            new_methods_or_kwargs=[
                "track_filesystem",
                "record_history",
                "clear_history",
                "record_fs_changes",
                "fs_root",
                "fs_changes",
                "elapsed_seconds",
                "has_changes",
            ],
            expected_exceptions=["FileNotFoundError"],
            behavioral_requirements=[
                "Define FilesystemDiff(created: tuple[str, ...], modified: tuple[str, ...], deleted: tuple[str, ...]) dataclass with property has_changes -> bool and method to_dict() -> dict[str, list[str]].",
                "Snapshot directories recursively using sorted POSIX relative paths and SHA-256 content digests so sub-tick modifications are reliably detected.",
                "Add CliRunner.track_filesystem(path=None) context manager defaulting to Path.cwd(), raising FileNotFoundError if path does not exist, and populating the yielded FilesystemDiff on exit.",
                "Add CliRunner(..., record_history: bool = False) storing Result objects in runner.history when enabled and providing runner.clear_history().",
                "Extend CliRunner.invoke(..., record_fs_changes: bool = False, fs_root=None) and Result with fs_changes: FilesystemDiff | None and elapsed_seconds: float (>= 0.0).",
            ],
            regression_test_files=[
                "tests/test_testing.py",
                "tests/test_imports.py",
            ],
        ),
    ]


def verify_non_existence(
    blueprint: TaskBlueprint,
    repo_profile: RepoProfile,
    repo_path: Path,
) -> list[str]:
    """Verify none of a blueprint's newly proposed symbols exist upstream at base_commit."""
    existing_symbols = repo_profile.all_public_symbols()
    all_defined: set[str] = set()
    for mod in repo_profile.modules:
        all_defined.update(mod.all_defined_names)
        for cls in mod.classes:
            for m in cls.methods:
                all_defined.add(m.name)
                all_defined.update(m.args)
                all_defined.update(m.kwonly_args)
        for fn in mod.functions:
            all_defined.add(fn.name)
            all_defined.update(fn.args)
            all_defined.update(fn.kwonly_args)

    collisions: list[str] = []
    # Check primary symbols against both AST profile and git grep
    for sym in blueprint.new_symbols:
        if sym in existing_symbols or sym in all_defined:
            collisions.append(sym)
            continue
        proc = subprocess.run(
            ["git", "-C", str(repo_path), "grep", "-Fw", sym, "--", "src/click/"],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            collisions.append(sym)

    # Check target-module-specific methods/kwargs against the target module AST
    target_modules = set()
    for rel in blueprint.target_files:
        stem = Path(rel).stem
        target_modules.add("click" if stem == "__init__" else f"click.{stem}")

    target_module_names: set[str] = set()
    for mod_name in target_modules:
        mod = repo_profile.module_by_name(mod_name)
        if mod is None:
            continue
        target_module_names.update(mod.all_defined_names)
        for cls in mod.classes:
            for m in cls.methods:
                target_module_names.add(m.name)
                target_module_names.update(m.args)
                target_module_names.update(m.kwonly_args)
        for fn in mod.functions:
            target_module_names.add(fn.name)
            target_module_names.update(fn.args)
            target_module_names.update(fn.kwonly_args)

    for kw in blueprint.new_methods_or_kwargs:
        if kw in target_module_names:
            collisions.append(kw)

    return sorted(set(collisions))


def validate_diversity_matrix(blueprints: list[TaskBlueprint]) -> None:
    """Enforce distinct subsystems, patterns, and task IDs across all 5 blueprints."""
    if len(blueprints) != 5:
        raise ValueError(f"Expected 5 task blueprints, got {len(blueprints)}")
    subsystems = [bp.subsystem for bp in blueprints]
    patterns = [bp.pattern for bp in blueprints]
    ids = [bp.task_id for bp in blueprints]
    if len(set(subsystems)) != 5:
        raise ValueError(f"Duplicate subsystems in blueprint matrix: {subsystems}")
    if len(set(patterns)) != 5:
        raise ValueError(f"Duplicate engineering patterns in blueprint matrix: {patterns}")
    if len(set(ids)) != 5:
        raise ValueError(f"Duplicate task_ids in blueprint matrix: {ids}")


def run_stage2_plan(
    config: FactoryConfig,
    profile: RepoProfile,
    repo_path: Path,
    llm: LLMClient | None = None,
) -> list[TaskBlueprint]:
    """Generate and validate the 5 diversity-constrained task blueprints."""
    blueprints = _default_blueprints()
    validate_diversity_matrix(blueprints)

    config.blueprints_dir.mkdir(parents=True, exist_ok=True)
    for bp in blueprints:
        collisions = verify_non_existence(bp, profile, repo_path)
        if collisions:
            raise UpstreamConflictError(
                f"Blueprint {bp.task_id} conflicts with upstream symbols: {collisions}"
            )
        bp.non_existence_verified = True
        if llm is not None:
            llm.record_telemetry(
                stage="stage2_planner",
                task_id=bp.task_id,
                provider=llm.resolve_provider()[0],
                model=llm.resolve_provider()[1],
                status="blueprint_verified",
                duration_ms=0.0,
                note=f"subsystem={bp.subsystem}",
            )
        out_path = config.blueprints_dir / f"{bp.task_id}_{bp.slug}.json"
        with out_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(bp.model_dump(mode="json"), indent=2) + "\n")
    return blueprints


class LiveBlueprintProposal(BaseModel):
    """Structured LLM response schema for dynamic feature-task planning."""

    slug: str
    target_files: list[str]
    pattern: str
    complexity: str
    title: str
    summary: str
    new_symbols: list[str] = Field(default_factory=list)
    new_methods_or_kwargs: list[str] = Field(default_factory=list)
    new_class_kwargs: list[str] = Field(default_factory=list)
    expected_exceptions: list[str] = Field(default_factory=list)
    behavioral_requirements: list[str] = Field(default_factory=list)
    regression_test_files: list[str] = Field(default_factory=list)


def _showcase_task_06_blueprint() -> TaskBlueprint:
    """Curated 6th subsystem showcase blueprint targeting click.shell_completion."""
    return TaskBlueprint(
        task_id="task_06",
        slug="shell_completion_policy",
        subsystem="click.shell_completion",
        target_files=["src/click/shell_completion.py"],
        pattern="completion_filtering_and_ranking_policy",
        complexity="medium",
        title="Configurable CompletionPolicy Filtering and Ranking for ShellComplete",
        summary=(
            "Add click.shell_completion.CompletionPolicy, filter_completions(), and "
            "ShellComplete(..., policy=...) supporting prefix, substring, and fuzzy matching, "
            "tiered ranking, optional help-text matching, deduplication, and result caps."
        ),
        new_symbols=["CompletionPolicy", "filter_completions"],
        new_methods_or_kwargs=["policy"],
        new_class_kwargs=[
            "match_mode",
            "case_sensitive",
            "include_help",
            "limit",
            "deduplicate",
        ],
        expected_exceptions=["ValueError"],
        behavioral_requirements=[
            "CompletionPolicy(match_mode='prefix', case_sensitive=True, include_help=False, limit=None, deduplicate=True) validates match_mode in {'prefix', 'substring', 'fuzzy'} and positive int limit (raising ValueError otherwise).",
            "filter_completions(items, incomplete, *, policy=None, match_mode='prefix', case_sensitive=True, include_help=False, limit=None, deduplicate=True) filters and ranks CompletionItem sequences.",
            "Support 'prefix', 'substring', and 'fuzzy' (in-order subsequence) matching; rank prefix value matches ahead of substring value matches ahead of help-only matches while preserving relative input order within each tier.",
            "Deduplicate by (item.type, item.value) preserving the first ranked occurrence when deduplicate=True, and apply [:limit] when limit is set.",
            "ShellComplete.__init__ accepts optional policy: CompletionPolicy | None = None and applies it inside ShellComplete.get_completions(args, incomplete).",
        ],
        regression_test_files=[
            "tests/test_shell_completion.py",
            "tests/test_imports.py",
        ],
    )


def _format_subsystem_ast_context(
    profile: RepoProfile,
    target_subsystem: str,
    existing_blueprints: list[TaskBlueprint],
) -> str:
    mod = profile.module_by_name(target_subsystem)
    lines = [f"Target subsystem: {target_subsystem}"]
    if mod is not None:
        lines.append(f"Source file: {mod.rel_path}")
        lines.append(
            "Existing classes: "
            + ", ".join(
                f"{c.name}({', '.join(m.name for m in c.methods if m.is_public)})"
                for c in mod.classes
            )
        )
        lines.append(
            "Existing functions: "
            + ", ".join(fn.name for fn in mod.functions if fn.is_public)
        )
    taken = [
        f"{bp.task_id} ({bp.subsystem}): {bp.title} -> {bp.new_symbols + bp.new_methods_or_kwargs}"
        for bp in existing_blueprints
    ]
    if taken:
        lines.append("Already planned tasks (do not overlap):\n- " + "\n- ".join(taken))
    return "\n".join(lines)


_PREFERRED_LIVE_SUBSYSTEMS = (
    "click.shell_completion",
    "click.formatting",
    "click.exceptions",
    "click.parser",
    "click.utils",
    "click.decorators",
    "click.termui",
    "click.testing",
    "click.types",
)


def _pick_unused_subsystem(
    profile: RepoProfile,
    existing_blueprints: list[TaskBlueprint],
) -> str:
    """Select an unused Click subsystem from RepoProfile for dynamic task synthesis."""
    used = {bp.subsystem for bp in existing_blueprints}
    for cand in _PREFERRED_LIVE_SUBSYSTEMS:
        if cand not in used and profile.module_by_name(cand) is not None:
            return cand
    for mod in profile.modules:
        if mod.module != "click" and not mod.module.startswith("click._") and mod.module not in used:
            return mod.module
    raise UpstreamConflictError(
        "All public Click subsystems are already used by existing planned tasks."
    )


def _normalize_slug(raw_slug: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", raw_slug.strip().lower()).strip("_")
    return re.sub(r"_+", "_", cleaned)


def _validate_live_proposal(
    bp: TaskBlueprint,
    repo_path: Path,
    existing_blueprints: list[TaskBlueprint],
) -> list[str]:
    """Validate path existence, slug safety, and non-overlap against prior blueprints."""
    issues: list[str] = []
    if not bp.slug:
        issues.append("slug must be a non-empty snake_case identifier.")
    if not bp.target_files:
        issues.append("target_files must contain at least one src/click/*.py file.")
    for rel in bp.target_files:
        parts = Path(rel).parts
        if ".." in parts or not rel.startswith("src/click/") or not rel.endswith(".py"):
            issues.append(f"Illegal target_file {rel!r}; must be under src/click/*.py.")
        elif not (repo_path / rel).is_file():
            issues.append(f"target_file does not exist at base_commit: {rel!r}.")

    if not bp.new_symbols and not bp.new_methods_or_kwargs:
        issues.append("At least one new_symbols or new_methods_or_kwargs entry is required.")
    for field_name, items in (
        ("new_symbols", bp.new_symbols),
        ("new_methods_or_kwargs", bp.new_methods_or_kwargs),
        ("new_class_kwargs", bp.new_class_kwargs),
        ("expected_exceptions", bp.expected_exceptions),
    ):
        for item in items:
            if not item.isidentifier():
                issues.append(
                    f"Invalid identifier {item!r} in {field_name}; provide bare Python identifiers only (e.g. 'option_width', 'ValueError')."
                )
    if not bp.behavioral_requirements:
        issues.append("behavioral_requirements must contain at least one requirement.")

    prior_symbols: set[str] = set()
    prior_patterns: set[str] = set()
    for prev in existing_blueprints:
        prior_symbols.update(prev.new_symbols)
        prior_symbols.update(prev.new_methods_or_kwargs)
        prior_patterns.add(prev.pattern)
    overlap = (set(bp.new_symbols) | set(bp.new_methods_or_kwargs)) & prior_symbols
    if overlap:
        issues.append(f"Proposed symbols overlap with existing planned tasks: {sorted(overlap)}.")
    if bp.pattern in prior_patterns:
        issues.append(f"Pattern {bp.pattern!r} duplicates an existing planned task pattern.")
    if any(prev.subsystem == bp.subsystem for prev in existing_blueprints):
        issues.append(f"Subsystem {bp.subsystem!r} is already used by an existing planned task.")

    for tf in bp.regression_test_files:
        parts = Path(tf).parts
        if ".." in parts or not tf.startswith("tests/") or not tf.endswith(".py"):
            issues.append(f"Illegal regression_test_files entry {tf!r}.")
        elif not (repo_path / tf).is_file():
            issues.append(f"Regression test file does not exist at base_commit: {tf!r}.")

    return issues


def plan_live_blueprint(
    config: FactoryConfig,
    profile: RepoProfile,
    repo_path: Path,
    llm: LLMClient,
    *,
    task_id: str = "task_06",
    target_subsystem: str | None = None,
    existing_blueprints: list[TaskBlueprint] | None = None,
    max_attempts: int = 3,
) -> TaskBlueprint:
    """Dynamically synthesize a non-overlapping TaskBlueprint with upstream collision retries."""
    prior = existing_blueprints if existing_blueprints is not None else _default_blueprints()
    chosen_subsystem = target_subsystem or _pick_unused_subsystem(profile, prior)

    if not llm.is_live_provider():
        bp = _showcase_task_06_blueprint()
        bp.task_id = task_id
        collisions = verify_non_existence(bp, profile, repo_path)
        if collisions:
            raise UpstreamConflictError(
                f"Showcase blueprint {bp.task_id} collided upstream: {collisions}"
            )
        bp.non_existence_verified = True
        llm.generate_text(
            stage="stage2_live_planner",
            task_id=task_id,
            system_instruction="Plan non-overlapping feature task blueprint.",
            prompt=f"Plan {task_id} on {chosen_subsystem}",
        )
        return bp

    ast_ctx = _format_subsystem_ast_context(profile, chosen_subsystem, prior)
    valid_test_files = sorted(
        p.relative_to(repo_path).as_posix()
        for p in (repo_path / "tests").rglob("test_*.py")
        if p.is_file()
    )
    feedback = ""
    last_errors: list[str] = []

    for attempt in range(1, max_attempts + 1):
        prov, mdl = llm.resolve_provider()
        print(
            f"[Planner] Designing {task_id} ({chosen_subsystem}) via {prov}/{mdl} "
            f"(attempt {attempt}/{max_attempts})...",
            flush=True,
        )
        prompt = (
            f"Design 1 realistic, self-contained new feature task for {config.repo_name} "
            f"({config.release_tag}) targeting {chosen_subsystem}.\n\n"
            f"{ast_ctx}\n\n"
            "Constraints:\n"
            "- Strictly a new feature (no bug fixes), pure Python stdlib only, zero network calls.\n"
            "- Propose brand-new class/function/kwarg names that do NOT exist upstream or in prior tasks.\n"
            "- `new_symbols`, `new_methods_or_kwargs`, `new_class_kwargs`, and `expected_exceptions` MUST be bare Python identifiers only (e.g. 'option_width', 'ValueError' — no dots, spaces, or descriptions).\n"
            "- For `regression_test_files`, pick ONLY from these existing files (always include 'tests/test_imports.py'):\n"
            f"  {valid_test_files}"
        )
        if feedback:
            prompt = f"{prompt}\n\n{feedback}"

        proposal = llm.generate_json(
            stage="stage2_live_planner" if attempt == 1 else f"stage2_live_planner_retry_{attempt}",
            task_id=task_id,
            system_instruction=(
                "You are a staff Python architect designing verifiable benchmark feature specifications."
            ),
            prompt=prompt,
            schema_model=LiveBlueprintProposal,
        )
        assert proposal is not None

        reg_files = list(
            dict.fromkeys(
                [*(proposal.regression_test_files or []), "tests/test_imports.py"]
            )
        )
        bp = TaskBlueprint(
            task_id=task_id,
            slug=_normalize_slug(proposal.slug),
            subsystem=chosen_subsystem,
            target_files=[f.strip().lstrip("/") for f in proposal.target_files],
            pattern=proposal.pattern.strip(),
            complexity=proposal.complexity.strip(),
            title=proposal.title.strip(),
            summary=proposal.summary.strip(),
            new_symbols=proposal.new_symbols,
            new_methods_or_kwargs=proposal.new_methods_or_kwargs,
            new_class_kwargs=proposal.new_class_kwargs,
            expected_exceptions=proposal.expected_exceptions,
            behavioral_requirements=proposal.behavioral_requirements,
            regression_test_files=reg_files,
        )
        validation_issues = _validate_live_proposal(bp, repo_path, prior)
        collisions = verify_non_existence(bp, profile, repo_path) if not validation_issues else []
        if not validation_issues and not collisions:
            bp.non_existence_verified = True
            return bp

        reasons: list[str] = []
        if validation_issues:
            reasons.extend(validation_issues)
        if collisions:
            reasons.append(
                f"Symbols {collisions} already exist upstream in {config.repo_name}."
            )
        last_errors = reasons
        feedback = (
            f"Attempt {attempt} REJECTED:\n- "
            + "\n- ".join(reasons)
            + "\nFix every listed issue and propose completely distinct symbol and parameter names."
        )

    raise UpstreamConflictError(
        f"Live planner exhausted {max_attempts} attempts for {task_id}; "
        f"last issues: {last_errors}"
    )


def plan_live_blueprints(
    config: FactoryConfig,
    profile: RepoProfile,
    repo_path: Path,
    llm: LLMClient,
    *,
    count: int = 5,
    subsystems: list[str] | None = None,
    start_index: int = 1,
    output_dir: Path | None = None,
) -> list[TaskBlueprint]:
    """Autonomously plan `count` non-overlapping live blueprints across distinct subsystems."""
    if not llm.is_live_provider():
        raise RuntimeError(
            "Live multi-task planning requires a live LLM provider (e.g. `--provider ollama` "
            "or a configured API provider); `--provider builtin` only supports curated tasks."
        )
    if count < 1:
        raise ValueError(f"count must be >= 1, got {count}")

    chosen_subsystems: list[str] = list(subsystems) if subsystems else []
    if len(set(chosen_subsystems)) != len(chosen_subsystems):
        raise ValueError(f"subsystems must be distinct, got {chosen_subsystems}")

    target_dir = output_dir or config.blueprints_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    planned: list[TaskBlueprint] = []

    for idx in range(count):
        task_id = f"task_{start_index + idx:02d}"
        target_sub = chosen_subsystems[idx] if idx < len(chosen_subsystems) else None
        bp = plan_live_blueprint(
            config=config,
            profile=profile,
            repo_path=repo_path,
            llm=llm,
            task_id=task_id,
            target_subsystem=target_sub,
            existing_blueprints=planned,
        )
        planned.append(bp)
        llm.record_telemetry(
            stage="stage2_live_planner",
            task_id=bp.task_id,
            provider=llm.resolve_provider()[0],
            model=llm.resolve_provider()[1],
            status="blueprint_verified",
            duration_ms=0.0,
            note=f"subsystem={bp.subsystem}",
        )
        out_path = target_dir / f"{bp.task_id}_{bp.slug}.json"
        with out_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(bp.model_dump(mode="json"), indent=2) + "\n")

    return planned
