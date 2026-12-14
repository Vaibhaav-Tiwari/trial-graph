import json

import pytest

from trialgraph.criteria.load import load_criteria_file, match_trial

TEXT = "Inclusion Criteria:\n* Age ≥ 18 years\n* Prior kidney transplant\nExclusion Criteria:\n* Pregnancy"


def _clause(i, kind, text, criteria=(), status="parsed"):
    return {"nct_id": "NCT00000001", "index": i, "kind": kind, "text": text, "parse_status": status,
            "path": "rules" if criteria else None, "reason": None if criteria else "x", "criteria": list(criteria)}


def _crit(text, kind, variable, operator, value=None, unit=None, category="demographic"):
    return {"kind": kind, "category": category, "parse_status": "parsed", "confidence": 1.0, "variable": variable,
            "operator": operator, "value": value, "unit": unit, "parser": "rules",
            "evidence": {"nct_id": "NCT00000001", "quote": text, "section": "eligibility"}}


@pytest.fixture
def path(tmp_path):
    doc = {"version": "ckd-criteria-v1", "normalizer": {"git_commit": "abc"}, "clauses": [
        _clause(0, "inclusion", "Age ≥ 18 years", [_crit("Age ≥ 18 years", "inclusion", "age", ">=", 18.0, "years")]),
        _clause(1, "inclusion", "Prior kidney transplant", status="unparsed"),
        _clause(2, "exclusion", "Pregnancy", [_crit("Pregnancy", "exclusion", "pregnancy", "present",
                                                    category="other")]),
    ]}
    p = tmp_path / "ckd_criteria_v1.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_load_and_match(path):
    f = load_criteria_file(path)
    assert f.version == "ckd-criteria-v1" and len(f.clauses) == 3
    matched, skipped = match_trial(f, "NCT00000001", TEXT)
    assert skipped == 0
    assert [(c.index, c.parse_status, [p.variable for p in c.criteria]) for c in matched] == [
        (0, "parsed", ["age"]), (1, "unparsed", []), (2, "parsed", ["pregnancy"])]


def test_changed_text_is_skipped_and_counted(path):
    f = load_criteria_file(path)
    matched, skipped = match_trial(f, "NCT00000001", TEXT.replace("Age ≥ 18", "Age ≥ 21"))
    assert [c.index for c in matched] == [1, 2] and skipped == 1


def test_duplicate_key_is_an_error(tmp_path):
    doc = {"version": "v", "clauses": [_clause(0, "inclusion", "a", status="unparsed")] * 2}
    p = tmp_path / "f.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_criteria_file(p)
