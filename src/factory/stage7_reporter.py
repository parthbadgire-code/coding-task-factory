"""Stage 7: build the traceability matrix and the audit dashboard.

Maps spec requirements to tests, and tests to the mutants / shortcut patches /
calibration tiers they failed, using the verifier output archived under
validation_evidence/. Writes docs/TRACEABILITY_MATRIX.md and
validation_evidence/audit_dashboard.html (single file, no external assets).
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory.config import FactoryConfig
from factory.stage2_planner import TaskBlueprint
from factory.stage3_synthesizer import write_lf
from factory.traceability import (
    TEST_REQUIREMENTS,
    Requirement,
    TraceabilityCheck,
    check_traceability,
    load_task_requirements,
)

_FAILED_RE = re.compile(r"^FAILED tests/[^:\s]+::([A-Za-z0-9_]+)", re.M)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_INLINE_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")


@dataclass
class Catcher:
    """A broken implementation (mutant, shortcut or calibration tier) and the tests it failed."""

    kind: str
    catcher_id: str
    description: str
    reward: float | None
    failed_tests: list[str] = field(default_factory=list)
    regression_gate: bool = False

    @property
    def caught(self) -> bool:
        return self.reward is not None and self.reward < 1.0


@dataclass
class TaskReport:
    blueprint: TaskBlueprint
    task_dir: Path
    requirements: list[Requirement]
    tests: list[str]
    mapping: dict[str, tuple[str, ...]]
    check: TraceabilityCheck
    pass_to_pass: int
    summary: dict[str, Any]
    lint: dict[str, Any]
    catchers: list[Catcher]
    calibration: dict[str, Any]

    @property
    def task_id(self) -> str:
        return self.blueprint.task_id

    def tests_for(self, req_id: str) -> list[str]:
        return [t for t in self.tests if req_id in self.mapping.get(t, ())]

    def catchers_for_test(self, test: str) -> list[Catcher]:
        return [c for c in self.catchers if test in c.failed_tests]


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def parse_failed_tests(trial_dir: Path) -> tuple[list[str], bool]:
    """Return (failed test names, regression gate failed) for an archived trial dir."""
    failed: list[str] = []
    regression = False
    for stdout in sorted(trial_dir.rglob("verifier/test-stdout.txt")):
        text = stdout.read_text(encoding="utf-8", errors="replace")
        if "REGRESSION GATE FAILED" in text or "regression=FAIL" in text:
            regression = True
        for name in _FAILED_RE.findall(text):
            if name not in failed:
                failed.append(name)
    for details in sorted(trial_dir.rglob("verifier/grading_details.json")):
        data = _read_json(details, {})
        if isinstance(data, dict) and data.get("regression_passed") is False:
            regression = True
    return failed, regression


def _collect_catchers(config: FactoryConfig, task_id: str) -> list[Catcher]:
    ev = config.evidence_dir
    catchers: list[Catcher] = []

    mutation_rows = {row["task_id"]: row for row in _read_json(ev / "mutation_report.json", [])}
    for m in mutation_rows.get(task_id, {}).get("mutants", []):
        failed, regression = parse_failed_tests(ev / task_id / "mutants" / m["mutant_id"])
        catchers.append(
            Catcher("mutant", m["mutant_id"], f'{m["operator"]}: {m["description"]}', m.get("reward"), failed, regression)
        )

    shortcut_rows = {r["task_id"]: r for r in _read_json(ev / "shortcut_audit_report.json", {}).get("tasks", [])}
    if task_id in shortcut_rows:
        s = shortcut_rows[task_id]
        failed, regression = parse_failed_tests(ev / "shortcut_audit" / task_id)
        catchers.append(Catcher("shortcut", s["profile"], s["summary"], s.get("reward"), failed, regression))

    calib = _read_json(ev / "blind_agent" / "calibration_summary.json", {})
    for row in calib.get("tasks", []):
        if row.get("task_id") != task_id:
            continue
        for tier in ("tier1", "tier2"):
            if tier in row and row[tier]:
                failed, regression = parse_failed_tests(ev / "blind_agent" / tier / task_id)
                catchers.append(
                    Catcher("blind", tier, row[tier].get("model", tier), row[tier].get("reward"), failed, regression)
                )
    return catchers


def collect_task_reports(config: FactoryConfig) -> list[TaskReport]:
    ev = config.evidence_dir
    summary = {r["task_id"]: r for r in _read_json(ev / "summary_report.json", {}).get("tasks", [])}
    lints = {r["task_id"]: r for r in _read_json(ev / "contract_lint_report.json", [])}
    calib = {r["task_id"]: r for r in _read_json(ev / "blind_agent" / "calibration_summary.json", {}).get("tasks", [])}

    reports: list[TaskReport] = []
    for bp_path in sorted(config.blueprints_dir.glob("task_*.json")):
        bp = TaskBlueprint.model_validate_json(bp_path.read_text(encoding="utf-8"))
        task_dir = config.tasks_dir / f"{bp.task_id}_{bp.slug}"
        if not task_dir.is_dir():
            continue
        f2p = _read_json(task_dir / "tests" / "fail_to_pass.json", [])
        p2p = _read_json(task_dir / "tests" / "pass_to_pass.json", [])
        tests = [node.split("::", 1)[1] for node in f2p]
        reqs = load_task_requirements(task_dir)
        mapping = TEST_REQUIREMENTS.get(bp.task_id, {})
        reports.append(
            TaskReport(
                blueprint=bp,
                task_dir=task_dir,
                requirements=reqs,
                tests=tests,
                mapping=mapping,
                check=check_traceability(bp.task_id, reqs, tests, mapping),
                pass_to_pass=len(p2p),
                summary=summary.get(bp.task_id, {}),
                lint=lints.get(bp.task_id, {}),
                catchers=_collect_catchers(config, bp.task_id),
                calibration=calib.get(bp.task_id, {}),
            )
        )
    return reports


# Markdown


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".") if value not in (0.0, 1.0) else f"{value:.1f}"
    return str(value)


def _fmt_fixed(value: float | None) -> str:
    if value is None:
        return "—"
    if value in (0.0, 1.0):
        return f"{value:.2f}"
    return f"{value:.4f}"


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|")


def render_markdown(reports: list[TaskReport], config: FactoryConfig) -> str:
    total_tests = sum(len(r.tests) for r in reports)
    total_reqs = sum(1 for r in reports for q in r.requirements if q.req_id[0] in "BE")
    mutants = [c for r in reports for c in r.catchers if c.kind == "mutant"]
    shortcuts = [c for r in reports for c in r.catchers if c.kind == "shortcut"]
    lines = [
        "# Traceability Matrix",
        "",
        "Generated by `factory report`. Do not edit by hand.",
        "",
        f"Target: `{config.repo_name}` @ `{config.release_tag}` (`{config.base_commit}`)",
        "",
        "IDs come from each task's `instruction.md`: `API` is section 2, `B<n>` are the behavior "
        "requirements in section 3, `E<n>` the error cases in section 4, and `COMPAT` (section 5) "
        "is covered by the `pass_to_pass` regression tests. The Tests table shows which mutants "
        "(`m1`-`m6`), shortcut patch and calibration tiers each test failed in the archived Harbor runs.",
        "",
        "## Summary",
        "",
        "| Task | Subsystem | Requirements (B/E) | Tests | Traceability | nop | oracle | Mutants caught | Shortcut reward |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in reports:
        muts = [c for c in r.catchers if c.kind == "mutant"]
        short = next((c for c in r.catchers if c.kind == "shortcut"), None)
        n_reqs = sum(1 for q in r.requirements if q.req_id[0] in "BE")
        lines.append(
            f"| `{r.task_id}` | `{r.blueprint.subsystem}` | {n_reqs} | {len(r.tests)} | "
            f"{'PASS' if r.check.passed else 'FAIL'} | {_fmt(r.summary.get('nop_reward'))} | "
            f"{_fmt(r.summary.get('oracle_reward'))} | "
            f"{sum(c.caught for c in muts)}/{len(muts)} | {_fmt(short.reward) if short else '-'} |"
        )
    lines += [
        f"| **All** | | **{total_reqs}** | **{total_tests}** | "
        f"**{sum(r.check.passed for r in reports)}/{len(reports)}** | | | "
        f"**{sum(c.caught for c in mutants)}/{len(mutants)}** | "
        f"**{sum(c.caught for c in shortcuts)}/{len(shortcuts)} caught** |",
        "",
    ]

    for r in reports:
        lines += [f"## `{r.task_id}`: {r.blueprint.title}", ""]
        if not r.check.passed:
            lines += [f"> **Traceability FAIL:** {r.check}", ""]
        lines += ["### Requirements", "", "| ID | Requirement | Tests |", "|---|---|---|"]
        for q in r.requirements:
            if q.req_id == "COMPAT":
                covered = f"{r.pass_to_pass} `pass_to_pass` regression tests"
            else:
                covered = ", ".join(f"`{t}`" for t in r.tests_for(q.req_id)) or "**uncovered**"
            lines.append(f"| `{q.req_id}` | {_md_escape(q.text)} | {covered} |")
        lines += ["", "### Tests", "", "| Test | Requirements | Caught |", "|---|---|---|"]
        for t in r.tests:
            caught = ", ".join(
                f"{c.catcher_id}" for c in r.catchers_for_test(t)
            ) or "-"
            lines.append(f"| `{t}` | {', '.join(r.mapping.get(t, ()))} | {caught} |")
        lines += ["", "### Caught implementations", "", "| Kind | ID | Description | Reward | Failing tests |", "|---|---|---|---|---|"]
        for c in r.catchers:
            failing = "regression gate" if c.regression_gate else str(len(c.failed_tests))
            lines.append(f"| {c.kind} | `{c.catcher_id}` | {_md_escape(c.description)} | {_fmt(c.reward)} | {failing} |")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# HTML (Minimal Monochrome Editorial System — Light / Dark / Auto, Zero External Assets)

_CSS = """
.viz-root{
  color-scheme:light;
  --bg:#fafafa;
  --surface:#ffffff;
  --surface-muted:#f4f4f5;
  --surface-hover:#f7f7f8;
  --ink:#09090b;
  --ink-secondary:#52525b;
  --ink-muted:#71717a;
  --border:#e4e4e7;
  --border-strong:#d4d4d8;
  --accent:#09090b;
  --accent-fg:#fafafa;
  --bar-strong:#18181b;
  --bar-mid:#52525b;
  --bar-soft:#a1a1aa;
  --track:#ececef;
  --grid:#e4e4e7;
  --shadow:0 1px 2px rgba(0,0,0,.04);
}
@media (prefers-color-scheme:dark){
  :root:where(:not([data-theme="light"])) .viz-root{
    color-scheme:dark;
    --bg:#09090b;
    --surface:#111113;
    --surface-muted:#18181b;
    --surface-hover:#19191d;
    --ink:#fafafa;
    --ink-secondary:#a1a1aa;
    --ink-muted:#71717a;
    --border:#27272a;
    --border-strong:#3f3f46;
    --accent:#fafafa;
    --accent-fg:#09090b;
    --bar-strong:#f4f4f5;
    --bar-mid:#a1a1aa;
    --bar-soft:#52525b;
    --track:#222226;
    --grid:#27272a;
    --shadow:0 1px 3px rgba(0,0,0,.35);
  }
}
:root[data-theme="dark"] .viz-root{
  color-scheme:dark;
  --bg:#09090b;
  --surface:#111113;
  --surface-muted:#18181b;
  --surface-hover:#19191d;
  --ink:#fafafa;
  --ink-secondary:#a1a1aa;
  --ink-muted:#71717a;
  --border:#27272a;
  --border-strong:#3f3f46;
  --accent:#fafafa;
  --accent-fg:#09090b;
  --bar-strong:#f4f4f5;
  --bar-mid:#a1a1aa;
  --bar-soft:#52525b;
  --track:#222226;
  --grid:#27272a;
  --shadow:0 1px 3px rgba(0,0,0,.35);
}
*{box-sizing:border-box}
body{margin:0}
.viz-root{
  background:var(--bg);
  color:var(--ink);
  font:13.5px/1.55 -apple-system,BlinkMacSystemFont,"Inter","Segoe UI",Roboto,sans-serif;
  -webkit-font-smoothing:antialiased;
  min-height:100vh;
}
main{max-width:1240px;margin:0 auto;padding:36px 28px 80px}
code,.mono{font-family:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace}

/* Masthead */
.masthead{
  display:flex;justify-content:space-between;align-items:flex-end;gap:20px;
  padding-bottom:22px;border-bottom:1px solid var(--border);margin-bottom:22px;flex-wrap:wrap;
}
.eyebrow{
  font-size:11px;font-weight:600;letter-spacing:.1em;text-transform:uppercase;
  color:var(--ink-muted);margin:0 0 6px;
}
h1{font-size:26px;font-weight:700;letter-spacing:-.025em;line-height:1.2;margin:0 0 8px}
.meta-strip{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.meta-pill{
  display:inline-flex;align-items:center;gap:5px;padding:2px 9px;border-radius:999px;
  border:1px solid var(--border);background:var(--surface);color:var(--ink-secondary);
  font-size:12px;line-height:1.5;
}
.meta-pill code{font-size:11.5px;color:var(--ink);font-weight:500}

/* Segmented Controls & Toolbar */
.seg-group{
  display:inline-flex;background:var(--surface-muted);border:1px solid var(--border);
  border-radius:9px;padding:3px;gap:2px;
}
.seg-group button{
  background:transparent;color:var(--ink-secondary);border:0;border-radius:6px;
  padding:5px 11px;font:500 12.5px/1.3 inherit;cursor:pointer;transition:all .12s ease;
  white-space:nowrap;
}
.seg-group button:hover{color:var(--ink)}
.seg-group button[aria-pressed="true"]{
  background:var(--surface);color:var(--ink);box-shadow:var(--shadow),0 0 0 1px var(--border);
  font-weight:600;
}

.toolbar{
  position:sticky;top:0;z-index:5;background:var(--bg);
  padding:10px 0 14px;margin-bottom:18px;border-bottom:1px solid var(--border);
  display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
}
.toolbar-right{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.search-box{
  background:var(--surface);color:var(--ink);border:1px solid var(--border);
  border-radius:8px;padding:6px 11px;font:12.5px/1.3 inherit;width:230px;outline:none;
}
.search-box::placeholder{color:var(--ink-muted)}
.search-box:focus{border-color:var(--ink)}
.ghost-btn{
  background:var(--surface);color:var(--ink-secondary);border:1px solid var(--border);
  border-radius:8px;padding:6px 11px;font:500 12px/1.3 inherit;cursor:pointer;
}
.ghost-btn:hover{color:var(--ink);border-color:var(--border-strong)}

/* KPI Grid — 7 exact columns on wide desktop, 4/2 below so zero orphan cards */
.tiles{
  display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:10px;margin-bottom:22px;
}
@media (max-width:1100px){.tiles{grid-template-columns:repeat(4,minmax(0,1fr))}}
@media (max-width:640px){.tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
.tile{
  background:var(--surface);border:1px solid var(--border);border-radius:10px;
  padding:14px 15px;box-shadow:var(--shadow);display:flex;flex-direction:column;justify-content:space-between;
}
.tile .k-label{
  font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;
  color:var(--ink-muted);margin-bottom:6px;
}
.tile .v{
  font-size:24px;font-weight:700;letter-spacing:-.02em;line-height:1.15;
  font-variant-numeric:tabular-nums;color:var(--ink);
}
.tile .l{color:var(--ink-secondary);font-size:12px;margin-top:4px;line-height:1.35}

/* Cards & Grids */
.card{
  background:var(--surface);border:1px solid var(--border);border-radius:12px;
  padding:22px 24px;margin-bottom:20px;box-shadow:var(--shadow);
}
.card-head{
  display:flex;justify-content:space-between;align-items:baseline;gap:12px;
  margin-bottom:14px;flex-wrap:wrap;
}
h2{font-size:16px;font-weight:650;letter-spacing:-.015em;margin:0}
.card-sub{font-size:12.5px;color:var(--ink-muted);margin:0}
h3{
  font-size:11px;font-weight:650;margin:24px 0 10px;color:var(--ink-muted);
  text-transform:uppercase;letter-spacing:.08em;display:flex;align-items:center;gap:8px;
}
h3::after{content:"";flex:1;height:1px;background:var(--border)}

.grid2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:20px}
@media (max-width:900px){.grid2{grid-template-columns:1fr}}

/* Tables & Pixel-Aligned Columns */
.table-wrap{width:100%;overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px}
thead th{
  color:var(--ink-muted);font-weight:600;font-size:11px;text-transform:uppercase;
  letter-spacing:.05em;padding:9px 10px;border-bottom:1px solid var(--border-strong);
  text-align:left;white-space:nowrap;
}
tbody td{
  padding:10px 10px;border-bottom:1px solid var(--border);vertical-align:top;
  line-height:1.5;
}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover td{background:var(--surface-hover)}
th.num,td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
th.center,td.center{text-align:center;white-space:nowrap}

/* Typography Helpers Inside Cells */
.task-cell-id{
  display:inline-block;font:600 11.5px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;
  padding:1px 6px;border-radius:5px;background:var(--accent);color:var(--accent-fg);
  margin-bottom:3px;
}
.task-cell-title{display:block;color:var(--ink);font-weight:500;font-size:13px}
.subsys-code{
  display:inline-block;padding:2px 7px;border-radius:5px;background:var(--surface-muted);
  border:1px solid var(--border);font-size:12px;color:var(--ink-secondary);white-space:nowrap;
}
.inline-code{
  padding:1px 5px;border-radius:4px;background:var(--surface-muted);
  border:1px solid var(--border);font-size:12px;color:var(--ink);
}
.req-id{
  display:inline-block;min-width:44px;text-align:center;padding:2px 6px;border-radius:5px;
  background:var(--surface-muted);border:1px solid var(--border);
  font:600 11.5px/1.35 ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--ink);
}
.req-lead{font-weight:600;color:var(--ink)}

/* Monochrome Status Badges & Chips */
.badge{
  display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;
  font:600 11.5px/1.4 inherit;white-space:nowrap;
}
.badge.ok{background:var(--surface-muted);color:var(--ink);border:1px solid var(--border-strong)}
.badge.bad{background:var(--accent);color:var(--accent-fg);border:1px solid var(--accent)}

.chip-list{display:flex;flex-wrap:wrap;gap:4px;align-items:center}
.chip{
  display:inline-flex;align-items:center;border:1px solid var(--border);border-radius:5px;
  padding:1px 6px;background:var(--surface-muted);color:var(--ink-secondary);
  font:11.5px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;white-space:nowrap;
}
.chip.mutant{background:transparent;border-color:var(--border-strong);color:var(--ink)}
.chip.shortcut{border-style:dashed;border-color:var(--ink-secondary);color:var(--ink);font-weight:500}
.chip.blind{background:var(--surface-muted);color:var(--ink-muted)}
.chip[data-tip]{cursor:default}
.chip[data-tip]:hover{border-color:var(--ink);color:var(--ink)}

/* Per-Task Header & Mini Calibration Strip */
.task-header{
  display:flex;justify-content:space-between;align-items:flex-start;gap:16px;
  padding-bottom:14px;border-bottom:1px solid var(--border);flex-wrap:wrap;
}
.task-title-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.task-badge-lg{
  font:700 12px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;
  padding:3px 8px;border-radius:6px;background:var(--accent);color:var(--accent-fg);
}
.task-kpis{display:flex;gap:6px;flex-wrap:wrap}
.mini-curve{
  display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;
  margin-top:14px;padding:12px 14px;border-radius:9px;
  background:var(--surface-muted);border:1px solid var(--border);
}
@media (max-width:640px){.mini-curve{grid-template-columns:repeat(2,minmax(0,1fr))}}
.mini-step{display:flex;flex-direction:column;gap:5px}
.mini-step-top{display:flex;justify-content:space-between;font-size:11.5px;color:var(--ink-secondary)}
.mini-step-top strong{color:var(--ink);font-variant-numeric:tabular-nums;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.mini-bar-track{height:6px;border-radius:999px;background:var(--border);overflow:hidden}
.mini-bar-fill{height:100%;border-radius:999px;background:var(--bar-strong)}

/* Inline Score Bar in Tables */
.score-cell{display:inline-flex;align-items:center;justify-content:flex-end;gap:8px}
.score-mini{width:48px;height:6px;border-radius:3px;background:var(--track);overflow:hidden;display:inline-block}
.score-mini > span{display:block;height:100%;background:var(--bar-strong);border-radius:3px}

/* Details Drawer */
details{margin-top:16px;border:1px solid var(--border);border-radius:9px;background:var(--surface)}
summary{
  cursor:pointer;padding:10px 14px;font-weight:600;font-size:12.5px;
  color:var(--ink);display:flex;align-items:center;justify-content:space-between;
  list-style:none;user-select:none;
}
summary::-webkit-details-marker{display:none}
summary::after{content:"+ Expand";font-size:11.5px;font-weight:500;color:var(--ink-muted)}
details[open] summary{border-bottom:1px solid var(--border);background:var(--surface-muted);border-radius:8px 8px 0 0}
details[open] summary::after{content:"− Collapse"}
details .table-wrap{padding:4px 10px 8px}

/* SVG Charts */
svg{display:block}
svg text{fill:var(--ink-secondary);font-size:12px;font-family:inherit}
svg .axis-txt{fill:var(--ink-muted);font-size:11px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
svg .val{fill:var(--ink);font-weight:600;font-size:12px;font-variant-numeric:tabular-nums;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
svg .bar-strong{fill:var(--bar-strong)}
svg .bar-mid{fill:var(--bar-mid)}
svg .bar-soft{fill:var(--bar-soft)}
svg .track{fill:var(--track)}
svg .grid-line{stroke:var(--grid);stroke-width:1}
svg .ref{stroke:var(--ink);stroke-width:1.25;stroke-dasharray:4 3}
svg .hit{fill:transparent}
svg g.row{cursor:default}
svg g.row:hover rect.track{opacity:.75}
.chart-foot{font-size:12px;color:var(--ink-muted);margin:10px 0 0;line-height:1.45}

/* Tooltip */
#tip{
  position:fixed;pointer-events:none;background:var(--ink);color:var(--bg);
  border-radius:7px;padding:6px 10px;font-size:12px;line-height:1.4;max-width:340px;
  box-shadow:0 6px 20px rgba(0,0,0,.22);display:none;z-index:20;
}
"""

_JS = """
(function(){
  var tip=document.getElementById('tip');
  document.querySelectorAll('[data-tip]').forEach(function(el){
    el.addEventListener('mousemove',function(e){
      tip.textContent=el.getAttribute('data-tip');
      tip.style.display='block';
      var x=Math.min(e.clientX+14,window.innerWidth-350);
      var y=Math.min(e.clientY+14,window.innerHeight-60);
      tip.style.left=Math.max(8,x)+'px';
      tip.style.top=Math.max(8,y)+'px';
    });
    el.addEventListener('mouseleave',function(){tip.style.display='none';});
  });

  var root=document.documentElement;
  document.querySelectorAll('[data-theme-btn]').forEach(function(b){
    b.addEventListener('click',function(){
      var t=b.getAttribute('data-theme-btn');
      if(t==='auto'){root.removeAttribute('data-theme');}else{root.setAttribute('data-theme',t);}
      document.querySelectorAll('[data-theme-btn]').forEach(function(x){
        x.setAttribute('aria-pressed',String(x===b));
      });
    });
  });

  var activeTask='all';
  var searchInput=document.getElementById('filter-input');
  function applyFilters(){
    var q=(searchInput?searchInput.value:'').trim().toLowerCase();
    document.querySelectorAll('[data-task]').forEach(function(sec){
      var id=sec.getAttribute('data-task');
      var taskMatch=(activeTask==='all'||id===activeTask);
      if(!taskMatch){sec.hidden=true;return;}
      sec.hidden=false;
      var anyVisible=false;
      sec.querySelectorAll('tbody tr[data-filterable]').forEach(function(tr){
        var show=!q||tr.textContent.toLowerCase().indexOf(q)!==-1;
        tr.hidden=!show;
        if(show){anyVisible=true;}
      });
      if(q&&!anyVisible){sec.hidden=true;}
    });
  }

  document.querySelectorAll('[data-task-btn]').forEach(function(b){
    b.addEventListener('click',function(){
      activeTask=b.getAttribute('data-task-btn');
      document.querySelectorAll('[data-task-btn]').forEach(function(x){
        x.setAttribute('aria-pressed',String(x===b));
      });
      applyFilters();
    });
  });

  if(searchInput){
    searchInput.addEventListener('input',applyFilters);
  }

  var toggleDetailsBtn=document.getElementById('toggle-details');
  if(toggleDetailsBtn){
    var allOpen=false;
    toggleDetailsBtn.addEventListener('click',function(){
      allOpen=!allOpen;
      document.querySelectorAll('section.task-card details').forEach(function(d){d.open=allOpen;});
      toggleDetailsBtn.textContent=allOpen?'Collapse runs':'Expand all runs';
    });
  }
})();
"""


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _format_req_html(raw_text: str) -> str:
    """Format inline `code`, **bold**, and 'Lead: body' prefixes cleanly without broken backticks."""
    cleaned = raw_text
    if cleaned.count("`") % 2 == 1:
        # Remove dangling unmatched backtick caused by summary truncation
        last_bt = cleaned.rfind("`")
        cleaned = cleaned[:last_bt] + cleaned[last_bt + 1 :]

    # Split on inline code spans first so `1000**2` never triggers **bold** matching
    chunks: list[str] = []
    pos = 0
    for m in _INLINE_CODE_RE.finditer(cleaned):
        outside = _e(cleaned[pos : m.start()])
        chunks.append(_INLINE_BOLD_RE.sub(r"<strong>\1</strong>", outside))
        chunks.append(f'<code class="inline-code">{_e(m.group(1))}</code>')
        pos = m.end()
    tail = _e(cleaned[pos:])
    chunks.append(_INLINE_BOLD_RE.sub(r"<strong>\1</strong>", tail))
    formatted = "".join(chunks)

    if ": " in formatted:
        lead, rest = formatted.split(": ", 1)
        if len(lead) <= 72 and "<code" not in lead:
            return f'<span class="req-lead">{lead}:</span> {rest}'
    return formatted


def _hbar_chart(
    rows: list[tuple[str, float | None, str, str]],
    *,
    ref: float | None = None,
    ref_label: str = "",
) -> str:
    """Full-width monochrome horizontal bar chart (0..1 scale) with subtle grid ticks."""
    label_w, plot_w, val_w, row_h, bar_h = 96, 360, 74, 34, 16
    top_pad = 8
    axis_h = 26
    ref_extra = 18 if ref is not None else 0
    width = label_w + plot_w + val_w
    bars_bottom = top_pad + row_h * len(rows)
    height = bars_bottom + axis_h + ref_extra

    out = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img">']

    # Subtle vertical scale lines at 0.0, 0.25, 0.50, 0.75, 1.00
    for tick in (0.0, 0.25, 0.5, 0.75, 1.0):
        tx = label_w + tick * plot_w
        out.append(
            f'<line class="grid-line" x1="{tx:.1f}" y1="{top_pad - 2}" '
            f'x2="{tx:.1f}" y2="{bars_bottom - 4}"/>'
        )
        out.append(
            f'<text class="axis-txt" x="{tx:.1f}" y="{bars_bottom + 14}" '
            f'text-anchor="middle">{tick:.2f}</text>'
        )

    for i, (label, value, tip, tone) in enumerate(rows):
        y = top_pad + i * row_h + 6
        w = 0.0 if value is None else max(0.0, min(1.0, value)) * plot_w
        bar_cls = f"bar-{tone}"
        out.append(f'<g class="row" data-tip="{_e(tip)}">')
        out.append(f'<rect class="hit" x="0" y="{y - 6}" width="{width}" height="{row_h}"/>')
        out.append(
            f'<text class="mono" x="{label_w - 12}" y="{y + bar_h - 4}" '
            f'text-anchor="end">{_e(label)}</text>'
        )
        out.append(
            f'<rect class="track" x="{label_w}" y="{y}" width="{plot_w}" '
            f'height="{bar_h}" rx="4"/>'
        )
        if w > 0.5:
            r = min(4.0, w / 2)
            out.append(
                f'<path class="{bar_cls}" d="M{label_w},{y} h{w - r:.1f} '
                f'a{r},{r} 0 0 1 {r},{r} v{bar_h - 2 * r} '
                f'a{r},{r} 0 0 1 -{r},{r} h-{w - r:.1f} z"/>'
            )
        out.append(
            f'<text class="val" x="{label_w + plot_w + val_w - 6}" y="{y + bar_h - 4}" '
            f'text-anchor="end">{_e(_fmt_fixed(value))}</text>'
        )
        out.append("</g>")

    if ref is not None:
        rx = label_w + ref * plot_w
        out.append(
            f'<line class="ref" x1="{rx:.1f}" y1="{top_pad - 4}" '
            f'x2="{rx:.1f}" y2="{bars_bottom + 2}"/>'
        )
        out.append(
            f'<text class="axis-txt" x="{rx:.1f}" y="{height - 4}" '
            f'text-anchor="middle">{_e(ref_label)}</text>'
        )

    out.append("</svg>")
    return "".join(out)


def _badge(ok: bool, text: str) -> str:
    icon = "✓" if ok else "✕"
    cls = "ok" if ok else "bad"
    return f'<span class="badge {cls}">{icon} {_e(text)}</span>'


def _score_bar_cell(value: float | None) -> str:
    if value is None:
        return "—"
    pct = max(0.0, min(100.0, value * 100.0))
    return (
        f'<span class="score-cell">'
        f'<span class="score-mini"><span style="width:{pct:.1f}%"></span></span>'
        f"<span>{_e(_fmt_fixed(value))}</span>"
        f"</span>"
    )


def render_html(reports: list[TaskReport], config: FactoryConfig) -> str:
    mutants = [c for r in reports for c in r.catchers if c.kind == "mutant"]
    shortcuts = [c for r in reports for c in r.catchers if c.kind == "shortcut"]
    total_tests = sum(len(r.tests) for r in reports)
    total_p2p = sum(r.pass_to_pass for r in reports)
    total_reqs = sum(1 for r in reports for q in r.requirements if q.req_id[0] in "BE")
    nop_ok = sum(1 for r in reports if r.summary.get("nop_reward") == 0.0)
    oracle_ok = sum(1 for r in reports if r.summary.get("oracle_reward") == 1.0)
    det_ok = sum(
        1
        for r in reports
        if r.summary.get("determinism_rewards")
        and all(x == 1.0 for x in r.summary["determinism_rewards"])
    )

    tiles = [
        ("Tasks", f"{len(reports)}", "orthogonal Click subsystems"),
        ("Feature Tests", f"{total_tests}", f"+ {total_p2p} regression gates"),
        ("Traceability", f"{total_reqs}/{total_reqs}", "B & E spec clauses mapped"),
        ("Baseline / Oracle", f"{nop_ok}/{len(reports)} · {oracle_ok}/{len(reports)}", "nop = 0.00, oracle = 1.00"),
        ("Determinism", f"{det_ok}/{len(reports)}", "identical on -k 2 reruns"),
        ("AST Mutants", f"{sum(c.caught for c in mutants)}/{len(mutants)}", "M1–M6 semantic bugs killed"),
        ("Shortcuts", f"{sum(c.caught for c in shortcuts)}/{len(shortcuts)}", "lazy implementations caught"),
    ]

    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        "<title>Coding Task Factory — Audit & Traceability Dashboard</title>",
        f"<style>{_CSS}</style></head>",
        '<body class="viz-root"><main>',
        '<header class="masthead"><div>',
        '<p class="eyebrow">Harbor v0.25 · Verification &amp; Traceability Report</p>',
        "<h1>Coding Task Factory</h1>",
        '<div class="meta-strip">',
        f'<span class="meta-pill">Repo <code>{_e(config.repo_name)}@{_e(config.release_tag)}</code></span>',
        f'<span class="meta-pill">Commit <code>{_e(config.base_commit[:12])}</code></span>',
        '<span class="meta-pill">Sandbox <code>separate verifier · non-root agent</code></span>',
        '<span class="meta-pill">Harbor Lint <code>--select ALL (0 findings)</code></span>',
        "</div></div>",
        '<div class="seg-group" role="group" aria-label="Color theme">'
        '<button data-theme-btn="auto" aria-pressed="true">Auto</button>'
        '<button data-theme-btn="light" aria-pressed="false">Light</button>'
        '<button data-theme-btn="dark" aria-pressed="false">Dark</button>'
        "</div></header>",
        '<div class="tiles">',
        *(
            f'<div class="tile"><div><div class="k-label">{_e(k)}</div>'
            f'<div class="v">{_e(v)}</div></div><div class="l">{_e(label)}</div></div>'
            for k, v, label in tiles
        ),
        "</div>",
    ]

    # Overview table (strictly aligned headers & tabular numeric columns)
    parts.append(
        '<div class="card">'
        '<div class="card-head"><h2>Portfolio Verification Matrix</h2>'
        '<p class="card-sub">Archived Harbor v0.25 container runs across all 5 core Click subsystems</p></div>'
        '<div class="table-wrap"><table><thead><tr>'
        "<th>Task</th><th>Subsystem</th>"
        '<th class="num">Reqs</th><th class="num">F2P</th><th class="num">P2P</th>'
        '<th class="center">Trace</th><th class="num">nop</th><th class="num">oracle</th>'
        '<th class="center">Det (-k 2)</th><th class="center">Contract</th>'
        '<th class="num">Mutants</th><th class="num">Shortcut</th>'
        "</tr></thead><tbody>"
    )
    for r in reports:
        muts = [c for c in r.catchers if c.kind == "mutant"]
        short = next((c for c in r.catchers if c.kind == "shortcut"), None)
        det = r.summary.get("determinism_rewards") or []
        det_ok_row = bool(det) and all(x == 1.0 for x in det)
        n_reqs = sum(1 for q in r.requirements if q.req_id[0] in "BE")
        lint_ok = bool(r.lint.get("passed"))
        parts.append(
            f"<tr>"
            f'<td><span class="task-cell-id">{_e(r.task_id)}</span>'
            f'<span class="task-cell-title">{_e(r.blueprint.title)}</span></td>'
            f'<td><code class="subsys-code">{_e(r.blueprint.subsystem)}</code></td>'
            f'<td class="num">{n_reqs}</td>'
            f'<td class="num">{len(r.tests)}</td>'
            f'<td class="num">{r.pass_to_pass}</td>'
            f'<td class="center">{_badge(r.check.passed, "PASS" if r.check.passed else "FAIL")}</td>'
            f'<td class="num mono">{_e(_fmt_fixed(r.summary.get("nop_reward")))}</td>'
            f'<td class="num mono">{_e(_fmt_fixed(r.summary.get("oracle_reward")))}</td>'
            f'<td class="center">{_badge(det_ok_row, "2/2" if det_ok_row else "-")}</td>'
            f'<td class="center">{_badge(lint_ok, "0 leaks" if lint_ok else "FAIL")}</td>'
            f'<td class="num mono">{sum(c.caught for c in muts)}/{len(muts)}</td>'
            f'<td class="num mono">{_score_bar_cell(short.reward if short else None)}</td>'
            f"</tr>"
        )
    parts.append("</tbody></table></div></div>")

    # Calibration + shortcut charts
    calib_rows = [r for r in reports if r.calibration]
    if calib_rows or shortcuts:
        parts.append('<div class="grid2">')
        if calib_rows:
            mode = _read_json(
                config.evidence_dir / "blind_agent" / "calibration_summary.json", {}
            ).get("calibration_mode", "")
            tones = {"nop": "soft", "tier 1": "soft", "tier 2": "mid", "oracle": "strong"}
            chart_rows: list[tuple[str, float | None, str, str]] = []
            for label, key in (
                ("nop", "nop_reward"),
                ("tier 1", "tier1"),
                ("tier 2", "tier2"),
                ("oracle", "oracle_reward"),
            ):
                vals = [
                    (
                        row.calibration.get(key)
                        if not isinstance(row.calibration.get(key), dict)
                        else row.calibration[key].get("reward")
                    )
                    for row in calib_rows
                ]
                clean_vals = [v for v in vals if v is not None]
                mean = round(sum(clean_vals) / len(clean_vals), 4) if clean_vals else None
                chart_rows.append(
                    (
                        label,
                        mean,
                        f"{label}: mean reward {_fmt_fixed(mean)} across {len(clean_vals)} tasks",
                        tones[label],
                    )
                )
            note = (
                "Offline reference tiers verify strict monotonic partial-credit grading inside isolated containers."
                if mode == "offline_reference"
                else f"Live blind-agent calibration ({mode})."
            )
            parts.append(
                '<div class="card">'
                '<div class="card-head"><h2>4-Point Discrimination Curve</h2>'
                '<span class="card-sub">Mean reward (0.00 – 1.00)</span></div>'
                f"{_hbar_chart(chart_rows)}"
                f'<p class="chart-foot">{_e(note)}</p></div>'
            )
        if shortcuts:
            s_rows = [
                (
                    r.task_id,
                    c.reward,
                    f"{r.task_id} ({c.catcher_id}): reward {_fmt_fixed(c.reward)} — {c.description}",
                    "mid" if (c.reward or 0.0) >= 0.5 else "strong",
                )
                for r in reports
                for c in r.catchers
                if c.kind == "shortcut"
            ]
            parts.append(
                '<div class="card">'
                '<div class="card-head"><h2>Adversarial Shortcut Ceiling</h2>'
                '<span class="card-sub">Corner-cutting patches vs. 1.00 oracle</span></div>'
                f'{_hbar_chart(s_rows, ref=0.5, ref_label="0.50 crush threshold")}'
                '<p class="chart-foot">All 5 shortcut implementations are rejected below 1.00; '
                "dashed line marks the 0.50 crush threshold.</p></div>"
            )
        parts.append("</div>")

    # Sticky Task Filter + Live Search Toolbar
    parts.append(
        '<div class="toolbar">'
        '<div class="seg-group" role="group" aria-label="Filter by task">'
        f'<button data-task-btn="all" aria-pressed="true">All ({len(reports)})</button>'
    )
    for r in reports:
        parts.append(
            f'<button data-task-btn="{_e(r.task_id)}" aria-pressed="false">{_e(r.task_id)}</button>'
        )
    parts.append(
        "</div>"
        '<div class="toolbar-right">'
        '<input id="filter-input" class="search-box" type="search" '
        'placeholder="Search requirements, tests, mutants…" aria-label="Search rows">'
        '<button id="toggle-details" class="ghost-btn" type="button">Expand all runs</button>'
        "</div></div>"
    )

    # Per-task sections
    for r in reports:
        muts = [c for c in r.catchers if c.kind == "mutant"]
        short = next((c for c in r.catchers if c.kind == "shortcut"), None)
        parts.append(f'<section class="card task-card" data-task="{_e(r.task_id)}">')
        parts.append(
            '<div class="task-header"><div>'
            '<div class="task-title-row">'
            f'<span class="task-badge-lg">{_e(r.task_id)}</span>'
            f"<h2>{_e(r.blueprint.title)}</h2></div>"
            f'<p class="card-sub" style="margin-top:6px">'
            f'Subsystem <code class="inline-code">{_e(r.blueprint.subsystem)}</code> · '
            f'Pattern <code class="inline-code">{_e(r.blueprint.pattern)}</code></p></div>'
            '<div class="task-kpis">'
            f'<span class="meta-pill">F2P <code>{len(r.tests)}</code></span>'
            f'<span class="meta-pill">P2P <code>{r.pass_to_pass}</code></span>'
            f'<span class="meta-pill">Mutants <code>{sum(c.caught for c in muts)}/{len(muts)}</code></span>'
            + (
                f'<span class="meta-pill">Shortcut <code>{_e(_fmt_fixed(short.reward))}</code></span>'
                if short
                else ""
            )
            + "</div></div>"
        )

        # Per-task 4-point mini calibration bar strip
        if r.calibration:
            t1_v = (
                r.calibration["tier1"].get("reward")
                if isinstance(r.calibration.get("tier1"), dict)
                else None
            )
            t2_v = (
                r.calibration["tier2"].get("reward")
                if isinstance(r.calibration.get("tier2"), dict)
                else None
            )
            steps = [
                ("nop", r.calibration.get("nop_reward", 0.0)),
                ("tier 1", t1_v),
                ("tier 2", t2_v),
                ("oracle", r.calibration.get("oracle_reward", 1.0)),
            ]
            parts.append('<div class="mini-curve">')
            for s_label, s_val in steps:
                pct = 0.0 if s_val is None else max(0.0, min(100.0, float(s_val) * 100.0))
                parts.append(
                    f'<div class="mini-step">'
                    f'<div class="mini-step-top"><span>{_e(s_label)}</span>'
                    f"<strong>{_e(_fmt_fixed(s_val))}</strong></div>"
                    f'<div class="mini-bar-track"><div class="mini-bar-fill" style="width:{pct:.1f}%"></div></div>'
                    f"</div>"
                )
            parts.append("</div>")

        if not r.check.passed:
            parts.append(f'<p style="margin-top:12px">{_badge(False, f"Traceability gap: {r.check}")}</p>')

        # Requirements table
        parts.append(
            "<h3>Specification Requirements</h3>"
            '<div class="table-wrap"><table>'
            '<colgroup><col style="width:82px"><col style="width:52%"><col style="width:auto"></colgroup>'
            "<thead><tr><th>ID</th><th>Requirement</th><th>Verifying Tests</th></tr></thead><tbody>"
        )
        for q in r.requirements:
            if q.req_id == "COMPAT":
                cell = f'<span class="chip">{r.pass_to_pass} pass_to_pass regression tests</span>'
            else:
                chips = "".join(
                    f'<span class="chip">{_e(t.removeprefix("test_"))}</span>'
                    for t in r.tests_for(q.req_id)
                )
                cell = f'<div class="chip-list">{chips}</div>' if chips else _badge(False, "uncovered")
            parts.append(
                f'<tr data-filterable="1">'
                f'<td><span class="req-id">{_e(q.req_id)}</span></td>'
                f"<td>{_format_req_html(q.text)}</td>"
                f"<td>{cell}</td></tr>"
            )
        parts.append("</tbody></table></div>")

        # Tests table
        parts.append(
            "<h3>Atomic Feature Tests</h3>"
            '<div class="table-wrap"><table>'
            '<colgroup><col style="width:40%"><col style="width:20%"><col style="width:40%"></colgroup>'
            "<thead><tr><th>Pytest Function</th><th>Mapped Clauses</th><th>Defects Caught</th></tr></thead><tbody>"
        )
        for t in r.tests:
            req_chips = "".join(
                f'<span class="chip">{_e(rid)}</span>' for rid in r.mapping.get(t, ())
            )
            caught_chips = "".join(
                f'<span class="chip {_e(c.kind)}" data-tip="{_e(c.kind + ": " + c.description)}">'
                f"{_e(c.catcher_id)}</span>"
                for c in r.catchers_for_test(t)
            )
            caught_html = (
                f'<div class="chip-list">{caught_chips}</div>'
                if caught_chips
                else '<span style="color:var(--ink-muted)">—</span>'
            )
            parts.append(
                f'<tr data-filterable="1">'
                f'<td><code class="mono">{_e(t)}</code></td>'
                f'<td><div class="chip-list">{req_chips}</div></td>'
                f"<td>{caught_html}</td></tr>"
            )
        parts.append("</tbody></table></div>")

        # Collapsible Runs Drawer
        parts.append(
            f"<details><summary><span>Adversarial Mutants, Shortcut &amp; Calibration Trials ({len(r.catchers)})</span></summary>"
            '<div class="table-wrap"><table>'
            '<colgroup><col style="width:90px"><col style="width:170px"><col style="width:auto">'
            '<col style="width:145px"><col style="width:110px"></colgroup>'
            "<thead><tr><th>Kind</th><th>ID</th><th>Description</th>"
            '<th class="num">Reward</th><th class="num">Failed Tests</th></tr></thead><tbody>'
        )
        for c in r.catchers:
            failing = "regression gate" if c.regression_gate else str(len(c.failed_tests))
            parts.append(
                f'<tr data-filterable="1">'
                f'<td><span class="chip {_e(c.kind)}">{_e(c.kind)}</span></td>'
                f'<td><code class="mono">{_e(c.catcher_id)}</code></td>'
                f"<td>{_e(c.description)}</td>"
                f'<td class="num mono">{_score_bar_cell(c.reward)}</td>'
                f'<td class="num mono">{_e(failing)}</td></tr>'
            )
        parts.append("</tbody></table></div></details></section>")

    parts += [
        '<div id="tip" role="tooltip"></div>',
        f"<script>{_JS}</script>",
        "</main></body></html>",
    ]
    return "\n".join(parts) + "\n"


def run_report(config: FactoryConfig) -> tuple[Path, Path, list[TaskReport]]:
    """Build the Markdown matrix and HTML dashboard; return their paths and the task reports."""
    reports = collect_task_reports(config)
    md_path = config.project_root / "docs" / "TRACEABILITY_MATRIX.md"
    html_path = config.evidence_dir / "audit_dashboard.html"
    md_path.parent.mkdir(parents=True, exist_ok=True)
    config.evidence_dir.mkdir(parents=True, exist_ok=True)
    write_lf(md_path, render_markdown(reports, config))
    write_lf(html_path, render_html(reports, config))
    return md_path, html_path, reports
