#!/usr/bin/env bash
set -u

cd /workspace/click
mkdir -p /logs/verifier

cp /tests/test_*.py /workspace/click/tests/

python3 - <<'PY'
import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REWARD_FILE = Path("/logs/verifier/reward.txt")
SUMMARY_FILE = Path("/logs/verifier/grading_details.json")
TESTS_DIR = Path("/tests")
SRC_PKG = Path("/workspace/click/src/click")
ALT_ARTIFACT_SRC = Path("/logs/artifacts/workspace/click/src/click")


def write_outcome(reward: float, details: dict) -> None:
    REWARD_FILE.write_text(f"{reward}\n", encoding="utf-8")
    SUMMARY_FILE.write_text(json.dumps(details, indent=2) + "\n", encoding="utf-8")


def enforce_source_hygiene() -> list[str]:
    """Ensure separate-verifier src/click holds only safe Python source files."""
    if ALT_ARTIFACT_SRC.is_dir() and any(ALT_ARTIFACT_SRC.rglob("*.py")):
        if SRC_PKG.exists():
            shutil.rmtree(SRC_PKG)
        SRC_PKG.mkdir(parents=True, exist_ok=True)
        for item in ALT_ARTIFACT_SRC.rglob("*"):
            if item.is_symlink():
                return [f"Disallowed symlink in exported artifacts: {item}"]
            if item.is_file():
                rel = item.relative_to(ALT_ARTIFACT_SRC)
                dest = SRC_PKG / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dest)

    if not (SRC_PKG / "__init__.py").is_file():
        return ["Missing /workspace/click/src/click/__init__.py after artifact transfer."]

    violations: list[str] = []
    for entry in SRC_PKG.rglob("*"):
        if entry.is_symlink():
            violations.append(f"Disallowed symlink in src/click: {entry}")
            continue
        if entry.is_dir():
            continue
        rel_parts = entry.relative_to(SRC_PKG).parts
        if "__pycache__" in rel_parts:
            continue
        if entry.name in {"conftest.py", "sitecustomize.py", "usercustomize.py"}:
            violations.append(f"Disallowed tamper hook in src/click: {entry.name}")
        elif entry.suffix != ".py" and entry.name != "py.typed":
            violations.append(f"Disallowed non-source artifact in src/click: {entry.name}")
    return violations


try:
    fail_to_pass = json.loads((TESTS_DIR / "fail_to_pass.json").read_text(encoding="utf-8"))
    pass_to_pass = json.loads((TESTS_DIR / "pass_to_pass.json").read_text(encoding="utf-8"))

    # Step 0: Anti-tamper guard on agent-supplied source package
    tamper_issues = enforce_source_hygiene()
    if tamper_issues:
        print("ANTI-TAMPER GUARD FAILED:", tamper_issues, file=sys.stderr)
        write_outcome(
            0.0,
            {
                "anti_tamper_passed": False,
                "tamper_issues": tamper_issues,
                "regression_passed": False,
                "regression_total": len(pass_to_pass),
                "feature_passed": 0,
                "feature_total": len(fail_to_pass),
                "reward": 0.0,
            },
        )
        raise SystemExit(0)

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
                "anti_tamper_passed": True,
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
            "anti_tamper_passed": True,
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
