"""Draw the W2.6 labelled-sample sheet from an indication criteria file (``ckd_criteria_v<N>.json``).

The sheet is blind: each row carries the clause (nct_id, index, kind, text) and an empty ``label``, never the
normalizer's parse, path or reason, so the labeller is not anchored by it. Scoring joins the labels back to the
criteria file by ``(nct_id, index)``.

The sample is stratified by kind (inclusion/exclusion) in proportion to the corpus, with a fixed seed. Lead-in
lines ending in ":" are left out (they are never criteria), and each clause appears once.

    .venv/bin/python scripts/sample_clauses.py <criteria.json> data/criteria/label_sample.jsonl [--n 200] [--seed 1214]
        [--numeric-out data/criteria/label_sample_numeric.jsonl --numeric-n 100]

A supplementary stratum (``--numeric-out``) draws clauses the normalizer parsed with a numeric criterion, stratified
by variable, disjoint from the main sample, to tighten the numeric precision estimate. Its rows are blind too.
Precision is reported per stratum and pooled for numeric, disclosed as such (scripts/score_normalizer.py).

Labelling (Worker C) fills ``label`` per row: ``parse_status`` "parsed" or "unparsed"; for parsed, ``criteria`` as
CriterionProps-shaped dicts without evidence (variable as a concepts.json key where one exists, operator, value,
unit, category); ``notes`` free text. Report labels as "agent-labelled, not expert-validated".
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any

SEED = 1214


def _eligible(clauses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, int]] = set()
    out = []
    for c in clauses:
        key = (c["nct_id"], int(c["index"]))
        if key in seen or c["text"].rstrip().endswith(":"):
            continue
        seen.add(key)
        out.append(c)
    return out


def _allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """Proportional allocation with largest remainders, never more than a stratum holds."""
    total = sum(sizes.values())
    n = min(n, total)
    exact = {k: n * v / total for k, v in sizes.items()}
    alloc = {k: min(int(x), sizes[k]) for k, x in exact.items()}
    for k in sorted(exact, key=lambda k: (exact[k] - int(exact[k]), k), reverse=True):
        if sum(alloc.values()) >= n:
            break
        if alloc[k] < sizes[k]:
            alloc[k] += 1
    return alloc


def sample_clauses(corpus: dict[str, Any], n: int = 200, seed: int = SEED) -> list[dict[str, Any]]:
    """``n`` blind rows stratified by kind, deterministic for a seed; rows in random order with ids s001..."""
    rng = random.Random(seed)
    pool = _eligible(corpus["clauses"])
    strata: dict[str, list[dict[str, Any]]] = {}
    for c in sorted(pool, key=lambda c: (c["nct_id"], int(c["index"]))):
        strata.setdefault(c["kind"], []).append(c)
    alloc = _allocate({k: len(v) for k, v in strata.items()}, n)
    picked = [c for k in sorted(strata) for c in rng.sample(strata[k], alloc[k])]
    rng.shuffle(picked)
    width = max(3, len(str(len(picked))))
    return [{"sample_id": f"s{i + 1:0{width}d}", "nct_id": c["nct_id"], "index": int(c["index"]), "kind": c["kind"],
             "text": c["text"], "label": {"parse_status": None, "criteria": [], "notes": ""}}
            for i, c in enumerate(picked)]


NUMERIC_MIN_PER_VARIABLE = 3


def _numeric_variable(c: dict[str, Any]) -> str | None:
    for p in c.get("criteria") or []:
        if isinstance(p.get("value"), (int, float)) and not isinstance(p.get("value"), bool):
            return p["variable"]
    return None


def sample_numeric_supplement(corpus: dict[str, Any], n: int = 100, seed: int = SEED,
                              exclude: list[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    """``n`` blind rows from clauses the normalizer parsed with a numeric criterion, not in ``exclude``.

    Stratified by the clause's (first) numeric variable: every variable gets at least
    ``NUMERIC_MIN_PER_VARIABLE`` rows (or all it has), the rest in proportion. Rows carry no normalizer output; ids
    n001... keep them apart from the main sheet.
    """
    rng = random.Random(seed)
    skip = {(e["nct_id"], int(e["index"])) for e in exclude}
    pool = [c for c in _eligible(corpus["clauses"])
            if c.get("parse_status") == "parsed" and _numeric_variable(c) and (c["nct_id"], int(c["index"])) not in skip]
    strata: dict[str, list[dict[str, Any]]] = {}
    for c in sorted(pool, key=lambda c: (c["nct_id"], int(c["index"]))):
        strata.setdefault(_numeric_variable(c), []).append(c)
    n = min(n, len(pool))
    alloc = {k: min(NUMERIC_MIN_PER_VARIABLE, len(v)) for k, v in strata.items()}
    if sum(alloc.values()) > n:  # more variables than room: the largest strata keep their minimum
        keep = sorted(strata, key=lambda k: (-len(strata[k]), k))
        alloc, left = {}, n
        for k in keep:
            alloc[k] = min(NUMERIC_MIN_PER_VARIABLE, len(strata[k]), left)
            left -= alloc[k]
    else:
        rest = _allocate({k: len(v) - alloc[k] for k, v in strata.items() if len(v) > alloc[k]},
                         n - sum(alloc.values()))
        for k, extra in rest.items():
            alloc[k] += extra
    picked = [c for k in sorted(strata) for c in rng.sample(strata[k], alloc.get(k, 0))]
    rng.shuffle(picked)
    width = max(3, len(str(len(picked))))
    return [{"sample_id": f"n{i + 1:0{width}d}", "nct_id": c["nct_id"], "index": int(c["index"]), "kind": c["kind"],
             "text": c["text"], "label": {"parse_status": None, "criteria": [], "notes": ""}}
            for i, c in enumerate(picked)]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("criteria", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--numeric-out", type=Path, help="also write the parsed-numeric supplement sheet here")
    ap.add_argument("--numeric-n", type=int, default=100)
    args = ap.parse_args(argv)
    corpus = json.loads(args.criteria.read_text(encoding="utf-8"))
    rows = sample_clauses(corpus, n=args.n, seed=args.seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    kinds = {k: sum(r["kind"] == k for r in rows) for k in ("inclusion", "exclusion")}
    print(f"wrote {len(rows)} rows to {args.out} ({kinds}; source {corpus.get('version')}, seed {args.seed})")
    if args.numeric_out:
        extra = sample_numeric_supplement(corpus, n=args.numeric_n, seed=args.seed, exclude=rows)
        args.numeric_out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in extra), encoding="utf-8")
        print(f"wrote {len(extra)} parsed-numeric supplement rows to {args.numeric_out}")


if __name__ == "__main__":
    main()
