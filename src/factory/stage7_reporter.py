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
            if tier in row:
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
        return f"{value:.4g}" if value not in (0.0, 1.0) else f"{value:.1f}"
    return str(value)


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


# HTML

_CSS = """
.viz-root{color-scheme:light;--surface-0:#f7f7f5;--surface-1:#ffffff;--text-primary:#191919;
--text-secondary:#666666;--rule:#e3e3e0;--series-1:#257de0;--track:#ececea;--good:#008a17;--critical:#d93a3b}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;
--surface-0:#111111;--surface-1:#191919;--text-primary:#efefef;--text-secondary:#9c9c9c;--rule:#2f2f2f;
--series-1:#338ced;--track:#2a2a2a;--good:#0aac23;--critical:#eb6263}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--surface-0:#111111;--surface-1:#191919;--text-primary:#efefef;
--text-secondary:#9c9c9c;--rule:#2f2f2f;--series-1:#338ced;--track:#2a2a2a;--good:#0aac23;--critical:#eb6263}
*{box-sizing:border-box}body{margin:0}
.viz-root{background:var(--surface-0);color:var(--text-primary);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;min-height:100vh}
main{max-width:1180px;margin:0 auto;padding:32px 24px 64px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:0 0 12px}h3{font-size:14px;margin:20px 0 8px;color:var(--text-secondary);text-transform:uppercase;letter-spacing:.04em}
.sub{color:var(--text-secondary);margin:0 0 24px}code{font:12.5px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin-bottom:24px}
.tile{background:var(--surface-1);border:1px solid var(--rule);border-radius:10px;padding:14px 16px}
.tile .v{font-size:26px;font-weight:650;font-variant-numeric:tabular-nums}.tile .l{color:var(--text-secondary);font-size:12.5px}
.card{background:var(--surface-1);border:1px solid var(--rule);border-radius:12px;padding:20px;margin-bottom:20px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:20px}@media (max-width:860px){.grid2{grid-template-columns:1fr}}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--rule);vertical-align:top}
th{color:var(--text-secondary);font-weight:600;font-size:12px}td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
.ok::before{content:"✓ ";color:var(--good)}.bad::before{content:"✕ ";color:var(--critical)}
.chip{display:inline-block;border:1px solid var(--rule);border-radius:6px;padding:0 5px;margin:1px 2px 1px 0;font:11.5px/1.6 ui-monospace,Menlo,monospace;white-space:nowrap}
details{margin-top:8px}summary{cursor:pointer;color:var(--text-secondary);font-weight:600}
.controls{display:flex;gap:8px;align-items:center;margin-bottom:16px;flex-wrap:wrap}
.controls button{background:var(--surface-1);color:var(--text-primary);border:1px solid var(--rule);border-radius:8px;padding:5px 12px;font:inherit;cursor:pointer}
.controls button[aria-pressed="true"]{border-color:var(--series-1);box-shadow:inset 0 0 0 1px var(--series-1)}
svg text{fill:var(--text-secondary);font-size:12px}svg .val{fill:var(--text-primary);font-variant-numeric:tabular-nums}
svg .bar{fill:var(--series-1)}svg .track{fill:var(--track)}svg .ref{stroke:var(--text-secondary);stroke-dasharray:3 3}
svg .hit{fill:transparent}svg g.row:hover .bar{opacity:.8}
#tip{position:fixed;pointer-events:none;background:var(--surface-1);color:var(--text-primary);border:1px solid var(--rule);border-radius:8px;padding:6px 10px;font-size:12.5px;box-shadow:0 4px 16px rgba(0,0,0,.12);display:none;z-index:9}
"""

_JS = """
(function(){var tip=document.getElementById('tip');
document.querySelectorAll('[data-tip]').forEach(function(el){
el.addEventListener('mousemove',function(e){tip.textContent=el.getAttribute('data-tip');tip.style.display='block';
tip.style.left=(e.clientX+14)+'px';tip.style.top=(e.clientY+14)+'px';});
el.addEventListener('mouseleave',function(){tip.style.display='none';});});
var root=document.documentElement;document.querySelectorAll('[data-theme-btn]').forEach(function(b){
b.addEventListener('click',function(){var t=b.getAttribute('data-theme-btn');if(t==='auto'){root.removeAttribute('data-theme');}else{root.setAttribute('data-theme',t);}
document.querySelectorAll('[data-theme-btn]').forEach(function(x){x.setAttribute('aria-pressed',String(x===b));});});});
document.querySelectorAll('[data-task-btn]').forEach(function(b){b.addEventListener('click',function(){var id=b.getAttribute('data-task-btn');
document.querySelectorAll('[data-task]').forEach(function(s){s.hidden=!(id==='all'||s.getAttribute('data-task')===id);});
document.querySelectorAll('[data-task-btn]').forEach(function(x){x.setAttribute('aria-pressed',String(x===b));});});});})();
"""


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _hbar_chart(rows: list[tuple[str, float | None, str]], *, ref: float | None = None, ref_label: str = "") -> str:
    """Single-series horizontal bar chart (0..1 scale) with direct labels and hover tooltips."""
    label_w, plot_w, val_w, row_h, bar_h = 150, 300, 56, 30, 16
    width = label_w + plot_w + val_w
    height = row_h * len(rows) + (18 if ref is not None else 6)
    out = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" style="max-width:{width}px">']
    for i, (label, value, tip) in enumerate(rows):
        y = i * row_h + 6
        w = 0.0 if value is None else max(0.0, min(1.0, value)) * plot_w
        out.append(f'<g class="row" data-tip="{_e(tip)}">')
        out.append(f'<rect class="hit" x="0" y="{y - 6}" width="{width}" height="{row_h}"/>')
        out.append(f'<text x="{label_w - 8}" y="{y + bar_h - 4}" text-anchor="end">{_e(label)}</text>')
        out.append(f'<rect class="track" x="{label_w}" y="{y}" width="{plot_w}" height="{bar_h}" rx="4"/>')
        if w > 0:
            # square at the baseline, 4px rounded data-end
            r = min(4.0, w / 2)
            out.append(
                f'<path class="bar" d="M{label_w},{y} h{w - r:.1f} a{r},{r} 0 0 1 {r},{r} v{bar_h - 2 * r} '
                f'a{r},{r} 0 0 1 -{r},{r} h-{w - r:.1f} z"/>'
            )
        out.append(f'<text class="val" x="{label_w + plot_w + 8}" y="{y + bar_h - 4}">{_e(_fmt(value))}</text>')
        out.append("</g>")
    if ref is not None:
        x = label_w + ref * plot_w
        out.append(f'<line class="ref" x1="{x}" y1="0" x2="{x}" y2="{height - 14}"/>')
        out.append(f'<text x="{x}" y="{height - 2}" text-anchor="middle">{_e(ref_label)}</text>')
    out.append("</svg>")
    return "".join(out)


def _status(ok: bool, text: str) -> str:
    return f'<span class="{"ok" if ok else "bad"}">{_e(text)}</span>'


def render_html(reports: list[TaskReport], config: FactoryConfig) -> str:
    mutants = [c for r in reports for c in r.catchers if c.kind == "mutant"]
    shortcuts = [c for r in reports for c in r.catchers if c.kind == "shortcut"]
    total_tests = sum(len(r.tests) for r in reports)
    total_reqs = sum(1 for r in reports for q in r.requirements if q.req_id[0] in "BE")
    nop_ok = sum(1 for r in reports if r.summary.get("nop_reward") == 0.0)
    oracle_ok = sum(1 for r in reports if r.summary.get("oracle_reward") == 1.0)
    det_ok = sum(1 for r in reports if r.summary.get("determinism_rewards") and all(x == 1.0 for x in r.summary["determinism_rewards"]))

    tiles = [
        (f"{len(reports)}", "tasks, one Click subsystem each"),
        (f"{total_tests}", "fail_to_pass feature tests"),
        (f"{total_reqs}", "spec requirements, all traced"),
        (f"{nop_ok}/{len(reports)}, {oracle_ok}/{len(reports)}", "nop = 0.0, oracle = 1.0"),
        (f"{det_ok}/{len(reports)}", "deterministic (-k 2)"),
        (f"{sum(c.caught for c in mutants)}/{len(mutants)}", "AST mutants caught"),
        (f"{sum(c.caught for c in shortcuts)}/{len(shortcuts)}", "shortcut patches caught"),
    ]

    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        "<title>Coding Task Factory: audit dashboard</title>",
        f"<style>{_CSS}</style></head>",
        '<body class="viz-root"><main>',
        "<h1>Coding Task Factory: audit dashboard</h1>",
        f'<p class="sub">Target <code>{_e(config.repo_name)}</code> @ <code>{_e(config.release_tag)}</code> '
        f"(<code>{_e(config.base_commit[:12])}</code>) - generated by <code>factory report</code> from archived Harbor evidence</p>",
        '<div class="controls"><span class="sub" style="margin:0">Task</span>',
        '<button data-task-btn="all" aria-pressed="true">All</button>',
        *(f'<button data-task-btn="{_e(r.task_id)}" aria-pressed="false">{_e(r.task_id)}</button>' for r in reports),
        '<span style="flex:1"></span><button data-theme-btn="auto" aria-pressed="true">Auto</button>'
        '<button data-theme-btn="light" aria-pressed="false">Light</button>'
        '<button data-theme-btn="dark" aria-pressed="false">Dark</button></div>',
        '<div class="tiles">',
        *(f'<div class="tile"><div class="v">{_e(v)}</div><div class="l">{_e(label)}</div></div>' for v, label in tiles),
        "</div>",
    ]

    # Overview table
    parts.append('<div class="card"><h2>Task overview</h2><table><thead><tr><th>Task</th><th>Subsystem</th>'
                 "<th>Tests</th><th>Requirements</th><th>nop</th><th>oracle</th><th>Determinism</th>"
                 "<th>Contract lint</th><th>Mutants</th><th>Shortcut</th></tr></thead><tbody>")
    for r in reports:
        muts = [c for c in r.catchers if c.kind == "mutant"]
        short = next((c for c in r.catchers if c.kind == "shortcut"), None)
        det = r.summary.get("determinism_rewards") or []
        parts.append(
            f"<tr><td><code>{_e(r.task_id)}</code><br>{_e(r.blueprint.title)}</td><td><code>{_e(r.blueprint.subsystem)}</code></td>"
            f'<td class="num">{len(r.tests)}</td><td>{_status(r.check.passed, "traced")}</td>'
            f'<td class="num">{_e(_fmt(r.summary.get("nop_reward")))}</td><td class="num">{_e(_fmt(r.summary.get("oracle_reward")))}</td>'
            f'<td class="num">{_e(det or "-")}</td><td>{_status(bool(r.lint.get("passed")), "pass" if r.lint.get("passed") else "fail")}</td>'
            f'<td class="num">{sum(c.caught for c in muts)}/{len(muts)}</td>'
            f'<td class="num">{_e(_fmt(short.reward)) if short else "-"}</td></tr>'
        )
    parts.append("</tbody></table></div>")

    # Calibration + shortcut charts
    calib_rows = [r for r in reports if r.calibration]
    parts.append('<div class="grid2">')
    if calib_rows:
        mode = _read_json(config.evidence_dir / "blind_agent" / "calibration_summary.json", {}).get("calibration_mode", "")
        chart_rows: list[tuple[str, float | None, str]] = []
        for label, key in (("nop", "nop_reward"), ("tier 1", "tier1"), ("tier 2", "tier2"), ("oracle", "oracle_reward")):
            vals = [
                (row.calibration.get(key) if not isinstance(row.calibration.get(key), dict) else row.calibration[key].get("reward"))
                for row in calib_rows
            ]
            vals = [v for v in vals if v is not None]
            mean = round(sum(vals) / len(vals), 4) if vals else None
            chart_rows.append((label, mean, f"{label}: mean reward {_fmt(mean)} across {len(vals)} tasks"))
        note = (
            "Tiers are scripted reference implementations with known gaps (offline calibration), not live models."
            if mode == "offline_reference"
            else f"Calibration mode: {mode}"
        )
        parts.append(f'<div class="card"><h2>Calibration (mean reward)</h2>{_hbar_chart(chart_rows)}'
                     f'<p class="sub" style="margin:8px 0 0">{_e(note)}</p></div>')
    if shortcuts:
        rows = [
            (r.task_id, c.reward, f"{r.task_id} {c.catcher_id}: reward {_fmt(c.reward)}")
            for r in reports for c in r.catchers if c.kind == "shortcut"
        ]
        parts.append(f'<div class="card"><h2>Shortcut patch reward</h2>'
                     f'{_hbar_chart(rows, ref=0.5, ref_label="0.5 crush line")}'
                     '<p class="sub" style="margin:8px 0 0">Every shortcut must score below the oracle (1.0); '
                     "below 0.5 counts as crushed.</p></div>")
    parts.append("</div>")

    # Per-task sections
    for r in reports:
        parts.append(f'<section class="card" data-task="{_e(r.task_id)}"><h2><code>{_e(r.task_id)}</code> {_e(r.blueprint.title)}</h2>')
        parts.append(f'<p class="sub" style="margin:0">{_e(r.blueprint.subsystem)}, {_e(r.blueprint.pattern)}, '
                     f"{len(r.tests)} feature tests, {r.pass_to_pass} regression tests</p>")
        if not r.check.passed:
            parts.append(f'<p class="bad">Traceability check failed: {_e(r.check)}</p>')
        parts.append("<h3>Requirements</h3><table><thead><tr><th>ID</th><th>Requirement</th><th>Tests</th></tr></thead><tbody>")
        for q in r.requirements:
            if q.req_id == "COMPAT":
                cell = f"{r.pass_to_pass} pass_to_pass regression tests"
            else:
                cell = "".join(f'<span class="chip">{_e(t.removeprefix("test_"))}</span>' for t in r.tests_for(q.req_id)) or '<span class="bad">uncovered</span>'
            parts.append(f"<tr><td><code>{_e(q.req_id)}</code></td><td>{_e(q.text)}</td><td>{cell}</td></tr>")
        parts.append("</tbody></table>")
        parts.append("<h3>Tests</h3><table><thead><tr><th>Test</th><th>Requirements</th><th>Caught</th></tr></thead><tbody>")
        for t in r.tests:
            caught = "".join(
                f'<span class="chip" data-tip="{_e(c.kind + ": " + c.description)}">{_e(c.catcher_id)}</span>'
                for c in r.catchers_for_test(t)
            ) or "-"
            parts.append(f"<tr><td><code>{_e(t)}</code></td><td>{_e(', '.join(r.mapping.get(t, ())))}</td><td>{caught}</td></tr>")
        parts.append("</tbody></table>")
        parts.append("<details><summary>Mutants, shortcut and calibration runs</summary><table><thead><tr><th>Kind</th><th>ID</th>"
                     "<th>Description</th><th>Reward</th><th>Failing tests</th></tr></thead><tbody>")
        for c in r.catchers:
            failing = "regression gate" if c.regression_gate else str(len(c.failed_tests))
            parts.append(f"<tr><td>{_e(c.kind)}</td><td><code>{_e(c.catcher_id)}</code></td><td>{_e(c.description)}</td>"
                         f'<td class="num">{_status(c.caught, _fmt(c.reward))}</td><td class="num">{_e(failing)}</td></tr>')
        parts.append("</tbody></table></details></section>")

    parts += ['<div id="tip" role="tooltip"></div>', f"<script>{_JS}</script>", "</main></body></html>"]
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
