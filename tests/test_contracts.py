"""Shape A cross-workstream contracts (plan Task 0)."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from trialgraph.contracts import (
    CONFIDENCE_MIN,
    AggRow,
    Amendment,
    Coverage,
    CriterionProps,
    CriterionResult,
    DraftCheckRequest,
    DraftCheckResponse,
    DraftPosition,
    Evidence,
    Indication,
)
from trialgraph.schema import build_schema

EV = Evidence(nct_id="NCT01601847", quote="eGFR < 30 mL/min/1.73m2", section="Exclusion Criteria")


def _parsed(**kw) -> CriterionProps:
    base = {"kind": "exclusion", "category": "lab", "parse_status": "parsed", "confidence": 1.0, "variable": "egfr",
            "operator": "<", "value": 30.0, "unit": "mL/min/1.73m2", "parser": "rules", "evidence": EV}
    return CriterionProps(**{**base, **kw})


def test_unparsed_criterion_carries_no_parsed_fields():
    ok = CriterionProps(kind="inclusion", category="other", parse_status="unparsed", confidence=0.3, evidence=EV)
    assert ok.variable is None and ok.operator is None and ok.value is None and ok.unit is None
    for field, value in (("variable", "egfr"), ("operator", "<"), ("value", 30.0), ("unit", "mL/min/1.73m2")):
        with pytest.raises(ValidationError):
            CriterionProps(kind="inclusion", category="other", parse_status="unparsed", confidence=0.3,
                           evidence=EV, **{field: value})


def test_parsed_criterion_needs_confidence_floor():
    assert CONFIDENCE_MIN == 0.8
    assert _parsed(confidence=0.8).confidence == 0.8
    with pytest.raises(ValidationError):
        _parsed(confidence=0.79)
    with pytest.raises(ValidationError):
        _parsed(variable=None)
    with pytest.raises(ValidationError):
        _parsed(operator=None)
    with pytest.raises(ValidationError):
        _parsed(confidence=1.5)


def test_indication_namespace_is_never_the_benchmark():
    ckd = Indication(key="ckd", label="Chronic kidney disease", conditions=["chronic kidney disease"])
    assert ckd.namespace == "trialgraph_ckd"
    assert ckd.phases == ["PHASE2", "PHASE3"]
    assert ckd.first_posted_from == date(2010, 1, 1)
    assert ckd.max_trials == 1500 and ckd.fallback_first_posted_from == date(2015, 1, 1)
    with pytest.raises(ValidationError):
        Indication(key="eval", label="x", conditions=["x"])
    with pytest.raises(ValidationError):
        Indication(key="Not A Slug", label="x", conditions=["x"])


def test_draft_check_response_round_trips_json():
    draft = _parsed(evidence=Evidence(nct_id="draft", quote="eGFR < 30", section="Draft"))
    resp = DraftCheckResponse(
        indication="ckd",
        before=date(2018, 1, 1),
        coverage=Coverage(full_history=3, snapshots_since=10, current_only=40, total=53),
        criteria=[CriterionResult(
            draft=draft,
            share=AggRow(key="uses", value=2, members=["NCT1", "NCT2"]),
            of_trials=53,
            distribution=[AggRow(key="30", value=30.0, members=["NCT1"], evidence=["relation:a"])],
            position=DraftPosition(stricter_than=0.6, looser_than=0.2, comparable=5),
            amendments=[Amendment(nct_id="NCT1", date=date(2016, 1, 8), before_text="< 15", after_text="< 10",
                                  coverage="full eligibility history")],
            query_ids=["variable_share", "threshold_distribution"],
        )],
        unparsed=["adequate organ function"],
        elapsed_ms=812.5,
    )
    assert DraftCheckResponse.model_validate_json(resp.model_dump_json()) == resp
    req = DraftCheckRequest(indication="ckd", text="eGFR < 30")
    assert req.before is None and req.phrase is False


def test_schema_declares_criterion_properties_optional():
    crit = next(e for e in build_schema().entities if e.name == "EligibilityCriterion")
    props = {p.name: p for p in crit.properties}
    assert props["kind"].required is True
    for name in ("variable", "operator", "value", "unit", "category", "parse_status", "confidence", "parser"):
        assert name in props and props[name].required is False




def test_canonical_value_formats():
    from trialgraph.contracts import canonical_value

    assert canonical_value(30) == canonical_value(30.0) == "30"
    assert canonical_value(1.50) == "1.5"
    assert canonical_value(0.0005) == "0.0005"
    assert canonical_value(-2) == "-2"
    assert canonical_value(100000) == "100000"
    assert canonical_value("  Positive   Test ") == "positive test"
    assert canonical_value(None) == ""


def test_constraint_name_and_id_round_trip():
    from trialgraph.contracts import constraint_id, constraint_name, parse_constraint_name

    a = _parsed()
    b = _parsed(evidence=Evidence(nct_id="NCT00000002", quote="eGFR<30", section="Exclusion Criteria"))
    assert constraint_name(a) == constraint_name(b) == "egfr|exclusion|<|30|mL/min/1.73m2"
    assert constraint_id(a) == "constraint:egfr|exclusion|<|30|ml/min/1.73m2"
    assert parse_constraint_name(constraint_name(a)) == ("egfr", "exclusion", "<", 30.0, "mL/min/1.73m2")
    alt = _parsed(kind="inclusion", operator="<=", value=2.5, unit="xULN", variable="alt")
    assert constraint_name(alt) == "alt|inclusion|<=|2.5|xULN"
    present = _parsed(operator="present", value=None, unit=None, variable="pregnancy")
    assert constraint_name(present) == "pregnancy|exclusion|present||"
    assert parse_constraint_name(constraint_name(present)) == ("pregnancy", "exclusion", "present", None, None)


def test_node_ids():
    from trialgraph.contracts import first_posted_id, parse_status_id, variable_id

    assert variable_id("egfr") == "variable:egfr"
    assert first_posted_id("2016-05-01") == "firstposted:2016-05-01"
    assert parse_status_id("unparsed") == "parsestatus:unparsed"


def test_kind_maps_to_variable_relation():
    from trialgraph.contracts import KIND_VARIABLE_RELATION

    assert KIND_VARIABLE_RELATION == {"inclusion": "INCLUDES_VARIABLE", "exclusion": "EXCLUDES_VARIABLE"}


def test_unparsed_criteria_have_no_constraint():
    from trialgraph.contracts import constraint_name

    unparsed = CriterionProps(kind="inclusion", category="other", parse_status="unparsed", confidence=0.3, evidence=EV)
    with pytest.raises(ValueError, match="unparsed"):
        constraint_name(unparsed)


def test_schema_declares_the_final_structure():
    schema = build_schema()
    names = {e.name for e in schema.entities}
    assert {"Variable", "Constraint", "FirstPosted", "ParseStatus"} <= names and "RegistrationEvent" not in names
    rels = {r.type: (r.from_.types, r.to.types, r.from_.max_count) for r in schema.relations}
    assert rels["HAS_CONSTRAINT"][:2] == (["Trial"], ["Constraint"])
    assert rels["INCLUDES_VARIABLE"][:2] == (["Trial"], ["Variable"])
    assert rels["EXCLUDES_VARIABLE"][:2] == (["Trial"], ["Variable"])
    assert rels["CONSTRAINS"][:2] == (["EligibilityCriterion"], ["Constraint"])
    assert rels["OF_VARIABLE"] == (["Constraint"], ["Variable"], 1)
    assert rels["HAS_PARSE_STATUS"] == (["EligibilityCriterion"], ["ParseStatus"], 1)
    assert rels["FIRST_POSTED"] == (["Trial"], ["FirstPosted"], 1)
    assert "REGISTERED" not in rels
