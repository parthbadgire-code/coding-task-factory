"""Standalone CLI for live dynamic task synthesis, Task 06 showcase, and Harbor self-repair demos."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from rich.console import Console

from factory.config import FactoryConfig, LLMConfig, ProviderChoice
from factory.llm import LLMClient
from factory.stage1_profiler import (
    BaselineTestInventory,
    RepoProfile,
    ensure_pinned_repo,
    run_stage1_profile,
)
from factory.stage2_planner import plan_live_blueprint
from factory.stage3_synthesizer import build_flawed_task_06_patch, synthesize_task, write_lf
from factory.stage4_packager import package_task, validate_package_static
from factory.stage5_verifier import ensure_docker_running, validate_task_with_harbor
from factory.stage6_auditor import build_task_mutants, lint_spec_contract, run_mutation_audit

console = Console()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m factory.live_showcase",
        description="Synthesize and verify a dynamic 6th Harbor task and/or run a live self-repair demo.",
    )
    parser.add_argument("--root", default=".", help="Project root directory.")
    parser.add_argument(
        "--subsystem",
        default=None,
        help="Target Click subsystem for dynamic blueprint planning (auto-picks unused if omitted).",
    )
    parser.add_argument(
        "--task-id",
        default="task_06",
        help="Task identifier prefix for the generated showcase package.",
    )
    parser.add_argument(
        "--output-dir",
        default="examples/live_generated_task_06",
        help="Output directory (relative to project root) keeping tasks/ strictly at 5 tasks.",
    )
    parser.add_argument(
        "--provider",
        default="auto",
        choices=["auto", "gemini", "groq", "openai", "anthropic", "ollama", "builtin"],
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Optional model override for the selected provider.",
    )
    parser.add_argument(
        "--validate-harbor",
        action="store_true",
        help="Run live Docker Harbor nop, oracle, and determinism (-k 2) checks.",
    )
    parser.add_argument(
        "--run-repair-demo",
        action="store_true",
        help="Inject a realistic defective first-draft patch and execute live Harbor self-repair.",
    )
    parser.add_argument(
        "--run-mutations",
        action="store_true",
        help="Run 4-mutant AST Harbor mutation audit on the generated showcase task.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.validate_harbor or args.run_repair_demo or args.run_mutations:
        ensure_docker_running()
    root = Path(args.root).resolve()
    provider: ProviderChoice = args.provider
    config = FactoryConfig(
        project_root=root,
        llm=LLMConfig(provider=provider, model_override=args.model),
    )
    llm = LLMClient(config.llm, config.telemetry_path)

    profile_path = config.artifacts_dir / "repo_profile.json"
    baseline_path = config.artifacts_dir / "baseline_tests.json"
    if profile_path.is_file() and baseline_path.is_file():
        repo_path = ensure_pinned_repo(config)
        profile = RepoProfile.model_validate_json(profile_path.read_text(encoding="utf-8"))
        baseline = BaselineTestInventory.model_validate_json(
            baseline_path.read_text(encoding="utf-8")
        )
    else:
        repo_path, profile, baseline = run_stage1_profile(config)

    bp = plan_live_blueprint(
        config,
        profile,
        repo_path,
        llm,
        task_id=args.task_id,
        target_subsystem=args.subsystem,
    )
    console.print(
        f"[green]Planned[/green] {bp.task_id} ({bp.subsystem}): {bp.title} "
        f"[provider={llm.resolve_provider()[0]}]"
    )

    synthesized = synthesize_task(
        bp,
        config,
        repo_path,
        profile,
        baseline,
        llm,
        force_live=llm.is_live_provider(),
    )

    out_root = (root / args.output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    # Render package directly into output_dir without touching tasks/
    pkg_cfg = config.model_copy(update={"tasks_dir_override": out_root})
    task_dir = out_root / f"{bp.task_id}_{bp.slug}"
    if task_dir.exists():
        shutil.rmtree(task_dir)

    task_dir = package_task(synthesized, pkg_cfg)

    static_errors = validate_package_static(task_dir, config, repo_path, run_harbor_lint=True)
    if static_errors:
        raise RuntimeError(f"Showcase static validation failed: {static_errors}")

    contract_res = lint_spec_contract(task_dir, bp, profile)
    if not contract_res.passed:
        raise RuntimeError(f"Showcase contract lint failed: {contract_res}")

    console.print(
        f"[green]Packaged & Static-Verified[/green] -> {task_dir.relative_to(root).as_posix()} "
        f"(f2p={len(synthesized.fail_to_pass)}, p2p={len(synthesized.pass_to_pass)}, leaks=0)"
    )

    evidence_subdir = config.evidence_dir / "live_task_06"
    val_res = None
    mut_res = None

    if args.run_repair_demo:
        if not llm.is_live_provider() and bp.task_id == "task_06":
            flawed_patch = build_flawed_task_06_patch(repo_path, config.base_commit)
        else:
            mutants = build_task_mutants(task_dir, config, repo_path, limit=1)
            if not mutants:
                raise RuntimeError(f"Could not generate a defective mutant patch for {bp.task_id}")
            flawed_patch = mutants[0][3]
        write_lf(task_dir / "solution" / "fix.patch", flawed_patch)
        console.print(
            f"[yellow]Injected defective first-draft patch[/yellow] into {bp.task_id}; "
            "launching Harbor verification + traceback self-repair..."
        )

    if args.validate_harbor or args.run_repair_demo:
        val_res = validate_task_with_harbor(
            bp=bp,
            task_dir=task_dir,
            config=config,
            repo_path=repo_path,
            profile=profile,
            baseline=baseline,
            llm=llm,
            check_determinism=True,
            evidence_subdir=evidence_subdir,
            delete_containers=True,
        )
        if not val_res.passed:
            raise RuntimeError(f"Showcase Harbor validation failed: {val_res}")
        console.print(
            f"[green]Harbor Validation PASS[/green]: nop={val_res.nop.rewards} "
            f"oracle={val_res.oracle.rewards} det={val_res.determinism.rewards if val_res.determinism else []} "
            f"repairs={val_res.repair_attempts} trace={val_res.repair_trace_path}"
        )

    if args.run_mutations:
        mut_res = run_mutation_audit(bp, task_dir, config, repo_path, limit=4)
        # Clean scratch mutant trial dirs to keep evidence compact
        mut_scratch = config.evidence_dir / bp.task_id / "mutants"
        if mut_scratch.exists():
            shutil.rmtree(mut_scratch, ignore_errors=True)
        empty_parent = config.evidence_dir / bp.task_id
        if empty_parent.exists() and not any(empty_parent.iterdir()):
            empty_parent.rmdir()
        console.print(
            f"[cyan]Showcase Mutation Audit[/cyan]: "
            f"{mut_res.killed_mutants}/{mut_res.total_mutants} killed ({mut_res.kill_rate}%)"
        )
        if mut_res.killed_mutants < mut_res.total_mutants:
            raise RuntimeError(
                f"Showcase mutation audit had surviving mutants: {mut_res}"
            )

    if val_res is not None or mut_res is not None:
        evidence_subdir.mkdir(parents=True, exist_ok=True)
        provider_name, model_name = llm.resolve_provider()
        report_path = evidence_subdir / "showcase_report.json"
        write_lf(
            report_path,
            json.dumps(
                {
                    "task_id": bp.task_id,
                    "slug": bp.slug,
                    "subsystem": bp.subsystem,
                    "provider": provider_name,
                    "model": model_name,
                    "validation": val_res.model_dump(mode="json") if val_res else None,
                    "contract_lint": contract_res.model_dump(mode="json"),
                    "mutation_audit": mut_res.model_dump(mode="json") if mut_res else None,
                },
                indent=2,
            )
            + "\n",
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
