"""Contracts shared by the Shape A workstreams (plan Task 0).

Ingestion (W1), normalization (W2), aggregation (W3), the UI and API (W4) and amendment history (W5) build
against these models. Change them only in a reviewed PR, because every workstream imports them.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Category = Literal["demographic", "lab", "disease", "prior_therapy", "comorbidity", "procedure", "other"]
Kind = Literal["inclusion", "exclusion"]
Operator = Literal["<", "<=", ">", ">=", "==", "!=", "present", "absent"]
ParseStatus = Literal["parsed", "unparsed"]
Parser = Literal["rules", "selfgraph"]

CONFIDENCE_MIN = 0.8
BENCHMARK_NAMESPACE = "trialgraph_eval"
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_]*$")


class Evidence(BaseModel):
    """The verbatim clause a criterion was parsed from. ``nct_id`` is "draft" for pasted draft text."""

    nct_id: str
    quote: str
    section: str
    version_date: date | None = None


class CriterionProps(BaseModel):
    """Properties of one normalized EligibilityCriterion.

    A numeric range ("18 to 75 years") is two criteria (>= 18 and <= 75) that share one Evidence.
    An unparsed clause keeps only its text (in ``evidence``) and carries no variable, operator, value or unit.
    """

    kind: Kind
    category: Category
    parse_status: ParseStatus
    confidence: float = Field(ge=0.0, le=1.0)
    variable: str | None = None
    operator: Operator | None = None
    value: float | str | None = None
    unit: str | None = None
    parser: Parser | None = None
    evidence: Evidence

    @model_validator(mode="after")
    def _status_matches_fields(self) -> CriterionProps:
        parsed_fields = (self.variable, self.operator, self.value, self.unit)
        if self.parse_status == "unparsed" and any(f is not None for f in parsed_fields):
            raise ValueError("an unparsed criterion carries no variable, operator, value or unit")
        if self.parse_status == "parsed":
            if self.variable is None or self.operator is None:
                raise ValueError("a parsed criterion needs a variable and an operator")
            if self.confidence < CONFIDENCE_MIN:
                raise ValueError(f"a parsed criterion needs confidence >= {CONFIDENCE_MIN}")
        return self


# Graph structure for normalized criteria (orchestrator decision, option B). HydraDB 0.5.0 Cypher filters and groups
# on node ids, names and types and on relation types, endpoints, is_current and event_time, but not on entity or
# relation `properties` (SelfGraph keeps those in a JSON string). So a parsed criterion is written as structure:
#   EligibilityCriterion -[CONSTRAINS]-> Constraint -[OF_VARIABLE]-> Variable
#   Trial -[REGISTERED]-> RegistrationEvent, whose relation event_time is the first-posted date (the `before` filter)
# A Constraint is shared by every clause with the same variable, kind, operator, value and canonical unit, so shares
# and threshold distributions are Cypher groupings. Unparsed clauses get no Constraint; a separate query counts
# them. CriterionProps stays the Python-side type: the Constraint name is derived from it, and it is also stored
# as the clause node's properties for display.
OP_TOKENS: dict[str, str] = {"<": "lt", "<=": "le", ">": "gt", ">=": "ge", "==": "eq", "!=": "ne",
                             "present": "present", "absent": "absent"}
_OPS_BY_TOKEN = {v: k for k, v in OP_TOKENS.items()}
_SEP = "|"
VALUE_DECIMALS = 4


def variable_node_id(variable: str) -> str:
    return f"variable:{variable.lower()}"


def registration_event_id(nct_id: str) -> str:
    return f"registrationevent:{nct_id.lower()}"


def _value_text(value: float | str | None) -> str:
    """Numbers as fixed 4-decimal text (30 -> '30.0000'), so equal thresholds share one Constraint."""
    if value is None:
        return ""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return f"{float(value):.{VALUE_DECIMALS}f}"
    return str(value).strip().lower()


def constraint_name(props: CriterionProps) -> str:
    """``<variable>|<kind>|<op>|<value>|<unit>`` with op tokens and the canonical unit (case kept)."""
    if props.parse_status == "unparsed":
        raise ValueError("an unparsed criterion has no Constraint")
    parts = (props.variable or "", props.kind, OP_TOKENS[props.operator or ""], _value_text(props.value),
             props.unit or "")
    if any(_SEP in part for part in parts):
        raise ValueError(f"constraint parts cannot contain {_SEP!r}: {parts}")
    return _SEP.join(parts)


def constraint_node_id(props: CriterionProps) -> str:
    """The Constraint's entity id; SelfGraph lowercases explicit ids and keeps '|' and '/'."""
    return "constraint:" + constraint_name(props).lower()


def parse_constraint_name(name: str) -> tuple[str, str, str, float | str | None, str | None]:
    """(variable, kind, operator, value, unit) from a Constraint name; numbers come back as float."""
    variable, kind, token, value, unit = name.split(_SEP)
    parsed: float | str | None
    try:
        parsed = float(value) if value else None
    except ValueError:
        parsed = value
    return variable, kind, _OPS_BY_TOKEN[token], parsed, unit or None


class Indication(BaseModel):
    """One indication corpus: its CT.gov query and its own HydraDB namespace."""

    key: str
    label: str
    conditions: list[str]
    phases: list[str] = Field(default_factory=lambda: ["PHASE2", "PHASE3"])
    first_posted_from: date = date(2010, 1, 1)
    max_trials: int = 1500
    fallback_first_posted_from: date = date(2015, 1, 1)

    @field_validator("key")
    @classmethod
    def _key_is_slug(cls, key: str) -> str:
        if not _SLUG.match(key):
            raise ValueError("key must be a lowercase slug: letters, digits and underscores")
        if f"trialgraph_{key}" == BENCHMARK_NAMESPACE:
            raise ValueError(f"key would map to the benchmark namespace {BENCHMARK_NAMESPACE}")
        return key

    @property
    def namespace(self) -> str:
        return f"trialgraph_{self.key}"


class AggRow(BaseModel):
    """One aggregation row. ``members`` are the sorted NCT ids behind ``value``; ``evidence`` are relation ids."""

    key: str
    value: float | int | str | None
    members: list[str]
    evidence: list[str] = Field(default_factory=list)


class AggResult(BaseModel):
    """The rows of one fixed Cypher template. ``query_id`` is the template key in aggregate.TEMPLATES."""

    query_id: str
    params: dict[str, Any]
    before: date | None
    total_trials: int
    rows: list[AggRow]


class DraftCheckRequest(BaseModel):
    indication: str
    text: str
    before: date | None = None
    phrase: bool = False


class DraftPosition(BaseModel):
    """Where a draft threshold sits among ``comparable`` precedent thresholds; ties count as neither."""

    stricter_than: float
    looser_than: float
    comparable: int


class Amendment(BaseModel):
    nct_id: str
    date: date
    before_text: str | None
    after_text: str | None
    coverage: str


class CriterionResult(BaseModel):
    draft: CriterionProps
    share: AggRow | None
    of_trials: int
    distribution: list[AggRow]
    position: DraftPosition | None
    amendments: list[Amendment]
    query_ids: list[str]
    note: str | None = None


class Coverage(BaseModel):
    full_history: int
    snapshots_since: int
    current_only: int
    total: int


class DraftCheckResponse(BaseModel):
    indication: str
    before: date | None
    coverage: Coverage
    criteria: list[CriterionResult]
    unparsed: list[str]
    elapsed_ms: float
