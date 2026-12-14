"""Draft check (Shape A plan, W3.2): for each draft eligibility criterion, how precedent trials use it.

For every parsed draft criterion the result gives:
- `share`: precedents with a criterion of the same kind on the same variable (members listed);
- `distribution`: precedent thresholds with the same kind, operator family and canonical unit;
- `position`: where the draft threshold sits among them;
- `amendments`: precedents that later changed it (W5.2).

All numbers come from `trialgraph.aggregate` (Cypher `count(*)` with member trials and query ids). This module
only picks rows and computes the draft's position over them. It never counts trials itself.

The draft goes through the same W2 normalizer as the precedents, so a value in another unit is converted
(creatinine 1.5 mg/dL becomes 132.6 umol/L) before it's compared. A unit with no conversion leaves the clause
unparsed. A parsed criterion whose unit no precedent shares (ALT in xULN against precedents in U/L) is reported as
"no comparable unit" and never compared raw. Clauses the normalizer can't parse are listed in `unparsed`, not
guessed.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import date
from types import ModuleType
from typing import Any

from trialgraph import aggregate as default_aggregate
from trialgraph.contracts import (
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
    Kind,
    parse_constraint_name,
)
from trialgraph.ingest import _parse_criteria

Normalize = Callable[[str, Kind, Evidence], list[CriterionProps]]
CoverageOf = Callable[[str], tuple[str, date | None]]
AmendmentsFor = Callable[[str, date | None], Awaitable[list[Amendment]]]


def split_draft(text: str) -> list[tuple[str, Kind]]:
    """Draft clauses with their kind, using the same parser as ingest (headings switch inclusion/exclusion)."""
    return [(clause, kind) for kind, clause in _parse_criteria(text)]


def position(draft_value: float, operator_family: str, rows: list[AggRow]) -> DraftPosition | None:
    """Share of comparable precedent trials the draft is stricter / looser than; ties count as neither.

    Each row is one threshold with `value` trials. Stricter means a higher lower bound or a lower upper bound.
    `equal` thresholds have no order, so they get no position.
    """
    if operator_family not in ("lower", "upper"):
        return None
    comparable = stricter = looser = 0
    for r in rows:
        threshold = parse_constraint_name(r.key)[3]
        if not isinstance(threshold, float):
            continue
        n = int(r.value)
        comparable += n
        if threshold == draft_value:
            continue
        draft_tighter = draft_value > threshold if operator_family == "lower" else draft_value < threshold
        if draft_tighter:
            stricter += n
        else:
            looser += n
    if not comparable:
        return None
    return DraftPosition(stricter_than=round(stricter / comparable, 4), looser_than=round(looser / comparable, 4),
                         comparable=comparable)


def _summarize(labels: list[str]) -> Coverage:
    return Coverage(full_history=sum(lbl == "full history" for lbl in labels),
                    snapshots_since=sum(lbl.startswith("snapshots since") for lbl in labels),
                    current_only=sum(lbl == "current only" for lbl in labels), total=len(labels))


async def run_draft_check(graph, ind: Indication, req: DraftCheckRequest, *, normalize: Normalize,
                          coverage_of: CoverageOf, amendments_for: AmendmentsFor | None = None,
                          aggregate: ModuleType | Any = default_aggregate) -> DraftCheckResponse:
    start = time.perf_counter()
    before = req.before
    scope = await aggregate.trials_in_scope(graph, before=before)
    coverage = _summarize([coverage_of(nct)[0] for nct in scope])
    criteria: list[CriterionResult] = []
    unparsed: list[str] = []
    shares: dict[tuple[str, str], Any] = {}
    thresholds: dict[str, Any] = {}
    for clause, kind in split_draft(req.text):
        parsed = [p for p in normalize(clause, kind, Evidence(nct_id="draft", quote=clause, section="Draft"))
                  if p.parse_status == "parsed"]
        if not parsed:
            if clause not in unparsed:
                unparsed.append(clause)
            continue
        for p in parsed:
            key = (p.variable, p.kind)
            if key not in shares:
                shares[key] = await aggregate.variable_share(graph, p.variable, p.kind, before=before)
            share = shares[key]
            uses = share.rows[0]
            query_ids = ["share"]
            note: str | None = None
            distribution: list[AggRow] = []
            pos: DraftPosition | None = None
            if not uses.value:
                note = "no precedents"
            elif p.operator in ("present", "absent") or not isinstance(p.value, int | float):
                pass  # a share is all there is to compare
            else:
                if p.variable not in thresholds:
                    thresholds[p.variable] = await aggregate.all_thresholds(graph, p.variable, before=before)
                query_ids.append("distribution")
                family = default_aggregate.FAMILY[p.operator]
                distribution = default_aggregate.select_distribution(thresholds[p.variable].rows, p.kind, family,
                                                                     p.unit or "")
                if distribution:
                    pos = position(float(p.value), family, distribution)
                else:
                    other_units = {parse_constraint_name(r.key)[4] for r in thresholds[p.variable].rows
                                   if parse_constraint_name(r.key)[1] == p.kind
                                   and default_aggregate.FAMILY.get(parse_constraint_name(r.key)[2]) == family}
                    note = "no comparable unit" if other_units - {p.unit} else "no precedent thresholds"
            amendments = await amendments_for(p.variable, before) if amendments_for else []
            criteria.append(CriterionResult(draft=p, share=uses, of_trials=share.total_trials,
                                            distribution=distribution, position=pos, amendments=amendments,
                                            query_ids=query_ids, note=note))
    return DraftCheckResponse(indication=ind.key, before=before, coverage=coverage, criteria=criteria,
                              unparsed=unparsed, elapsed_ms=(time.perf_counter() - start) * 1000)
