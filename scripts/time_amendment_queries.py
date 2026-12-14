"""Time the W5 amendment templates on an indication namespace (read-only) and check them against the offline file.

    .venv/bin/python scripts/time_amendment_queries.py --indication ckd --amendments <ckd_amendments_v1.json> [--runs 3]

For each template: median and max wall time over ``--runs`` (target < 2 s on the full corpus). Then the graph's M
and N per (variable, kind) without a ``before`` cut are compared with what the offline file implies.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import statistics
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trialgraph import aggregate
from trialgraph.amendment_ingest import expected_counts, load_amendments

KEYS = [("egfr", "inclusion"), ("egfr", "exclusion"), ("age", "inclusion"), ("hba1c", "exclusion"),
        ("sbp", "exclusion"), ("dbp", "exclusion"), ("uacr", "inclusion"), ("pregnancy", "exclusion")]


async def _timed(fn, runs: int):
    times, result = [], None
    for _ in range(runs):
        t = time.perf_counter()
        result = await fn()
        times.append(time.perf_counter() - t)
    return result, {"median_s": round(statistics.median(times), 3), "max_s": round(max(times), 3)}


async def run(indication: str, path: Path, runs: int) -> dict:
    from trialgraph.config import Settings
    from trialgraph.indications import load_indication
    from trialgraph.ingest import open_graph

    ind = load_indication(indication)
    _meta, trials, amendments = load_amendments(path)
    expected = expected_counts(trials, amendments)
    settings = dataclasses.replace(Settings.from_env().for_indication(), namespace=ind.namespace)
    out: dict = {"namespace": ind.namespace, "timings": {}}
    async with open_graph(settings) as graph:
        for before in (None, date(2020, 1, 1)):
            tag = "no_before" if before is None else f"before_{before}"
            covered, t1 = await _timed(lambda b=before: aggregate.history_covered(graph, before=b), runs)
            amended, t2 = await _timed(lambda b=before: aggregate.amended_variables(graph, KEYS, before=b, total=0), runs)
            members = {k: r.rows[0].members for k, r in amended.items()}
            _events, t3 = await _timed(lambda b=before, m=members: aggregate.amendment_events(graph, KEYS, before=b,
                                                                                              members=m), runs)
            out["timings"][tag] = {"history_covered (2 queries)": t1, "amended_variables (2 queries)": t2,
                                   "amendment_events (1 query)": t3}
            if before is None:
                got = {f"{v}|{k}": r.rows[0].members for (v, k), r in amended.items()}
                want = {k: v for k, v in expected["amended"].items() if tuple(k.split("|")) in set(KEYS)}
                out["check"] = {"covered": [covered.value, expected["covered"]],
                                "amended_equal": {k: got.get(k, []) == want.get(k, []) for k in sorted(set(got) | set(want))}}
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--indication", required=True)
    ap.add_argument("--amendments", type=Path, required=True)
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args(argv)
    print(json.dumps(asyncio.run(run(args.indication, args.amendments, args.runs)), indent=1))


if __name__ == "__main__":
    main()
