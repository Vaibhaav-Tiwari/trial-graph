import asyncio

import pytest

from trialgraph.contracts import CriterionProps, Evidence
from trialgraph.criteria.normalize import normalize_clauses, normalize_sync


def _ev(text):
    return Evidence(nct_id="NCT01234567", quote=text, section="eligibility")


def _item(text, kind="inclusion"):
    return (text, kind, _ev(text))


def _parsed(text, kind, variable, operator, value=None, unit=None, category="disease"):
    return CriterionProps(kind=kind, category=category, parse_status="parsed", confidence=0.9, variable=variable,
                          operator=operator, value=value, unit=unit, parser="selfgraph", evidence=_ev(text))


def _unparsed_from_extractor(text, kind):
    return [CriterionProps(kind=kind, category="other", parse_status="unparsed", confidence=0.0,
                           parser="selfgraph", evidence=_ev(text))]


class RecordingExtractor:
    def __init__(self, answers):
        self.answers = answers
        self.seen: list[str] = []

    async def __call__(self, items):
        self.seen.extend(text for text, _k, _e in items)
        return [self.answers[text](text, kind) for text, kind, _e in items]


def test_rules_win_and_extractor_sees_only_the_rest():
    ex = RecordingExtractor({"Prior kidney transplant": lambda t, k: [_parsed(t, k, "kidney_transplant", "present")],
                             "adequate organ function": lambda t, k: _unparsed_from_extractor(t, k)})
    out = asyncio.run(normalize_clauses(
        [_item("eGFR ≥ 30 mL/min/1.73m2"), _item("Prior kidney transplant", "exclusion"),
         _item("adequate organ function")], extract=ex))
    # Fully parsed by rules: not sent. No rule, and a rule's partial match: both sent.
    assert ex.seen == ["Prior kidney transplant", "adequate organ function"]
    assert [(p.variable, p.parser) for p in out[0]] == [("egfr", "rules")]
    assert [(p.variable, p.parser, p.kind) for p in out[1]] == [("kidney_transplant", "selfgraph", "exclusion")]
    assert out[2][0].parse_status == "unparsed"


def test_values_convert_to_canonical_units():
    [[p]] = asyncio.run(normalize_clauses([_item("Serum Creatinine > 2.0 mg/dL")]))
    assert (p.variable, p.operator, p.unit) == ("creatinine", ">", "umol/L")
    assert p.value == pytest.approx(176.8)
    assert p.evidence.quote == "Serum Creatinine > 2.0 mg/dL"


def test_unconvertible_unit_becomes_unparsed():
    text = "eGFR ≥ 30 mL/min"
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, "egfr", ">=", 30.0, "mL/min", "lab")]})
    [[p]] = asyncio.run(normalize_clauses([_item(text)], extract=ex))
    assert p.parse_status == "unparsed" and p.unit is None and p.evidence.quote == text


def test_numeric_variable_without_a_canonical_unit_is_unparsed():
    text = "Insulin requirement >60 units/day"
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, "insulin_requirement", ">", 60.0, "units/day")]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, "exclusion")], extract=ex))
    assert p.parse_status == "unparsed"


def test_extractor_variable_names_are_canonicalized():
    text = "Poor glycemic control, at or above 7%"
    ex = RecordingExtractor({text: lambda t, k: [
        _parsed(t, k, "glycated_hemoglobin", ">=", 7.0, "%", "other")]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, "exclusion")], extract=ex))
    assert ex.seen == [text]
    assert (p.variable, p.category, p.unit) == ("hba1c", "lab", "mmol/mol")
    assert p.value == pytest.approx((7 - 2.15) * 10.929)


def test_one_bad_criterion_unparses_the_clause():
    text = "Hemoglobin 9-11 g/dL and UACR 30-5000 mg/furlong"
    ex = RecordingExtractor({text: lambda t, k: [
        _parsed(t, k, "hemoglobin", ">=", 9.0, "g/dL", "lab"),
        _parsed(t, k, "uacr", ">=", 30.0, "mg/furlong", "lab")]})
    out = asyncio.run(normalize_clauses([_item(text)], extract=ex))
    assert len(out[0]) == 1 and out[0][0].parse_status == "unparsed"


def test_without_extractor_rule_misses_are_unparsed():
    [[p]] = asyncio.run(normalize_clauses([_item("Prior kidney transplant", "exclusion")]))
    assert p.parse_status == "unparsed" and p.evidence.quote == "Prior kidney transplant"


def test_normalize_sync_is_rules_only():
    assert normalize_sync("Prior kidney transplant", "exclusion", _ev("Prior kidney transplant"))[0].parse_status \
        == "unparsed"
    [lo, hi] = normalize_sync("Age 18 to 75 years", "inclusion", _ev("Age 18 to 75 years"))
    assert (lo.operator, lo.value, hi.operator, hi.value, lo.unit) == (">=", 18.0, "<=", 75.0, "years")


def test_exclusion_direction_survives_normalization():
    [p] = normalize_sync("eGFR < 30 mL/min/1.73m2", "exclusion", _ev("eGFR < 30 mL/min/1.73m2"))
    assert (p.kind, p.operator, p.value) == ("exclusion", "<", 30.0)


def test_uln_and_score_units_pass_through():
    [p] = normalize_sync("ALT ≤ 2.5 × ULN", "inclusion", _ev("ALT ≤ 2.5 × ULN"))
    assert (p.value, p.unit) == (2.5, "xULN")
    [e] = normalize_sync("ECOG Performance Status of ≤ 2", "inclusion", _ev("ECOG Performance Status of ≤ 2"))
    assert (e.variable, e.value, e.unit) == ("ecog", 2.0, "score")


def test_rule_partial_match_goes_to_the_extractor():
    text = "Diagnosed with chronic kidney disease (CKD) stage 3 or 4, with eGFR of 15-59 mL/min/1.73 m2"
    ex = RecordingExtractor({text: lambda t, k: [
        _parsed(t, k, "ckd_stage", "==", "3 or 4"),
        _parsed(t, k, "egfr", ">=", 15.0, "mL/min/1.73m2", "lab"), _parsed(t, k, "egfr", "<=", 59.0, "mL/min/1.73m2", "lab")]})
    out = asyncio.run(normalize_clauses([_item(text)], extract=ex))
    assert ex.seen == [text]
    assert [(p.variable, p.operator, p.value, p.parser) for p in out[0]] == [
        ("ckd_stage", "==", "3 or 4", "selfgraph"), ("egfr", ">=", 15.0, "selfgraph"), ("egfr", "<=", 59.0, "selfgraph")]


def test_partial_match_stays_unparsed_when_the_extractor_also_fails():
    text = "Diagnosed with type 2 diabetes at least 6 months ago, with HbA1c 7-10%"
    ex = RecordingExtractor({text: _unparsed_from_extractor})
    [[p]] = asyncio.run(normalize_clauses([_item(text)], extract=ex))
    assert p.parse_status == "unparsed" and p.evidence.quote == text


def test_egfr_component_is_the_last_resort():
    text = "Chronic kidney disease stage 3-4 (eGFR 15-59 mL/min/1.73m2 body surface area)"
    # The extractor represents the whole clause: its output wins.
    full = RecordingExtractor({text: lambda t, k: [
        _parsed(t, k, "ckd_stage", "==", "3-4"), _parsed(t, k, "egfr", ">=", 15.0, "mL/min/1.73m2", "lab"),
        _parsed(t, k, "egfr", "<=", 59.0, "mL/min/1.73m2", "lab")]})
    [out] = asyncio.run(normalize_clauses([_item(text)], extract=full))
    assert [p.variable for p in out] == ["ckd_stage", "egfr", "egfr"]
    # It can't: the eGFR part alone, from the rules.
    none = RecordingExtractor({text: _unparsed_from_extractor})
    [out] = asyncio.run(normalize_clauses([_item(text)], extract=none))
    assert [(p.variable, p.operator, p.value, p.parser) for p in out] == [
        ("egfr", ">=", 15.0, "rules"), ("egfr", "<=", 59.0, "rules")]
    assert out[0].evidence.quote == text
    assert [p.variable for p in normalize_sync(text, "inclusion", _ev(text))] == ["egfr", "egfr"]


def test_targeted_egfr_extraction_sees_only_unparsed_egfr_clauses():
    seen = []
    text = "Meet the criteria for CKD stage 3-4 (15 ≤eGFR<60 ml/(min*1.73m2)) in the KDIGO guideline."

    async def egfr(items):
        seen.extend(t for t, _k, _e in items)
        return [[_parsed(t, k, "egfr", ">=", 15.0, "ml/(min*1.73m2)", "lab")] for t, k, _e in items]

    out = asyncio.run(normalize_clauses([_item(text), _item("eGFR ≥ 30 mL/min/1.73m2"), _item("Prior kidney transplant")],
                                        extract_egfr=egfr))
    assert seen == [text]
    assert (out[0][0].variable, out[0][0].value, out[0][0].unit) == ("egfr", 15.0, "mL/min/1.73m2")



def test_negated_egfr_clause_is_never_read_as_the_requirement():
    text = "Subjects must not have an eGFR < 45 mL/min/1.73m2"
    assert normalize_sync(text, "inclusion", _ev(text))[0].parse_status == "unparsed"
    [[p]] = asyncio.run(normalize_clauses([_item(text)], extract=RecordingExtractor({text: _unparsed_from_extractor})))
    assert p.parse_status == "unparsed"


# --- clause-level negation / exception guard (review P1, applied to every path) ------------------------------

from trialgraph.criteria.normalize import clause_guard_refuses


def _x(t, k, *crits):
    return lambda text, kind: [_parsed(text, kind, *c) for c in crits]


@pytest.mark.parametrize(
    ("text", "kind", "answer", "status"),
    [
        # exclusion clauses phrased as requirements: refused (the literal reading inverts them)
        ("They will have no active liver disease", "exclusion", ("active_liver_disease", "absent"), "unparsed"),
        ("No patient will be nephrectomized", "exclusion", ("nephrectomy", "absent"), "unparsed"),
        ("Women must not be breastfeeding", "exclusion", ("breastfeeding", "absent"), "unparsed"),
        ("Subjects without diabetes", "exclusion", ("diabetes", "absent"), "unparsed"),
        ("Absence of informed consent", "exclusion", ("informed_consent", "absent"), "unparsed"),
        ("Free of malignancy for less than 5 years", "exclusion", ("malignancy", "absent"), "unparsed"),
        ("Patients who don't have a caregiver", "exclusion", ("caregiver", "absent"), "unparsed"),
        ("Never vaccinated against hepatitis B", "exclusion", ("hepatitis_b_vaccination", "absent"), "unparsed"),
        # exceptions and conditions: refused on any path
        ("Any form of diabetes other than T1D", "exclusion", ("type_1_diabetes", "present"), "unparsed"),
        ("Organ transplant other than kidney, cornea, and hair", "exclusion", ("organ_transplant", "present"),
         "unparsed"),
        ("Active malignancy excluding basal cell skin cancer", "exclusion", ("active_malignancy", "present"),
         "unparsed"),
        ("Gastrectomy (except for appendectomy)", "exclusion", ("gastrectomy", "present"), "unparsed"),
        ("Mechanical heart valve (does not include bioprosthetic valves)", "exclusion",
         ("mechanical_heart_valve", "present"), "unparsed"),
        ("Dialysis unless planned within 3 months", "exclusion", ("dialysis", "present"), "unparsed"),
        ("For participants without diabetes: receiving an SGLT2 inhibitor", "exclusion",
         ("prior_sglt2_inhibitor", "present"), "unparsed"),
        ("The patient has never been on cinacalcet OR,", "inclusion", ("prior_cinacalcet", "absent"), "unparsed"),
        ("for CKD patients without Diabetes", "inclusion", ("diabetes", "absent"), "unparsed"),
        ("Stroke, or", "exclusion", ("stroke", "present"), "parsed"),              # list punctuation
        ("Diabetes mellitus, or", "inclusion", ("diabetes_mellitus", "present"), "unparsed"),   # an alternative
        ("Cirrhosis; and", "exclusion", ("cirrhosis", "present"), "unparsed"),
        # inclusion negation: kept only when a criterion encodes it
        ("No history of diabetes mellitus", "inclusion", ("diabetes_mellitus", "absent"), "parsed"),
        ("Not on dialysis", "inclusion", ("dialysis", "absent"), "parsed"),
        ("Must not have received prior treatment with Caphosol", "inclusion", ("prior_caphosol", "absent"), "parsed"),
        ("Atrial fibrillation not due to a reversible cause", "inclusion", ("atrial_fibrillation", "present"),
         "unparsed"),
        ("Subjects must not have type 2 diabetes", "inclusion", ("type_2_diabetes", "present"), "unparsed"),
        # literal exclusion without negation: kept
        ("History of kidney transplant", "exclusion", ("kidney_transplant", "present"), "parsed"),
    ],
)
def test_clause_guard_on_the_extractor_path(text, kind, answer, status):
    ex = RecordingExtractor({text: _x(text, kind, answer)})
    [[p]] = asyncio.run(normalize_clauses([_item(text, kind)], extract=ex))
    assert p.parse_status == status
    assert p.evidence.quote == text


@pytest.mark.parametrize(
    ("text", "kind", "status"),
    [
        ("Serum bilirubin must not exceed 2X ULN", "exclusion", "unparsed"),   # found by the corpus audit
        ("ALT not more than 3 x ULN", "exclusion", "unparsed"),
        ("ALT not more than 3 x ULN", "inclusion", "parsed"),                  # a comparator in an inclusion clause
        ("Subjects must not have an eGFR < 45 mL/min/1.73m2", "inclusion", "unparsed"),
        ("Subjects must not have an eGFR < 45 mL/min/1.73m2", "exclusion", "unparsed"),
        ("No eGFR < 30 mL/min/1.73m2", "exclusion", "unparsed"),
        ("CKD patients not on dialysis with eGFR between 15 and 45 ml/min/1.73m2", "inclusion", "parsed"),
        ("Age 18-75 years, gender is not limited", "inclusion", "parsed"),
    ],
)
def test_clause_guard_on_the_rules_path(text, kind, status):
    assert normalize_sync(text, kind, _ev(text))[0].parse_status == status


def test_guard_reports_its_reason():
    assert clause_guard_refuses("Organ transplant other than kidney", "exclusion", []) == "exception"
    assert clause_guard_refuses("Women must not be breastfeeding", "exclusion", []) == "negated exclusion"
    assert clause_guard_refuses("History of kidney transplant", "exclusion", []) is None


NEGATION_FORMS = ["must not have an", "no", "never had an", "without an", "in the absence of an", "free of an",
                  "who don't have an"]
EXCEPTION_FORMS = ["unless they have an", "except those with an", "other than an"]


@pytest.mark.parametrize("kind", ["inclusion", "exclusion"])
@pytest.mark.parametrize("form", NEGATION_FORMS + EXCEPTION_FORMS)
def test_every_negation_and_exception_form_is_refused_on_the_rules_path(form, kind):
    for text in (f"Subjects {form} eGFR < 45 mL/min/1.73m2", f"Subjects {form} ALT > 3 x ULN",
                 f"CKD stage 3 with subjects {form} eGFR < 45 mL/min/1.73m2"):
        assert normalize_sync(text, kind, _ev(text))[0].parse_status == "unparsed", (text, kind)


@pytest.mark.parametrize("kind", ["inclusion", "exclusion"])
@pytest.mark.parametrize("form", NEGATION_FORMS + EXCEPTION_FORMS)
def test_every_negation_and_exception_form_is_refused_on_the_extractor_path(form, kind):
    # The model returns the literal criterion without encoding the negation or exception.
    text = f"Subjects {form} diabetes"
    ex = RecordingExtractor({text: _x(text, kind, ("diabetes", "present"))})
    [[p]] = asyncio.run(normalize_clauses([_item(text, kind)], extract=ex))
    assert p.parse_status == "unparsed", (text, kind)


# --- bound direction vs clause kind (W2.6 finding, NCT07020832) ------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind", "crits", "status"),
    [
        # W2.6 miss: "<20 or >120" excluded, stored as the band 20..120 -> excludes the normal range: refused
        ("Weigh less than 20kg or more than 120kg at screening.", "exclusion",
         [("weight", ">=", 20.0, "kg", "demographic"), ("weight", "<=", 120.0, "kg", "demographic")], "unparsed"),
        # the correct reading of the same clause: two outward exclusions
        ("Weigh less than 20kg or more than 120kg at screening.", "exclusion",
         [("weight", "<", 20.0, "kg", "demographic"), ("weight", ">", 120.0, "kg", "demographic")], "parsed"),
        # any variable: a band inside an exclusion clause is refused
        ("Hemoglobin 9 to 11 g/dL", "exclusion",
         [("hemoglobin", ">=", 9.0, "g/dL", "lab"), ("hemoglobin", "<=", 11.0, "g/dL", "lab")], "unparsed"),
        # inclusion: a band is fine, outward bounds are an "or" and are refused
        ("Age 18 to 75 years", "inclusion",
         [("age", ">=", 18.0, "years", "demographic"), ("age", "<=", 75.0, "years", "demographic")], "parsed"),
        ("BMI < 18 or > 40 kg/m2", "inclusion",
         [("bmi", "<", 18.0, "kg/m2", "demographic"), ("bmi", ">", 40.0, "kg/m2", "demographic")], "unparsed"),
        # compared in canonical units: 24 months is 2 years, so this is a band (real clause, extractor path)
        ("Aged between ≥24 months and <18 years at screening", "inclusion",
         [("age", ">=", 24.0, "months", "demographic"), ("age", "<", 18.0, "years", "demographic")], "parsed"),
        # bounds on different variables are independent
        ("SBP > 180 mmHg or DBP > 110 mmHg", "exclusion",
         [("sbp", ">", 180.0, "mmHg", "other"), ("dbp", "<", 200.0, "mmHg", "other")], "parsed"),
    ],
)
def test_bound_directions_must_fit_the_clause_kind(text, kind, crits, status):
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, *c) for c in crits]})
    out = asyncio.run(normalize_clauses([_item(text, kind)], extract=ex))
    assert out[0][0].parse_status == status


# --- extractor-output guards found in the W5 amendment audit (2026-12-15) ------------------------------------


@pytest.mark.parametrize(
    ("text", "kind", "crit", "status"),
    [
        # (a) a number with words around it, sent as text: refused unless it is an xULN multiple read back as a number
        ("Hepatic disease (AST greater than 3 mg per deciliter on two visits)", "exclusion",
         ("ast", ">", "3 mg per deciliter", None, "lab"), "unparsed"),
        ("Hepatic disease (ALT or AST greater than 3-times the upper limit of normal)", "exclusion",   # NCT02836574
         ("ast", ">", "3-times the upper limit of normal", None, "lab"), "parsed"),
        ("NYHA class III or IV heart failure", "exclusion", ("nyha_class", "==", "III", None, "other"), "parsed"),
        ("CKD stage 3 or 4", "inclusion", ("ckd_stage", "==", "3 or 4", None, "disease"), "parsed"),
        # ...but "3 times the upper limit of normal" as text is read as 3 xULN (the number is in the clause)
        ("Total bilirubin ≤ 1.5 x the upper limit of the normal range (ULN).", "inclusion",
         ("bilirubin", "<=", "1.5 x the upper limit of the normal range", None, "lab"), "parsed"),
        ("Elevated ALT during the run-in (above 3 times the upper limit of normal)", "exclusion",
         ("alt", ">", "4 times the upper limit of normal", None, "lab"), "unparsed"),   # 4 is not in the clause
        # "increased" describes a level; "rising ... after initial drop" is a change
        ("Increased liver enzymes (ALT > 3 times upper limit of normal) at Screening", "exclusion",
         ("alt", ">", 3.0, "xULN", "lab"), "parsed"),
        # (b) "absent" with nothing in the clause that negates (NCT02174627: an inverted extraction)
        ("Any treatment with roxadustat or a hypoxia-inducible factor prolyl hydroxylase inhibitor (HIF-PHI)",
         "exclusion", ("roxadustat", "absent", None, None, "prior_therapy"), "unparsed"),
        ("Not on dialysis", "inclusion", ("dialysis", "absent", None, None, "procedure"), "parsed"),
        ("Non-dialysis chronic kidney disease", "inclusion", ("dialysis", "absent", None, None, "procedure"), "parsed"),
        # (c) a rate of change is not a level (NCT07029503)
        ("Projected decline in eGFR to < 10 ml/min/1.73m2 within 12 months", "exclusion",
         ("egfr", "<", 10.0, "mL/min/1.73m2", "lab"), "unparsed"),
    ],
)
def test_extractor_output_guards(text, kind, crit, status):
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, *crit)]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, kind)], extract=ex))
    assert p.parse_status == status


def test_uln_text_becomes_a_number_in_xuln():
    text = "Total bilirubin ≤ 1.5 x the upper limit of the normal range (ULN)."
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, "bilirubin", "<=", "1.5 x the upper limit of the normal range",
                                                         None, "lab")]})
    [[p]] = asyncio.run(normalize_clauses([_item(text)], extract=ex))
    assert (p.variable, p.operator, p.value, p.unit) == ("bilirubin", "<=", 1.5, "xULN")


@pytest.mark.parametrize(
    ("text", "kind", "crit", "status"),
    [
        # NCT05510323: exclusion "Under 18 years old" stored as age >= 18 (inverted): refused
        ("Under 18 years old (legal minors in the country)", "exclusion", ("age", ">=", 18.0, "years", "demographic"), "unparsed"),
        ("Under 18 years old (legal minors in the country)", "exclusion", ("age", "<", 18.0, "years", "demographic"), "parsed"),
        ("Serum albumin of at least 3.0 g/dL (bromocresol green)", "inclusion", ("albumin", "<", 3.0, "g/dL", "lab"), "unparsed"),
        # both directions written: no verdict from the words, so the criterion stands
        ("BMI below 18 or above 40 kg/m2", "exclusion", ("bmi", ">", 40.0, "kg/m2", "demographic"), "parsed"),
        # reversed notation ("15 ≤ eGFR"): no verdict from the words
        ("CKD stage 3-4 (15 ≤eGFR<60 ml/(min*1.73m2))", "inclusion", ("egfr", ">=", 15.0, "mL/min/1.73m2", "lab"), "parsed"),
        # strictness wording is not a direction conflict
        ("Serum potassium < or = 5.5 mEq/L", "inclusion", ("potassium", "<=", 5.5, "mEq/L", "lab"), "parsed"),
    ],
)
def test_operator_direction_must_match_the_clause_words(text, kind, crit, status):
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, *crit)]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, kind)], extract=ex))
    assert p.parse_status == status


# --- PR #52 review fixes, over-refusal check, QA audit fixes (2026-12-15) ---------------------------------------


@pytest.mark.parametrize(
    ("text", "kind", "crit", "status", "value"),
    [
        # review 1: a text xULN value in a rate-of-change clause is refused like a numeric one
        ("ALT rising to > 3 times the upper limit of normal during run-in", "exclusion",
         ("alt", ">", "3 times the upper limit of normal", None, "lab"), "unparsed", None),
        # review 2: "3" is not in "3.5"
        ("Elevated ALT (above 3.5 x ULN) during run-in", "exclusion",
         ("alt", ">", "3 times the upper limit of normal", None, "lab"), "unparsed", None),
        # audit #52, #82: xULN in words
        ("Blood AST/ALT concentration exceeds three times Upper Normal Limit of Normal (UNL)", "exclusion",
         ("alt", ">", "three times Upper Normal Limit of Normal (UNL)", None, "lab"), "parsed", 3.0),
        ("Alanine aminotransferase (ALT) > upper limit of normal (ULN)", "exclusion",
         ("alt", ">", "upper limit of normal", None, "lab"), "parsed", 1.0),
        ("Bilirubin above twice the upper limit of normal", "exclusion",
         ("bilirubin", ">", "twice the upper limit of normal", None, "lab"), "parsed", 2.0),
        # over-refusals that must parse
        ("HIV-negative", "inclusion", ("hiv", "absent", None, None, "disease"), "parsed", None),
        ("Negative pregnancy test at screening", "inclusion", ("pregnancy", "absent", None, None, "other"), "parsed", None),
        ("Treatment-naive for HCV", "inclusion", ("prior_hcv_treatment", "absent", None, None, "prior_therapy"), "parsed", None),
        ("Decreased kidney function (eGFR < 60 mL/min/1.73m2) by CKD-EPI and something else", "inclusion",
         ("egfr", "<", 60.0, "mL/min/1.73m2", "lab"), "parsed", 60.0),
        ("Type 2 diabetes", "inclusion", ("diabetes_type", "==", "type 2", None, "disease"), "parsed", "type 2"),
        ("CKD stage 3 by KDIGO", "inclusion", ("ckd_stage", "==", "stage 3", None, "disease"), "parsed", "stage 3"),
        # still refused: a measurement in text, and a real rate
        ("Hepatic disease (AST greater than 3 mg per deciliter on two visits)", "exclusion",
         ("ast", ">", "3 mg per deciliter", None, "lab"), "unparsed", None),
        ("eGFR decline of more than 5 mL/min/1.73m2 in the last year", "exclusion",
         ("egfr", ">", 5.0, "mL/min/1.73m2", "lab"), "unparsed", None),
        # subgroup scope written inline (audit #99, #22)
        ("ESA users: Hb >= 9.0 g/dL", "inclusion", ("hemoglobin", ">=", 9.0, "g/dL", "lab"), "unparsed", None),
        ("Participants not on dialysis must have an estimated glomerular filtration rate of < 60 mL/min/1.73m2",
         "inclusion", ("egfr", "<", 60.0, "mL/min/1.73m2", "lab"), "unparsed", None),
        ("Serum Ca: >= 8.4 mg/dL and < 10.0 mg/dL and other", "inclusion",
         ("calcium", ">=", 8.4, "mg/dL", "lab"), "parsed", 8.4 * 10 / 40.078),
    ],
)
def test_review_and_audit_fixes(text, kind, crit, status, value):
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, *crit)]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, kind)], extract=ex))
    assert p.parse_status == status, text
    if value is not None:
        assert p.value == (pytest.approx(value) if isinstance(value, float) else value)


def test_a_clause_scoped_to_a_cohort_is_unparsed():
    from trialgraph.contracts import Evidence

    ev = Evidence(nct_id="NCT1", quote="Autonomic disorders?", section="eligibility (scope: for health older subjects)")
    ex = RecordingExtractor({"Autonomic disorders?": lambda t, k: [_parsed(t, k, "autonomic_disorder", "present")]})
    [[p]] = asyncio.run(normalize_clauses([("Autonomic disorders?", "exclusion", ev)], extract=ex))
    assert p.parse_status == "unparsed"


def test_an_exclusion_of_subjects_on_a_drug_is_not_a_subgroup_scope():
    text = "Subjects on warfarin or rosuvastatin will also be excluded."
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, "warfarin", "present", None, None, "prior_therapy")]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, "exclusion")], extract=ex))
    assert p.parse_status == "parsed"


def test_an_unreadable_uln_value_in_words_is_never_stored_as_text():
    text = "Transaminases more than two times upper reference levels"
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, "alt", ">", "two times upper reference levels",
                                                         None, "lab")]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, "exclusion")], extract=ex))
    assert p.parse_status == "unparsed"


@pytest.mark.parametrize(
    ("text", "crit"),
    [
        ("Serum potassium not exceeding 5.0 mmol/L (local lab)", ("potassium", "<=", 5.0, "mmol/L", "lab")),
        ("Hemoglobin no less than 9 g/dL (local lab)", ("hemoglobin", ">=", 9.0, "g/dL", "lab")),
        ("Serum potassium not greater than 5.0 mmol/L (local lab)", ("potassium", "<=", 5.0, "mmol/L", "lab")),
        ("Serum potassium no greater than 5.0 mmol/L (local lab)", ("potassium", "<=", 5.0, "mmol/L", "lab")),
        ("Hemoglobin not below 9 g/dL (local lab)", ("hemoglobin", ">=", 9.0, "g/dL", "lab")),
        ("Serum potassium not above 5.0 mmol/L (local lab)", ("potassium", "<=", 5.0, "mmol/L", "lab")),
        ("ALT not exceeding 3 times ULN (local lab)", ("alt", "<=", "3 times ULN", None, "lab")),
    ],
)
def test_negated_comparators_are_not_read_as_their_opposite(text, crit):
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, *crit)]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, "inclusion")], extract=ex))
    assert p.parse_status == "parsed", text


@pytest.mark.parametrize(
    ("text", "crit", "status"),
    [
        # review: inverted absent output on a fixed "non-" name is still refused (v4 QA rows)
        ("Use of NSAIDs (Non-Steroidal Anti-Inflammatory Drugs)", ("nsaid_use", "absent", None, None, "prior_therapy"),
         "unparsed"),
        ("Known non-MASH liver disease.", ("non_mash_liver_disease", "absent", None, None, "disease"), "unparsed"),
        # a real "non-" negation still counts
        ("Non-smoker", ("smoking", "absent", None, None, "other"), "parsed"),
        ("Non diabetic patients", ("diabetes", "absent", None, None, "disease"), "parsed"),
    ],
)
def test_non_in_a_fixed_or_own_name_is_not_a_negation(text, crit, status):
    kind = "inclusion" if status == "parsed" else "exclusion"
    ex = RecordingExtractor({text: lambda t, k: [_parsed(t, k, *crit)]})
    [[p]] = asyncio.run(normalize_clauses([_item(text, kind)], extract=ex))
    assert p.parse_status == status, text
