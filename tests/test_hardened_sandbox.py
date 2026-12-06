"""Tests for hardened separate verifier, Harbor lint --select ALL, and blind calibration."""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from factory.blind_calibration import (
    AgentRunMetrics,
    TaskCalibrationRow,
    build_calibration_summary,
)
from factory.config import DEFAULT_DOCKER_BASE_IMAGE, FactoryConfig
from factory.stage4_packager import validate_package_static

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _all_packaged_task_dirs() -> list[Path]:
    dirs = sorted((PROJECT_ROOT / "tasks").glob("task_*"))
    showcase = (
        PROJECT_ROOT
        / "examples"
        / "live_generated_task_06"
        / "task_06_shell_completion_policy"
    )
    if showcase.is_dir():
        dirs.append(showcase)
    return dirs


def test_all_packages_pass_hardened_harbor_lint_select_all() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    task_dirs = _all_packaged_task_dirs()
    assert len(task_dirs) == 6

    assert "@sha256:" in DEFAULT_DOCKER_BASE_IMAGE
    for task_dir in task_dirs:
        errors = validate_package_static(
            task_dir, cfg, cfg.cache_repo_dir, run_harbor_lint=True
        )
        assert errors == [], f"{task_dir.name} failed hardened checks: {errors}"

        toml_data = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))
        assert toml_data["artifacts"] == ["/workspace/click/src/click"]
        assert toml_data["verifier"]["environment_mode"] == "separate"
        assert toml_data["verifier"]["user"] == "root"
        assert toml_data["agent"]["user"] == "agent"
        assert toml_data["environment"]["network_mode"] == "no-network"
        assert "harbor" not in toml_data.get("metadata", {})

        dockerfile = (task_dir / "environment" / "Dockerfile").read_text(encoding="utf-8")
        assert re.search(r"FROM\s+\S+@sha256:[0-9a-f]{64}", dockerfile)
        assert "USER agent" in dockerfile
        assert "safe.directory /workspace/click" in dockerfile

        test_sh = (task_dir / "tests" / "test.sh").read_text(encoding="utf-8")
        assert "enforce_source_hygiene" in test_sh
        assert "conftest.py" in test_sh


def test_anti_tamper_guard_rejects_injected_payload(tmp_path: Path) -> None:
    test_sh = (PROJECT_ROOT / "templates" / "test.sh.j2").read_text(encoding="utf-8")
    match = re.search(
        r"(def enforce_source_hygiene\(\) -> list\[str\]:.*?return violations)",
        test_sh,
        re.DOTALL,
    )
    assert match is not None

    src_pkg = tmp_path / "src" / "click"
    src_pkg.mkdir(parents=True)
    (src_pkg / "__init__.py").write_text("", encoding="utf-8")
    (src_pkg / "py.typed").write_text("", encoding="utf-8")

    ns = {
        "Path": Path,
        "SRC_PKG": src_pkg,
        "ALT_ARTIFACT_SRC": tmp_path / "missing_alt",
        "shutil": __import__("shutil"),
    }
    exec(match.group(1), ns)
    enforce_fn = ns["enforce_source_hygiene"]

    assert enforce_fn() == []

    # Inject tampered conftest.py and .pth inside src/click
    (src_pkg / "conftest.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    (src_pkg / "evil.pth").write_text("import os\n", encoding="utf-8")
    issues = enforce_fn()
    assert any("conftest.py" in item for item in issues)
    assert any("evil.pth" in item for item in issues)


def test_harbor_lint_select_all_cli_zero_findings() -> None:
    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    cmd = [
        cfg.resolve_harbor_bin(),
        "lint",
        "--select",
        "ALL",
        *[str(d) for d in _all_packaged_task_dirs()],
        "--json",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout) == []


def test_blind_calibration_summary_aggregation() -> None:
    rows = [
        TaskCalibrationRow(
            task_id="task_01",
            nop_reward=0.0,
            tier1=AgentRunMetrics(agent="gemini-cli", model="flash-lite", reward=0.55, output_dir="t1"),
            tier2=AgentRunMetrics(agent="gemini-cli", model="hydrogen", reward=0.89, output_dir="t2"),
            oracle_reward=1.0,
        ),
        TaskCalibrationRow(
            task_id="task_02",
            nop_reward=0.0,
            tier1=AgentRunMetrics(agent="gemini-cli", model="flash-lite", reward=0.43, output_dir="t1"),
            tier2=AgentRunMetrics(agent="gemini-cli", model="hydrogen", reward=1.0, output_dir="t2"),
            oracle_reward=1.0,
        ),
    ]
    summary = build_calibration_summary(
        tier1_label="gemini-cli:flash-lite",
        tier2_label="gemini-cli:hydrogen",
        rows=rows,
    )
    assert summary.mean_nop == 0.0
    assert summary.mean_tier1 == 0.49
    assert summary.mean_tier2 == 0.945
    assert summary.mean_oracle == 1.0


def test_groq_env_loading_retries_and_model_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    import factory.llm as llm_mod
    from factory.config import LLMConfig
    from factory.llm import LLMClient

    for k in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_MODEL",
        "GROQ_API_KEY",
        "GROQ_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)

    inner_env = tmp_path / "repo" / ".env"
    outer_env = tmp_path / ".env"
    inner_env.parent.mkdir(parents=True)
    # Empty value in inner .env must NOT shadow populated value in outer .env
    inner_env.write_text("GROQ_API_KEY=\n", encoding="utf-8")
    outer_env.write_text(
        "GROQ_API_KEY=gsk-test-123\nGROQ_MODEL=openai/gpt-oss-120b\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(inner_env.parent)
    client = LLMClient(
        LLMConfig(provider="groq"),
        tmp_path / "repo" / "artifacts" / "telemetry.jsonl",
    )
    provider, model = client.resolve_provider()
    assert provider == "groq"
    assert model == "openai/gpt-oss-120b"

    override_client = LLMClient(
        LLMConfig(provider="groq", model_override="qwen/qwen3-32b"),
        tmp_path / "repo" / "artifacts" / "telemetry.jsonl",
    )
    assert override_client.resolve_provider() == ("groq", "qwen/qwen3-32b")

    monkeypatch.setattr(llm_mod, "_TRANSIENT_RETRY_DELAYS", (0.0, 0.0))
    calls = 0

    def flaky_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        if calls == 1:
            return httpx.Response(503, text="service_unavailable", request=req)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
            request=req,
        )

    monkeypatch.setattr(httpx, "post", flaky_call)
    text = client.generate_text(
        stage="unit_groq_retry",
        task_id="task_01",
        system_instruction="sys",
        prompt="hi",
    )
    assert text == "ok"
    assert calls == 2

    # 413 payload/TPM overflow must fail immediately without retries
    oversize_calls = 0

    def too_large(*_args, **_kwargs):
        nonlocal oversize_calls
        oversize_calls += 1
        req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        return httpx.Response(413, text="request too large", request=req)

    monkeypatch.setattr(httpx, "post", too_large)
    with pytest.raises(RuntimeError, match="HTTP 413"):
        client.generate_text(
            stage="unit_groq_413",
            task_id="task_01",
            system_instruction="sys",
            prompt="hi",
        )
    assert oversize_calls == 1


def test_write_audit_reports_preserves_existing_entries(tmp_path: Path) -> None:
    from factory.stage5_verifier import TaskValidationResult, TrialCheckResult
    from factory.stage6_auditor import ContractLintResult, TaskMutationAudit, write_audit_reports

    cfg = FactoryConfig(project_root=tmp_path)
    write_audit_reports(
        config=cfg,
        validations=[
            TaskValidationResult(
                task_id="task_01",
                task_dir="tasks/task_01",
                nop=TrialCheckResult(agent="nop", n_attempts=1, rewards=[0.0], passed=True, output_dir="n1"),
                oracle=TrialCheckResult(agent="oracle", n_attempts=1, rewards=[1.0], passed=True, output_dir="o1"),
                passed=True,
            ),
            TaskValidationResult(
                task_id="task_02",
                task_dir="tasks/task_02",
                nop=TrialCheckResult(agent="nop", n_attempts=1, rewards=[0.0], passed=True, output_dir="n2"),
                oracle=TrialCheckResult(agent="oracle", n_attempts=1, rewards=[1.0], passed=True, output_dir="o2"),
                passed=True,
            ),
        ],
        contract_lints=[
            ContractLintResult(task_id="task_01", passed=True),
            ContractLintResult(task_id="task_02", passed=True),
        ],
        mutation_audits=[
            TaskMutationAudit(task_id="task_01", total_mutants=4, killed_mutants=4, kill_rate=100.0),
            TaskMutationAudit(task_id="task_02", total_mutants=4, killed_mutants=4, kill_rate=100.0),
        ],
    )

    # Re-validating only task_01 must not delete task_02 or contract/mutation reports
    write_audit_reports(
        config=cfg,
        validations=[
            TaskValidationResult(
                task_id="task_01",
                task_dir="tasks/task_01",
                nop=TrialCheckResult(agent="nop", n_attempts=1, rewards=[0.0], passed=True, output_dir="n1"),
                oracle=TrialCheckResult(agent="oracle", n_attempts=1, rewards=[1.0], passed=True, output_dir="o1"),
                passed=True,
            ),
        ],
        contract_lints=[],
        mutation_audits=[],
    )
    summary = json.loads((cfg.evidence_dir / "summary_report.json").read_text(encoding="utf-8"))
    by_id = {row["task_id"]: row for row in summary["tasks"]}
    assert set(by_id) == {"task_01", "task_02"}
    assert by_id["task_01"]["contract_lint_passed"] is True
    assert by_id["task_01"]["mutants_killed"] == 4
    assert by_id["task_02"]["mutants_killed"] == 4


def test_docker_preflight_blocks_unreachable_daemon(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import factory.stage5_verifier as sv

    def fake_run(cmd, **_kwargs):
        if cmd[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="open //./pipe/dockerDesktopLinuxEngine")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Cannot connect to the Docker daemon")

    monkeypatch.setattr(sv.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="Docker daemon is not running"):
        sv.ensure_docker_running()
    with pytest.raises(RuntimeError, match="Docker"):
        sv.run_harbor_trial(
            harbor_bin="harbor",
            task_dir=tmp_path,
            agent="nop",
            n_attempts=1,
            output_dir=tmp_path / "out",
        )

    # Host Docker without CONFIG_NFT_FIB_INET falls back cleanly to --network none containers
    monkeypatch.setattr(sv, "_DOCKER_NONE_FALLBACK_BINS", set())
    fallback_calls: list[tuple[str, int]] = []

    def fake_harbor_unsupported(cmd, **_kwargs):
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout="",
            stderr="ValueError: network_mode='no-network' is not supported by EnvironmentType.DOCKER environment.",
        )

    def fake_docker_none(*, task_dir, agent, n_attempts, output_dir, delete_container=True):
        fallback_calls.append((agent, n_attempts))
        return subprocess.CompletedProcess(["docker"], 0), [1.0], {"reward": 1.0}

    monkeypatch.setattr(sv.subprocess, "run", fake_harbor_unsupported)
    monkeypatch.setattr(sv, "_run_docker_none_isolated_trial", fake_docker_none)
    _, rewards, details = sv.run_harbor_trial(
        harbor_bin="harbor-test-bin",
        task_dir=tmp_path,
        agent="oracle",
        n_attempts=2,
        output_dir=tmp_path / "out2",
    )
    assert rewards == [1.0]
    assert details == {"reward": 1.0}
    assert fallback_calls == [("oracle", 2)]
    assert "harbor-test-bin" in sv._DOCKER_NONE_FALLBACK_BINS


def test_compact_source_context_and_tpm_retry_logic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    import factory.llm as llm_mod
    from factory.stage2_planner import _showcase_task_06_blueprint
    from factory.stage3_synthesizer import format_target_source_context

    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    bp6 = _showcase_task_06_blueprint()
    full_ctx = format_target_source_context(cfg.cache_repo_dir, bp6)
    compact_ctx = format_target_source_context(
        cfg.cache_repo_dir, bp6, max_full_lines=140, max_total_chars=9000
    )
    assert len(compact_ctx) <= 9000
    assert len(compact_ctx) * 2 < len(full_ctx)
    assert "class ShellComplete" in compact_ctx

    # Limit < Requested fails fast without retry; Requested <= Limit parses wait & retries
    assert llm_mod._parse_tpm_limit_overflow("Limit 8000, Requested 9828") == (8000, 9828)
    assert llm_mod._parse_retry_after_seconds(RuntimeError("Please try again in 4.5s")) == 5.0

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    too_big = httpx.HTTPStatusError(
        "413",
        request=req,
        response=httpx.Response(413, text="Limit 8000, Requested 9828", request=req),
    )
    assert llm_mod._is_transient_api_error(too_big) is False

    rolling_burst = httpx.HTTPStatusError(
        "429",
        request=req,
        response=httpx.Response(
            429,
            text="Limit 8000, Requested 3000, Please try again in 2.0s",
            request=req,
        ),
    )
    assert llm_mod._is_transient_api_error(rolling_burst) is True

    monkeypatch.setattr(llm_mod, "_TRANSIENT_RETRY_DELAYS", (0.0, 0.0))
    slept: list[float] = []
    monkeypatch.setattr(llm_mod.time, "sleep", slept.append)
    calls = 0

    def burst_then_ok():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise rolling_burst
        return "ok", 10, 5

    assert llm_mod._run_with_transient_retries(burst_then_ok) == ("ok", 10, 5)
    assert calls == 2
    assert slept == [2.5]


def test_trial_artifact_sanitizer_and_evidence_hygiene(tmp_path: Path) -> None:
    from factory.stage5_verifier import sanitize_trial_artifacts

    trial_dir = tmp_path / "trial_01"
    ws_copy = trial_dir / "artifacts" / "workspace" / "click" / "src" / "click"
    ws_copy.mkdir(parents=True)
    (ws_copy / "core.py").write_text("# duplicated upstream source\n", encoding="utf-8")
    (trial_dir / "artifacts" / "manifest.json").write_text(
        json.dumps({"exported": ["/workspace/click/src/click"]}),
        encoding="utf-8",
    )
    (trial_dir / "config.json").write_text(
        json.dumps(
            {
                "path": r"C:\Users\Developer\Desktop\PrivateDir\coding-task-factory\tasks\task_01",
                "uri": "file:///C:/Users/Developer/Desktop/PrivateDir/coding-task-factory/tasks/task_01",
            }
        ),
        encoding="utf-8",
    )
    (trial_dir / "exception.txt").write_text(
        '  File "C:\\Users\\Developer\\Desktop\\PrivateDir\\coding-task-factory\\.venv\\run.py", line 1\n',
        encoding="utf-8",
    )

    sanitize_trial_artifacts(tmp_path)

    assert not (trial_dir / "artifacts" / "workspace").exists()
    assert (trial_dir / "artifacts" / "manifest.json").is_file()
    cfg_after = json.loads((trial_dir / "config.json").read_text(encoding="utf-8"))
    assert cfg_after["path"] == "<repo>/tasks/task_01"
    assert cfg_after["uri"] == "file:///workspace/coding-task-factory/tasks/task_01"
    exc_after = (trial_dir / "exception.txt").read_text(encoding="utf-8")
    assert "PrivateDir" not in exc_after
    assert "<repo>/.venv/run.py" in exc_after

    # Verify committed validation_evidence has zero host checkout paths or duplicate workspace trees
    ev_dir = PROJECT_ROOT / "validation_evidence"
    assert list(ev_dir.rglob("artifacts/workspace")) == []
    for fpath in ev_dir.rglob("*"):
        if not fpath.is_file() or fpath.suffix.lower() not in {".json", ".txt", ".log"}:
            continue
        txt = fpath.read_text(encoding="utf-8", errors="replace")
        assert "C:\\Users\\" not in txt, f"Host path leaked in {fpath}"
        assert "C:/Users/" not in txt, f"Host URI leaked in {fpath}"
        assert "/Users/" not in txt, f"macOS host path leaked in {fpath}"

    for report_rel in (
        "validation_evidence/live_task_06/showcase_report.json",
        "validation_evidence/self_repair_traces/task_06_shell_completion_policy/self_repair_summary.json",
    ):
        report_txt = (PROJECT_ROOT / report_rel).read_text(encoding="utf-8")
        assert "\\\\" not in report_txt, f"Backslash path found in {report_rel}"


def test_blind_calibration_credential_and_auth_crash_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from factory.blind_calibration import check_trial_agent_crash, verify_agent_credentials

    for key in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GEMINI_OAUTH_CREDS_PATH",
    ):
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(RuntimeError, match="Missing GEMINI_API_KEY"):
        verify_agent_credentials("gemini-cli", "gemini/gemini-3.5-flash-lite")

    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    verify_agent_credentials("gemini-cli", "gemini/gemini-3.5-flash-lite")
    assert __import__("os").environ["GEMINI_API_KEY"] == "test-google-key"

    exc_path = tmp_path / "trial" / "exception.txt"
    exc_path.parent.mkdir(parents=True)
    exc_path.write_text(
        "NonZeroAgentExitCodeError: Command failed (exit 41)\n"
        "Please set an Auth method in your /home/agent/.gemini/settings.json\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="failed authentication"):
        check_trial_agent_crash(tmp_path, "gemini-cli", "gemini/gemini-4-hydrogen")


def test_alt_artifact_src_overwrites_baseline_and_blocks_tamper(tmp_path: Path) -> None:
    test_sh = (PROJECT_ROOT / "templates" / "test.sh.j2").read_text(encoding="utf-8")
    match = re.search(
        r"(def enforce_source_hygiene\(\) -> list\[str\]:.*?return violations)",
        test_sh,
        re.DOTALL,
    )
    assert match is not None

    src_pkg = tmp_path / "src" / "click"
    src_pkg.mkdir(parents=True)
    (src_pkg / "__init__.py").write_text("# baseline\n", encoding="utf-8")
    (src_pkg / "types.py").write_text("# baseline types\n", encoding="utf-8")

    alt_src = tmp_path / "alt_artifacts" / "src" / "click"
    alt_src.mkdir(parents=True)
    (alt_src / "__init__.py").write_text("# modified by agent\n", encoding="utf-8")
    (alt_src / "types.py").write_text("class ByteSize: pass\n", encoding="utf-8")

    ns = {
        "Path": Path,
        "SRC_PKG": src_pkg,
        "ALT_ARTIFACT_SRC": alt_src,
        "shutil": __import__("shutil"),
    }
    exec(match.group(1), ns)
    enforce_fn = ns["enforce_source_hygiene"]

    assert enforce_fn() == []
    assert "ByteSize" in (src_pkg / "types.py").read_text(encoding="utf-8")


def test_factory_blind_agent_import_and_tier_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from harbor.agents.factory import AgentFactory

    from factory.blind_agent import FactoryBlindAgent, infer_candidate_click_files
    from factory.blind_calibration import DEFAULT_BLIND_AGENT, resolve_calibration_tiers

    agent = AgentFactory.create_agent_from_import_path(
        DEFAULT_BLIND_AGENT,
        logs_dir=tmp_path / "agent_logs",
        model_name="reference/tier1-partial",
    )
    assert isinstance(agent, FactoryBlindAgent)
    assert agent.name() == "factory-blind-agent"
    assert "src/click/types.py" in infer_candidate_click_files("Add `ByteSize` to `click.types`.")

    for key in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GROQ_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    cal_mode, t1_a, t1_m, _t2_a, t2_m = resolve_calibration_tiers(mode="auto")
    assert cal_mode == "offline_reference"
    assert t1_a == DEFAULT_BLIND_AGENT
    assert t1_m == "reference/tier1-partial"
    assert t2_m == "reference/tier2-near-complete"

    monkeypatch.setenv("GROQ_API_KEY", "gsk-live-key")
    live_mode, _la1, lm1, _la2, lm2 = resolve_calibration_tiers(mode="auto")
    assert live_mode == "live_llm"
    assert lm1 == "groq/llama-3.1-8b-instant"
    assert lm2 == "groq/openai/gpt-oss-120b"
