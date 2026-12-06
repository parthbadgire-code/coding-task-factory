"""Harbor v0.25.x blind coding agent supporting live multi-provider LLMs and offline calibration tiers."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Literal, override

from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from pydantic import BaseModel, Field

from factory.config import FactoryConfig, LLMConfig, ProviderChoice
from factory.llm import LLMClient, load_project_env
from factory.stage1_profiler import ensure_pinned_repo
from factory.stage3_synthesizer import (
    FileEdit,
    _apply_task_01_impl,
    _apply_task_02_impl,
    _apply_task_03_impl,
    _apply_task_04_impl,
    _apply_task_05_impl,
    _apply_task_06_impl,
    _create_worktree,
    _remove_worktree,
    write_lf,
)

_MODULE_REF_RE = re.compile(r"\bclick\.([a-zA-Z_][a-zA-Z0-9_]*)\b")
_FRONTIER_MARKERS = ("hydrogen", "argon", "carbon", "neon", "120b", "gpt-4.1", "sonnet", "opus")


class BlindAgentPatchPlan(BaseModel):
    """Structured edit plan generated strictly from instruction.md and container sources."""

    summary: str
    edits: list[FileEdit] = Field(default_factory=list)


def infer_candidate_click_files(instruction: str) -> list[str]:
    """Infer relevant src/click/*.py modules strictly from public spec references."""
    candidates: list[str] = ["src/click/__init__.py"]
    known_modules = {
        "core",
        "types",
        "decorators",
        "formatting",
        "testing",
        "shell_completion",
        "termui",
        "utils",
        "parser",
        "exceptions",
        "globals",
    }
    for match in _MODULE_REF_RE.finditer(instruction):
        mod = match.group(1)
        if mod in known_modules:
            rel = f"src/click/{mod}.py"
            if rel not in candidates:
                candidates.append(rel)
    if "`Group`" in instruction and "src/click/core.py" not in candidates:
        candidates.append("src/click/core.py")
    if "`Command`" in instruction and "src/click/core.py" not in candidates:
        candidates.append("src/click/core.py")
    return candidates


def parse_provider_and_model(raw_model: str | None) -> tuple[str, str]:
    """Split `<provider>/<model>` into `(provider, model_id)`."""
    if not raw_model:
        return ("reference", "tier2-near-complete")
    if "/" in raw_model:
        prefix, rest = raw_model.split("/", 1)
        if prefix in {"gemini", "groq", "openai", "anthropic", "ollama", "reference"}:
            return (prefix, rest)
    return ("gemini", raw_model)


def infer_reference_task_id(instruction: str) -> str:
    """Identify which specification contract an instruction describes."""
    if "class ByteSize" in instruction or "click.ByteSize" in instruction:
        return "task_01"
    if "class OptionConstraint" in instruction or "option_constraint" in instruction:
        return "task_02"
    if "format_json_schema" in instruction or "to_json_schema" in instruction:
        return "task_03"
    if "get_aliases" in instruction or "Native Command Aliases" in instruction:
        return "task_04"
    if "class FilesystemDiff" in instruction or "track_filesystem" in instruction:
        return "task_05"
    if "class CompletionPolicy" in instruction or "filter_completions" in instruction:
        return "task_06"
    raise ValueError("Unable to infer reference task contract from instruction text.")


def build_reference_tier_files(
    *,
    repo_path: Path,
    base_commit: str,
    task_id: str,
    tier: Literal["tier1", "tier2"],
) -> dict[str, str]:
    """Build calibrated partial (tier1) or near-complete (tier2) Click source files in a clean worktree."""
    wt = _create_worktree(repo_path, base_commit)
    try:
        appliers = {
            "task_01": _apply_task_01_impl,
            "task_02": _apply_task_02_impl,
            "task_03": _apply_task_03_impl,
            "task_04": _apply_task_04_impl,
            "task_05": _apply_task_05_impl,
            "task_06": _apply_task_06_impl,
        }
        appliers[task_id](wt)

        if task_id == "task_01":
            p = wt / "src" / "click" / "types.py"
            src = p.read_text(encoding="utf-8")
            # Tier 2 misses bool guard inside format_bytes (16/17 = 0.9412)
            src = src.replace(
                "if isinstance(num_bytes, bool) or not isinstance(num_bytes, int) or num_bytes < 0:",
                "if not isinstance(num_bytes, int) or num_bytes < 0:",
                1,
            )
            if tier == "tier1":
                # Tier 1 also omits ByteSize clamping, binary shorthand, and clamp info field (10/17 = 0.5882)
                src = src.replace(
                    "        if self.min is not None and byte_val < self.min:\n"
                    "            if self.clamp:\n"
                    "                return self.min\n",
                    "        if self.min is not None and byte_val < self.min:\n",
                    1,
                )
                src = src.replace(
                    "            base = 1024 if self.binary else 1000",
                    "            base = 1000",
                    1,
                )
                src = src.replace(
                    '            "binary": self.binary,\n            "clamp": self.clamp,\n',
                    '            "binary": self.binary,\n',
                    1,
                )
            p.write_text(src, encoding="utf-8")

        elif task_id == "task_02":
            p = wt / "src" / "click" / "core.py"
            src = p.read_text(encoding="utf-8")
            # Tier 2 misses resilient_parsing bypass (15/16 = 0.9375)
            src = src.replace(
                "        if ctx.resilient_parsing:\n            return\n",
                "",
                1,
            )
            if tier == "tier1":
                # Tier 1 also omits 'requires' mode & eager unknown-param validation (13/16 = 0.8125)
                src = src.replace(
                    '        elif self.mode == "requires":\n            anchor = self.params[0]',
                    '        elif self.mode == "requires" and False:\n            anchor = self.params[0]',
                    1,
                )
                src = src.replace(
                    "        if self.constraints:\n            self._validate_constraint_definitions()\n",
                    "",
                    1,
                )
            p.write_text(src, encoding="utf-8")

        elif task_id == "task_03":
            p = wt / "src" / "click" / "formatting.py"
            src = p.read_text(encoding="utf-8")
            # Tier 2 misses non-Command TypeError guard (15/16 = 0.9375)
            src = src.replace(
                "    if not isinstance(cmd, Command):\n"
                '        raise TypeError(f"Expected a click.Command instance, got {type(cmd).__name__}.")\n',
                "",
                1,
            )
            if tier == "tier1":
                # Tier 1 also omits recursive Group subcommands (13/16 = 0.8125)
                src = src.replace(
                    "    if isinstance(cmd, Group):",
                    "    if False and isinstance(cmd, Group):",
                    1,
                )
            p.write_text(src, encoding="utf-8")

        elif task_id == "task_04":
            p = wt / "src" / "click" / "core.py"
            src = p.read_text(encoding="utf-8")
            # Tier 2 misses collision / whitespace alias validation (13/15 = 0.8667)
            src = src.replace(
                "        if name in self._aliases:\n"
                "            raise ValueError(\n"
                '                f"Command name {name!r} conflicts with an existing alias."\n'
                "            )\n",
                "",
                1,
            )
            src = src.replace(
                "                if not isinstance(alias, str) or not alias.strip() or alias != alias.strip():",
                "                if False:",
                1,
            )
            if tier == "tier1":
                # Tier 1 also omits alias display in Group.format_commands help (11/15 = 0.7333)
                src = src.replace(
                    'label = f"{subcommand} ({\', \'.join(aliases)})" if aliases else subcommand',
                    "label = subcommand",
                    1,
                )
            p.write_text(src, encoding="utf-8")

        elif task_id == "task_05":
            p = wt / "src" / "click" / "testing.py"
            src = p.read_text(encoding="utf-8")
            # Tier 2 misses FileNotFoundError check on missing root (15/17 = 0.8824)
            src = src.replace(
                "        if not root.exists() or not root.is_dir():\n"
                '            raise FileNotFoundError(f"Directory does not exist: {root}")\n',
                "        if not root.exists() or not root.is_dir():\n"
                "            yield FilesystemDiff()\n"
                "            return\n",
                1,
            )
            if tier == "tier1":
                # Tier 1 also omits record_history append & default CWD fs_root fallback (13/17 = 0.7647)
                src = src.replace(
                    "        if self.record_history:\n            self.history.append(result)\n",
                    "",
                    1,
                )
                src = src.replace(
                    "root = pathlib.Path(path) if path is not None else pathlib.Path.cwd()",
                    "root = pathlib.Path(path) if path is not None else pathlib.Path('/nonexistent_default')",
                    1,
                )
            p.write_text(src, encoding="utf-8")

        elif task_id == "task_06":
            p = wt / "src" / "click" / "shell_completion.py"
            src = p.read_text(encoding="utf-8")
            src = src.replace(
                "if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:",
                "if not isinstance(limit, int) or limit < 2:",
                1,
            )
            if tier == "tier1":
                src = src.replace("if deduplicate:", "if False:", 1)
            p.write_text(src, encoding="utf-8")

        diff_proc = subprocess.run(
            ["git", "-C", str(wt), "diff", "--name-only", "--", "src/click/"],
            capture_output=True,
            text=True,
            check=True,
        )
        changed_files: dict[str, str] = {}
        for rel_line in diff_proc.stdout.splitlines():
            rel = rel_line.strip()
            if rel:
                changed_files[rel] = (wt / rel).read_text(encoding="utf-8")
        return changed_files
    finally:
        _remove_worktree(repo_path, wt)


async def _write_container_file_as_agent(
    environment: BaseEnvironment,
    rel_path: str,
    content: str,
) -> None:
    """Write UTF-8 source text inside `/workspace/click/<rel_path>` as non-root `agent`."""
    if not rel_path.startswith("src/click/") or ".." in Path(rel_path).parts:
        raise ValueError(f"Blind agent may only edit files under src/click/, got {rel_path!r}")
    import tempfile
    import uuid

    staged = f"/tmp/blind_edit_{uuid.uuid4().hex}.py"
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "payload.py"
        local.write_bytes(content.replace("\r\n", "\n").encode("utf-8"))
        await environment.upload_file(local, staged)
    dest = f"/workspace/click/{rel_path}"
    res = await environment.exec(
        command=(
            f"mkdir -p \"$(dirname '{dest}')\" && cp '{staged}' '{dest}' "
            f"&& chown agent:agent '{dest}' && rm -f '{staged}'"
        ),
        user="root",
    )
    if res.return_code != 0:
        raise RuntimeError(
            f"Failed writing {rel_path} inside agent container: {res.stderr or res.stdout}"
        )


async def _read_container_file(environment: BaseEnvironment, rel_path: str) -> str:
    py_cmd = (
        "python3 -c "
        f"\"import pathlib, sys; p = pathlib.Path({rel_path!r}); "
        'sys.stdout.write(p.read_text(encoding=\'utf-8\') if p.is_file() else \'\')"'
    )
    res = await environment.exec(command=py_cmd, cwd="/workspace/click", user="agent")
    return res.stdout or ""


class FactoryBlindAgent(BaseAgent):
    """Blind Harbor coding agent operating strictly from `instruction.md` and `/workspace/click`."""

    capabilities = AgentCapabilities(windows=False)

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        extra_env: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            logs_dir=logs_dir,
            model_name=model_name,
            extra_env=extra_env,
            **kwargs,
        )

    @staticmethod
    @override
    def name() -> str:
        return "factory-blind-agent"

    @override
    def version(self) -> str:
        return "1.0.0"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        return

    @override
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        project_root = Path(__file__).resolve().parent.parent.parent
        load_project_env(project_root)

        # Runtime blindness verification inside the container: /solution and /tests must not exist
        blind_check = await environment.exec(
            command="test ! -e /solution && test ! -e /tests",
            cwd="/workspace/click",
            user="agent",
        )
        blindness_verified = blind_check.return_code == 0

        provider_str, model_id = parse_provider_and_model(self.model_name)
        trace: dict[str, Any] = {
            "agent": self.name(),
            "model_name": self.model_name,
            "provider": provider_str,
            "model_id": model_id,
            "blindness_verified": blindness_verified,
            "modified_files": [],
        }

        if provider_str == "reference":
            tier: Literal["tier1", "tier2"] = (
                "tier1" if "tier1" in model_id.lower() else "tier2"
            )
            cfg = FactoryConfig(project_root=project_root)
            repo_path = ensure_pinned_repo(cfg)
            task_id = infer_reference_task_id(instruction)
            file_map = build_reference_tier_files(
                repo_path=repo_path,
                base_commit=cfg.base_commit,
                task_id=task_id,
                tier=tier,
            )
            for rel_path, content in sorted(file_map.items()):
                await _write_container_file_as_agent(environment, rel_path, content)
            trace["mode"] = "offline_reference"
            trace["tier"] = tier
            trace["inferred_task_id"] = task_id
            trace["modified_files"] = sorted(file_map.keys())
        else:
            provider_choice: ProviderChoice = provider_str  # type: ignore[assignment]
            cfg = FactoryConfig(
                project_root=project_root,
                llm=LLMConfig(provider=provider_choice, model_override=model_id),
            )
            llm = LLMClient(cfg.llm, cfg.telemetry_path)
            candidates = infer_candidate_click_files(instruction)
            originals: dict[str, str] = {}
            for rel in candidates:
                txt = await _read_container_file(environment, rel)
                if txt:
                    originals[rel] = txt

            compact = provider_str == "groq"
            max_chars = 9000 if compact else (24000 if provider_str == "ollama" else None)
            rendered_sources: list[str] = []
            for rel, content in originals.items():
                snippet = (
                    content
                    if max_chars is None or len(content) <= max_chars
                    else content[:max_chars]
                )
                rendered_sources.append(f"### `{rel}`\n```python\n{snippet}\n```")

            is_frontier = any(m in model_id.lower() for m in _FRONTIER_MARKERS)
            max_turns = 2 if is_frontier else 1
            feedback = ""

            for turn in range(1, max_turns + 1):
                prompt = (
                    "Implement the requested feature inside `pallets/click` strictly from the "
                    "specification below.\n\n"
                    f"## Task Specification (`instruction.md`)\n{instruction}\n\n"
                    "## Relevant Container Files (`/workspace/click`)\n"
                    + "\n\n".join(rendered_sources)
                    + "\n\nReturn JSON with `summary` and `edits` (`path`, `target`, `replacement`). "
                    "Each `target` must match an exact contiguous snippet from the file above."
                )
                if feedback:
                    prompt += f"\n\n## Self-Check Feedback from Previous Turn\n{feedback}"

                plan = llm.generate_json(
                    stage=f"blind_agent_{model_id}_turn_{turn}",
                    task_id="blind_calibration",
                    system_instruction=(
                        "You are an autonomous coding agent solving a benchmark task inside Click. "
                        "Preserve backward compatibility and light-import rules."
                    ),
                    prompt=prompt,
                    schema_model=BlindAgentPatchPlan,
                )
                assert plan is not None

                working = dict(originals)
                apply_errors: list[str] = []
                touched: set[str] = set()
                for edit in plan.edits:
                    rel = edit.path.strip().lstrip("./")
                    base_txt = working.get(rel)
                    if base_txt is None:
                        fetched = await _read_container_file(environment, rel)
                        if not fetched:
                            apply_errors.append(f"Target file not found: {rel}")
                            continue
                        originals[rel] = fetched
                        base_txt = fetched
                    if edit.target not in base_txt:
                        apply_errors.append(f"Target snippet not found in {rel}")
                        continue
                    working[rel] = base_txt.replace(edit.target, edit.replacement, 1)
                    touched.add(rel)

                if apply_errors:
                    feedback = "; ".join(apply_errors)
                    continue

                for rel in sorted(touched):
                    await _write_container_file_as_agent(environment, rel, working[rel])
                trace["modified_files"] = sorted(touched)

                imp_check = await environment.exec(
                    command="pytest -q tests/test_imports.py",
                    cwd="/workspace/click",
                    user="agent",
                )
                trace["import_check_returncode"] = imp_check.return_code
                if imp_check.return_code == 0:
                    break
                feedback = (
                    "Baseline `pytest -q tests/test_imports.py` failed after your edits:\n"
                    f"{(imp_check.stdout or '')[-1000:]}\n{(imp_check.stderr or '')[-500:]}"
                )
                # Reset modified files to clean originals before retry turn
                for rel in sorted(touched):
                    await _write_container_file_as_agent(environment, rel, originals[rel])

            trace["mode"] = "live_llm"

        self.logs_dir.mkdir(parents=True, exist_ok=True)
        write_lf(self.logs_dir / "blind_agent_trace.json", json.dumps(trace, indent=2) + "\n")
