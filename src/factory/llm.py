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
from urllib.parse import urlparse

import httpx
from dotenv import dotenv_values
from pydantic import BaseModel, ValidationError

from factory.config import LLMConfig, ProviderChoice

ModelT = TypeVar("ModelT", bound=BaseModel)

_THINK_BLOCK_RE = re.compile(r"^\s*(?:<think>.*?</think>\s*)+", re.DOTALL | re.IGNORECASE)
_FENCE_EXACT_RE = re.compile(
    r"^\s*```(?:json|python|diff|markdown|md)?\s*[\r\n]?(.*?)\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)
_FENCE_SEARCH_RE = re.compile(
    r"```(?:json|python|diff|markdown|md)?\s*[\r\n]?(.*?)\s*```",
    re.DOTALL | re.IGNORECASE,
)


class EmptyModelResponseError(ValueError):
    """Raised when a live LLM endpoint returns empty message content."""


def strip_thinking_blocks(raw: str) -> str:
    """Remove leading `<think>...</think>` reasoning preambles emitted by reasoning models."""
    return _THINK_BLOCK_RE.sub("", raw).strip()


def strip_code_fences(raw: str, *, search_fallback: bool = True) -> str:
    """Strip leading thinking blocks and unwrap markdown triple-backtick fences."""
    cleaned = strip_thinking_blocks(raw)
    match = _FENCE_EXACT_RE.match(cleaned)
    if match:
        return match.group(1).strip()
    if search_fallback:
        search = _FENCE_SEARCH_RE.search(cleaned)
        if search:
            return search.group(1).strip()
    return cleaned


def _extract_json_object(raw: str) -> str:
    """Extract a JSON object from fenced or prose-wrapped model output."""
    cleaned = strip_code_fences(raw)
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch != "{":
            continue
        try:
            _, end_idx = decoder.raw_decode(cleaned, idx)
            return cleaned[idx:end_idx]
        except json.JSONDecodeError:
            continue
    return cleaned


def _normalize_ollama_base_url(raw_url: str) -> str:
    """Normalize an Ollama host or OpenAI-compat URL to end with `/v1`."""
    url = raw_url.strip().rstrip("/")
    if not url:
        return "http://localhost:11434/v1"
    if "://" not in url:
        url = f"http://{url}"
    if not url.endswith("/v1"):
        url = f"{url}/v1"
    return url


def _inline_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Resolve local $defs/$ref pointers so Gemini response_format accepts nested models."""
    defs = schema.get("$defs", {})

    def _resolve(node: Any, seen_refs: frozenset[str]) -> Any:
        if isinstance(node, list):
            return [_resolve(item, seen_refs) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            def_name = ref.removeprefix("#/$defs/")
            if def_name in defs and def_name not in seen_refs:
                target = dict(defs[def_name])
                merged = {k: v for k, v in node.items() if k != "$ref"}
                resolved_target = _resolve(target, seen_refs | {def_name})
                if isinstance(resolved_target, dict):
                    return {**resolved_target, **merged}
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k == "$defs":
                continue
            out[k] = _resolve(v, seen_refs)
        return out

    resolved = _resolve(schema, frozenset())
    assert isinstance(resolved, dict)
    return resolved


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
_TRANSIENT_RETRY_DELAYS: tuple[float, ...] = (2.0, 6.0)


def load_project_env(
    project_root: Path | None = None,
    *,
    dotenv_path: Path | None = None,
) -> None:
    """Populate os.environ from project .env/.env.local files without overriding non-empty keys."""
    candidates: list[Path] = []
    if dotenv_path is not None:
        candidates.append(dotenv_path)
    else:
        search_roots: list[Path] = [Path.cwd()]
        if project_root is not None:
            search_roots.extend([project_root, project_root.parent])
        seen_roots: set[Path] = set()
        for root in search_roots:
            resolved = root.resolve()
            if resolved in seen_roots:
                continue
            seen_roots.add(resolved)
            candidates.append(resolved / ".env.local")
            candidates.append(resolved / ".env")

    for env_file in candidates:
        if not env_file.is_file():
            continue
        for key, value in dotenv_values(env_file).items():
            if not key or not value:
                continue
            if not os.environ.get(key):
                os.environ[key] = value


def _parse_tpm_limit_overflow(text: str) -> tuple[int, int] | None:
    match = re.search(r"Limit\s+(\d+),\s*Requested\s+(\d+)", text, re.IGNORECASE)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _parse_retry_after_seconds(exc: Exception) -> float | None:
    text = (
        f"{exc}\n{exc.response.text}"
        if isinstance(exc, httpx.HTTPStatusError)
        else str(exc)
    )
    if isinstance(exc, httpx.HTTPStatusError):
        header_val = exc.response.headers.get("retry-after")
        if header_val:
            try:
                return min(70.0, max(1.0, float(header_val)))
            except ValueError:
                pass
    match = re.search(
        r"try again in\s+(?:(\d+)m)?([\d.]+)(ms|s)\b",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    minutes = float(match.group(1) or 0.0)
    val = float(match.group(2))
    unit = match.group(3).lower()
    secs = minutes * 60.0 + (val / 1000.0 if unit == "ms" else val)
    return min(70.0, max(1.0, secs + 0.5))


def _is_transient_api_error(exc: Exception) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        body_lower = exc.response.text.lower()
        overflow = _parse_tpm_limit_overflow(exc.response.text)
        if overflow is not None and overflow[1] > overflow[0]:
            return False
        if code == 413 and overflow is None:
            return False
        if "request too large" in body_lower and overflow is None:
            return False
        if code == 413 and overflow is not None and overflow[1] <= overflow[0]:
            return True
        return code in {408, 429, 500, 502, 503, 504}
    msg = str(exc).lower()
    overflow = _parse_tpm_limit_overflow(str(exc))
    if overflow is not None and overflow[1] > overflow[0]:
        return False
    if "request too large" in msg or "payload too large" in msg:
        return False
    return any(
        needle in msg
        for needle in (
            "service_unavailable",
            "high demand",
            "try again later",
            "server disconnected",
            "connection reset",
            "timed out",
            "503",
            "502",
            "504",
        )
    )


_MAX_RATELIMIT_RETRIES = 5


def _run_with_transient_retries(call_fn: Callable[[], tuple[str, int | None, int | None]]) -> tuple[str, int | None, int | None]:
    last_exc: Exception | None = None
    transient_failures = 0
    ratelimit_retries = 0
    while True:
        try:
            return call_fn()
        except Exception as exc:
            last_exc = exc
            if not _is_transient_api_error(exc):
                raise
            retry_after = _parse_retry_after_seconds(exc)
            if retry_after is not None:
                if ratelimit_retries >= _MAX_RATELIMIT_RETRIES:
                    raise
                ratelimit_retries += 1
                delay = retry_after
                print(
                    f"[LLM] Rate limit reached; waiting {delay:.1f}s for TPM window "
                    f"(retry {ratelimit_retries}/{_MAX_RATELIMIT_RETRIES})...",
                    flush=True,
                )
            else:
                if transient_failures >= len(_TRANSIENT_RETRY_DELAYS):
                    raise
                delay = _TRANSIENT_RETRY_DELAYS[transient_failures]
                transient_failures += 1
            if delay > 0:
                time.sleep(delay)
    assert last_exc is not None
    raise last_exc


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
        inferred_root = (
            telemetry_path.parent.parent
            if telemetry_path.parent.name == "artifacts"
            else telemetry_path.parent
        )
        load_project_env(inferred_root, dotenv_path=dotenv_path)
        self.config = llm_config
        self.telemetry_path = telemetry_path
        self.custom_responder = custom_responder

    def is_live_provider(self) -> bool:
        """Return True when backed by a live LLM API or injected test responder."""
        provider, _ = self.resolve_provider()
        return provider != "builtin"

    def _effective_model(self, env_var: str, default_model: str) -> str:
        if self.config.model_override and self.config.model_override.strip():
            return self.config.model_override.strip()
        env_model = os.environ.get(env_var)
        if env_model and env_model.strip():
            return env_model.strip()
        return default_model

    def _effective_timeout(self, env_var: str, default_timeout: float) -> float:
        for var in (env_var, "LLM_TIMEOUT_SEC"):
            raw = os.environ.get(var)
            if raw and raw.strip():
                try:
                    val = float(raw.strip())
                    if val > 0:
                        return val
                except ValueError:
                    pass
        return default_timeout

    def resolve_provider(self) -> tuple[str, str]:
        """Resolve active provider and model name based on config and environment keys."""
        if self.custom_responder is not None:
            return "custom", "custom-test-responder"

        choice: ProviderChoice = self.config.provider
        if choice == "auto":
            if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
                return "gemini", self._effective_model("GEMINI_MODEL", self.config.gemini_model)
            if os.environ.get("OPENAI_API_KEY"):
                return "openai", self._effective_model("OPENAI_MODEL", self.config.openai_model)
            if os.environ.get("GROQ_API_KEY"):
                return "groq", self._effective_model("GROQ_MODEL", self.config.groq_model)
            if os.environ.get("ANTHROPIC_API_KEY"):
                return "anthropic", self._effective_model(
                    "ANTHROPIC_MODEL", self.config.anthropic_model
                )
            return "builtin", "deterministic-ast-synthesizer-v1"
        if choice == "gemini":
            return "gemini", self._effective_model("GEMINI_MODEL", self.config.gemini_model)
        if choice == "groq":
            return "groq", self._effective_model("GROQ_MODEL", self.config.groq_model)
        if choice == "openai":
            return "openai", self._effective_model("OPENAI_MODEL", self.config.openai_model)
        if choice == "anthropic":
            return "anthropic", self._effective_model(
                "ANTHROPIC_MODEL", self.config.anthropic_model
            )
        if choice == "ollama":
            return "ollama", self._effective_model("OLLAMA_MODEL", self.config.ollama_model)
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
        with self.telemetry_path.open("a", encoding="utf-8", newline="\n") as fh:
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
                    json_schema=json_schema,
                )
            elif provider == "groq":
                text, in_tokens, out_tokens = self._call_groq(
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
            elif provider == "ollama":
                text, in_tokens, out_tokens = self._call_ollama(
                    model=model,
                    system_instruction=system_instruction,
                    prompt=prompt,
                    json_mode=json_schema is not None,
                    json_schema=json_schema,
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

        schema_dict = _inline_json_schema(schema_model.model_json_schema())
        schema_json = json.dumps(schema_dict, separators=(",", ":"))
        top_fields = list(schema_dict.get("properties", {}).keys())
        augmented_prompt = (
            f"{prompt}\n\n"
            f"Respond ONLY with one valid JSON data object with top-level keys {top_fields}. "
            "Do NOT return the JSON Schema definition itself (`$defs`, `properties`, `type: object`).\n"
            f"Schema:\n```json\n{schema_json}\n```"
        )

        last_err: Exception | None = None
        current_prompt = augmented_prompt
        for attempt in range(max_retries + 1):
            try:
                raw = self.generate_text(
                    stage=stage if attempt == 0 else f"{stage}_json_retry_{attempt}",
                    task_id=task_id,
                    system_instruction=system_instruction,
                    prompt=current_prompt,
                    json_schema=schema_dict,
                )
            except EmptyModelResponseError as exc:
                last_err = exc
                current_prompt = (
                    f"{augmented_prompt}\n\n"
                    f"Previous response was empty ({exc}).\n"
                    "Return a non-empty valid JSON object matching every required field and type."
                )
                continue
            if raw is None:
                return None
            cleaned = _extract_json_object(raw)
            try:
                return schema_model.model_validate_json(cleaned)
            except (ValidationError, ValueError) as exc:
                last_err = exc
                schema_echo_hint = ""
                try:
                    raw_obj = json.loads(cleaned)
                    if isinstance(raw_obj, dict) and (
                        "$defs" in raw_obj or "properties" in raw_obj
                    ):
                        schema_echo_hint = (
                            f"You echoed a JSON Schema definition instead of actual data! "
                            f"Populate the actual values directly under keys {top_fields}.\n"
                        )
                except Exception:
                    pass
                current_prompt = (
                    f"{augmented_prompt}\n\n"
                    f"{schema_echo_hint}"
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
        json_schema: dict[str, Any] | None = None,
    ) -> tuple[str, int | None, int | None]:
        from google import genai
        from google.genai import types

        if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
            raise RuntimeError("GEMINI_API_KEY or GOOGLE_API_KEY must be set for Gemini provider.")

        timeout_ms = max(1000, int(self.config.timeout_sec * 1000))
        client = genai.Client(http_options=types.HttpOptions(timeout=timeout_ms))

        gen_cfg: dict[str, Any] = {"temperature": self.config.temperature}
        thinking = self.config.gemini_thinking_level or os.environ.get("GEMINI_THINKING_LEVEL")
        if thinking and thinking.strip():
            gen_cfg["thinking_level"] = thinking.strip().lower()
        elif model.startswith("gemini-4"):
            gen_cfg["thinking_level"] = "low"

        kwargs: dict[str, Any] = {
            "model": model,
            "input": prompt,
            "system_instruction": system_instruction,
            "generation_config": gen_cfg,
            "store": False,
        }
        if json_schema is not None:
            kwargs["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
                "schema": _inline_json_schema(json_schema),
            }

        def _invoke_once() -> tuple[str, int | None, int | None]:
            req_kwargs = {
                **kwargs,
                "generation_config": dict(gen_cfg),
            }
            if json_schema is not None:
                req_kwargs["response_format"] = dict(kwargs["response_format"])
            try:
                interaction = client.interactions.create(**req_kwargs)
            except Exception as exc:
                err_l = str(exc).lower()
                if "thinking" in err_l and "thinking_level" in req_kwargs["generation_config"]:
                    req_kwargs["generation_config"].pop("thinking_level", None)
                    interaction = client.interactions.create(**req_kwargs)
                elif json_schema is not None and (
                    "schema" in err_l or "invalid_argument" in err_l
                ):
                    req_kwargs["response_format"] = {
                        "type": "text",
                        "mime_type": "application/json",
                    }
                    interaction = client.interactions.create(**req_kwargs)
                else:
                    raise
            if not interaction.output_text:
                raise EmptyModelResponseError("Gemini Interactions API returned empty output_text")
            usage = getattr(interaction, "usage", None)
            in_tok = (
                getattr(usage, "total_input_tokens", None)
                if usage is not None
                else None
            )
            if in_tok is None and usage is not None:
                in_tok = getattr(usage, "input_tokens", None)
            out_tok = (
                getattr(usage, "total_output_tokens", None)
                if usage is not None
                else None
            )
            if out_tok is None and usage is not None:
                out_tok = getattr(usage, "output_tokens", None)
            return interaction.output_text, in_tok, out_tok

        return _run_with_transient_retries(_invoke_once)

    def _call_openai_compat(
        self,
        *,
        provider_label: str,
        base_url: str,
        api_key: str,
        model: str,
        system_instruction: str,
        prompt: str,
        json_mode: bool = False,
        json_schema: dict[str, Any] | None = None,
        timeout_sec: float | None = None,
    ) -> tuple[str, int | None, int | None]:
        req_timeout = (
            timeout_sec
            if timeout_sec is not None
            else self._effective_timeout("LLM_TIMEOUT_SEC", self.config.timeout_sec)
        )

        def _invoke_once() -> tuple[str, int | None, int | None]:
            payload: dict[str, Any] = {
                "model": model,
                "temperature": self.config.temperature,
                "messages": [
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": prompt},
                ],
            }
            if provider_label == "Ollama":
                reasoning_effort = (
                    os.environ.get("OLLAMA_REASONING_EFFORT")
                    or self.config.ollama_reasoning_effort
                    or ""
                ).strip().lower()
                if reasoning_effort and reasoning_effort not in {"default", "auto"}:
                    payload["reasoning_effort"] = reasoning_effort
            if json_schema is not None and provider_label == "Ollama":
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": str(json_schema.get("title") or "response"),
                        "schema": _inline_json_schema(json_schema),
                        "strict": True,
                    },
                }
            elif json_mode:
                payload["response_format"] = {"type": "json_object"}
            resp = httpx.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
                timeout=req_timeout,
            )
            if (
                resp.status_code == 400
                and "reasoning_effort" in payload
                and ("reasoning" in resp.text.lower() or "think" in resp.text.lower())
            ):
                payload.pop("reasoning_effort", None)
                resp = httpx.post(
                    f"{base_url.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                    timeout=req_timeout,
                )
            if (
                resp.status_code == 400
                and "response_format" in payload
                and ("response_format" in resp.text.lower() or "json" in resp.text.lower() or "schema" in resp.text.lower())
            ):
                if payload["response_format"].get("type") == "json_schema" and json_mode:
                    payload["response_format"] = {"type": "json_object"}
                    resp = httpx.post(
                        f"{base_url.rstrip('/')}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json=payload,
                        timeout=req_timeout,
                    )
                if (
                    resp.status_code == 400
                    and "response_format" in payload
                    and ("response_format" in resp.text.lower() or "json" in resp.text.lower())
                ):
                    payload.pop("response_format", None)
                    resp = httpx.post(
                        f"{base_url.rstrip('/')}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json=payload,
                        timeout=req_timeout,
                    )
            resp.raise_for_status()
            body = resp.json()
            msg = body["choices"][0]["message"]
            content = msg.get("content") or ""
            if not content.strip():
                raise EmptyModelResponseError(
                    f"{provider_label} ({model}) returned empty message content."
                )
            usage = body.get("usage") or {}
            return (
                content,
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
            )

        try:
            return _run_with_transient_retries(_invoke_once)
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"{provider_label} API HTTP {exc.response.status_code} ({model}): "
                f"{exc.response.text[:600]}"
            ) from exc
        except httpx.ConnectError as exc:
            raise RuntimeError(
                f"Failed to connect to {provider_label} at {base_url} ({model}): {exc}"
            ) from exc

    def _call_ollama(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
        json_mode: bool = False,
        json_schema: dict[str, Any] | None = None,
    ) -> tuple[str, int | None, int | None]:
        raw_base = (
            os.environ.get("OLLAMA_BASE_URL")
            or os.environ.get("OLLAMA_HOST")
            or self.config.ollama_base_url
        )
        base_url = _normalize_ollama_base_url(raw_base)
        parsed = urlparse(base_url)
        explicit_api_key = (os.environ.get("OLLAMA_API_KEY") or "").strip()
        is_loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if explicit_api_key and parsed.scheme == "http" and not is_loopback:
            raise ValueError(
                f"Refusing to send OLLAMA_API_KEY over cleartext HTTP to non-loopback host "
                f"{parsed.hostname!r}; configure https:// in OLLAMA_BASE_URL."
            )
        api_key = explicit_api_key or "ollama"
        timeout_sec = self._effective_timeout(
            "OLLAMA_TIMEOUT_SEC", self.config.ollama_timeout_sec
        )
        return self._call_openai_compat(
            provider_label="Ollama",
            base_url=base_url,
            api_key=api_key,
            model=model,
            system_instruction=system_instruction,
            prompt=prompt,
            json_mode=json_mode,
            json_schema=json_schema,
            timeout_sec=timeout_sec,
        )

    def _call_openai(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
        json_mode: bool = False,
    ) -> tuple[str, int | None, int | None]:
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY must be set for OpenAI provider.")
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        return self._call_openai_compat(
            provider_label="OpenAI",
            base_url=base_url,
            api_key=api_key,
            model=model,
            system_instruction=system_instruction,
            prompt=prompt,
            json_mode=json_mode,
        )

    def _call_groq(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
        json_mode: bool = False,
    ) -> tuple[str, int | None, int | None]:
        api_key = os.environ.get("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError("GROQ_API_KEY must be set for Groq provider.")
        base_url = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
        return self._call_openai_compat(
            provider_label="Groq",
            base_url=base_url,
            api_key=api_key,
            model=model,
            system_instruction=system_instruction,
            prompt=prompt,
            json_mode=json_mode,
        )

    def _call_anthropic(
        self,
        *,
        model: str,
        system_instruction: str,
        prompt: str,
    ) -> tuple[str, int | None, int | None]:
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY must be set for Anthropic provider.")

        def _invoke_once() -> tuple[str, int | None, int | None]:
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

        try:
            return _run_with_transient_retries(_invoke_once)
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"Anthropic API HTTP {exc.response.status_code} ({model}): "
                f"{exc.response.text[:600]}"
            ) from exc
