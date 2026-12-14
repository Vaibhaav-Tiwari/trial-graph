"""Contracts shared by the Shape A workstreams (plan Task 0).

Ingestion (W1), normalization (W2), aggregation (W3), the UI and API (W4) and amendment history (W5) build
against these models. Change them only in a reviewed PR, because every workstream imports them.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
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


# Graph structure for normalized criteria (orchestrator decision, W3's final shape). HydraDB 0.5.0 Cypher filters and
# groups on node ids, names and types and on relation types, endpoints and is_current, but not on entity or
# relation `properties` (SelfGraph keeps those in a JSON string inside the record's doc). It also has no
# count(DISTINCT ...), so the shape keeps one current path per (trial, group key), and plain count(*) is exact.
# SelfGraph derives relation ids from (from, type, to), so each direct edge below exists at most once per pair.
#   Trial -[HAS_CONSTRAINT]-> Constraint                          distributions: count(*) grouped by c.name
#   Trial -[INCLUDES_VARIABLE | EXCLUDES_VARIABLE]-> Variable     shares: count(*)
#   EligibilityCriterion -[CONSTRAINS]-> Constraint              the clause that produced it; its quote is the evidence
#   Constraint -[OF_VARIABLE]-> Variable
#   EligibilityCriterion -[HAS_PARSE_STATUS]-> ParseStatus       unparsed clauses get no Constraint; counted by this edge
#   Trial -[FIRST_POSTED]-> FirstPosted                          `before` filter: fp.name < $before (ISO date text)
# A current relation's event_time is the latest version that asserted it, so first-posted dates are nodes, not
# event times. CriterionProps stays the Python-side type: names come from it, and it is also stored as the clause
# node's properties for display.
KIND_VARIABLE_RELATION: dict[str, str] = {"inclusion": "INCLUDES_VARIABLE", "exclusion": "EXCLUDES_VARIABLE"}
_SEP = "|"


def canonical_value(value: float | str | None) -> str:
    """Numbers in plain decimal without trailing zeros (30 -> "30", 1.50 -> "1.5", 0.0005 -> "0.0005"); text
    lowercased with whitespace collapsed; None -> ""."""
    if value is None:
        return ""
    if isinstance(value, int | float) and not isinstance(value, bool):
        text = format(Decimal(str(value)).normalize(), "f")
        return text.removesuffix(".0")
    return " ".join(str(value).split()).lower()


def constraint_name(props: CriterionProps) -> str:
    """``<variable>|<kind>|<operator>|<value>|<unit>``, e.g. ``egfr|exclusion|<|30|mL/min/1.73m2``."""
    if props.parse_status == "unparsed":
        raise ValueError("an unparsed criterion has no Constraint")
    parts = (props.variable or "", props.kind, props.operator or "", canonical_value(props.value), props.unit or "")
    if any(_SEP in part for part in parts):
        raise ValueError(f"constraint parts cannot contain {_SEP!r}: {parts}")
    return _SEP.join(parts)


def constraint_id(props: CriterionProps) -> str:
    """The Constraint's entity id exactly as SelfGraph stores it (lowercased; spaces become hyphens)."""
    from selfgraph.ids import canonical_entity_id

    return canonical_entity_id("constraint:" + constraint_name(props))


def parse_constraint_name(name: str) -> tuple[str, str, str, float | str | None, str | None]:
    """(variable, kind, operator, value, unit) from a Constraint name; numbers come back as float."""
    variable, kind, operator, value, unit = name.split(_SEP)
    parsed: float | str | None
    try:
        parsed = float(value) if value else None
    except ValueError:
        parsed = value
    return variable, kind, operator, parsed, unit or None


def variable_id(variable: str) -> str:
    return f"variable:{variable.lower()}"


def first_posted_id(day: str) -> str:
    """``firstposted:<YYYY-MM-DD>``; the node's name is the date, shared by every trial posted that day."""
    return f"firstposted:{day}"


def parse_status_id(status: ParseStatus) -> str:
    return f"parsestatus:{status}"


# Benchmark carry-over structure (W3.4, trialgraph_eval_v2). The tier_a questions ask about outcome designations
# from posted results, intervention types and start dates. Those live in entity properties, which Cypher can't read,
# so build_document(structural=True) also writes them as structure:
#   OutcomeMeasure -[HAS_SOURCE]-> OutcomeSource      'outcomesource:results' | 'outcomesource:registered'
#   Trial -[USES_INTERVENTION_TYPE]-> InterventionType  one path per (trial, type); Intervention nodes are shared
#   Trial -[STARTED]-> StartDate                        name = ISO start date, compared as text
#   Trial -[HAS_TITLE]-> TrialTitle                     official and brief title, so a question can name a trial
OutcomeSourceName = Literal["results", "registered"]


def outcome_source_id(source: OutcomeSourceName) -> str:
    return f"outcomesource:{source}"


def title_id(title: str) -> str:
    """``trialtitle:<sha1 of the lowercased, whitespace-collapsed title>``."""
    import hashlib

    return "trialtitle:" + hashlib.sha1(" ".join(title.split()).lower().encode()).hexdigest()[:16]


def start_date_id(day: str) -> str:
    """``startdate:<YYYY-MM-DD>``; the node's name is the date, shared by every trial that started that day."""
    return f"startdate:{day}"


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


AmendmentChange = Literal["added", "removed", "threshold_changed", "uncertain"]


class Amendment(BaseModel):
    """One change to a trial's criteria on one variable between two consecutive eligibility versions (W5.2).

    ``before_text``/``after_text`` are the clause quotes; ``before_value``/``after_value`` describe the bounds
    ("egfr >= 30 mL/min/1.73m2"). "uncertain" marks an apparent add/remove where the other version has an unparsed
    clause that mentions the variable: shown with that caveat, never counted.
    """

    nct_id: str
    date: date
    before_text: str | None
    after_text: str | None
    coverage: str
    variable: str | None = None
    kind: Kind | None = None
    change: AmendmentChange | None = None
    before_value: str | None = None
    after_value: str | None = None
    version_from: int | None = None
    version_to: int | None = None
    evidence: list[str] = Field(default_factory=list)


class CriterionResult(BaseModel):
    draft: CriterionProps
    share: AggRow | None
    of_trials: int
    distribution: list[AggRow]
    position: DraftPosition | None
    amendments: list[Amendment]
    query_ids: list[str]
    note: str | None = None
    # W5.2: precedent trials (with eligibility history, in scope) that amended this variable+kind, and how many
    # precedents in scope have eligibility history at all (the denominator).
    amended: AggRow | None = None
    amended_of: int | None = None


# W5.1 coverage labels, used verbatim in the API and UI (trialgraph.coverage documents the definitions).
FULL_ELIGIBILITY_HISTORY = "full eligibility history"
CURRENT_ONLY = "current only"


def partial_history_label(on_disk: int, versions: int) -> str:
    return f"eligibility history partial ({on_disk} of {versions} eligibility versions)"


def snapshots_label(day: date) -> str:
    return f"snapshots since {day.isoformat()}"


class Coverage(BaseModel):
    """Precedents by W5.1 label; ``full_history`` counts "full eligibility history"."""

    full_history: int
    snapshots_since: int
    current_only: int
    total: int
    partial_history: int = 0


class DraftCheckResponse(BaseModel):
    indication: str
    before: date | None
    coverage: Coverage
    criteria: list[CriterionResult]
    unparsed: list[str]
    elapsed_ms: float


# W5.2 amendment structure. Every query starts at an indexed node and walks outward (no full edge scan), dates are
# the leading part of names so `before` is a name comparison, and the kind is in the edge type so count(*) groups by
# (variable, kind) exactly, without DISTINCT:
#   Variable <-[AMENDS_INCLUDED_VARIABLE | AMENDS_EXCLUDED_VARIABLE]- VariableAmendment
#       (one per trial, variable and kind; name "<first change date>|<variable>|<kind>")
#   Trial -[HAS_VARIABLE_AMENDMENT]-> VariableAmendment -[HAS_EVENT]-> AmendmentEvent (amendment_event_name)
#   Trial -[HAS_COVERAGE]-> HistoryCoverage (history_coverage_id of the W5.1 label)
# Only counted changes (added, removed, threshold_changed) are written, and only for trials with full eligibility
# history, so "N of M precedents amended" has N within M.
KIND_AMENDS_RELATION: dict[str, str] = {"inclusion": "AMENDS_INCLUDED_VARIABLE", "exclusion": "AMENDS_EXCLUDED_VARIABLE"}


def variable_amendment_name(first_date: str, variable: str, kind: str) -> str:
    """``<YYYY-MM-DD>|<variable>|<kind>``: ``name < $before`` keeps trials whose first change came before it."""
    return _SEP.join((first_date, variable, kind))


def variable_amendment_id(nct_id: str, variable: str, kind: str) -> str:
    from selfgraph.ids import canonical_entity_id

    return canonical_entity_id(f"variableamendment:{nct_id.lower()}-{variable}-{kind[:3]}")


def nct_of_variable_amendment(sid: str) -> str:
    return sid.split(":", 1)[1].split("-", 1)[0].upper()


def amendment_event_name(a: Amendment) -> str:
    """``<YYYY-MM-DD>|<variable>|<kind>|<change>|<before>|<after>|v<from>-v<to>`` (date first: ``name < $before``)."""
    parts = (a.date.isoformat(), a.variable or "", a.kind or "", a.change or "", a.before_value or "",
             a.after_value or "", f"v{a.version_from}-v{a.version_to}")
    return _SEP.join(p.replace(_SEP, "/") for p in parts)


def parse_amendment_event_name(name: str) -> dict[str, str]:
    keys = ("date", "variable", "kind", "change", "before_value", "after_value", "versions")
    return dict(zip(keys, name.split(_SEP), strict=True))


def amendment_event_id(nct_id: str, a: Amendment) -> str:
    from selfgraph.ids import canonical_entity_id

    return canonical_entity_id(f"amendmentevent:{nct_id.lower()}-v{a.version_to}-{a.variable}-{(a.kind or '')[:3]}")


def history_coverage_id(label: str) -> str:
    from selfgraph.ids import canonical_entity_id

    return canonical_entity_id("historycoverage:" + re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-"))
