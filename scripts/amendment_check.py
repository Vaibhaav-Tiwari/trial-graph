"""Exploratory held-out check (Shape A W5.3): do the draft check's flags point at variables trials later amend?

For n >= 10 held-out trials with "full eligibility history" (W5.1) and at least one eligibility change:
- the draft is the trial's version-0 eligibility text, checked with ``before`` = its version-0 date, so precedents
  are only trials first posted earlier and only amendments dated earlier count (no leakage);
- a draft variable is flagged when the draft is stricter than >= 80% of comparable precedents, or when any precedent
  amended that variable;
- the trial's own later counted amendments (W5.2) are the outcome.

Reported: flags that were later amended (hit rate, Wilson 95%) next to the base rate (share of all draft variables
that were later amended). Labelled "exploratory": a small, non-random sample of trials with history, no claim
beyond it.

    .venv/bin/python scripts/amendment_check.py <amendments.json> [--n 20] [--seed 1214] [--out reports/amendment_check.json]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

STRICTER = 0.8


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float | None, float | None]:
    if n == 0:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(c - h, 6), round(c + h, 6)


def flagged_variables(criteria) -> set[str]:
    """Draft variables the check flags: stricter than >= 80% of comparable precedents, or amended by precedents."""
    out = set()
    for c in criteria:
        if (c.position is not None and c.position.stricter_than >= STRICTER) or (c.amended and c.amended.value):
            out.add(c.draft.variable)
    return out


def score(trials: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    flagged = hits = drafted = drafted_amended = 0
    for t in trials:
        draft, flags, later = set(t["draft_variables"]), set(t["flagged"]), set(t["amended_later"])
        h = sorted(flags & later)
        rows.append({**t, "hits": h})
        flagged += len(flags)
        hits += len(h)
        drafted += len(draft)
        drafted_amended += len(draft & later)
    return {
        "label": "exploratory",
        "n_trials": len(trials), "flagged": flagged, "flagged_and_amended": hits,
        "hit_rate": hits / flagged if flagged else None, "hit_rate_ci": wilson(hits, flagged),
        "draft_variables": drafted, "draft_variables_amended": drafted_amended,
        "base_rate": drafted_amended / drafted if drafted else None, "base_rate_ci": wilson(drafted_amended, drafted),
        "trials": rows,
    }


def held_out(amendments_doc: dict[str, Any], n: int, seed: int) -> list[str]:
    """Trials with full eligibility history and at least one diffable version pair, deterministic sample."""
    pool = sorted(nct for nct, t in amendments_doc["trials"].items() if t["coverage"] == "full eligibility history" and t["pairs"])
    return sorted(random.Random(seed).sample(pool, min(n, len(pool))))


async def _run(amendments_doc: dict[str, Any], ncts: list[str]) -> list[dict[str, Any]]:
    from trialgraph.amendments import COUNTED, eligibility_states
    from trialgraph.criteria import split_clauses
    from trialgraph.draft_check import draft_check

    trials = []
    for nct in ncts:
        pairs = eligibility_states(nct)
        v0 = pairs[0][0]
        draft_text = v0.text
        res = await draft_check(draft_text, indication="ckd", before=v0.date)
        later = sorted({a["variable"] for a in amendments_doc["amendments"]
                        if a["nct_id"] == nct and a["change"] in COUNTED and date.fromisoformat(a["date"]) > v0.date})
        trials.append({"nct_id": nct, "version0_date": v0.date.isoformat(), "clauses": len(split_clauses(draft_text)),
                       "draft_variables": sorted({c.draft.variable for c in res.criteria}),
                       "flagged": sorted(flagged_variables(res.criteria)), "amended_later": later})
    return trials


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("amendments", type=Path)
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--seed", type=int, default=1214)
    ap.add_argument("--out", type=Path, default=ROOT / "reports" / "amendment_check.json")
    args = ap.parse_args(argv)
    doc = json.loads(args.amendments.read_text())
    ncts = held_out(doc, args.n, args.seed)
    if len(ncts) < 10:
        raise SystemExit(f"only {len(ncts)} held-out trials with full eligibility history; the check needs >= 10")
    result = score(asyncio.run(_run(doc, ncts)))
    result["source"] = {"amendments": doc.get("version"), "seed": args.seed, "stricter_threshold": STRICTER}
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "trials"}, indent=1))


if __name__ == "__main__":
    main()
