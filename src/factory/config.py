"""Central configuration models for the Coding Task Factory."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

DEFAULT_REPO_URL = "https://github.com/pallets/click.git"
DEFAULT_REPO_NAME = "pallets/click"
DEFAULT_REPO_LICENSE = "BSD-3-Clause"
DEFAULT_RELEASE_TAG = "8.5.1"
DEFAULT_BASE_COMMIT = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"

DEFAULT_DOCKER_BASE_IMAGE = (
    "python:3.11.11-slim@sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5"
)
DEFAULT_PYTEST_VERSION = "9.2.0"
DEFAULT_FLIT_CORE_VERSION = "3.12.0"

ProviderChoice = Literal["auto", "gemini", "groq", "openai", "anthropic", "ollama", "builtin"]


class LLMConfig(BaseModel):
    """Configuration for LLM-backed synthesis and repair stages."""

    provider: ProviderChoice = "auto"
    gemini_model: str = "gemini-4-hydrogen"
    groq_model: str = "openai/gpt-oss-120b"
    openai_model: str = "gpt-4.1"
    anthropic_model: str = "claude-sonnet-4-20250514"
    ollama_model: str = "qwen3.5"
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_timeout_sec: float = 600.0
    ollama_reasoning_effort: str | None = "none"
    model_override: str | None = None
    gemini_thinking_level: str | None = None
    temperature: float = 0.2
    timeout_sec: float = 120.0


class FactoryConfig(BaseModel):
    """Top-level configuration for all 6 pipeline stages."""

    project_root: Path = Field(default_factory=lambda: Path.cwd())
    repo_url: str = DEFAULT_REPO_URL
    repo_name: str = DEFAULT_REPO_NAME
    repo_license: str = DEFAULT_REPO_LICENSE
    release_tag: str = DEFAULT_RELEASE_TAG
    base_commit: str = DEFAULT_BASE_COMMIT
    docker_base_image: str = DEFAULT_DOCKER_BASE_IMAGE
    pytest_version: str = DEFAULT_PYTEST_VERSION
    flit_core_version: str = DEFAULT_FLIT_CORE_VERSION
    max_repair_retries: int = 3
    harbor_bin: str | None = None
    blueprints_dir_override: Path | None = None
    tasks_dir_override: Path | None = None
    evidence_dir_override: Path | None = None
    llm: LLMConfig = Field(default_factory=LLMConfig)

    @field_validator("base_commit")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        clean = value.strip().lower()
        if len(clean) != 40 or any(ch not in "0123456789abcdef" for ch in clean):
            raise ValueError(f"base_commit must be a 40-char hex SHA, got {value!r}")
        return clean

    @property
    def cache_repo_dir(self) -> Path:
        return self.project_root / ".cache" / "repos" / "click"

    @property
    def artifacts_dir(self) -> Path:
        return self.project_root / "artifacts"

    @property
    def blueprints_dir(self) -> Path:
        if self.blueprints_dir_override is not None:
            return self.blueprints_dir_override
        return self.artifacts_dir / "blueprints"

    @property
    def tasks_dir(self) -> Path:
        if self.tasks_dir_override is not None:
            return self.tasks_dir_override
        return self.project_root / "tasks"

    @property
    def templates_dir(self) -> Path:
        return self.project_root / "templates"

    @property
    def evidence_dir(self) -> Path:
        if self.evidence_dir_override is not None:
            return self.evidence_dir_override
        return self.project_root / "validation_evidence"

    @property
    def telemetry_path(self) -> Path:
        return self.artifacts_dir / "telemetry.jsonl"

    def resolve_harbor_bin(self) -> str:
        if self.harbor_bin:
            return self.harbor_bin
        candidates = [
            self.project_root / ".venv" / "bin" / "harbor",
            self.project_root / ".venv" / "Scripts" / "harbor.exe",
            self.project_root / ".venv" / "Scripts" / "harbor",
            Path(sys.executable).parent / "harbor",
            Path(sys.executable).parent / "harbor.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return "harbor"
