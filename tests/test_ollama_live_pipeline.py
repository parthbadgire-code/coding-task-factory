"""Tests for zero-key local Ollama provider support and autonomous live pipeline mode."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from factory.blind_agent import parse_provider_and_model
from factory.blind_calibration import (
    detect_available_live_provider,
    resolve_calibration_tiers,
    verify_agent_credentials,
)
from factory.cli import _build_config, build_parser
from factory.config import FactoryConfig, LLMConfig
from factory.llm import (
    LLMClient,
    _extract_json_object,
    _normalize_ollama_base_url,
    strip_code_fences,
    strip_thinking_blocks,
)
from factory.stage1_profiler import RepoProfile
from factory.stage2_planner import TaskBlueprint, plan_live_blueprints
from factory.stage6_redteam import has_shortcut_profile

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _MiniModel(BaseModel):
    slug: str
    count: int


def _clear_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_MODEL",
        "GROQ_API_KEY",
        "GROQ_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_MODEL",
        "OLLAMA_MODEL",
        "OLLAMA_BASE_URL",
        "OLLAMA_HOST",
        "OLLAMA_API_KEY",
        "OLLAMA_TIMEOUT_SEC",
        "LLM_TIMEOUT_SEC",
    ):
        monkeypatch.delenv(key, raising=False)


def test_thinking_block_stripping_and_prose_json_extraction() -> None:
    raw = '<think>Let me reason step by step.\n{"ignore": true}\n</think>\nSure! Here is JSON:\n{"slug": "demo", "count": 3}\nThanks!'
    assert strip_thinking_blocks(raw).startswith("Sure! Here is JSON:")
    extracted = _extract_json_object(raw)
    parsed = _MiniModel.model_validate_json(extracted)
    assert parsed.slug == "demo"
    assert parsed.count == 3

    spec_raw = "<think>drafting spec</think>\n```markdown\n# Spec Title\nBody\n```"
    assert strip_code_fences(spec_raw, search_fallback=False) == "# Spec Title\nBody"


def test_ollama_provider_resolution_url_normalization_and_zero_key_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_provider_env(monkeypatch)
    monkeypatch.chdir(tmp_path)

    assert _normalize_ollama_base_url("localhost:11434") == "http://localhost:11434/v1"
    assert _normalize_ollama_base_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434/v1"
    assert _normalize_ollama_base_url("http://localhost:11434/v1/") == "http://localhost:11434/v1"

    # Explicit --provider ollama works with zero env vars
    client = LLMClient(
        LLMConfig(provider="ollama"),
        tmp_path / "artifacts" / "telemetry.jsonl",
    )
    assert client.resolve_provider() == ("ollama", "qwen3.5")
    assert client.is_live_provider() is True

    # Auto stays builtin unless OLLAMA_* or a cloud key is configured
    auto_client = LLMClient(
        LLMConfig(provider="auto"),
        tmp_path / "artifacts" / "telemetry.jsonl",
    )
    assert auto_client.resolve_provider() == ("builtin", "deterministic-ast-synthesizer-v1")

    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:9b")
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_TIMEOUT_SEC", "420")
    assert auto_client.resolve_provider() == ("ollama", "qwen3.5:9b")

    captured: dict = {}

    def fake_post(url: str, *, headers: dict, json: dict, timeout: float):
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = json
        captured["timeout"] = timeout
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '<think>checking schema</think>\n{"slug": "local_ok", "count": 7}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            },
            request=req,
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    result = auto_client.generate_json(
        stage="unit_ollama",
        task_id="task_01",
        system_instruction="Return JSON",
        prompt="Test",
        schema_model=_MiniModel,
    )
    assert result == _MiniModel(slug="local_ok", count=7)
    assert captured["url"] == "http://127.0.0.1:11434/v1/chat/completions"
    assert captured["payload"]["model"] == "qwen3.5:9b"
    assert captured["timeout"] == 420.0


def test_plan_live_blueprints_multi_task_and_cli_live_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_provider_env(monkeypatch)
    profile = RepoProfile.model_validate_json(
        (PROJECT_ROOT / "artifacts" / "repo_profile.json").read_text(encoding="utf-8")
    )
    cfg = FactoryConfig(
        project_root=PROJECT_ROOT,
        blueprints_dir_override=tmp_path / "live_blueprints",
        tasks_dir_override=tmp_path / "live_tasks",
        evidence_dir_override=tmp_path / "live_evidence",
    )
    repo_path = cfg.cache_repo_dir

    builtin_llm = LLMClient(LLMConfig(provider="builtin"), tmp_path / "t_builtin.jsonl")
    with pytest.raises(RuntimeError, match="requires a live LLM provider"):
        plan_live_blueprints(cfg, profile, repo_path, builtin_llm, count=2)

    counter = 0

    def responder(_stage: str, _sys: str, _prompt: str) -> str:
        nonlocal counter
        counter += 1
        sub_file = (
            "src/click/formatting.py" if counter == 1 else "src/click/exceptions.py"
        )
        return json.dumps(
            {
                "slug": f"live_feature_{counter}",
                "target_files": [sub_file],
                "pattern": f"live_pattern_{counter}",
                "complexity": "medium",
                "title": f"Live Feature {counter}",
                "summary": "Non-overlapping test feature.",
                "new_symbols": [f"LiveUniqueSymbol{counter}"],
                "new_methods_or_kwargs": [],
                "new_class_kwargs": [],
                "expected_exceptions": ["ValueError"],
                "behavioral_requirements": ["Behave deterministically."],
                "regression_test_files": ["tests/test_imports.py"],
            }
        )

    live_llm = LLMClient(
        LLMConfig(provider="ollama"),
        tmp_path / "telemetry.jsonl",
        custom_responder=responder,
    )
    bps = plan_live_blueprints(
        cfg,
        profile,
        repo_path,
        live_llm,
        count=2,
        subsystems=["click.formatting", "click.exceptions"],
    )
    assert [bp.task_id for bp in bps] == ["task_01", "task_02"]
    assert [bp.subsystem for bp in bps] == ["click.formatting", "click.exceptions"]
    assert all(bp.non_existence_verified for bp in bps)
    assert len(list((tmp_path / "live_blueprints").glob("task_*.json"))) == 2
    assert has_shortcut_profile(bps[0]) is False

    parser = build_parser()
    args = parser.parse_args(
        [
            "--root",
            str(PROJECT_ROOT),
            "pipeline",
            "--live",
            "--provider",
            "ollama",
            "--model",
            "qwen3.5",
            "--num-tasks",
            "2",
        ]
    )
    built_cfg = _build_config(args)
    expected_root = (PROJECT_ROOT / "examples" / "live_pipeline").resolve()
    assert built_cfg.blueprints_dir == expected_root / "blueprints"
    assert built_cfg.tasks_dir == expected_root / "tasks"
    assert built_cfg.evidence_dir == expected_root / "validation_evidence"
    assert built_cfg.llm.provider == "ollama"
    assert built_cfg.llm.model_override == "qwen3.5"

    curated_bp = TaskBlueprint(
        task_id="task_01",
        slug="byte_size_param_type",
        subsystem="click.types",
        target_files=["src/click/types.py"],
        pattern="p",
        complexity="medium",
        title="ByteSize",
        summary="Curated",
    )
    assert has_shortcut_profile(curated_bp) is True


def test_ollama_blind_agent_and_calibration_zero_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_provider_env(monkeypatch)
    assert parse_provider_and_model("ollama/qwen3.5:9b") == ("ollama", "qwen3.5:9b")
    assert detect_available_live_provider("ollama") == "ollama"
    assert detect_available_live_provider("auto") is None

    verify_agent_credentials("factory.blind_agent:FactoryBlindAgent", "ollama/qwen3.5")

    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:9b")
    assert detect_available_live_provider("auto") == "ollama"
    mode, _a1, m1, _a2, m2 = resolve_calibration_tiers(mode="auto")
    assert mode == "live_llm"
    assert m1 == "ollama/qwen3.5:9b"
    assert m2 == "ollama/qwen3.5:9b"
