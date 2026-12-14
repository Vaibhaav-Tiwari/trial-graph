import json
from pathlib import Path

import pytest

from trialgraph.contracts import CONFIDENCE_MIN, Evidence
from trialgraph.criteria.rules import parse_rules

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "criteria" / "rules_cases.jsonl"
CASES = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines() if line.strip()]


def _ev(text: str, nct_id: str = "NCT00000000") -> Evidence:
    return Evidence(nct_id=nct_id, quote=text, section="eligibility")


def _key(p):
    return (p["variable"], p["operator"], None if p["value"] is None else str(p["value"]), p["unit"])


@pytest.mark.parametrize("case", CASES, ids=[f"{c['nct_id']}:{c['text'][:40]}" for c in CASES])
def test_rules_cases_fixture(case):
    got = parse_rules(case["text"], case["kind"], _ev(case["text"], case["nct_id"]))
    expected = case["expected"]
    if expected == "none":
        assert got is None
        return
    assert got is not None
    assert all(p.kind == case["kind"] and p.evidence.quote == case["text"] for p in got)
    if expected == "unparsed":
        assert len(got) == 1 and got[0].parse_status == "unparsed" and got[0].confidence < CONFIDENCE_MIN
        return
    assert all(p.parse_status == "parsed" and p.parser == "rules" and p.confidence == 1.0 for p in got)
    actual = [
        {"variable": p.variable, "operator": p.operator,
         "value": float(p.value) if isinstance(p.value, (int, float)) else p.value, "unit": p.unit}
        for p in got
    ]
    want = [{**e, "value": float(e["value"]) if isinstance(e["value"], (int, float)) else e["value"]}
            for e in expected]
    assert sorted(map(_key, actual)) == sorted(map(_key, want))


def test_fixture_is_large_enough():
    parsed = [c for c in CASES if isinstance(c["expected"], list)]
    assert len(CASES) >= 60 and len(parsed) >= 40


def test_exclusion_keeps_operator_direction():
    got = parse_rules("eGFR < 30 mL/min/1.73m2", "exclusion", _ev("eGFR < 30 mL/min/1.73m2"))
    assert [(p.variable, p.operator, p.value, p.kind) for p in got] == [("egfr", "<", 30.0, "exclusion")]


def test_range_splits_into_two():
    got = parse_rules("Age 18 to 75 years", "inclusion", _ev("Age 18 to 75 years"))
    assert [(p.operator, p.value, p.unit) for p in got] == [(">=", 18.0, "years"), ("<=", 75.0, "years")]
    assert got[0].evidence == got[1].evidence


def test_uln_multiples_keep_uln_unit():
    got = parse_rules("ALT ≤ 2.5 × ULN", "inclusion", _ev("ALT ≤ 2.5 × ULN"))
    assert [(p.variable, p.operator, p.value, p.unit) for p in got] == [("alt", "<=", 2.5, "xULN")]


def test_vague_clause_is_unparsed():
    got = parse_rules("adequate organ function", "inclusion", _ev("adequate organ function"))
    assert len(got) == 1 and got[0].parse_status == "unparsed" and got[0].confidence < CONFIDENCE_MIN


def test_range_in_exclusion_is_not_split():
    # "exclude Hb 9-11 g/dL" excludes values inside the band; two separate exclusions would exclude everyone.
    got = parse_rules("Hemoglobin 9-11 g/dL", "exclusion", _ev("Hemoglobin 9-11 g/dL"))
    assert got[0].parse_status == "unparsed"


def test_or_in_inclusion_is_not_split():
    text = "Hemoglobin ≥ 9 g/dL or platelets ≥ 100 x 10^9/L"
    assert parse_rules(text, "inclusion", _ev(text))[0].parse_status == "unparsed"


def test_missing_unit_is_not_guessed():
    for text in ("HbA1c > 9", "Age ≥ 18", "Creatinine > 2"):
        assert parse_rules(text, "inclusion", _ev(text))[0].parse_status == "unparsed", text


def test_no_rule_keyword_returns_none():
    assert parse_rules("Prior kidney transplant", "exclusion", _ev("Prior kidney transplant")) is None


@pytest.mark.parametrize(
    "text",
    [
        "UACR > 700 mg/g (> 7.9 mg/mmol)",   # restated value disagrees tenfold
        "UACR > 700 mg/g (< 79 mg/mmol)",    # restated operator disagrees
        "UACR > 700 mg/g (79 furlongs)",     # restated unit unknown
    ],
)
def test_inconsistent_restatement_is_unparsed(text):
    assert parse_rules(text, "inclusion", _ev(text))[0].parse_status == "unparsed"


def test_consistent_restatement_is_accepted():
    text = "UACR > 700 mg/g (> 79 mg/mmol)"
    assert [(p.variable, p.operator, p.value, p.unit) for p in parse_rules(text, "inclusion", _ev(text))] == [
        ("uacr", ">", 700.0, "mg/g")]


def test_creatinine_clearance_is_not_serum_creatinine():
    [p] = parse_rules("Creatinine clearance ≥ 30 mL/min", "inclusion", _ev("Creatinine clearance ≥ 30 mL/min"))
    assert (p.variable, p.unit) == ("crcl", "mL/min")
    # BSA-normalized clearance has no conversion to plain mL/min: unparsed, not merged.
    text = "Creatinine clearance less than 45 ml / min / 1.73m²"
    assert parse_rules(text, "inclusion", _ev(text))[0].parse_status == "unparsed"


def test_ratio_denominator_is_not_a_creatinine_threshold():
    text = "UACR ≥ 500 mg/g creatinine"
    assert [(p.variable, p.value, p.unit) for p in parse_rules(text, "inclusion", _ev(text))] == [
        ("uacr", 500.0, "mg/g")]
