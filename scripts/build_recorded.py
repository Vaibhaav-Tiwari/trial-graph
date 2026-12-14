"""Build the hosted demo: the web UI as static files, answering from deploy/recorded/ (scripts/record_demo.py).

    .venv/bin/python scripts/build_recorded.py [--out dist]

Output: web/ with web/recorded.js loaded before app.js, the recordings under /_recorded/, the repo's published
reports under /reports/ (the files the pages link to, verbatim), and vercel.json. No server, database or model key is
involved; `vercel deploy dist` publishes it. Fails if a recording contains an internal name, or if index.html
loads a local file the build does not have.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record_demo import LEAK, ROOT

RECORDED = ROOT / "deploy" / "recorded"
REPORTS = ("eval_summary.md", "eval_results.json", "eval_v2_results.json")
# Pages that say Compare runs "live": in the hosted demo it replays a recording.
WORDING = [
    ("The last columns show the live app's system (v2) on the same question; Compare runs it live.",
     "The last columns show the live app's system (v2) on the same question; Compare shows its recorded answer."),
    (">Compare live</a>", ">Compare (recorded)</a>"),
]


def missing_assets(out: Path) -> list[str]:
    """Local files index.html loads (src/href) that are not in the build, e.g. a directory a gitignore kept out."""
    html = (out / "index.html").read_text()
    refs = re.findall(r"""(?:src|href)=["']([^"'#?]+)""", html)
    local = {r.lstrip("/") for r in refs if not re.match(r"(https?:|data:|mailto:|//)", r) and r.strip("/")}
    return sorted(r for r in local if not (out / r).is_file())


def bust_cache(out: Path) -> None:
    """Tag every local script and stylesheet in index.html with ?v=<content hash>, so during a deploy switch a page
    never pairs new HTML with an old cached copy of app.js or style.css (a changed file gets a new URL)."""
    html = (out / "index.html").read_text()

    def tag(m: re.Match[str]) -> str:
        attr, path = m.group(1), m.group(2)
        digest = hashlib.sha256((out / path.lstrip("/")).read_bytes()).hexdigest()[:10]
        return f'{attr}="{path}?v={digest}"'

    html = re.sub(r'(src|href)="((?!https?:|data:|//|#)[^"?#]+\.(?:js|css))"', tag, html)
    (out / "index.html").write_text(html)


def build(out: Path) -> None:
    index = json.loads((RECORDED / "index.json").read_text())
    if "meta" not in index:
        sys.exit("deploy/recorded/index.json has no meta: run scripts/record_demo.py to the end first")
    link = out / ".vercel" / "project.json"  # `vercel link` state survives a rebuild
    saved = link.read_bytes() if link.exists() else None
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "web", out)
    if saved:
        link.parent.mkdir()
        link.write_bytes(saved)
    html = (out / "index.html").read_text()
    tag = '<script src="graph.js"></script>'
    assert html.count(tag) == 1
    (out / "index.html").write_text(html.replace(tag, '<script src="recorded.js"></script>\n  ' + tag))
    app = (out / "app.js").read_text()
    for old, new in WORDING:
        assert app.count(old) == 1, old
        app = app.replace(old, new)
    (out / "app.js").write_text(app)
    shutil.copytree(RECORDED, out / "_recorded")
    (out / "reports" / "charts").mkdir(parents=True)
    for name in REPORTS:
        shutil.copy(ROOT / "reports" / name, out / "reports" / name)
    for chart in json.loads((RECORDED / "get" / "reports_charts.json").read_text()):
        shutil.copy(ROOT / "reports" / "charts" / chart, out / "reports" / "charts" / chart)
    shutil.copy(ROOT / "deploy" / "vercel.json", out / "vercel.json")
    # The picker's question list, exactly as the live server's GET /benchmark/questions returns it: a small file, so
    # the hosted page never downloads the 4.7 MB results file for it. Generated, not recorded.
    sys.path.insert(0, str(ROOT / "src"))
    from trialgraph.benchmark_api import EvalResults, questions_view

    (out / "_recorded" / "get" / "benchmark_questions.json").write_text(json.dumps(
        questions_view(EvalResults(ROOT / "reports" / "eval_results.json")), ensure_ascii=False, separators=(",", ":")))
    # The recordings only: the UI code is the repo's, and tests/e2e checks the text it renders.
    leaks = [f"{p.relative_to(out)}: {m.group(0)!r}" for p in (out / "_recorded").rglob("*.json")
             if (m := LEAK.search(p.read_text()))]
    if leaks:
        sys.exit("internal names in the build:\n" + "\n".join(leaks))
    if missing := missing_assets(out):
        sys.exit("index.html references files the build does not have (not committed?):\n" + "\n".join(missing))
    bust_cache(out)
    meta = index["meta"]
    print(f"built {out}: {meta['questions']} questions, {meta['comparisons']} comparisons, "
          f"recorded {meta['recorded_at']} at {meta['commit'][:7]}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    build(ap.parse_args().out)
