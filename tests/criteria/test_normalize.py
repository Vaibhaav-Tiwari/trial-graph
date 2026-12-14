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
