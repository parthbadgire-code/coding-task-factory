"""Assemble the GitHub Pages site into an output folder.

Copies the landing page, the audit dashboard and the evidence JSON. The
dashboard gets a link back to the landing page and the shared theme
setting added on the way; the committed dashboard file is left as is so
the CI determinism check still compares it byte for byte.

    python site/build.py _site
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "validation_evidence"

EVIDENCE_FILES = [
    EVIDENCE / "summary_report.json",
    EVIDENCE / "mutation_report.json",
    EVIDENCE / "shortcut_audit_report.json",
    EVIDENCE / "blind_agent" / "calibration_summary.json",
]

BACK_LINK = (
    '<a class="ctf-back" href="./">Back to project page</a>\n'
)

DASHBOARD_EXTRA = """<style>
.ctf-back{display:inline-block;margin:0 0 14px;font-size:12.5px;color:var(--ink-secondary);text-decoration:none}
.ctf-back:hover{color:var(--ink)}
</style>
<script>
(function(){
  var root=document.documentElement,t=localStorage.getItem("ctf-theme");
  if(t==="light"||t==="dark"){root.setAttribute("data-theme",t);}
  document.querySelectorAll("[data-theme-btn]").forEach(function(b){
    if(t){b.setAttribute("aria-pressed",String(b.getAttribute("data-theme-btn")===t));}
    b.addEventListener("click",function(){localStorage.setItem("ctf-theme",b.getAttribute("data-theme-btn"));});
  });
})();
</script>
"""


def build(out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    (out / "evidence").mkdir(parents=True)

    shutil.copy(ROOT / "site" / "index.html", out / "index.html")
    for f in EVIDENCE_FILES:
        shutil.copy(f, out / "evidence" / f.name)

    html = (EVIDENCE / "audit_dashboard.html").read_text(encoding="utf-8")
    anchor = '<p class="eyebrow">'
    if html.count(anchor) != 1 or html.count("</body>") != 1:
        raise SystemExit("dashboard layout changed; update site/build.py")
    html = html.replace(anchor, BACK_LINK + anchor).replace("</body>", DASHBOARD_EXTRA + "</body>")
    (out / "dashboard.html").write_text(html, encoding="utf-8")

    (out / ".nojekyll").touch()


if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else "_site"))
