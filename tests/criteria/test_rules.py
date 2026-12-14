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


# --- eGFR component rule -------------------------------------------------------------------------------------

from trialgraph.criteria.rules import parse_egfr_component


def _comp(text, kind="inclusion"):
    out = parse_egfr_component(text, kind, _ev(text))
    return None if out is None else [(p.variable, p.operator, p.value, p.unit) for p in out]


E = "mL/min/1.73m2"


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [
        # inclusion conjunctions: the eGFR part is a required condition on its own
        (("Chronic kidney disease stage 3-4 (eGFR 15-59 mL/min/1.73m2 body surface area, calculated using the MDRD Study "
         "equation GFR calculator)"), "inclusion", [("egfr", ">=", 15.0, E), ("egfr", "<=", 59.0, E)]),
        (("Diagnosed with chronic kidney disease (CKD) stage 3 or 4, with estimated glomerular filtration rate (eGFR) of "
         "15-59 mL/min/1.73 m\\^2"), "inclusion", [("egfr", ">=", 15.0, E), ("egfr", "<=", 59.0, E)]),
        ("CKD (eGFR 25-60 mL/min/1.73m2) with urine albumin-to-creatinine ratio > 30 mg/g", "inclusion",
         [("egfr", ">=", 25.0, E), ("egfr", "<=", 60.0, E)]),
        # exclusion disjunction: any part alone excludes
        ("eGFR< 25 ml/min/1.73m2, dialysis or kidney transplantation.", "exclusion", [("egfr", "<", 25.0, E)]),
        # refused: or-joined inclusion, conditional, trailing list connector, rate of change, range in exclusion
        ("CKD as defined by an eGFR <60 ml/min/1.73 m2 or urinary albumin to creatinine ratio ≥ 30 mg/g", "inclusion", None),
        ("Serum or plasma potassium ≥ 3.0 and ≤ 4.5 mmol/L if eGFR < 45 mL/min/1.73 m2.", "inclusion", None),
        ("eGFR 20-44 ml/min/1.73m2 or", "inclusion", None),
        ("eGFR decline at a rate of ≥ 4 mL/min/1.73 m2 in prior year", "inclusion", None),
        ("Stage 4 or 5 CKD (eGFR 15-29 mL/min/1.73 m2)", "exclusion", None),
        ("Heart failure and eGFR between 25-90 mL/min/1.73m2 OR", "inclusion", None),
        (("Age 45-80 years old CKD stage III and IV (estimated glomerular filtration rate: 15-60 mL/min/1.73m2) BMI <40 "
         "kg/m2"), "inclusion", [("egfr", ">=", 15.0, E), ("egfr", "<=", 60.0, E)]),
        ("CKD stages 1-3 (eGFR ≥30 mL/min/1.73m2) for children ≥1 year to <18 years of age", "inclusion", None),
        ("Male and female subjects with eGFR between 25-65 mL/min/1.73m2 (if aged 18 to55)", "inclusion", None),
        # negation turns the requirement around: never read alone (review P1)
        ("Subjects must not have an eGFR < 45 mL/min/1.73m2", "inclusion", None),
        ("No eGFR < 30 mL/min/1.73m2 at screening", "inclusion", None),
        ("Patients without CKD stage 4 (eGFR < 30 mL/min/1.73m2)", "inclusion", None),
        ("Absence of severe renal impairment (eGFR < 30 mL/min/1.73m2)", "inclusion", None),
        ("Free of advanced CKD (eGFR < 15 mL/min/1.73m2)", "inclusion", None),
        ("Subjects who don't have an eGFR < 45 mL/min/1.73m2", "inclusion", None),
        # ...but a negation of dialysis or transplant scopes over that object, not over eGFR
        ("CKD patients not on dialysis stage 3b or 4, with eGFR between 15 and 45 ml/min/1.73m2", "inclusion",
         [("egfr", ">=", 15.0, E), ("egfr", "<=", 45.0, E)]),
        ("Diagnosis of CKD with eGFR ≤60 mL/min/1.73m2 and no expected need for dialysis", "inclusion",
         [("egfr", "<=", 60.0, E)]),
        ("Subjects not on dialysis who must not have eGFR < 15 mL/min/1.73m2", "inclusion", None),
        # exclusion with "and": both, or either? unclear
        ("Diabetes and eGFR < 30 mL/min/1.73m2", "exclusion", None),
        # found when reading every component parse on the CKD corpus
        ("Subjects diagnosed with NDD-CKD with MDRD calculated eGFR between 15-59 mL/min.", "inclusion", None),
        ("eGFR 15-59 ml/m2", "inclusion", None),
        ("severe CKD (eGFR<30 cc/minute)", "exclusion", None),
        ("Patients with stage 3-4 CKD (eGFR 15-59 ml/min/1/73 m2)", "inclusion", None),
        ("eGFR 8 and more and less than 20 mL/min/1.73m2 determined twice in last 12 weeks.", "inclusion", None),
        ("Screening eGFR of ≥60 - <90 mL/minute/1.73 m2 for Cohort A and ≥30 - <60 mL/minute/1.73 m2 for Cohort B.",
         "inclusion", None),
        (("Serum K 3.5 to 5.2 mEq/L at the time of randomization. In patients with eGFR < 45 ml/min/1.73 m2 and "
         "serum K > 5.2 mEq/L"), "inclusion", None),
    ],
)
def test_egfr_component(text, kind, expected):
    assert _comp(text, kind) == expected


def test_egfr_component_never_reads_a_unit_it_cannot_convert():
    assert _comp("CKD stage 3 (eGFR 30-59 ml/min) with anemia") is None



@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Glomerular filtration rate (calculated according to Schwartz) > 15 ml/min/1.73 m2", [("egfr", ">", 15.0)]),
        (("Glomerular Filtration Rate <60 mL/min/1.73m2 (estimated by Chronic Kidney Disease Epidemiology "
         "Collaboration (CKD-EPI) equation)"), [("egfr", "<", 60.0)]),
        (("Kidney impairment defined by cystatin C-based Egfr greater than or equal to (>=) 15 and less than (<) 90 "
         "mL/min/1.73 m\\^2."), None),   # "kidney impairment" and "cystatin C-based" are left over: unparsed
        ("Estimated glomerular filtration rate (eGFR) greater than or equal to (>=) 15 and below 60 mL/min/1.73 m\\^2",
         [("egfr", ">=", 15.0), ("egfr", "<", 60.0)]),
        # Not an estimated GFR: never read as eGFR
        ("Glomerular filtration rate < 60 mL/min/1.73m2", None),
        ("Measured glomerular filtration rate (CKD-EPI) < 60 mL/min/1.73m2", None),
        ("GFR by Cockcroft-Gault equation < 60 mL/min/1.73m2", None),
    ],
)
def test_gfr_is_egfr_only_when_estimated(text, expected):
    out = parse_rules(text, "inclusion", _ev(text))
    got = None if not out or out[0].parse_status != "parsed" else [(p.variable, p.operator, p.value) for p in out]
    assert got == expected


# --- cheap recall (QA audit): unit-table variables, "years old", "> or =", consent-date qualifier ---------------


def test_recall_additions():
    from trialgraph.contracts import Evidence
    from trialgraph.criteria.rules import parse_rules

    def got(text, kind="inclusion"):
        r = parse_rules(text, kind, Evidence(nct_id="NCT1", quote=text, section="eligibility"))
        return r and [(p.parse_status, p.variable, p.operator, p.value, p.unit) for p in r]

    assert got("Serum Ca: ≥ 8.4 mg/dL and < 10.0 mg/dL") == [
        ("parsed", "calcium", ">=", 8.4, "mg/dL"), ("parsed", "calcium", "<", 10.0, "mg/dL")]
    assert got("The subject is male or female, 30 to 80 years of age on the date of informed consent.") == [
        ("parsed", "age", ">=", 30.0, "years"), ("parsed", "age", "<=", 80.0, "years")]
    assert got("Patient is > or = 18 years old.") == [("parsed", "age", ">=", 18.0, "years")]
    assert got("Systolic Blood Pressure (SBP) > or = 110 mmHg and < or = 180 mmHg") == [
        ("parsed", "sbp", ">=", 110.0, "mmHg"), ("parsed", "sbp", "<=", 180.0, "mmHg")]
    assert got("CA-125 elevated", "exclusion") is None              # "Ca" is case-sensitive: not calcium
    assert got("Plasma iPTH ≥350 pg/mL (35 pmol/L) and <1000 pg/mL (100 pmol/L)")[0][0] == "unparsed"
