"""Multi-tier blind coding agent calibration runner and 4-point curve aggregator."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field

from factory.config import FactoryConfig
from factory.llm import load_project_env
from factory.stage5_verifier import (
    ensure_docker_running,
    extract_grading_details,
    extract_harbor_rewards,
    sanitize_trial_artifacts,
)


class AgentRunMetrics(BaseModel):
    """Score and grading metadata for one Harbor trial run on a task."""

    agent: str
    model: str | None = None
    reward: float | None = None
    output_dir: str
    details: dict = Field(default_factory=dict)


class TaskCalibrationRow(BaseModel):
    """Four-point discrimination curve row for a single task."""

    task_id: str
    nop_reward: float | None = 0.0
    tier1: AgentRunMetrics | None = None
    tier2: AgentRunMetrics | None = None
    oracle_reward: float | None = 1.0


class CalibrationSummary(BaseModel):
    """Consolidated multi-tier blind-agent calibration curve."""

    tier1_label: str
    tier2_label: str
    tasks: list[TaskCalibrationRow] = Field(default_factory=list)
    mean_nop: float | None = None
    mean_tier1: float | None = None
    mean_tier2: float | None = None
    mean_oracle: float | None = None


def _mean_non_null(values: list[float | None]) -> float | None:
    valid = [v for v in values if v is not None]
    if not valid:
        return None
    return round(sum(valid) / len(valid), 4)


def verify_agent_credentials(agent: str, model: str) -> None:
    """Fail fast before booting containers if required provider credentials are unset."""
    if not os.environ.get("GEMINI_API_KEY") and os.environ.get("GOOGLE_API_KEY"):
        os.environ["GEMINI_API_KEY"] = os.environ["GOOGLE_API_KEY"]

    agent_l = agent.lower()
    model_l = model.lower()
    if agent_l == "gemini-cli" or model_l.startswith("gemini/"):
        if not (
            os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_GENAI_USE_VERTEXAI")
            or os.environ.get("GEMINI_OAUTH_CREDS_PATH")
        ):
            raise RuntimeError(
                f"Missing GEMINI_API_KEY for blind agent {agent!r} ({model!r}). "
                "Populate GEMINI_API_KEY in .env or environment before running blind_calibration."
            )
    elif model_l.startswith("groq/"):
        if not os.environ.get("GROQ_API_KEY"):
            raise RuntimeError(
                f"Missing GROQ_API_KEY for blind agent {agent!r} ({model!r})."
            )
    elif agent_l == "claude-code" or model_l.startswith("anthropic/"):
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError(
                f"Missing ANTHROPIC_API_KEY for blind agent {agent!r} ({model!r})."
            )
    elif agent_l == "codex" or model_l.startswith("openai/"):
        if not os.environ.get("OPENAI_API_KEY"):
            raise RuntimeError(
                f"Missing OPENAI_API_KEY for blind agent {agent!r} ({model!r})."
            )


def check_trial_agent_crash(output_dir: Path, agent: str, model: str) -> None:
    """Abort calibration if Harbor recorded an agent authentication or infra crash."""
    for exc_file in sorted(output_dir.rglob("exception.txt")):
        text = exc_file.read_text(encoding="utf-8", errors="replace")
        lower = text.lower()
        if any(
            marker in lower
            for marker in (
                "please set an auth method",
                "exit 41",
                "authenticationerror",
                "invalid api key",
                "api_key_invalid",
                "missing api key",
            )
        ):
            excerpt = "\n".join(text.strip().splitlines()[-8:])
            raise RuntimeError(
                f"Blind agent {agent!r} ({model!r}) failed authentication during Harbor trial:\n{excerpt}"
            )


def run_blind_agent_trial(
    *,
    harbor_bin: str,
    task_dir: Path,
    agent: str,
    model: str,
    output_dir: Path,
    delete_container: bool = True,
) -> tuple[float | None, dict]:
    """Run one blind coding agent trial via Harbor CLI and return (reward, details)."""
    verify_agent_credentials(agent, model)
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
        "-m",
        model,
        "-k",
        "1",
        "-o",
        str(output_dir),
        "--delete" if delete_container else "--no-delete",
        "-y",
        "-q",
    ]
    subprocess.run(cmd, check=False)
    sanitize_trial_artifacts(output_dir)
    check_trial_agent_crash(output_dir, agent, model)
    rewards = extract_harbor_rewards(output_dir)
    details = extract_grading_details(output_dir)
    return (rewards[0] if rewards else None), details


def build_calibration_summary(
    *,
    tier1_label: str,
    tier2_label: str,
    rows: list[TaskCalibrationRow],
) -> CalibrationSummary:
    """Compute aggregate 4-point discrimination curve across calibrated tasks."""
    return CalibrationSummary(
        tier1_label=tier1_label,
        tier2_label=tier2_label,
        tasks=rows,
        mean_nop=_mean_non_null([r.nop_reward for r in rows]),
        mean_tier1=_mean_non_null([r.tier1.reward if r.tier1 else None for r in rows]),
        mean_tier2=_mean_non_null([r.tier2.reward if r.tier2 else None for r in rows]),
        mean_oracle=_mean_non_null([r.oracle_reward for r in rows]),
    )


def _load_baseline_scores(evidence_dir: Path) -> dict[str, tuple[float | None, float | None]]:
    summary_path = evidence_dir / "summary_report.json"
    if not summary_path.is_file():
        return {}
    raw = json.loads(summary_path.read_text(encoding="utf-8"))
    return {
        row["task_id"]: (row.get("nop_reward"), row.get("oracle_reward"))
        for row in raw.get("tasks", [])
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m factory.blind_calibration",
        description="Run 2-tier blind coding agents via Harbor and write calibration_summary.json.",
    )
    parser.add_argument("--root", default=".", help="Project root directory.")
    parser.add_argument("--tasks", default="all", help="Comma-separated task IDs or 'all'.")
    parser.add_argument("--tier1-agent", default="gemini-cli")
    parser.add_argument("--tier1-model", default="gemini/gemini-3.5-flash-lite")
    parser.add_argument("--tier2-agent", default="gemini-cli")
    parser.add_argument("--tier2-model", default="gemini/gemini-4-hydrogen")
    parser.add_argument("--output-dir", default="validation_evidence/blind_agent")
    return parser


def _safe_rel_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return Path(os.path.relpath(path, root)).as_posix()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve()
    load_project_env(root)
    verify_agent_credentials(args.tier1_agent, args.tier1_model)
    verify_agent_credentials(args.tier2_agent, args.tier2_model)
    ensure_docker_running()
    config = FactoryConfig(project_root=root)
    harbor_bin = config.resolve_harbor_bin()
    out_root = (root / args.output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    task_dirs = sorted(config.tasks_dir.glob("task_*"))
    if args.tasks != "all":
        wanted = {t.strip() for t in args.tasks.split(",") if t.strip()}
        task_dirs = [
            td for td in task_dirs if any(td.name.startswith(w) for w in wanted)
        ]
    if not task_dirs:
        raise ValueError(f"No task directories matched --tasks={args.tasks!r}")

    baselines = _load_baseline_scores(config.evidence_dir)
    rows: list[TaskCalibrationRow] = []

    for task_dir in task_dirs:
        parts = task_dir.name.split("_", 2)
        task_id = "_".join(parts[:2]) if len(parts) >= 2 else task_dir.name
        nop_r, ora_r = baselines.get(task_id, (0.0, 1.0))

        t1_dir = out_root / "tier1" / task_id
        t1_reward, t1_details = run_blind_agent_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent=args.tier1_agent,
            model=args.tier1_model,
            output_dir=t1_dir,
        )

        t2_dir = out_root / "tier2" / task_id
        t2_reward, t2_details = run_blind_agent_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent=args.tier2_agent,
            model=args.tier2_model,
            output_dir=t2_dir,
        )

        rows.append(
            TaskCalibrationRow(
                task_id=task_id,
                nop_reward=nop_r,
                tier1=AgentRunMetrics(
                    agent=args.tier1_agent,
                    model=args.tier1_model,
                    reward=t1_reward,
                    output_dir=_safe_rel_path(t1_dir, root),
                    details=t1_details,
                ),
                tier2=AgentRunMetrics(
                    agent=args.tier2_agent,
                    model=args.tier2_model,
                    reward=t2_reward,
                    output_dir=_safe_rel_path(t2_dir, root),
                    details=t2_details,
                ),
                oracle_reward=ora_r,
            )
        )

    tier1_label = f"{args.tier1_agent}:{args.tier1_model}"
    tier2_label = f"{args.tier2_agent}:{args.tier2_model}"
    summary_path = out_root / "calibration_summary.json"
    merged_rows: dict[str, TaskCalibrationRow] = {}
    if summary_path.is_file():
        try:
            prev = CalibrationSummary.model_validate_json(
                summary_path.read_text(encoding="utf-8")
            )
            if prev.tier1_label == tier1_label and prev.tier2_label == tier2_label:
                for prev_row in prev.tasks:
                    merged_rows[prev_row.task_id] = prev_row
        except Exception:
            pass
    for row in rows:
        merged_rows[row.task_id] = row

    summary = build_calibration_summary(
        tier1_label=tier1_label,
        tier2_label=tier2_label,
        rows=[merged_rows[k] for k in sorted(merged_rows)],
    )
    with summary_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(summary.model_dump(mode="json"), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
