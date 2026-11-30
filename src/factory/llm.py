"""Step 3: Multi-provider LLM client (Gemini Interactions API, OpenAI, Anthropic, built-in) and telemetry."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from factory.config import LLMConfig, ProviderChoice


class TelemetryRecord(BaseModel):
    """Structured telemetry entry recorded for each synthesis or repair invocation."""

    timestamp: str
    stage: str
    task_id: str
    provider: str
    model: str
    status: str
    duration_ms: float
    note: str | None = None


class LLMClient:
    """Unified multi-provider client for specification synthesis, oracle generation, and repair."""

    def __init__(self, llm_config: LLMConfig, telemetry_path: Path) -> None:
        self.config = llm_config
        self.telemetry_path = telemetry_path

    def resolve_provider(self) -> tuple[str, str]:
        """Resolve active provider and model name based on config and environment keys."""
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

        try:
            if provider == "gemini":
                text = self._call_gemini(
                    model=model,
                    system_instruction=system_instruction,
                    prompt=prompt,
                    json_schema=json_schema,
                )
            elif provider == "openai":
                text = self._call_openai(
                    model=model,
                    system_instruction=system_instruction,
                    prompt=prompt,
                )
            elif provider == "anthropic":
                text = self._call_anthropic(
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
        )
        return text

    def _call_gemini(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> str:
        from google import genai

        client = genai.Client()
        kwargs: dict[str, Any] = {
            "model": model,
            "input": prompt,
            "system_instruction": system_instruction,
            "store": False,
        }
        if json_schema is not None:
            kwargs["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
                "schema": json_schema,
            }
        interaction = client.interactions.create(**kwargs)
        if not interaction.output_text:
            raise RuntimeError("Gemini Interactions API returned empty output_text")
        return interaction.output_text

    def _call_openai(self, *, model: str, system_instruction: str, prompt: str) -> str:
        api_key = os.environ["OPENAI_API_KEY"]
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        resp = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "temperature": self.config.temperature,
                "messages": [
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=self.config.timeout_sec,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]

    def _call_anthropic(self, *, model: str, system_instruction: str, prompt: str) -> str:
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
        blocks = resp.json()["content"]
        return "".join(b["text"] for b in blocks if b.get("type") == "text")
