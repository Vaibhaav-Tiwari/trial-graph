"""Build the amendments-per-variable file for an indication (Shape A W5.2).

For each trial with eligibility versions on disk, normalize every eligibility state with the W2 normalizer
(rules, then the SelfGraph extractor, cache-first under a hard budget) and diff consecutive states per
(variable, kind). Writes ``<out>`` with one Amendment per change, the trial's coverage label, and run stats.

    .venv/bin/python scripts/build_amendments.py <nct_list.txt> <out.json> [--budget 2.0] [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import datetime
import json
import subprocess
import sys
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trialgraph.amendments import COUNTED, diff_states, eligibility_states, normalize_state
from trialgraph.contracts import Evidence
from trialgraph.coverage import coverage_of
from trialgraph.criteria import extract as X
from trialgraph.criteria import split_clauses
from trialgraph.criteria.normalize import normalize_clauses


async def _normalized_lookup(clauses: list[tuple[str, str]], *, live: bool, budget: float, stats: dict):
    cache = X.ExtractCache()
    items = [(t, k, Evidence(nct_id="history", quote=t, section="eligibility")) for k, t in clauses]
    if live:
        extract = partial(X.extract_clauses, llm=X.ExtractionLLM(), cache=cache, budget_usd=budget, stats=stats)
    else:
        fp = X.extractor_fingerprint(X.DEFAULT_MODEL)

        async def extract(sub):
            return [X._props(cache.get(X.clause_key(t, k), fp), k, ev) for t, k, ev in sub]
    out = await normalize_clauses(items, extract=extract)
    return {(k, t): props for (k, t), props in zip(clauses, out, strict=True)}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("ncts", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--budget", type=float, default=2.0)
    ap.add_argument("--dry-run", action="store_true", help="cache only: clauses not cached stay unparsed")
    args = ap.parse_args(argv)
    ids = [line.strip() for line in args.ncts.read_text().splitlines() if line.strip()]
    pairs = {n: eligibility_states(n) for n in ids}
    clauses = sorted({(k, t) for ps in pairs.values() for a, b in ps for st in (a, b) for k, t in split_clauses(st.text)})
    stats: dict = {}
    lookup = asyncio.run(_normalized_lookup(clauses, live=not args.dry_run, budget=args.budget, stats=stats))

    def normalize(text, kind, ev):
        return [p.model_copy(update={"evidence": ev}) for p in lookup[(kind, text)]]

    amendments, trials = [], {}
    for nct, ps in pairs.items():
        label = coverage_of(nct)[0]
        trials[nct] = {"coverage": label, "pairs": len(ps)}
        for a, b in ps:
            old = normalize_state(nct, a.version, a.date, a.text, normalize=normalize)
            new = normalize_state(nct, b.version, b.date, b.text, normalize=normalize)
            amendments += diff_states(old, new, coverage=label)
    counted = [a for a in amendments if a.change in COUNTED]
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], check=False, capture_output=True, text=True,
                            cwd=ROOT).stdout.strip()
    doc = {
        "version": "ckd-amendments-v1",
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "source": {"nct_list": str(args.ncts), "history_dir": str(__import__("trialgraph.coverage").coverage.default_history_dir()),
                   "trials": len(ids), "trials_with_pairs": sum(1 for p in pairs.values() if p),
                   "pairs": sum(len(p) for p in pairs.values()), "clauses": len(clauses)},
        "normalizer": {"git_commit": commit, "extractor_fingerprint": X.extractor_fingerprint(X.DEFAULT_MODEL),
                       "live_extraction": stats},
        "summary": {"amendments": len(amendments), "counted": len(counted),
                    "by_change": dict(collections.Counter(a.change for a in amendments)),
                    "trials_with_counted": len({a.nct_id for a in counted}),
                    "top_variables": collections.Counter(a.variable for a in counted).most_common(15)},
        "trials": trials,
        "amendments": [a.model_dump(mode="json") for a in amendments],
    }
    args.out.write_text(json.dumps(doc, ensure_ascii=False))
    print(json.dumps(doc["summary"], indent=1), "\nlive extraction:", stats)


if __name__ == "__main__":
    main()
