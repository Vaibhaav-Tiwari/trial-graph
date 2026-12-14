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
                                  coverage="full history")],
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



def test_constraint_name_round_trips_with_fixed_decimals():
    from trialgraph.contracts import constraint_name, constraint_node_id, parse_constraint_name

    a = _parsed()
    b = _parsed(evidence=Evidence(nct_id="NCT00000002", quote="eGFR<30", section="Exclusion Criteria"))
    assert constraint_name(a) == constraint_name(b) == "egfr|exclusion|lt|30.0000|mL/min/1.73m2"
    assert constraint_node_id(a) == "constraint:egfr|exclusion|lt|30.0000|ml/min/1.73m2"
    assert parse_constraint_name(constraint_name(a)) == ("egfr", "exclusion", "<", 30.0, "mL/min/1.73m2")
    alt = _parsed(kind="inclusion", operator="<=", value=2.5, unit="xULN", variable="alt")
    assert constraint_name(alt) == "alt|inclusion|le|2.5000|xULN"
    assert constraint_name(_parsed(value=30)) == constraint_name(_parsed(value=30.00001)) == constraint_name(a)
    present = _parsed(operator="present", value=None, unit=None, variable="pregnancy")
    assert constraint_name(present) == "pregnancy|exclusion|present||"
    assert parse_constraint_name(constraint_name(present)) == ("pregnancy", "exclusion", "present", None, None)


def test_node_ids_for_variable_and_registration():
    from trialgraph.contracts import registration_event_id, variable_node_id

    assert variable_node_id("egfr") == "variable:egfr"
    assert registration_event_id("NCT01601847") == "registrationevent:nct01601847"


def test_unparsed_criteria_have_no_constraint():
    from trialgraph.contracts import constraint_name

    unparsed = CriterionProps(kind="inclusion", category="other", parse_status="unparsed", confidence=0.3, evidence=EV)
    with pytest.raises(ValueError, match="unparsed"):
        constraint_name(unparsed)


def test_schema_declares_the_constraint_structure():
    schema = build_schema()
    assert {"Variable", "Constraint", "RegistrationEvent"} <= {e.name for e in schema.entities}
    rels = {r.type: (r.from_.types, r.to.types, r.from_.max_count) for r in schema.relations}
    assert rels["CONSTRAINS"][:2] == (["EligibilityCriterion"], ["Constraint"])
    assert rels["OF_VARIABLE"] == (["Constraint"], ["Variable"], 1)
    assert rels["REGISTERED"] == (["Trial"], ["RegistrationEvent"], 1)
    assert not {"INCLUDES", "EXCLUDES", "ON_VARIABLE", "FROM_CLAUSE"} & set(rels)
