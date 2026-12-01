#!/usr/bin/env bash
set -u

cd /workspace/click
mkdir -p /logs/verifier

cp /tests/test_*.py /workspace/click/tests/

python3 - <<'PY'
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REWARD_FILE = Path("/logs/verifier/reward.txt")
SUMMARY_FILE = Path("/logs/verifier/grading_details.json")
TESTS_DIR = Path("/tests")


def write_outcome(reward: float, details: dict) -> None:
    REWARD_FILE.write_text(f"{reward}\n", encoding="utf-8")
    SUMMARY_FILE.write_text(json.dumps(details, indent=2) + "\n", encoding="utf-8")


try:
    fail_to_pass = json.loads((TESTS_DIR / "fail_to_pass.json").read_text(encoding="utf-8"))
    pass_to_pass = json.loads((TESTS_DIR / "pass_to_pass.json").read_text(encoding="utf-8"))

    # Step 1: Regression Gate - ANY regression failure forces reward 0.0
    reg_proc = subprocess.run(
        ["pytest", "-q", "--tb=short", *pass_to_pass],
        capture_output=True,
        text=True,
    )
    if reg_proc.returncode != 0:
        print("REGRESSION GATE FAILED", file=sys.stderr)
        print(reg_proc.stdout, file=sys.stderr)
        print(reg_proc.stderr, file=sys.stderr)
        write_outcome(
            0.0,
            {
                "regression_passed": False,
                "regression_total": len(pass_to_pass),
                "feature_passed": 0,
                "feature_total": len(fail_to_pass),
                "reward": 0.0,
            },
        )
        raise SystemExit(0)

    # Step 2: Feature Evaluation - Fractional reward (passed / total)
    junit_path = Path("/tmp/f2p_junit.xml")
    junit_path.unlink(missing_ok=True)
    feat_proc = subprocess.run(
        ["pytest", "-q", "--tb=short", f"--junitxml={junit_path}", *fail_to_pass],
        capture_output=True,
        text=True,
    )
    print(feat_proc.stdout)
    if feat_proc.stderr:
        print(feat_proc.stderr, file=sys.stderr)

    passed = 0
    total = len(fail_to_pass)
    if junit_path.exists() and total > 0:
        tree = ET.parse(junit_path)
        root = tree.getroot()
        cases = root.findall(".//testcase")
        if feat_proc.returncode == 0 and len(cases) == total:
            passed = total
        else:
            for case in cases:
                if (
                    case.find("failure") is None
                    and case.find("error") is None
                    and case.find("skipped") is None
                ):
                    passed += 1
            passed = min(passed, total)

    reward = round(passed / total, 4) if total > 0 else 0.0
    write_outcome(
        reward,
        {
            "regression_passed": True,
            "regression_total": len(pass_to_pass),
            "feature_passed": passed,
            "feature_total": total,
            "reward": reward,
        },
    )
    print(f"FINAL: regression=PASS ({len(pass_to_pass)}), feature={passed}/{total}, reward={reward}")
except SystemExit:
    raise
except Exception as exc:
    print(f"VERIFIER ERROR: {exc}", file=sys.stderr)
    write_outcome(0.0, {"error": str(exc), "reward": 0.0})
    raise SystemExit(0)
PY
