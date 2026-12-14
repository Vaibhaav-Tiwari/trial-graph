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
