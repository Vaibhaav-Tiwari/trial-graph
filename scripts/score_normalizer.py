"""Score the normalizer against the W2.6 labelled sheets (labels by Worker C).

Joins each labelled row to the criteria file (``ckd_criteria_v<N>.json``) by ``(nct_id, index)``. The labeller's
criteria are brought into canonical form first (concept key, canonical unit via units.to_canonical), so "creatinine
< 1.5 mg/dL" matches the stored "creatinine < 132.6 umol/L".

Precision (the plan's target, >= 0.95): of the numeric criteria the normalizer parsed, the share that match a
labelled criterion (same variable, operator, unit, value within 1e-4 relative). Recall: of the numeric criteria the
labeller wrote, the share the normalizer produced. Counts are criterion-level; intervals are Wilson 95%.
Reported per stratum (main random sample; parsed-numeric supplement) and per variable, plus numeric precision
pooled across strata. The supplement is selected on the normalizer's own parses, so its recall is not a population
estimate, and the pooled precision over-represents rare variables; both are disclosed in the report.

    .venv/bin/python scripts/score_normalizer.py <criteria.json> --sheet main=data/criteria/label_sample.jsonl \\
        --sheet numeric-supplement=data/criteria/label_sample_numeric.jsonl [--out reports/normalizer_quality.json]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trialgraph.criteria.concepts import canonical_variable
from trialgraph.criteria.units import normalize_unit, to_canonical

LABELLING = "agent-labelled, not expert-validated"
REL_TOL = 1e-4


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float | None, float | None]:
    if n == 0:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(c - h, 6), round(c + h, 6)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _canon(c: dict[str, Any]) -> tuple[str, str, Any, str | None]:
    raw = str(c.get("variable") or "")
    var = canonical_variable(raw) or canonical_variable(raw.replace("_", " ")) or raw.lower()
    value, unit = c.get("value"), c.get("unit")
    if _is_num(value):
        u = normalize_unit(unit) if unit else None
        conv = to_canonical(var, float(value), u) if u else None
        if conv:
            value, unit = conv
        else:
            value = float(value)
    elif isinstance(value, str):
        value = " ".join(value.split()).lower()
    return var, str(c.get("operator")), value, unit


def _same(a: tuple, b: tuple) -> bool:
    if a[0] != b[0] or a[1] != b[1] or a[3] != b[3]:
        return False
    if _is_num(a[2]) and _is_num(b[2]):
        return abs(a[2] - b[2]) <= REL_TOL * max(1.0, abs(a[2]), abs(b[2]))
    return a[2] == b[2]


def _rate(k: int, n: int) -> dict[str, Any]:
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "p": round(k / n, 6) if n else None, "lo": lo, "hi": hi}


def _tally(labels: list[dict[str, Any]], preds: dict[tuple[str, int], dict[str, Any]]):
    """Per labelled row: (stratum, [(pred var, correct)], [(label var, found)], predicted unparsed)."""
    out = []
    for row in labels:
        lab = row.get("label") or {}
        if lab.get("parse_status") not in ("parsed", "unparsed"):
            continue  # not labelled yet
        pred = preds.get((row["nct_id"], int(row["index"]))) or {"parse_status": "unparsed", "criteria": []}
        p_crit = [_canon(c) for c in pred.get("criteria", []) if _is_num(c.get("value"))]
        l_crit = [_canon(c) for c in lab.get("criteria", []) if _is_num(c.get("value"))] \
            if lab["parse_status"] == "parsed" else []
        used: set[int] = set()
        prec = []
        for pc in p_crit:
            hit = next((i for i, lc in enumerate(l_crit) if i not in used and _same(pc, lc)), None)
            if hit is not None:
                used.add(hit)
            prec.append((pc[0], hit is not None))
        rec = [(lc[0], any(_same(lc, pc) for pc in p_crit)) for lc in l_crit]
        out.append((row.get("stratum", "main"), prec, rec, pred.get("parse_status") != "parsed"))
    return out


def score(labels: list[dict[str, Any]], preds: dict[tuple[str, int], dict[str, Any]]) -> dict[str, Any]:
    """The plan's summary: numeric precision (criterion-level), its n, the predicted-unparsed rate, n rows."""
    t = _tally(labels, preds)
    prec = [ok for _s, p, _r, _u in t for _v, ok in p]
    return {"precision_numeric_parsed": (sum(prec) / len(prec)) if prec else None, "n_numeric_parsed": len(prec),
            "unparsed_rate": (sum(u for *_x, u in t) / len(t)) if t else None, "n": len(t)}


def report(labels: list[dict[str, Any]], preds: dict[tuple[str, int], dict[str, Any]]) -> dict[str, Any]:
    t = _tally(labels, preds)
    strata: dict[str, dict[str, Any]] = {}
    for name in sorted({s for s, *_x in t}):
        rows = [x for x in t if x[0] == name]
        p = [ok for _s, pr, _r, _u in rows for _v, ok in pr]
        r = [ok for _s, _p, rc, _u in rows for _v, ok in rc]
        strata[name] = {"n_rows": len(rows), "precision": _rate(sum(p), len(p)), "recall": _rate(sum(r), len(r)),
                        "unparsed_rate": _rate(sum(u for *_x, u in rows), len(rows))}
    byvar: dict[str, dict[str, list[bool]]] = defaultdict(lambda: {"p": [], "r": []})
    for _s, pr, rc, _u in t:
        for v, ok in pr:
            byvar[v]["p"].append(ok)
        for v, ok in rc:
            byvar[v]["r"].append(ok)
    pooled = [ok for _s, pr, _r, _u in t for _v, ok in pr]
    return {
        "labelling": LABELLING,
        "metric": "criterion-level; numeric criteria; values compared in canonical units; Wilson 95% intervals",
        "strata": strata,
        "pooled_numeric": {"precision": _rate(sum(pooled), len(pooled)),
                           "disclosure": "pooled over the random main sample and the parsed-numeric supplement, "
                                         "which is stratified by variable; not a population estimate"},
        "by_variable": {v: {"precision": _rate(sum(d["p"]), len(d["p"])), "recall": _rate(sum(d["r"]), len(d["r"]))}
                        for v, d in sorted(byvar.items())},
        "recall_note": "recall in the parsed-numeric supplement is selected on the normalizer's parses; use the main "
                       "stratum for recall",
        "summary": score(labels, preds),
    }


def remap_by_text(labels: list[dict[str, Any]], clauses: list[dict[str, Any]]):
    """Predictions keyed by each label row's ``(nct_id, index)``, found by ``(nct_id, kind, text)`` when the
    criteria file's index for that text moved (a later splitter). A row whose clause now has another kind, or is
    gone, can't be scored against its label and is returned in ``dropped``."""
    by_index = {(c["nct_id"], int(c["index"])): c for c in clauses}
    by_text: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    by_text_any: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for c in clauses:
        by_text[(c["nct_id"], c["kind"], c["text"])].append(c)
        by_text_any[(c["nct_id"], c["text"])].append(c)
    preds: dict[tuple[str, int], dict[str, Any]] = {}
    dropped: list[dict[str, str]] = []
    for r in labels:
        key = (r["nct_id"], int(r["index"]))
        c = by_index.get(key)
        if c is not None and c["text"] == r["text"] and c["kind"] == r["kind"]:
            preds[key] = c
            continue
        same = by_text.get((r["nct_id"], r["kind"], r["text"]))
        if same and len(same) == 1:
            preds[key] = same[0]
            continue
        other = by_text_any.get((r["nct_id"], r["text"]))
        reason = (f"kind changed ({r['kind']} -> {other[0]['kind']})" if other and len(other) == 1
                  else "clause not found by text")
        dropped.append({"sample_id": r["sample_id"], "reason": reason})
    return preds, dropped


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("criteria", type=Path)
    ap.add_argument("--sheet", action="append", required=True, help="stratum=path.jsonl")
    ap.add_argument("--out", type=Path, default=ROOT / "reports" / "normalizer_quality.json")
    ap.add_argument("--remap-by-text", action="store_true",
                    help="join by (nct_id, kind, text) where the criteria file's indices moved; drop kind changes")
    args = ap.parse_args(argv)
    doc = json.loads(args.criteria.read_text(encoding="utf-8"))
    preds = {(c["nct_id"], int(c["index"])): c for c in doc["clauses"]}
    labels = []
    for spec in args.sheet:
        name, path = spec.split("=", 1)
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                labels.append({**json.loads(line), "stratum": name})
    dropped: list[dict[str, str]] = []
    if args.remap_by_text:
        preds, dropped = remap_by_text(labels, doc["clauses"])
        labels = [r for r in labels if r["sample_id"] not in {d["sample_id"] for d in dropped}]
    rep = report(labels, preds)
    rep["dropped_rows"] = dropped
    rep["source"] = {"criteria": doc.get("version"), "normalizer": doc.get("normalizer", {}), "sheets": args.sheet,
                     "unlabelled_rows": sum(1 for r in labels if (r.get("label") or {}).get("parse_status") is None)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: rep[k] for k in ("strata", "pooled_numeric")}, indent=1))


if __name__ == "__main__":
    main()
