"""Command-line interface for the Coding Task Factory."""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from rich.console import Console
from rich.table import Table

from factory.config import FactoryConfig, LLMConfig, ProviderChoice
from factory.llm import LLMClient
from factory.stage1_profiler import (
    BaselineTestInventory,
    RepoProfile,
    ensure_pinned_repo,
    run_stage1_profile,
)
from factory.stage2_planner import TaskBlueprint, plan_live_blueprints, run_stage2_plan
from factory.stage3_synthesizer import synthesize_task
from factory.stage4_packager import package_task, validate_package_static
from factory.stage5_verifier import (
    TaskValidationResult,
    _rel_or_abs,
    ensure_docker_running,
    validate_task_with_harbor,
)
from factory.stage6_auditor import (
    ContractLintResult,
    TaskMutationAudit,
    lint_spec_contract,
    run_mutation_audit,
    write_audit_reports,
)
from factory.stage6_redteam import (
    ShortcutResult,
    has_shortcut_profile,
    run_shortcut_audit,
    write_shortcut_report,
)
from factory.stage7_reporter import run_report

console = Console()


def _load_profile(config: FactoryConfig) -> RepoProfile:
    path = config.artifacts_dir / "repo_profile.json"
    return RepoProfile.model_validate_json(path.read_text(encoding="utf-8"))


def _load_baseline(config: FactoryConfig) -> BaselineTestInventory:
    path = config.artifacts_dir / "baseline_tests.json"
    return BaselineTestInventory.model_validate_json(path.read_text(encoding="utf-8"))


def _load_blueprints(config: FactoryConfig, task_filter: str = "all") -> list[TaskBlueprint]:
    files = sorted(config.blueprints_dir.glob("task_*.json"))
    blueprints = [
        TaskBlueprint.model_validate_json(p.read_text(encoding="utf-8")) for p in files
    ]
    if task_filter != "all":
        blueprints = [
            bp for bp in blueprints if bp.task_id == task_filter or bp.slug == task_filter
        ]
    if not blueprints:
        raise ValueError(f"No blueprints matched filter {task_filter!r}")
    return blueprints


def _task_dir_for(config: FactoryConfig, bp: TaskBlueprint) -> Path:
    return config.tasks_dir / f"{bp.task_id}_{bp.slug}"


def _resolve_live_output_root(project_root: Path, args: argparse.Namespace) -> Path | None:
    is_live = bool(getattr(args, "live", False))
    raw_out = getattr(args, "output_dir", None)
    if not is_live and not raw_out:
        return None
    target = Path(raw_out) if raw_out else Path("examples/live_pipeline")
    return target.resolve() if target.is_absolute() else (project_root / target).resolve()


def _parse_subsystems(raw: str | None) -> list[str] | None:
    if not raw or not raw.strip():
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    return items or None


def _build_config(args: argparse.Namespace) -> FactoryConfig:
    provider: ProviderChoice = getattr(args, "provider", "auto")
    model_override: str | None = getattr(args, "model", None)
    project_root = Path(getattr(args, "root", Path.cwd())).resolve()
    live_root = _resolve_live_output_root(project_root, args)
    return FactoryConfig(
        project_root=project_root,
        blueprints_dir_override=(live_root / "blueprints") if live_root else None,
        tasks_dir_override=(live_root / "tasks") if live_root else None,
        evidence_dir_override=(live_root / "validation_evidence") if live_root else None,
        llm=LLMConfig(provider=provider, model_override=model_override),
    )


def _cmd_profile(config: FactoryConfig) -> None:
    repo_path, profile, baseline = run_stage1_profile(config)
    console.print(
        f"[green]Stage 1 complete[/green]: {profile.repo_name}@{profile.release_tag} "
        f"({profile.base_commit[:12]}) | modules={len(profile.modules)} "
        f"| baseline_tests={baseline.total_count} | path={repo_path}"
    )


def _clear_stale_live_artifacts(config: FactoryConfig) -> None:
    """Reset prior live-generated tasks and evidence when a fresh live plan succeeds."""
    curated_tasks = (config.project_root / "tasks").resolve()
    if config.tasks_dir_override is not None and config.tasks_dir.resolve() != curated_tasks:
        if config.tasks_dir.exists():
            for old_task in config.tasks_dir.glob("task_*"):
                if old_task.is_dir():
                    shutil.rmtree(old_task)

    curated_evidence = (config.project_root / "validation_evidence").resolve()
    if (
        config.evidence_dir_override is not None
        and config.evidence_dir.resolve() != curated_evidence
        and config.evidence_dir.exists()
    ):
        for old_dir in (
            *config.evidence_dir.glob("task_*"),
            config.evidence_dir / "self_repair_traces",
            config.evidence_dir / "shortcut_audit",
        ):
            if old_dir.is_dir():
                shutil.rmtree(old_dir)
        for old_report in (
            "summary_report.json",
            "contract_lint_report.json",
            "mutation_report.json",
            "shortcut_audit_report.json",
        ):
            report_path = config.evidence_dir / old_report
            if report_path.is_file():
                report_path.unlink()


def _cmd_plan(
    config: FactoryConfig,
    llm: LLMClient,
    *,
    live: bool = False,
    num_tasks: int = 5,
    subsystems: list[str] | None = None,
) -> list[TaskBlueprint]:
    repo_path = ensure_pinned_repo(config)
    profile = _load_profile(config)
    if live:
        with tempfile.TemporaryDirectory(prefix="ctf_plan_") as stage_dir:
            stage_path = Path(stage_dir)
            bps = plan_live_blueprints(
                config,
                profile,
                repo_path,
                llm=llm,
                count=num_tasks,
                subsystems=subsystems,
                output_dir=stage_path,
            )
            config.blueprints_dir.mkdir(parents=True, exist_ok=True)
            for old_bp in config.blueprints_dir.glob("task_*.json"):
                old_bp.unlink()
            for staged_bp in sorted(stage_path.glob("task_*.json")):
                shutil.copy2(staged_bp, config.blueprints_dir / staged_bp.name)
            _clear_stale_live_artifacts(config)
        loc = (
            config.blueprints_dir.relative_to(config.project_root)
            if config.blueprints_dir.is_relative_to(config.project_root)
            else config.blueprints_dir
        )
        console.print(
            f"[green]Stage 2 complete (live LLM)[/green]: {len(bps)} autonomous blueprints verified "
            f"under {loc}"
        )
        return bps
    bps = run_stage2_plan(config, profile, repo_path, llm=llm)
    console.print(f"[green]Stage 2 complete[/green]: {len(bps)} diverse blueprints verified.")
    return bps


def _cmd_generate(
    config: FactoryConfig,
    llm: LLMClient,
    task_filter: str,
    *,
    force_live: bool = False,
) -> None:
    if force_live and not llm.is_live_provider():
        raise RuntimeError(
            "Live generation (--live) requires a live LLM provider (e.g. `--provider ollama` "
            "or a configured API key); refusing to fall back to the built-in curated catalog."
        )
    repo_path = ensure_pinned_repo(config)
    profile = _load_profile(config)
    baseline = _load_baseline(config)
    bps = _load_blueprints(config, task_filter)
    for bp in bps:
        synthesized = synthesize_task(
            bp,
            config,
            repo_path,
            profile,
            baseline,
            llm,
            force_live=force_live,
        )
        task_dir = package_task(synthesized, config)
        errors = validate_package_static(task_dir, config, repo_path, run_harbor_lint=True)
        if errors:
            raise RuntimeError(f"Static pre-flight failed for {bp.task_id}: {errors}")
        console.print(
            f"[green]Generated[/green] {bp.task_id} -> {task_dir.name} "
            f"(f2p={len(synthesized.fail_to_pass)}, p2p={len(synthesized.pass_to_pass)})"
        )


def _cmd_validate(
    config: FactoryConfig,
    llm: LLMClient,
    task_filter: str,
    determinism: bool,
) -> list[TaskValidationResult]:
    ensure_docker_running()
    repo_path = ensure_pinned_repo(config)
    profile = _load_profile(config)
    baseline = _load_baseline(config)
    bps = _load_blueprints(config, task_filter)
    results: list[TaskValidationResult] = []
    for bp in bps:
        task_dir = _task_dir_for(config, bp)
        res = validate_task_with_harbor(
            bp=bp,
            task_dir=task_dir,
            config=config,
            repo_path=repo_path,
            profile=profile,
            baseline=baseline,
            llm=llm,
            check_determinism=determinism,
        )
        results.append(res)
        status = "[green]PASS[/green]" if res.passed else "[red]FAIL[/red]"
        console.print(
            f"{status} {bp.task_id}: nop={res.nop.rewards} oracle={res.oracle.rewards} "
            f"det={res.determinism.rewards if res.determinism else []} repairs={res.repair_attempts}"
        )
    write_audit_reports(
        config=config,
        validations=results,
        contract_lints=[],
        mutation_audits=[],
    )
    return results


def _cmd_audit(
    config: FactoryConfig,
    task_filter: str,
    skip_mutations: bool,
    validations: list[TaskValidationResult] | None = None,
    skip_shortcuts: bool = False,
) -> tuple[list[ContractLintResult], list[TaskMutationAudit]]:
    if not skip_mutations:
        ensure_docker_running()
    repo_path = ensure_pinned_repo(config)
    profile = _load_profile(config)
    bps = _load_blueprints(config, task_filter)

    contract_lints: list[ContractLintResult] = []
    mutation_audits: list[TaskMutationAudit] = []
    shortcut_results: list[ShortcutResult] = []
    run_shortcuts = not skip_mutations and not skip_shortcuts

    for bp in bps:
        task_dir = _task_dir_for(config, bp)
        lint_res = lint_spec_contract(task_dir, bp, profile)
        contract_lints.append(lint_res)
        if not lint_res.passed:
            raise RuntimeError(
                f"Spec-to-Test Contract Lint failed for {bp.task_id}: "
                f"missing={lint_res.missing_from_spec}, leaked={lint_res.leaked_private_symbols}"
            )
        console.print(
            f"[green]Contract Lint PASS[/green] {bp.task_id}: "
            f"{len(lint_res.checked_symbols)} symbols, {len(lint_res.checked_exceptions)} exceptions, 0 leaks"
        )
        if not skip_mutations:
            mut_res = run_mutation_audit(bp, task_dir, config, repo_path)
            mutation_audits.append(mut_res)
            console.print(
                f"[cyan]Mutation Audit[/cyan] {bp.task_id}: "
                f"{mut_res.killed_mutants}/{mut_res.total_mutants} killed ({mut_res.kill_rate}%)"
            )
        if run_shortcuts:
            if not has_shortcut_profile(bp):
                console.print(
                    f"[dim]Shortcut Audit skipped[/dim] {bp.task_id}: no scripted shortcut profile for live slug {bp.slug!r}."
                )
            else:
                short = run_shortcut_audit(bp, task_dir, config, repo_path)
                shortcut_results.append(short)
                verdict = (
                    "[green]crushed[/green]"
                    if short.crushed
                    else ("[yellow]caught[/yellow]" if short.caught else "[red]NOT CAUGHT[/red]")
                )
                console.print(
                    f"[magenta]Shortcut Audit[/magenta] {bp.task_id} ({short.profile}): "
                    f"reward={short.reward} -> {verdict}"
                )

    if validations is None:
        validations = _load_existing_validations(config, bps)

    write_audit_reports(
        config=config,
        validations=validations,
        contract_lints=contract_lints,
        mutation_audits=mutation_audits,
    )
    if shortcut_results:
        write_shortcut_report(config, shortcut_results)
        uncaught = [r.task_id for r in shortcut_results if not r.caught]
        if uncaught:
            raise RuntimeError(f"Shortcut patches scored like the oracle for: {uncaught}")
    return contract_lints, mutation_audits


def _cmd_report(config: FactoryConfig) -> None:
    md_path, html_path, reports = run_report(config)
    failed = [r.task_id for r in reports if not r.check.passed]
    for r in reports:
        status = "[green]PASS[/green]" if r.check.passed else "[red]FAIL[/red]"
        n_reqs = sum(1 for q in r.requirements if q.req_id[0] in "BE")
        console.print(f"Traceability {status} {r.task_id}: {n_reqs} requirements, {len(r.tests)} tests")
        if not r.check.passed:
            console.print(f"  {r.check}")
    console.print(f"[green]Wrote[/green] {md_path.relative_to(config.project_root)}")
    console.print(f"[green]Wrote[/green] {html_path.relative_to(config.project_root)}")
    if failed:
        raise RuntimeError(f"Traceability check failed for: {failed}")


def _load_existing_validations(
    config: FactoryConfig,
    bps: list[TaskBlueprint],
) -> list[TaskValidationResult]:
    summary_path = config.evidence_dir / "summary_report.json"
    if not summary_path.is_file():
        return []
    raw = json.loads(summary_path.read_text(encoding="utf-8"))
    by_id = {row["task_id"]: row for row in raw.get("tasks", [])}
    out: list[TaskValidationResult] = []
    from factory.stage5_verifier import TrialCheckResult

    for bp in bps:
        row = by_id.get(bp.task_id)
        if not row:
            continue
        recorded_dir = row.get("task_dir")
        if recorded_dir and Path(str(recorded_dir)).name != f"{bp.task_id}_{bp.slug}":
            continue
        nop_r = row.get("nop_reward")
        ora_r = row.get("oracle_reward")
        det_r = row.get("determinism_rewards", [])
        resolved_task_dir = recorded_dir or _rel_or_abs(
            _task_dir_for(config, bp), config.project_root
        )
        out.append(
            TaskValidationResult(
                task_id=bp.task_id,
                task_dir=str(resolved_task_dir),
                nop=TrialCheckResult(
                    agent="nop",
                    n_attempts=1,
                    rewards=[nop_r] if nop_r is not None else [],
                    passed=nop_r == 0.0,
                    output_dir=_rel_or_abs(
                        config.evidence_dir / bp.task_id / "nop", config.project_root
                    ),
                ),
                oracle=TrialCheckResult(
                    agent="oracle",
                    n_attempts=1,
                    rewards=[ora_r] if ora_r is not None else [],
                    passed=ora_r == 1.0,
                    output_dir=_rel_or_abs(
                        config.evidence_dir / bp.task_id / "oracle", config.project_root
                    ),
                ),
                determinism=TrialCheckResult(
                    agent="oracle",
                    n_attempts=len(det_r),
                    rewards=det_r,
                    passed=bool(det_r) and all(r == 1.0 for r in det_r),
                    output_dir=_rel_or_abs(
                        config.evidence_dir / bp.task_id / "determinism",
                        config.project_root,
                    ),
                )
                if det_r
                else None,
                repair_attempts=row.get("repair_attempts", 0),
                passed=(nop_r == 0.0 and ora_r == 1.0),
            )
        )
    return out


def _print_summary(
    validations: list[TaskValidationResult],
    contract_lints: list[ContractLintResult],
    mutation_audits: list[TaskMutationAudit],
) -> None:
    table = Table(title="Coding Task Factory Pipeline Summary")
    table.add_column("Task")
    table.add_column("nop")
    table.add_column("oracle")
    table.add_column("det (-k 2)")
    table.add_column("Contract Lint")
    table.add_column("Mutants Killed")

    lint_map = {c.task_id: c for c in contract_lints}
    mut_map = {m.task_id: m for m in mutation_audits}
    for v in validations:
        c = lint_map.get(v.task_id)
        m = mut_map.get(v.task_id)
        det_str = str(v.determinism.rewards) if v.determinism else "-"
        lint_str = "PASS" if c and c.passed else "FAIL"
        mut_str = f"{m.killed_mutants}/{m.total_mutants} ({m.kill_rate}%)" if m else "-"
        table.add_row(
            v.task_id,
            str(v.nop.rewards),
            str(v.oracle.rewards),
            det_str,
            lint_str,
            mut_str,
        )
    console.print(table)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="factory",
        description="Automated closed-loop factory for Harbor v0.25.x coding tasks.",
    )
    parser.add_argument("--root", default=".", help="Project root directory.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("profile", help="Stage 1: Pin repository, build AST profile & test inventory.")

    provider_choices = ["auto", "gemini", "groq", "openai", "anthropic", "ollama", "builtin"]

    def _add_live_args(subparser: argparse.ArgumentParser, *, include_planning: bool = False) -> None:
        subparser.add_argument(
            "--live",
            action="store_true",
            help="Use autonomous live LLM task generation in an isolated output directory.",
        )
        subparser.add_argument(
            "--output-dir",
            default=None,
            help="Custom workspace for live blueprints/tasks/evidence (default with --live: examples/live_pipeline).",
        )
        if include_planning:
            subparser.add_argument(
                "--num-tasks",
                type=int,
                default=5,
                help="Number of distinct tasks to plan autonomously when --live is set (default: 5).",
            )
            subparser.add_argument(
                "--subsystems",
                default=None,
                help="Comma-separated Click subsystems to target when --live is set (e.g. click.formatting,click.utils).",
            )

    plan_p = sub.add_parser("plan", help="Stage 2: Generate diverse blueprints & verify upstream non-existence.")
    plan_p.add_argument("--provider", default="auto", choices=provider_choices)
    plan_p.add_argument("--model", default=None, help="Optional model override for the selected provider.")
    _add_live_args(plan_p, include_planning=True)

    gen_p = sub.add_parser("generate", help="Stages 3-4: Synthesize specs, patches, tests & Harbor packages.")
    gen_p.add_argument("--task", default="all")
    gen_p.add_argument("--provider", default="auto", choices=provider_choices)
    gen_p.add_argument("--model", default=None, help="Optional model override for the selected provider.")
    _add_live_args(gen_p)

    val_p = sub.add_parser("validate", help="Stage 5: Run Harbor nop, oracle, and determinism checks.")
    val_p.add_argument("--task", default="all")
    val_p.add_argument("--determinism", action="store_true", default=True)
    val_p.add_argument("--no-determinism", dest="determinism", action="store_false")
    val_p.add_argument("--provider", default="auto", choices=provider_choices)
    val_p.add_argument("--model", default=None, help="Optional model override for the selected provider.")
    _add_live_args(val_p)

    aud_p = sub.add_parser("audit", help="Stage 6: Run AST Spec-to-Test Contract Linter and Mutation Harness.")
    aud_p.add_argument("--task", default="all")
    aud_p.add_argument(
        "--skip-mutations",
        action="store_true",
        help="Skip all Docker-based audits (AST mutants and shortcut red-team).",
    )
    aud_p.add_argument("--skip-shortcuts", action="store_true", help="Skip the shortcut red-team only.")
    _add_live_args(aud_p)

    sub.add_parser(
        "report",
        help="Stage 7: Build the spec-to-test-to-mutant traceability matrix and HTML dashboard.",
    )

    pipe_p = sub.add_parser("pipeline", help="Run Stages 1 through 6 end-to-end.")
    pipe_p.add_argument("--task", default="all")
    pipe_p.add_argument("--provider", default="auto", choices=provider_choices)
    pipe_p.add_argument("--model", default=None, help="Optional model override for the selected provider.")
    pipe_p.add_argument("--skip-mutations", action="store_true")
    pipe_p.add_argument("--no-determinism", dest="determinism", action="store_false", default=True)
    _add_live_args(pipe_p, include_planning=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = _build_config(args)
    llm = LLMClient(config.llm, config.telemetry_path)
    is_live = bool(getattr(args, "live", False))
    subsystems = _parse_subsystems(getattr(args, "subsystems", None))

    if args.command == "profile":
        _cmd_profile(config)
    elif args.command == "plan":
        _cmd_plan(
            config,
            llm,
            live=is_live,
            num_tasks=getattr(args, "num_tasks", 5),
            subsystems=subsystems,
        )
    elif args.command == "generate":
        _cmd_generate(config, llm, args.task, force_live=is_live)
    elif args.command == "validate":
        _cmd_validate(config, llm, args.task, args.determinism)
    elif args.command == "audit":
        _cmd_audit(
            config,
            args.task,
            args.skip_mutations,
            skip_shortcuts=args.skip_shortcuts,
        )
    elif args.command == "report":
        _cmd_report(config)
    elif args.command == "pipeline":
        _cmd_profile(config)
        _cmd_plan(
            config,
            llm,
            live=is_live,
            num_tasks=getattr(args, "num_tasks", 5),
            subsystems=subsystems,
        )
        _cmd_generate(config, llm, args.task, force_live=is_live)
        validations = _cmd_validate(config, llm, args.task, args.determinism)
        contract_lints, mutation_audits = _cmd_audit(
            config,
            args.task,
            args.skip_mutations,
            validations=validations,
        )
        _print_summary(validations, contract_lints, mutation_audits)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
