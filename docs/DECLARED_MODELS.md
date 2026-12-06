# Declared Models & Tooling Inventory

All models, SDKs, frameworks, and developer tools used to build, run, and validate this repository are explicitly declared below.

## 1. Runtime Pipeline & Calibration Models (`src/factory/llm.py`, `src/factory/blind_agent.py`)

| Role | Provider | Model / Identifier | SDK / Transport | Notes |
|---|---|---|---|---|
| Primary LLM synthesis, repair & Tier 2 blind calibration | Google Gemini | `gemini-4-hydrogen` (configurable: `gemini-4-argon`, `gemini-4-carbon`) | `google-genai >= 3.5.0` (`client.interactions.create`) | Active when `GEMINI_API_KEY` or `GOOGLE_API_KEY` is set (`--provider auto` or `--provider gemini`). |
| Tier 1 fast blind-agent calibration | Google Gemini | `gemini-3.5-flash-lite` | `google-genai >= 3.5.0` / `FactoryBlindAgent` | Default Tier 1 fast model under `--provider gemini`. |
| Optional Groq synthesis & 2-tier blind calibration | Groq | `openai/gpt-oss-120b` (Tier 2 / synthesis), `llama-3.1-8b-instant` (Tier 1) | `httpx` (`POST /openai/v1/chat/completions`) | Active when `GROQ_API_KEY` is set (`--provider groq` or `--provider auto`), with automatic TPM window retry handling. |
| Optional OpenAI synthesis & 2-tier blind calibration | OpenAI | `gpt-4.1` (Tier 2 / synthesis), `gpt-4.1-mini` (Tier 1) | `httpx` (`POST /chat/completions`) | Active when `OPENAI_API_KEY` is set (`--provider openai` or `--provider auto`). |
| Optional Anthropic synthesis & 2-tier blind calibration | Anthropic | `claude-sonnet-4-20250514` (Tier 2 / synthesis), `claude-3-5-haiku-latest` (Tier 1) | `httpx` (`POST /v1/messages`) | Active when `ANTHROPIC_API_KEY` is set (`--provider anthropic` or `--provider auto`). |
| Local Ollama synthesis, repair & blind calibration | Ollama (local) | `qwen3.5` (configurable via `OLLAMA_MODEL` / `--model`) | `httpx` (`POST /v1/chat/completions` on `http://localhost:11434/v1`) | Zero external API keys required; active with `--provider ollama` or when `OLLAMA_MODEL`/`OLLAMA_HOST`/`OLLAMA_BASE_URL` is set. |
| Offline reproducible synthesis & reference calibration | Built-in | `deterministic-ast-synthesizer-v1`, `reference/tier1-partial`, `reference/tier2-near-complete` | Local Python AST + `git worktree` + `FactoryBlindAgent` | Default when no external API key is present (`--provider builtin` / `--mode reference`), enabling 100% offline reproducible builds and fractional verifier calibration. |

Every synthesis and repair invocation is logged to `artifacts/telemetry.jsonl`, and blind-agent calibration runs record `"calibration_mode"` (`"live_llm"` vs `"offline_reference"`) in `validation_evidence/blind_agent/calibration_summary.json`.

## 2. Authoring & Verification Agent Tools

- **Coding & Execution Assistant**: Antigravity IDE agent running **Gemini 4 Carbon (High)** for planning, implementation, Harbor verification, and audit orchestration.
- **Evaluation Harness**: Harbor Framework `0.25.0` (`harbor==0.25.*`), Docker Desktop `29.1.3` (`python:3.11.11-slim@sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5` isolated non-root `agent` + `separate` root verifier containers).
- **Language & Quality Tooling**: Python `3.13.7` (host orchestrator), `pytest 9.2.0`, `ruff 0.17.6`, `pydantic 2.14.4`, `jinja2 3.1.6`, `rich 15.0.0`, `python-dotenv`, `uv`.
- **Target Starter Repository**: `pallets/click` pinned to release tag `8.5.1` (commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`, `BSD-3-Clause` license).
