"""Shortcut patches: deliberately incomplete solutions graded through Harbor.

Each profile takes the oracle solution and strips out part of the feature (error
handling, secondary options, ...), roughly what you'd get from someone who only read
the first half of the spec. The audit fails if any of them still scores 1.0.

Edits are exact string matches against the oracle source, so if fix.patch changes
and an anchor disappears, building the patch fails instead of silently testing
something else.
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from factory.config import FactoryConfig
from factory.stage2_planner import TaskBlueprint
from factory.stage3_synthesizer import write_lf
from factory.stage5_verifier import ensure_docker_running, extract_grading_details, run_harbor_trial

# Reported only. The audit itself just requires reward < 1.0 ("caught"); a shortcut
# that gets most of the feature right should still earn partial credit.
SHORTCUT_THRESHOLD = 0.5


@dataclass(frozen=True)
class SourceEdit:
    """Replace `old` (or everything from `old` through `end`) with `new`."""

    old: str
    new: str
    end: str | None = None


@dataclass(frozen=True)
class ShortcutProfile:
    task_id: str
    name: str
    target_file: str
    summary: str
    corners_cut: tuple[str, ...]
    edits: tuple[SourceEdit, ...]


_LAZY_BYTE_PARSER = '''    def _parse_raw_bytes(self, value: t.Any) -> int:
        if isinstance(value, int):
            if value < 0:
                raise ValueError("Byte size must be non-negative.")
            return value
        text = str(value).strip().lower()
        for suffix, multiplier in (("kb", 1000), ("mb", 1000**2), ("b", 1)):
            if text.endswith(suffix):
                return int(float(text[: -len(suffix)]) * multiplier)
        return int(text)
'''

SHORTCUT_PROFILES: dict[str, ShortcutProfile] = {
    "task_01": ShortcutProfile(
        task_id="task_01",
        name="units-lite-parser",
        target_file="src/click/types.py",
        summary="Suffix-matches only B/KB/MB with decimal multipliers and ignores clamping.",
        corners_cut=(
            "No IEC units (KiB/MiB/GiB/TiB/PiB) and no GB/TB/PB",
            "Single-letter shorthand units and the binary flag are ignored",
            "Fractions truncated with int() instead of round()",
            "clamp=True is ignored (out-of-range values always fail)",
            "bool and negative-string inputs are not rejected",
        ),
        edits=(
            SourceEdit(
                old="    def _parse_raw_bytes(self, value: t.Any) -> int:\n",
                end="        return round(magnitude * multiplier)\n",
                new=_LAZY_BYTE_PARSER,
            ),
            SourceEdit(old="            if self.clamp:\n                return self.min\n", new=""),
            SourceEdit(old="            if self.clamp:\n                return self.max\n", new=""),
        ),
    ),
    "task_02": ShortcutProfile(
        task_id="task_02",
        name="non-none-params-check",
        target_file="src/click/core.py",
        summary="Treats a parameter as supplied when ctx.params[name] is not None.",
        corners_cut=(
            "Ignores ParameterSource, so defaults and default_map values count as supplied",
            "Flags defaulting to False count as supplied",
        ),
        edits=(
            SourceEdit(
                old="            if ctx.get_parameter_source(name) in explicit_sources\n",
                new="            if ctx.params.get(name) is not None\n",
            ),
        ),
    ),
    "task_03": ShortcutProfile(
        task_id="task_03",
        name="flat-string-schema",
        target_file="src/click/formatting.py",
        summary='Emits {"type": "string"} plus metadata for every parameter.',
        corners_cut=(
            "No integer/number/boolean/format/enum mapping and no range bounds",
            "No Tuple prefixItems and no multiple/nargs arrays",
            "Group subcommands are not serialized",
        ),
        edits=(
            SourceEdit(
                old="        item_schema = _param_type_to_json_schema(param.type)\n",
                new='        item_schema = {"type": "string"}\n',
            ),
            SourceEdit(
                old="        if param.multiple or ((param.nargs > 1 or param.nargs == -1) and not is_tuple):\n",
                new="        if False:\n",
            ),
            SourceEdit(old="    if isinstance(cmd, Group):\n", new="    if False:\n"),
        ),
    ),
    "task_04": ShortcutProfile(
        task_id="task_04",
        name="lookup-only-aliases",
        target_file="src/click/core.py",
        summary="Resolves aliases only inside get_command and skips every validation path.",
        corners_cut=(
            "resolve_command returns the typed alias, so info_name/invoked_subcommand are not canonical",
            "Help output does not show aliases",
            "No alias validation (blank, padded, duplicate, self, collision)",
            "New canonical names may shadow existing aliases",
        ),
        edits=(
            SourceEdit(
                old="        if cmd is not None and cmd_name in self._aliases:\n"
                "            cmd_name = self._aliases[cmd_name]\n",
                new="",
            ),
            SourceEdit(
                old="            label = f\"{subcommand} ({', '.join(aliases)})\" if aliases else subcommand\n",
                new="            label = subcommand\n",
            ),
            SourceEdit(
                old="                if not isinstance(alias, str) or not alias.strip() or alias != alias.strip():\n",
                end="                seen.add(alias)\n",
                new="",
            ),
            SourceEdit(
                old="        if name in self._aliases:\n"
                "            raise ValueError(\n"
                '                f"Command name {name!r} conflicts with an existing alias."\n'
                "            )\n",
                new="",
            ),
        ),
    ),
    "task_05": ShortcutProfile(
        task_id="task_05",
        name="name-only-diff",
        target_file="src/click/testing.py",
        summary="Diffs the set of file names only (no SHA-256 content digests).",
        corners_cut=(
            "Content changes are never reported as modified",
            "Missing or non-directory roots silently yield an empty diff",
            "record_history is accepted but results are never appended",
        ),
        edits=(
            SourceEdit(
                old="        digest = hashlib.sha256(entry.read_bytes()).hexdigest()\n"
                "        snapshot[rel] = digest\n",
                new='        snapshot[rel] = ""\n',
            ),
            SourceEdit(
                old="        if not root.exists() or not root.is_dir():\n"
                '            raise FileNotFoundError(f"Directory does not exist: {root}")\n',
                new="",
            ),
            SourceEdit(
                old="        if self.record_history:\n            self.history.append(result)\n",
                new="",
            ),
        ),
    ),
}


class ShortcutResult(BaseModel):
    """Harbor result for one shortcut patch."""

    task_id: str
    profile: str
    summary: str
    corners_cut: list[str] = Field(default_factory=list)
    target_file: str
    reward: float | None = None
    feature_passed: int | None = None
    feature_total: int | None = None
    threshold: float = SHORTCUT_THRESHOLD
    caught: bool = False
    crushed: bool = False
    output_dir: str = ""


def apply_source_edits(source: str, edits: tuple[SourceEdit, ...], label: str) -> str:
    """Apply edits in order. Each `old` anchor has to appear exactly once."""
    for i, edit in enumerate(edits, start=1):
        count = source.count(edit.old)
        if count != 1:
            raise ValueError(f"{label} edit {i}: anchor found {count} times (expected 1)")
        start = source.index(edit.old)
        if edit.end is None:
            stop = start + len(edit.old)
        else:
            end_at = source.find(edit.end, start)
            if end_at < 0:
                raise ValueError(f"{label} edit {i}: end marker not found after anchor")
            stop = end_at + len(edit.end)
        source = source[:start] + edit.new + source[stop:]
    return source


def build_shortcut_patch(
    task_dir: Path,
    profile: ShortcutProfile,
    config: FactoryConfig,
    repo_path: Path,
) -> str:
    """Build the shortcut diff against base_commit: oracle patch + profile edits."""
    wt = repo_path.parent / f"_wt_short_{uuid.uuid4().hex[:8]}"
    try:
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "add", "--detach", str(wt), config.base_commit],
            capture_output=True,
            text=True,
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(wt), "apply", str(task_dir / "solution" / "fix.patch")],
            capture_output=True,
            text=True,
            check=True,
        )
        target = wt / profile.target_file
        lazy_src = apply_source_edits(
            target.read_text(encoding="utf-8"), profile.edits, profile.task_id
        )
        ast.parse(lazy_src)
        target.write_text(lazy_src, encoding="utf-8")
        diff = subprocess.run(
            ["git", "-C", str(wt), "diff", "--", "src/click/"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    finally:
        subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(wt)],
            capture_output=True,
            text=True,
        )
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
    if not diff.strip():
        raise RuntimeError(f"Shortcut patch for {profile.task_id} is empty")
    return diff


_CURATED_SHORTCUT_SLUGS: dict[str, str] = {
    "task_01": "byte_size_param_type",
    "task_02": "option_constraints",
    "task_03": "command_json_schema",
    "task_04": "group_command_aliases",
    "task_05": "clirunner_fs_trace",
}


def has_shortcut_profile(bp: TaskBlueprint) -> bool:
    """Return True only for the curated tasks that have scripted shortcut profiles."""
    return (
        bp.task_id in SHORTCUT_PROFILES
        and _CURATED_SHORTCUT_SLUGS.get(bp.task_id) == bp.slug
    )


def _rel_or_abs(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def run_shortcut_audit(
    bp: TaskBlueprint,
    task_dir: Path,
    config: FactoryConfig,
    repo_path: Path,
    threshold: float = SHORTCUT_THRESHOLD,
) -> ShortcutResult:
    """Run the shortcut through Harbor by swapping it in as the oracle's fix.patch."""
    profile = SHORTCUT_PROFILES[bp.task_id]
    ensure_docker_running()
    patch = build_shortcut_patch(task_dir, profile, config, repo_path)

    out_dir = config.evidence_dir / "shortcut_audit" / bp.task_id
    with tempfile.TemporaryDirectory(prefix=f"ctf_shortcut_{bp.task_id}_") as tmp_dir:
        tmp_task = Path(tmp_dir) / f"{bp.task_id}_{profile.name}"
        shutil.copytree(task_dir, tmp_task)
        write_lf(tmp_task / "solution" / "fix.patch", patch)
        _, rewards, _ = run_harbor_trial(
            harbor_bin=config.resolve_harbor_bin(),
            task_dir=tmp_task,
            agent="oracle",
            n_attempts=1,
            output_dir=out_dir,
            delete_container=True,
        )

    reward = rewards[0] if rewards else None
    details = extract_grading_details(out_dir)
    return ShortcutResult(
        task_id=bp.task_id,
        profile=profile.name,
        summary=profile.summary,
        corners_cut=list(profile.corners_cut),
        target_file=profile.target_file,
        reward=reward,
        feature_passed=details.get("feature_passed"),
        feature_total=details.get("feature_total"),
        threshold=threshold,
        caught=reward is not None and reward < 1.0,
        crushed=reward is not None and reward < threshold,
        output_dir=_rel_or_abs(out_dir, config.project_root),
    )


def write_shortcut_report(config: FactoryConfig, results: list[ShortcutResult]) -> Path:
    """Write/merge results into validation_evidence/shortcut_audit_report.json."""
    config.evidence_dir.mkdir(parents=True, exist_ok=True)
    path = config.evidence_dir / "shortcut_audit_report.json"
    merged: dict[str, dict] = {}
    if path.is_file():
        try:
            for row in json.loads(path.read_text(encoding="utf-8")).get("tasks", []):
                merged[row["task_id"]] = row
        except (json.JSONDecodeError, KeyError, AttributeError):
            merged = {}
    for r in results:
        merged[r.task_id] = r.model_dump(mode="json")
    rows = [merged[k] for k in sorted(merged)]
    caught = sum(1 for r in rows if r.get("caught"))
    crushed = sum(1 for r in rows if r.get("crushed"))
    write_lf(
        path,
        json.dumps(
            {
                "threshold": SHORTCUT_THRESHOLD,
                "caught": caught,
                "crushed": crushed,
                "total": len(rows),
                "tasks": rows,
            },
            indent=2,
        )
        + "\n",
    )
    return path
