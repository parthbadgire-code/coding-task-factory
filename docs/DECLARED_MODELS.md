# Declared Models & Tooling Inventory

All models, SDKs, frameworks, and developer tools used to build, run, and validate this repository are explicitly declared below.

## 1. Runtime Pipeline Models (`src/factory/llm.py`)

| Role | Provider | Model / Identifier | SDK / Transport | Notes |
|---|---|---|---|---|
| Primary LLM synthesis & repair | Google Gemini | `gemini-4-hydrogen` (configurable: `gemini-4-argon`, `gemini-4-carbon`) | `google-genai >= 3.5.0` (`client.interactions.create`) | Active when `GEMINI_API_KEY` or `GOOGLE_API_KEY` is set (`--provider auto` or `--provider gemini`). |
| Optional OpenAI-compatible synthesis | OpenAI | `gpt-4.1` (configurable) | `httpx` (`POST /chat/completions`) | Active when `OPENAI_API_KEY` is set (`--provider openai` or `--provider auto`). |
| Optional Anthropic synthesis | Anthropic | `claude-sonnet-4-20250514` (configurable) | `httpx` (`POST /v1/messages`) | Active when `ANTHROPIC_API_KEY` is set (`--provider anthropic` or `--provider auto`). |
| Offline / reproducible synthesis | Built-in | `deterministic-ast-synthesizer-v1` | Local Python AST + `git worktree` | Default when no external API key is present (`--provider builtin` or `--provider auto`), enabling 100% reproducible fresh-clone builds. |

Every synthesis and repair invocation is logged to `artifacts/telemetry.jsonl`.

## 2. Authoring & Verification Agent Tools

- **Coding & Execution Assistant**: Antigravity IDE agent running **Gemini 4 Carbon (High)** for planning, implementation, Harbor verification, and audit orchestration.
- **Evaluation Harness**: Harbor Framework `0.25.0` (`harbor==0.25.*`), Docker Desktop `29.1.3` (`python:3.11.11-slim` task runtime containers).
- **Language & Quality Tooling**: Python `3.13.7` (host orchestrator), `pytest 9.2.0`, `ruff 0.17.6`, `pydantic 2.14.4`, `jinja2 3.1.6`, `rich 15.0.0`, `uv`.
- **Target Starter Repository**: `pallets/click` pinned to release tag `8.5.1` (commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`, `BSD-3-Clause` license).
