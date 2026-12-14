"""Verify the published benchmark offline: no API key, no Docker, no network.

1. Re-grades every stored reply in reports/eval_results.json with the real grader (src/trialgraph/grader.py)
   against the frozen benchmark answers in data/qa/tier_a.json, and checks each record's verdict.
2. Recomputes the summary (the tables and chart inputs) from the regraded records and checks it equals the
   stored summary.
3. Checks every claim in claims.json against its evidence file.
4. Runs scripts/fill_article.py --check and the unit tests that need no HydraDB.

Prints one PASS/FAIL line per check and exits non-zero on any failure.
Usage: .venv/bin/python scripts/verify.py
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("HF_HUB_OFFLINE", "1")

OFFLINE_TESTS = [
    "tests/test_grader.py", "tests/test_fill_article.py", "tests/test_vector_fairness.py",
    "tests/test_compare.py", "tests/test_benchmark_api.py", "tests/test_schema.py", "tests/test_claims.py",
    "tests/test_llm_cache.py",
]
results: list[tuple[bool, str]] = []


def check(ok: bool, label: str) -> bool:
    results.append((ok, label))
    print(f"{'PASS' if ok else 'FAIL'}  {label}", flush=True)
    return ok


def load_qa() -> dict:
    from trialgraph.data_loader import QAItem

    data = json.loads((ROOT / "data/qa/tier_a.json").read_text())
    return {d["id"]: QAItem(**d) for d in data["items"]}


def get(d, path: str):
    """Follow a dotted path; a final '#len' segment gives the length of the list it reaches."""
    for part in path.split("."):
        d = len(d) if part == "#len" else d[part]
    return d


def fmt(value, display: str) -> str:
    """Render value the way its display string is written (percent, ms, $ or a plain number)."""
    if display.endswith("%"):
        return f"{float(value) * 100:.1f}%"
    if display.endswith(" ms"):
        return f"{float(value):.0f} ms"
    if display.startswith("$"):
        return f"${float(value):.5f}"
    decimals = len(display.split(".")[1]) if "." in display else 0
    return f"{float(value):.{decimals}f}"


def same(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        if a is None or b is None:
            return a is b
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9) or (math.isnan(a) and math.isnan(b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    return a == b


def regrade(data: dict) -> list[dict]:
    from trialgraph.grader import grade_deterministic

    qa = load_qa()
    regraded, mismatches, missing = [], [], 0
    for rec in data["records"]:
        item = qa.get(rec["id"])
        if item is None:
            missing += 1
            continue
        if rec.get("error"):
            regraded.append(dict(rec))
            continue
        g = grade_deterministic(item, rec["reply"])
        if (g.correct, g.kind) != (rec["correct"], rec["kind"]):
            mismatches.append(f"{rec['system']}:{rec['id']}")
        regraded.append({**rec, "correct": g.correct, "kind": g.kind})
    n = len(data["records"])
    check(missing == 0, f"every record's question is in data/qa/tier_a.json ({n - missing}/{n})")
    check(not mismatches, f"re-graded {n} stored replies with the real grader; {len(mismatches)} verdicts differ"
          + (f": {', '.join(mismatches[:5])}" if mismatches else ""))
    judged = sum(bool(r.get("judged_by_llm")) for r in data["records"])
    check(judged == 0, f"no stored verdict came from an LLM judge ({judged} did)")
    return regraded


def summary(data: dict, regraded: list[dict]) -> None:
    from trialgraph.eval_runner import LABELS, summarize

    fresh = summarize(regraded)
    for system, stored in data["summary"].items():
        check(same(fresh.get(system), stored),
              f"summary for {LABELS[system]} recomputed from the records equals the stored summary "
              f"(accuracy {stored['accuracy'] * 100:.1f}%)")


def claims(data: dict) -> None:
    spec = importlib.util.spec_from_file_location("fill_article", ROOT / "scripts/fill_article.py")
    fa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fa)
    sources = {"reports/eval_results.json": {**data, "derived": fa.derived(data)}}
    for c in json.loads((ROOT / "claims.json").read_text())["claims"]:
        src = sources.get(c["evidence_file"])
        if src is None:
            src = sources[c["evidence_file"]] = json.loads((ROOT / c["evidence_file"]).read_text())
        try:
            actual = get(src, c["json_path"])
        except (KeyError, TypeError):
            check(False, f"claim {c['id']}: {c['json_path']} not found in {c['evidence_file']}")
            continue
        ok = same(actual, c["value"]) and fmt(actual, c["display"]) == c["display"]
        check(ok, f"claim {c['id']}: {c['display']} ({c['evidence_file']} {c['json_path']})")


def run(cmd: list[str], label: str) -> None:
    env = {**os.environ, "TRIALGRAPH_OFFLINE": "1", "HF_HUB_OFFLINE": "1"}
    p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    tail = (p.stdout.strip().splitlines() or [""])[-1]
    check(p.returncode == 0, f"{label}: {tail}")


def main() -> int:
    start = time.perf_counter()
    data = json.loads((ROOT / "reports/eval_results.json").read_text())
    regraded = regrade(data)
    summary(data, regraded)
    claims(data)
    run([sys.executable, "scripts/fill_article.py", "--check"], "article and README numbers trace to eval_results.json")
    run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *OFFLINE_TESTS],
        "offline unit tests (no HydraDB, no API key)")
    failed = sum(not ok for ok, _ in results)
    print(f"\n{'PASS' if not failed else 'FAIL'}: {len(results) - failed}/{len(results)} checks passed "
          f"in {time.perf_counter() - start:.1f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
