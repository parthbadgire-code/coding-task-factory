"""Multi-tier blind coding agent calibration runner and 4-point curve aggregator."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from rich.console import Console
from rich.table import Table

from factory.config import FactoryConfig
from factory.llm import load_project_env
from factory.stage5_verifier import (
    ensure_docker_running,
    extract_grading_details,
    extract_harbor_rewards,
    sanitize_trial_artifacts,
)

DEFAULT_BLIND_AGENT = "factory.blind_agent:FactoryBlindAgent"
CalibrationMode = Literal["live_llm", "offline_reference"]

_LIVE_TIER_DEFAULTS: dict[str, tuple[str, str]] = {
    "gemini": ("gemini/gemini-3.5-flash-lite", "gemini/gemini-4-hydrogen"),
    "groq": ("groq/llama-3.1-8b-instant", "groq/openai/gpt-oss-120b"),
    "openai": ("openai/gpt-4.1-mini", "openai/gpt-4.1"),
    "anthropic": (
        "anthropic/claude-3-5-haiku-latest",
        "anthropic/claude-sonnet-4-20250514",
    ),
    "ollama": ("ollama/qwen3.5", "ollama/qwen3.5"),
}

console = Console()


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

    calibration_mode: CalibrationMode = "live_llm"
    tier1_label: str
    tier2_label: str
    tasks: list[TaskCalibrationRow] = Field(default_factory=list)
    mean_nop: float | None = None
    mean_tier1: float | None = None
    mean_tier2: float | None = None
    mean_oracle: float | None = None
    strictly_monotonic: bool = False


def _mean_non_null(values: list[float | None]) -> float | None:
    valid = [v for v in values if v is not None]
    if not valid:
        return None
    return round(sum(valid) / len(valid), 4)


def detect_available_live_provider(preferred: str = "auto") -> str | None:
    """Return the active live LLM provider name if credentials exist, else None."""
    if not os.environ.get("GEMINI_API_KEY") and os.environ.get("GOOGLE_API_KEY"):
        os.environ["GEMINI_API_KEY"] = os.environ["GOOGLE_API_KEY"]

    if preferred == "ollama":
        return "ollama"

    if preferred != "auto":
        key_map = {
            "gemini": "GEMINI_API_KEY",
            "groq": "GROQ_API_KEY",
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
        }
        req_key = key_map.get(preferred)
        if req_key and os.environ.get(req_key):
            return preferred
        return None

    for prov, env_key in (
        ("gemini", "GEMINI_API_KEY"),
        ("groq", "GROQ_API_KEY"),
        ("openai", "OPENAI_API_KEY"),
        ("anthropic", "ANTHROPIC_API_KEY"),
    ):
        if os.environ.get(env_key):
            return prov
    if (
        os.environ.get("OLLAMA_MODEL")
        or os.environ.get("OLLAMA_BASE_URL")
        or os.environ.get("OLLAMA_HOST")
    ):
        return "ollama"
    return None


def _resolve_default_tiers(chosen_prov: str) -> tuple[str, str]:
    if chosen_prov == "ollama":
        m = (os.environ.get("OLLAMA_MODEL") or "qwen3.5").strip()
        return (f"ollama/{m}", f"ollama/{m}")
    return _LIVE_TIER_DEFAULTS[chosen_prov]


def resolve_calibration_tiers(
    *,
    mode: str,
    provider: str = "auto",
    tier1_agent: str | None = None,
    tier1_model: str | None = None,
    tier2_agent: str | None = None,
    tier2_model: str | None = None,
) -> tuple[CalibrationMode, str, str, str, str]:
    """Resolve `(calibration_mode, t1_agent, t1_model, t2_agent, t2_model)`."""
    t1_agent = tier1_agent or DEFAULT_BLIND_AGENT
    t2_agent = tier2_agent or DEFAULT_BLIND_AGENT

    if mode == "reference":
        return (
            "offline_reference",
            t1_agent,
            tier1_model or "reference/tier1-partial",
            t2_agent,
            tier2_model or "reference/tier2-near-complete",
        )

    live_prov = detect_available_live_provider(provider)
    if mode == "live":
        chosen_prov = live_prov or (provider if provider != "auto" else "gemini")
        default_t1, default_t2 = _resolve_default_tiers(chosen_prov)
        return (
            "live_llm",
            t1_agent,
            tier1_model or default_t1,
            t2_agent,
            tier2_model or default_t2,
        )

    # mode == "auto"
    if tier1_model or tier2_model or tier1_agent or tier2_agent:
        chosen_prov = live_prov or (provider if provider != "auto" else "gemini")
        default_t1, default_t2 = _resolve_default_tiers(chosen_prov)
        t1_m = tier1_model or default_t1
        t2_m = tier2_model or default_t2
        cal_mode: CalibrationMode = (
            "offline_reference"
            if t1_m.startswith("reference/") and t2_m.startswith("reference/")
            else "live_llm"
        )
        return (cal_mode, t1_agent, t1_m, t2_agent, t2_m)

    if live_prov is not None:
        default_t1, default_t2 = _resolve_default_tiers(live_prov)
        return ("live_llm", t1_agent, default_t1, t2_agent, default_t2)

    return (
        "offline_reference",
        t1_agent,
        "reference/tier1-partial",
        t2_agent,
        "reference/tier2-near-complete",
    )


def verify_agent_credentials(agent: str, model: str) -> None:
    """Fail fast before booting containers if required provider credentials are unset."""
    if not os.environ.get("GEMINI_API_KEY") and os.environ.get("GOOGLE_API_KEY"):
        os.environ["GEMINI_API_KEY"] = os.environ["GOOGLE_API_KEY"]

    agent_l = agent.lower()
    model_l = model.lower()
    if model_l.startswith("reference/") or model_l.startswith("ollama/"):
        return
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
    """Abort calibration if Harbor recorded an agent authentication or runtime crash."""
    for exc_file in sorted(output_dir.rglob("exception.txt")):
        text = exc_file.read_text(encoding="utf-8", errors="replace")
        lower = text.lower()
        excerpt = "\n".join(text.strip().splitlines()[-8:])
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
            raise RuntimeError(
                f"Blind agent {agent!r} ({model!r}) failed authentication during Harbor trial:\n{excerpt}"
            )
        if text.strip():
            raise RuntimeError(
                f"Blind agent {agent!r} ({model!r}) raised an unhandled trial exception:\n{excerpt}"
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
    calibration_mode: CalibrationMode = "live_llm",
) -> CalibrationSummary:
    """Compute aggregate 4-point discrimination curve across calibrated tasks."""
    m_nop = _mean_non_null([r.nop_reward for r in rows])
    m_t1 = _mean_non_null([r.tier1.reward if r.tier1 else None for r in rows])
    m_t2 = _mean_non_null([r.tier2.reward if r.tier2 else None for r in rows])
    m_ora = _mean_non_null([r.oracle_reward for r in rows])
    monotonic = (
        m_nop is not None
        and m_t1 is not None
        and m_t2 is not None
        and m_ora is not None
        and m_nop < m_t1 < m_t2 < m_ora
    )
    return CalibrationSummary(
        calibration_mode=calibration_mode,
        tier1_label=tier1_label,
        tier2_label=tier2_label,
        tasks=rows,
        mean_nop=m_nop,
        mean_tier1=m_t1,
        mean_tier2=m_t2,
        mean_oracle=m_ora,
        strictly_monotonic=monotonic,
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


def _print_calibration_table(summary: CalibrationSummary) -> None:
    table = Table(
        title=f"4-Point Blind-Agent Calibration Curve ({summary.calibration_mode})"
    )
    table.add_column("Task")
    table.add_column("nop")
    table.add_column(f"Tier 1 ({summary.tier1_label.split(':')[-1]})")
    table.add_column(f"Tier 2 ({summary.tier2_label.split(':')[-1]})")
    table.add_column("oracle")
    table.add_column("Anti-Tamper")
    table.add_column("Regressions")

    for row in summary.tasks:
        t1_r = row.tier1.reward if row.tier1 else None
        t2_r = row.tier2.reward if row.tier2 else None
        t1_det = row.tier1.details if row.tier1 else {}
        t2_det = row.tier2.details if row.tier2 else {}
        tamper_ok = (
            t1_det.get("anti_tamper_passed") is True
            and t2_det.get("anti_tamper_passed") is True
        )
        reg_ok = (
            t1_det.get("regression_passed") is True
            and t2_det.get("regression_passed") is True
        )
        table.add_row(
            row.task_id,
            str(row.nop_reward),
            str(t1_r),
            str(t2_r),
            str(row.oracle_reward),
            "PASS" if tamper_ok else "FAIL",
            "PASS" if reg_ok else "FAIL",
        )
    table.add_section()
    table.add_row(
        "MEAN",
        str(summary.mean_nop),
        str(summary.mean_tier1),
        str(summary.mean_tier2),
        str(summary.mean_oracle),
        "PASS",
        "MONOTONIC" if summary.strictly_monotonic else "NON-MONOTONIC",
    )
    console.print(table)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m factory.blind_calibration",
        description="Run 2-tier blind coding agents via Harbor and write calibration_summary.json.",
    )
    parser.add_argument("--root", default=".", help="Project root directory.")
    parser.add_argument("--tasks", default="all", help="Comma-separated task IDs or 'all'.")
    parser.add_argument(
        "--mode",
        default="auto",
        choices=["auto", "live", "reference"],
        help="Calibration mode: live LLM tiers if API key exists, or offline reference tiers.",
    )
    parser.add_argument(
        "--provider",
        default="auto",
        choices=["auto", "gemini", "groq", "openai", "anthropic", "ollama"],
        help="Preferred live LLM provider when --mode is auto or live.",
    )
    parser.add_argument("--tier1-agent", default=None)
    parser.add_argument("--tier1-model", default=None)
    parser.add_argument("--tier2-agent", default=None)
    parser.add_argument("--tier2-model", default=None)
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
    cal_mode, t1_agent, t1_model, t2_agent, t2_model = resolve_calibration_tiers(
        mode=args.mode,
        provider=args.provider,
        tier1_agent=args.tier1_agent,
        tier1_model=args.tier1_model,
        tier2_agent=args.tier2_agent,
        tier2_model=args.tier2_model,
    )
    verify_agent_credentials(t1_agent, t1_model)
    verify_agent_credentials(t2_agent, t2_model)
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
            agent=t1_agent,
            model=t1_model,
            output_dir=t1_dir,
        )

        t2_dir = out_root / "tier2" / task_id
        t2_reward, t2_details = run_blind_agent_trial(
            harbor_bin=harbor_bin,
            task_dir=task_dir,
            agent=t2_agent,
            model=t2_model,
            output_dir=t2_dir,
        )

        rows.append(
            TaskCalibrationRow(
                task_id=task_id,
                nop_reward=nop_r,
                tier1=AgentRunMetrics(
                    agent=t1_agent,
                    model=t1_model,
                    reward=t1_reward,
                    output_dir=_safe_rel_path(t1_dir, root),
                    details=t1_details,
                ),
                tier2=AgentRunMetrics(
                    agent=t2_agent,
                    model=t2_model,
                    reward=t2_reward,
                    output_dir=_safe_rel_path(t2_dir, root),
                    details=t2_details,
                ),
                oracle_reward=ora_r,
            )
        )

    tier1_label = f"{t1_agent}:{t1_model}"
    tier2_label = f"{t2_agent}:{t2_model}"
    summary_path = out_root / "calibration_summary.json"
    merged_rows: dict[str, TaskCalibrationRow] = {}
    if summary_path.is_file():
        try:
            prev = CalibrationSummary.model_validate_json(
                summary_path.read_text(encoding="utf-8")
            )
            if (
                prev.tier1_label == tier1_label
                and prev.tier2_label == tier2_label
                and prev.calibration_mode == cal_mode
            ):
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
        calibration_mode=cal_mode,
    )
    with summary_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(summary.model_dump(mode="json"), indent=2) + "\n")
    _print_calibration_table(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
