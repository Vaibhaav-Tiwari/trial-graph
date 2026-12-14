import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("score_normalizer", ROOT / "scripts/score_normalizer.py")
sn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sn)


def _pred(var, op, value, unit):
    return {"variable": var, "operator": op, "value": value, "unit": unit, "category": "lab"}


def _row(i, label_status, label_crit, pred_status, pred_crit, stratum="main"):
    return ({"sample_id": f"s{i:03d}", "nct_id": f"NCT{i:08d}", "index": 0, "stratum": stratum,
             "label": {"parse_status": label_status, "criteria": label_crit, "notes": ""}},
            {"parse_status": pred_status, "criteria": pred_crit})


def test_score_counts_only_parsed_numeric_in_precision():
    E = "mL/min/1.73m2"
    rows = [
        _row(1, "parsed", [_pred("egfr", ">=", 30, E)], "parsed", [_pred("egfr", ">=", 30.0, E)]),
        _row(2, "parsed", [_pred("eGFR", ">=", 45, E)], "parsed", [_pred("egfr", ">=", 45.0, E)]),
        # the labeller writes creatinine in mg/dL; the prediction is canonical umol/L (1.5 x 88.4)
        _row(3, "parsed", [_pred("creatinine", "<", 1.5, "mg/dL")], "parsed", [_pred("creatinine", "<", 132.6, "umol/L")]),
        _row(4, "parsed", [_pred("egfr", "<", 30, E)], "parsed", [_pred("egfr", ">=", 30.0, E)]),     # wrong operator
        _row(5, "unparsed", [], "unparsed", []),
        # a non-numeric parse is not in the numeric precision
        _row(6, "parsed", [{"variable": "pregnancy", "operator": "present"}], "parsed",
             [{"variable": "pregnancy", "operator": "absent", "value": None, "unit": None}]),
    ]
    labels = [r for r, _ in rows[:5]]
    preds = {(r["nct_id"], r["index"]): p for r, p in rows[:5]}
    s = sn.score(labels, preds)
    assert s["precision_numeric_parsed"] == pytest.approx(0.75)
    assert s["n_numeric_parsed"] == 4 and s["unparsed_rate"] == pytest.approx(0.2) and s["n"] == 5
    s6 = sn.score([r for r, _ in rows], {(r["nct_id"], r["index"]): p for r, p in rows})
    assert s6["n_numeric_parsed"] == 4


def test_wilson_interval():
    lo, hi = sn.wilson(18, 19)
    assert lo == pytest.approx(0.7536, abs=1e-3) and hi == pytest.approx(0.9906, abs=1e-3)
    assert sn.wilson(0, 0) == (None, None)


def test_report_has_strata_variables_and_pooled_numeric():
    E = "mL/min/1.73m2"
    rows = [_row(1, "parsed", [_pred("egfr", ">=", 30, E)], "parsed", [_pred("egfr", ">=", 30.0, E)]),
            _row(2, "parsed", [_pred("age", ">=", 18, "years")], "parsed", [_pred("age", ">=", 18.0, "years")],
                 stratum="numeric-supplement")]
    rep = sn.report([r for r, _ in rows], {(r["nct_id"], r["index"]): p for r, p in rows})
    assert rep["labelling"] == "agent-labelled, not expert-validated"
    assert set(rep["strata"]) == {"main", "numeric-supplement"}
    assert rep["pooled_numeric"]["precision"]["n"] == 2 and rep["pooled_numeric"]["precision"]["k"] == 2
    assert set(rep["by_variable"]) == {"egfr", "age"}
    assert "lo" in rep["pooled_numeric"]["precision"]


def test_remap_by_text_follows_shifted_indices_and_drops_changed_kind():
    E = "mL/min/1.73m2"
    crit = [_pred("egfr", ">=", 30.0, E)]
    criteria = [  # v3: the clause moved from index 3 to index 4; another clause changed kind
        {"nct_id": "NCT1", "index": 4, "kind": "inclusion", "text": "eGFR >= 30", "parse_status": "parsed", "criteria": crit},
        {"nct_id": "NCT2", "index": 0, "kind": "exclusion", "text": "Endocrinopathy", "parse_status": "unparsed",
         "criteria": []},
    ]
    labels = [
        {"sample_id": "s1", "nct_id": "NCT1", "index": 3, "kind": "inclusion", "text": "eGFR >= 30", "stratum": "main",
         "label": {"parse_status": "parsed", "criteria": [_pred("egfr", ">=", 30, E)], "notes": ""}},
        {"sample_id": "s2", "nct_id": "NCT2", "index": 0, "kind": "inclusion", "text": "Endocrinopathy",
         "stratum": "main", "label": {"parse_status": "unparsed", "criteria": [], "notes": ""}},
    ]
    preds, dropped = sn.remap_by_text(labels, criteria)
    assert preds[("NCT1", 3)]["criteria"] == crit
    assert dropped == [{"sample_id": "s2", "reason": "kind changed (inclusion -> exclusion)"}]
    kept = [r for r in labels if r["sample_id"] not in {d["sample_id"] for d in dropped}]
    assert sn.score(kept, preds)["precision_numeric_parsed"] == 1.0
