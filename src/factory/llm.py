"""Step 3: Multi-provider LLM client (Gemini Interactions API, OpenAI, Anthropic, built-in) and telemetry."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from factory.config import LLMConfig, ProviderChoice

ModelT = TypeVar("ModelT", bound=BaseModel)

_FENCE_RE = re.compile(r"^\s*```(?:json|python|diff|markdown|md)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL)


def strip_code_fences(raw: str) -> str:
    """Unwrap markdown triple-backtick fences around JSON or code responses."""
    cleaned = raw.strip()
    match = _FENCE_RE.match(cleaned)
    if match:
        return match.group(1).strip()
    return cleaned


class TelemetryRecord(BaseModel):
    """Structured telemetry entry recorded for each synthesis or repair invocation."""

    timestamp: str
    stage: str
    task_id: str
    provider: str
    model: str
    status: str
    duration_ms: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    note: str | None = None


CustomResponder = Callable[[str, str, str], str]


class LLMClient:
    """Unified multi-provider client for specification synthesis, oracle generation, and repair."""

    def __init__(
        self,
        llm_config: LLMConfig,
        telemetry_path: Path,
        *,
        custom_responder: CustomResponder | None = None,
        dotenv_path: Path | None = None,
    ) -> None:
        load_dotenv(dotenv_path=dotenv_path, override=False)
        self.config = llm_config
        self.telemetry_path = telemetry_path
        self.custom_responder = custom_responder

    def is_live_provider(self) -> bool:
        """Return True when backed by a live LLM API or injected test responder."""
        provider, _ = self.resolve_provider()
        return provider != "builtin"

    def resolve_provider(self) -> tuple[str, str]:
        """Resolve active provider and model name based on config and environment keys."""
        if self.custom_responder is not None:
            return "custom", "custom-test-responder"

        choice: ProviderChoice = self.config.provider
        if choice == "auto":
            if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
                return "gemini", self.config.gemini_model
            if os.environ.get("OPENAI_API_KEY"):
                return "openai", self.config.openai_model
            if os.environ.get("ANTHROPIC_API_KEY"):
                return "anthropic", self.config.anthropic_model
            return "builtin", "deterministic-ast-synthesizer-v1"
        if choice == "gemini":
            return "gemini", self.config.gemini_model
        if choice == "openai":
            return "openai", self.config.openai_model
        if choice == "anthropic":
            return "anthropic", self.config.anthropic_model
        return "builtin", "deterministic-ast-synthesizer-v1"

    def record_telemetry(
        self,
        *,
        stage: str,
        task_id: str,
        provider: str,
        model: str,
        status: str,
        duration_ms: float,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        note: str | None = None,
    ) -> None:
        self.telemetry_path.parent.mkdir(parents=True, exist_ok=True)
        entry = TelemetryRecord(
            timestamp=datetime.now(UTC).isoformat(),
            stage=stage,
            task_id=task_id,
            provider=provider,
            model=model,
            status=status,
            duration_ms=round(duration_ms, 2),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            note=note,
        )
        with self.telemetry_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry.model_dump(mode="json")) + "\n")

    def generate_text(
        self,
        *,
        stage: str,
        task_id: str,
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> str | None:
        """Invoke configured LLM provider; returns None when running in deterministic builtin mode."""
        provider, model = self.resolve_provider()
        started = time.perf_counter()
        if provider == "builtin":
            self.record_telemetry(
                stage=stage,
                task_id=task_id,
                provider=provider,
                model=model,
                status="builtin_synthesized",
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )
            return None

        in_tokens: int | None = None
        out_tokens: int | None = None
        try:
            if provider == "custom" and self.custom_responder is not None:
                text = self.custom_responder(stage, system_instruction, prompt)
            elif provider == "gemini":
                text, in_tokens, out_tokens = self._call_gemini(
                    model=model,
                    system_instruction=system_instruction,
                    prompt=prompt,
                    json_mode=json_schema is not None,
                )
            elif provider == "openai":
                text, in_tokens, out_tokens = self._call_openai(
                    model=model,
                    system_instruction=system_instruction,
                    prompt=prompt,
                    json_mode=json_schema is not None,
                )
            elif provider == "anthropic":
                text, in_tokens, out_tokens = self._call_anthropic(
                    model=model,
                    system_instruction=system_instruction,
                    prompt=prompt,
                )
            else:
                text = None
        except Exception as exc:
            self.record_telemetry(
                stage=stage,
                task_id=task_id,
                provider=provider,
                model=model,
                status="error",
                duration_ms=(time.perf_counter() - started) * 1000.0,
                note=str(exc),
            )
            raise

        self.record_telemetry(
            stage=stage,
            task_id=task_id,
            provider=provider,
            model=model,
            status="ok",
            duration_ms=(time.perf_counter() - started) * 1000.0,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
        )
        return text

    def generate_json(
        self,
        *,
        stage: str,
        task_id: str,
        system_instruction: str,
        prompt: str,
        schema_model: type[ModelT],
        max_retries: int = 2,
    ) -> ModelT | None:
        """Generate and validate structured Pydantic output with bounded schema-error retries."""
        if not self.is_live_provider():
            self.generate_text(
                stage=stage,
                task_id=task_id,
                system_instruction=system_instruction,
                prompt=prompt,
            )
            return None

        schema_dict = schema_model.model_json_schema()
        schema_json = json.dumps(schema_dict, indent=2)
        augmented_prompt = (
            f"{prompt}\n\n"
            "Respond ONLY with a single valid JSON object conforming strictly to this JSON Schema "
            "(do not wrap in prose):\n"
            f"```json\n{schema_json}\n```"
        )

        last_err: Exception | None = None
        current_prompt = augmented_prompt
        for attempt in range(max_retries + 1):
            raw = self.generate_text(
                stage=stage if attempt == 0 else f"{stage}_json_retry_{attempt}",
                task_id=task_id,
                system_instruction=system_instruction,
                prompt=current_prompt,
                json_schema=schema_dict,
            )
            if raw is None:
                return None
            cleaned = strip_code_fences(raw)
            try:
                return schema_model.model_validate_json(cleaned)
            except (ValidationError, ValueError) as exc:
                last_err = exc
                current_prompt = (
                    f"{augmented_prompt}\n\n"
                    f"Previous response failed schema validation:\n{exc}\n"
                    "Return corrected JSON matching every required field and type."
                )

        raise RuntimeError(
            f"LLM output for stage={stage} task={task_id} failed {schema_model.__name__} "
            f"validation after {max_retries + 1} attempts: {last_err}"
        )

    def _call_gemini(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
        json_mode: bool = False,
    ) -> tuple[str, int | None, int | None]:
        from google import genai

        client = genai.Client()
        kwargs: dict[str, Any] = {
            "model": model,
            "input": prompt,
            "system_instruction": system_instruction,
            "store": False,
        }
        if json_mode:
            kwargs["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
            }
        interaction = client.interactions.create(**kwargs)
        if not interaction.output_text:
            raise RuntimeError("Gemini Interactions API returned empty output_text")
        usage = getattr(interaction, "usage", None)
        in_tok = getattr(usage, "input_tokens", None) if usage else None
        out_tok = getattr(usage, "output_tokens", None) if usage else None
        return interaction.output_text, in_tok, out_tok

    def _call_openai(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
        json_mode: bool = False,
    ) -> tuple[str, int | None, int | None]:
        api_key = os.environ["OPENAI_API_KEY"]
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        payload: dict[str, Any] = {
            "model": model,
            "temperature": self.config.temperature,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        resp = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=payload,
            timeout=self.config.timeout_sec,
        )
        resp.raise_for_status()
        body = resp.json()
        usage = body.get("usage") or {}
        return (
            body["choices"][0]["message"]["content"],
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
        )

    def _call_anthropic(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
    ) -> tuple[str, int | None, int | None]:
        api_key = os.environ["ANTHROPIC_API_KEY"]
        resp = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": model,
                "max_tokens": 8192,
                "temperature": self.config.temperature,
                "system": system_instruction,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=self.config.timeout_sec,
        )
        resp.raise_for_status()
        body = resp.json()
        blocks = body["content"]
        usage = body.get("usage") or {}
        return (
            "".join(b["text"] for b in blocks if b.get("type") == "text"),
            usage.get("input_tokens"),
            usage.get("output_tokens"),
        )
