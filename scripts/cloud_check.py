"""Run nop and oracle on one task through Harbor and write the result as JSON.

Used by the Pages workflow so the published site always shows a fresh run from
a clean GitHub runner. Exits non-zero if the rewards are not 0.0 and 1.0.

    python scripts/cloud_check.py task_01 site_out/cloud_run.json
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from factory.config import FactoryConfig
from factory.stage5_verifier import run_harbor_trial

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    task_id = sys.argv[1] if len(sys.argv) > 1 else "task_01"
    out_path = Path(sys.argv[2] if len(sys.argv) > 2 else "cloud_run.json")

    cfg = FactoryConfig(project_root=ROOT)
    matches = sorted(cfg.tasks_dir.glob(f"{task_id}_*"))
    if not matches:
        print(f"no task directory for {task_id}", file=sys.stderr)
        return 2
    task_dir = matches[0]
    harbor = cfg.resolve_harbor_bin()

    result: dict = {
        "task_id": task_id,
        "task_dir": task_dir.name,
        "harbor_version": subprocess.run(
            [harbor, "--version"], capture_output=True, text=True
        ).stdout.strip(),
        "runner": "GitHub Actions ubuntu-latest",
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    server = os.environ.get("GITHUB_SERVER_URL")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if server and repo and run_id:
        result["run_url"] = f"{server}/{repo}/actions/runs/{run_id}"
    if os.environ.get("GITHUB_SHA"):
        result["commit"] = os.environ["GITHUB_SHA"][:7]

    for agent in ("nop", "oracle"):
        t0 = time.monotonic()
        _, rewards, _ = run_harbor_trial(
            harbor_bin=harbor,
            task_dir=task_dir,
            agent=agent,
            n_attempts=1,
            output_dir=ROOT / "jobs" / f"cloud_{agent}",
        )
        result[agent] = rewards[0] if rewards else None
        result[f"{agent}_seconds"] = round(time.monotonic() - t0)
        print(f"{agent}: {result[agent]} ({result[f'{agent}_seconds']}s)")

    result["passed"] = result["nop"] == 0.0 and result["oracle"] == 1.0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
