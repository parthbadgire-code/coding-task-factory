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
from factory.cli import (
    _build_config,
    _cmd_generate,
    _cmd_plan,
    _load_existing_validations,
    build_parser,
)
from factory.config import FactoryConfig, LLMConfig
from factory.llm import (
    EmptyModelResponseError,
    LLMClient,
    _extract_json_object,
    _normalize_ollama_base_url,
    strip_code_fences,
    strip_thinking_blocks,
)
from factory.stage1_profiler import RepoProfile
from factory.stage2_planner import TaskBlueprint, UpstreamConflictError, plan_live_blueprints
from factory.stage6_redteam import _rel_or_abs, has_shortcut_profile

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
    parsed = _MiniModel.model_validate_json(_extract_json_object(raw))
    assert parsed == _MiniModel(slug="demo", count=3)

    # Trailing prose right after offset-0 JSON object must extract cleanly too
    trailing_only = '{"slug": "offset_zero", "count": 4}\nDone!'
    assert _MiniModel.model_validate_json(_extract_json_object(trailing_only)) == _MiniModel(
        slug="offset_zero", count=4
    )

    # Literal <think> tags inside JSON string payloads must be preserved
    embedded_literal = (
        '<think>preamble</think>\n{"slug": "has <think>literal</think>", "count": 1}'
    )
    assert (
        _MiniModel.model_validate_json(_extract_json_object(embedded_literal)).slug
        == "has <think>literal</think>"
    )

    spec_raw = "<think>drafting spec</think>\n```markdown\n# Spec Title\nBody\n```"
    assert strip_code_fences(spec_raw, search_fallback=False) == "# Spec Title\nBody"


def test_ollama_provider_resolution_retry_on_empty_and_https_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_provider_env(monkeypatch)
    monkeypatch.chdir(tmp_path)

    assert _normalize_ollama_base_url("localhost:11434") == "http://localhost:11434/v1"
    assert _normalize_ollama_base_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434/v1"
    assert _normalize_ollama_base_url("http://localhost:11434/v1/") == "http://localhost:11434/v1"

    # Explicit --provider ollama works with zero env vars
    ollama_client = LLMClient(
        LLMConfig(provider="ollama"),
        tmp_path / "artifacts" / "telemetry.jsonl",
    )
    assert ollama_client.resolve_provider() == ("ollama", "qwen3.5")
    assert ollama_client.is_live_provider() is True

    # Auto stays builtin even if OLLAMA_* env vars are set (prevents unexpected non-live takeover)
    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:9b")
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    monkeypatch.setenv("OLLAMA_TIMEOUT_SEC", "420")
    auto_client = LLMClient(
        LLMConfig(provider="auto"),
        tmp_path / "artifacts" / "telemetry.jsonl",
    )
    assert auto_client.resolve_provider() == ("builtin", "deterministic-ast-synthesizer-v1")
    assert ollama_client.resolve_provider() == ("ollama", "qwen3.5:9b")

    # Plaintext HTTP with explicit OLLAMA_API_KEY must fail for non-loopback hosts
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama.internal:11434/v1")
    monkeypatch.setenv("OLLAMA_API_KEY", "secret-token")
    with pytest.raises(ValueError, match="https://"):
        ollama_client.generate_text(
            stage="unit_http_guard",
            task_id="task_01",
            system_instruction="sys",
            prompt="hi",
        )

    # Loopback HTTP continues working, uses json_schema, and retries empty or schema-echo responses
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    calls = 0
    seen_payloads: list[dict] = []

    def fake_post(url: str, *, headers: dict, json: dict, timeout: float):
        nonlocal calls
        calls += 1
        seen_payloads.append(json)
        req = httpx.Request("POST", url)
        if calls == 1:
            content = ""
        elif calls == 2:
            content = '{"$defs": {}, "properties": {"slug": {"type": "string"}}, "type": "object"}'
        else:
            content = '<think>checking schema</think>\n{"slug": "local_ok", "count": 7}'
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            },
            request=req,
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    result = ollama_client.generate_json(
        stage="unit_ollama",
        task_id="task_01",
        system_instruction="Return JSON",
        prompt="Test",
        schema_model=_MiniModel,
    )
    assert result == _MiniModel(slug="local_ok", count=7)
    assert calls == 3
    assert seen_payloads[0]["reasoning_effort"] == "none"
    assert seen_payloads[0]["response_format"]["type"] == "json_schema"
    assert "JSON Schema definition instead of actual data" in seen_payloads[2]["messages"][1]["content"]

    # Non-thinking Ollama model rejecting reasoning_effort falls back cleanly on HTTP 400
    monkeypatch.setenv("OLLAMA_REASONING_EFFORT", "low")
    fallback_payloads: list[dict] = []

    def fallback_post(url: str, *, headers: dict, json: dict, timeout: float):
        fallback_payloads.append(dict(json))
        req = httpx.Request("POST", url)
        if "reasoning_effort" in json:
            return httpx.Response(400, text="reasoning_effort is not supported by this model", request=req)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}]},
            request=req,
        )

    monkeypatch.setattr(httpx, "post", fallback_post)
    assert (
        ollama_client.generate_text(
            stage="unit_reasoning_fallback",
            task_id="task_01",
            system_instruction="sys",
            prompt="hi",
        )
        == "ok"
    )
    assert fallback_payloads[0]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in fallback_payloads[1]
    monkeypatch.delenv("OLLAMA_REASONING_EFFORT", raising=False)

    # Direct generate_text still raises EmptyModelResponseError when empty
    calls = 0

    def always_empty(url: str, *, headers: dict, json: dict, timeout: float):
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "   "}}]},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", always_empty)
    with pytest.raises(EmptyModelResponseError, match="empty message content"):
        ollama_client.generate_text(
            stage="unit_empty_text",
            task_id="task_01",
            system_instruction="sys",
            prompt="hi",
        )


def test_plan_live_blueprints_distinct_subsystems_and_safe_replan(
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

    with pytest.raises(RuntimeError, match="Live generation .* requires a live LLM provider"):
        _cmd_generate(cfg, builtin_llm, "all", force_live=True)

    counter = 0

    def responder(_stage: str, _sys: str, _prompt: str) -> str:
        nonlocal counter
        counter += 1
        sub_file = "src/click/formatting.py" if counter == 1 else "src/click/exceptions.py"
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

    with pytest.raises(ValueError, match="distinct"):
        plan_live_blueprints(
            cfg,
            profile,
            repo_path,
            live_llm,
            count=2,
            subsystems=["click.formatting", "click.formatting"],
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

    # Failed live replan via _cmd_plan must preserve existing blueprints, tasks, and evidence
    stale_task = cfg.tasks_dir / "task_01_live_feature_1"
    stale_task.mkdir(parents=True)
    cfg.evidence_dir.mkdir(parents=True)
    (cfg.evidence_dir / "summary_report.json").write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "task_id": "task_01",
                        "task_dir": "live_tasks/task_01_live_feature_1",
                        "nop_reward": 0.0,
                        "oracle_reward": 1.0,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="requires a live LLM provider"):
        _cmd_plan(cfg, builtin_llm, live=True, num_tasks=1)
    assert len(list((tmp_path / "live_blueprints").glob("task_*.json"))) == 2
    assert stale_task.is_dir()
    assert (cfg.evidence_dir / "summary_report.json").is_file()

    # Reloading matching task from summary_report.json preserves its live paths
    reloaded = _load_existing_validations(cfg, [bps[0]])
    assert len(reloaded) == 1
    assert reloaded[0].task_dir == "live_tasks/task_01_live_feature_1"
    assert reloaded[0].nop.output_dir == (cfg.evidence_dir / "task_01" / "nop").resolve().as_posix()

    # Mismatched task_dir slug in stale summary_report.json must not load for replanned blueprint
    replanned_bp = TaskBlueprint(
        task_id="task_01",
        slug="brand_new_feature",
        subsystem="click.parser",
        target_files=["src/click/parser.py"],
        pattern="new_pat",
        complexity="medium",
        title="New Feature",
        summary="New feature",
    )
    assert _load_existing_validations(cfg, [replanned_bp]) == []

    # Successful live replan cleans stale tasks and stale evidence
    _cmd_plan(
        cfg,
        live_llm,
        live=True,
        num_tasks=1,
        subsystems=["click.formatting"],
    )
    assert not stale_task.exists()
    assert not (cfg.evidence_dir / "summary_report.json").exists()

    # Exhausting all public subsystems raises UpstreamConflictError instead of repeating
    all_used = [
        TaskBlueprint(
            task_id=f"used_{i}",
            slug=f"used_{i}",
            subsystem=m.module,
            target_files=[m.rel_path],
            pattern=f"p_{i}",
            complexity="low",
            title="Used",
            summary="Used",
        )
        for i, m in enumerate(profile.modules)
        if m.module != "click" and not m.module.startswith("click._")
    ]
    with pytest.raises(UpstreamConflictError, match="All public Click subsystems"):
        plan_live_blueprints(cfg, profile, repo_path, live_llm, count=len(all_used) + 1)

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

    # External path serialization fallback for shortcut audits
    ext_path = tmp_path / "outside" / "shortcut_audit" / "task_01"
    assert _rel_or_abs(ext_path, PROJECT_ROOT) == ext_path.resolve().as_posix()


def test_validate_live_task_refuses_builtin_repair_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import factory.stage5_verifier as sv
    from factory.stage1_profiler import BaselineTestInventory

    _clear_provider_env(monkeypatch)
    profile = RepoProfile.model_validate_json(
        (PROJECT_ROOT / "artifacts" / "repo_profile.json").read_text(encoding="utf-8")
    )
    baseline = BaselineTestInventory.model_validate_json(
        (PROJECT_ROOT / "artifacts" / "baseline_tests.json").read_text(encoding="utf-8")
    )
    cfg = FactoryConfig(
        project_root=PROJECT_ROOT,
        blueprints_dir_override=tmp_path / "bp",
        tasks_dir_override=tmp_path / "tasks",
        evidence_dir_override=tmp_path / "ev",
        llm=LLMConfig(provider="builtin"),
    )
    live_bp = TaskBlueprint(
        task_id="task_01",
        slug="custom_live_feature",
        subsystem="click.formatting",
        target_files=["src/click/formatting.py"],
        pattern="custom_pat",
        complexity="medium",
        title="Custom Live Feature",
        summary="Live feature sharing task_01 id.",
    )
    task_dir = cfg.tasks_dir / f"{live_bp.task_id}_{live_bp.slug}"
    (task_dir / "solution").mkdir(parents=True)
    (task_dir / "solution" / "fix.patch").write_text("--- a\n+++ b\n", encoding="utf-8")

    monkeypatch.setattr(sv, "ensure_docker_running", lambda: None)

    def fake_harbor(*, agent: str, **_kwargs):
        reward = 0.0 if agent == "nop" else 0.25
        return (
            {},
            [reward],
            {
                "anti_tamper_passed": True,
                "regression_passed": True,
                "feature_passed": 1,
                "feature_total": 4,
            },
        )

    monkeypatch.setattr(sv, "run_harbor_trial", fake_harbor)
    builtin_llm = LLMClient(LLMConfig(provider="builtin"), tmp_path / "t.jsonl")
    with pytest.raises(RuntimeError, match="no live LLM provider is configured"):
        sv.validate_task_with_harbor(
            bp=live_bp,
            task_dir=task_dir,
            config=cfg,
            repo_path=cfg.cache_repo_dir,
            profile=profile,
            baseline=baseline,
            llm=builtin_llm,
        )


def test_ollama_blind_agent_and_calibration_zero_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_provider_env(monkeypatch)
    assert parse_provider_and_model("ollama/qwen3.5:9b") == ("ollama", "qwen3.5:9b")
    assert detect_available_live_provider("ollama") == "ollama"
    assert detect_available_live_provider("auto") is None

    verify_agent_credentials("factory.blind_agent:FactoryBlindAgent", "ollama/qwen3.5")

    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:9b")
    # auto still stays None without cloud keys; explicit ollama picks OLLAMA_MODEL
    assert detect_available_live_provider("auto") is None
    mode, _a1, m1, _a2, m2 = resolve_calibration_tiers(mode="live", provider="ollama")
    assert mode == "live_llm"
    assert m1 == "ollama/qwen3.5:9b"
    assert m2 == "ollama/qwen3.5:9b"


def test_validate_live_proposal_identifiers_and_track_a_spec_retry(tmp_path: Path) -> None:
    from factory.stage2_planner import _validate_live_proposal
    from factory.stage3_synthesizer import _synthesize_live_spec

    cfg = FactoryConfig(project_root=PROJECT_ROOT)
    profile = RepoProfile.model_validate_json(
        (PROJECT_ROOT / "artifacts" / "repo_profile.json").read_text(encoding="utf-8")
    )

    bad_bp = TaskBlueprint(
        task_id="task_01",
        slug="fmt_width",
        subsystem="click.formatting",
        target_files=["src/click/formatting.py"],
        pattern="kwarg",
        complexity="medium",
        title="Formatting Width",
        summary="Add option_width.",
        new_symbols=["option_width"],
        new_methods_or_kwargs=["HelpFormatter.__init__ (kwarg: option_width)"],
        behavioral_requirements=["Preserve defaults."],
        regression_test_files=["tests/test_imports.py"],
    )
    issues = _validate_live_proposal(bad_bp, cfg.cache_repo_dir, [])
    assert any("Invalid identifier" in issue for issue in issues)

    good_bp = bad_bp.model_copy(
        update={
            "new_methods_or_kwargs": ["option_width"],
            "expected_exceptions": ["ValueError"],
        }
    )
    assert _validate_live_proposal(good_bp, cfg.cache_repo_dir, []) == []

    spec_calls = 0

    def spec_responder(_stage: str, _sys: str, prompt: str) -> str:
        nonlocal spec_calls
        spec_calls += 1
        if spec_calls == 1:
            return "## 1. Context & Motivation\nMentions option_width only.\n"
        assert "ValueError" in prompt
        return "## 1. Context & Motivation\noption_width raises ValueError if < 0.\n"

    llm = LLMClient(
        LLMConfig(provider="ollama"),
        tmp_path / "t_spec.jsonl",
        custom_responder=spec_responder,
    )
    spec = _synthesize_live_spec(good_bp, cfg, profile, llm)
    assert spec_calls == 2
    assert "option_width" in spec and "ValueError" in spec

    from factory.stage3_synthesizer import _replace_with_indent_fallback

    src = "class Foo:\n    def bar(self):\n        return 1\n"
    # Dedented target & dedented replacement preserve class-method indentation
    patched = _replace_with_indent_fallback(
        src,
        "def bar(self):\n    return 1",
        "def bar(self, x=2):\n    return x",
    )
    assert patched == "class Foo:\n    def bar(self, x=2):\n        return x\n"

    # Dedented target with already-indented replacement must not double-indent
    already_indented = _replace_with_indent_fallback(
        src,
        "def bar(self):\n    return 1",
        "    def bar(self, x=3):\n        return x",
    )
    assert already_indented == "class Foo:\n    def bar(self, x=3):\n        return x\n"

    from factory.stage3_synthesizer import _check_local_spec_contract

    contract_issues = _check_local_spec_contract(
        "Use `option_width` via public APIs.",
        "",
        "from click.globals import _global_color_themes\n"
        "def test_private_leak():\n"
        "    assert _global_color_themes is not None\n",
        good_bp,
        profile,
    )
    assert any("must not import private symbol" in issue for issue in contract_issues)
