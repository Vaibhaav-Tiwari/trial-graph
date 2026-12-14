"""Draft check (Shape A plan, W3.2): for each draft eligibility criterion, how precedent trials use it.

For every parsed draft criterion the result gives:
- `share`: precedents with a criterion of the same kind on the same variable (members listed);
- `distribution` (THRESHOLDS): one row per precedent threshold value with the same kind, operator family and
  canonical unit; a row's `value` is the number of trials stating that threshold, so a trial with two thresholds
  appears in two rows;
- `position` (TRIALS): where the draft sits among the distinct precedent trials, each counted once at its
  binding threshold; `comparable` is a trial count and never exceeds `share.value`;
- `amendments`: precedents that later changed it (W5.2).

All numbers come from `trialgraph.aggregate` (Cypher `count(*)` with member trials and query ids). This module
only picks rows and computes the draft's position over them. It never counts trials itself.

The draft goes through the same W2 normalizer as the precedents, so a value in another unit is converted
(creatinine 1.5 mg/dL becomes 132.6 umol/L) before it's compared. A unit with no conversion leaves the clause
unparsed. Precedents are compared only with the same variable, kind (inclusion/exclusion) and bound direction
(lower/upper); anything else is "not comparable". A parsed criterion whose unit no precedent shares (ALT in xULN against precedents in U/L) is reported as
"no comparable unit" and never compared raw. Clauses the normalizer can't parse are listed in `unparsed`, not
guessed.
"""

from __future__ import annotations

import asyncio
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


def position(draft_value: float, operator_family: str, rows: list[AggRow], kind: Kind) -> DraftPosition | None:
    """Share of comparable precedent trials the draft is stricter / looser than; ties count as neither.

    Stricter means the criterion admits fewer patients:
    - inclusion lower bound (>= X): a higher X is stricter;
    - inclusion upper bound (<= X): a lower X is stricter;
    - exclusion "exclude if > X": a lower X is stricter (it excludes more);
    - exclusion "exclude if < X": a higher X is stricter.
    `rows` must already share the draft's variable, kind, bound direction and unit (select_distribution does
    that). `equal` thresholds have no order, so they get no position.

    Each trial counts once, at its binding threshold: when a trial states two thresholds of this kind and direction
    (age >= 18 in one clause, age >= 20 in another), the strictest one decides who it admits. `comparable` is the
    number of distinct member trials.
    """
    if operator_family not in ("lower", "upper"):
        return None
    stricter_if_higher = (kind == "inclusion") == (operator_family == "lower")
    binding: dict[str, float] = {}
    for r in rows:
        threshold = parse_constraint_name(r.key)[3]
        if not isinstance(threshold, float):
            continue
        for nct in r.members:
            prev = binding.get(nct)
            if prev is None or (threshold > prev) == stricter_if_higher:
                binding[nct] = threshold
    if not binding:
        return None
    stricter = sum(1 for t in binding.values() if t != draft_value and (draft_value > t) == stricter_if_higher)
    looser = sum(1 for t in binding.values() if t != draft_value and (draft_value > t) != stricter_if_higher)
    comparable = len(binding)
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
    total = len(scope)
    coverage = _summarize([coverage_of(nct)[0] for nct in scope])
    parsed_by_clause: list[tuple[str, list[CriterionProps]]] = []
    unparsed: list[str] = []
    for clause, kind in split_draft(req.text):
        parsed = [p for p in normalize(clause, kind, Evidence(nct_id="draft", quote=clause, section="Draft"))
                  if p.parse_status == "parsed"]
        if parsed:
            parsed_by_clause.append((clause, parsed))
        elif clause not in unparsed:
            unparsed.append(clause)
    props = [p for _, ps in parsed_by_clause for p in ps]
    share_keys = sorted({(p.variable, p.kind) for p in props})
    numeric_vars = sorted({p.variable for p in props
                           if p.operator not in ("present", "absent") and isinstance(p.value, int | float)})
    # Every distinct query once, all concurrently.
    share_results = await asyncio.gather(*(aggregate.variable_share(graph, v, k, before=before, total=total)
                                           for v, k in share_keys))
    threshold_results = await asyncio.gather(*(aggregate.all_thresholds(graph, v, before=before, total=total)
                                               for v in numeric_vars))
    shares = dict(zip(share_keys, share_results, strict=True))
    thresholds = dict(zip(numeric_vars, threshold_results, strict=True))
    criteria: list[CriterionResult] = []
    for p in props:
        share = shares[(p.variable, p.kind)]
        uses = share.rows[0]
        query_ids = ["share"]
        note: str | None = None
        distribution: list[AggRow] = []
        pos: DraftPosition | None = None
        if not uses.value:
            note = "no precedents"
        elif p.variable in thresholds and p.operator not in ("present", "absent"):
            query_ids.append("distribution")
            family = default_aggregate.FAMILY[p.operator]
            distribution = default_aggregate.select_distribution(thresholds[p.variable].rows, p.kind, family,
                                                                 p.unit or "")
            if distribution:
                pos = position(float(p.value), family, distribution, p.kind)
                if pos is not None and pos.comparable > int(uses.value):
                    # Every trial with a threshold on the variable also uses it; anything else is an encoding fault.
                    raise RuntimeError(f"{p.variable}/{p.kind}: {pos.comparable} comparable trials exceed "
                                       f"{uses.value} trials using the variable")
            else:
                other_units = {parse_constraint_name(r.key)[4] for r in thresholds[p.variable].rows
                               if parse_constraint_name(r.key)[1] == p.kind
                               and default_aggregate.FAMILY.get(parse_constraint_name(r.key)[2]) == family}
                note = "no comparable unit" if other_units - {p.unit} else "not comparable"
        amendments = await amendments_for(p.variable, before) if amendments_for else []
        criteria.append(CriterionResult(draft=p, share=uses, of_trials=share.total_trials,
                                        distribution=distribution, position=pos, amendments=amendments,
                                        query_ids=query_ids, note=note))
    return DraftCheckResponse(indication=ind.key, before=before, coverage=coverage, criteria=criteria,
                              unparsed=unparsed, elapsed_ms=(time.perf_counter() - start) * 1000)


# Entry point for the API (POST /draft-check) and scripts.

_BUILTIN_INDICATIONS = {"ckd": Indication(key="ckd", label="Chronic Kidney Disease",
                                          conditions=["Chronic Kidney Disease"])}
_graphs: dict[str, Any] = {}
_graphs_lock: Any = None


def _load_indication(key: str) -> Indication:
    try:
        from trialgraph.indications import load_indication  # W1.1, when merged

        return load_indication(key)
    except ImportError:
        if key not in _BUILTIN_INDICATIONS:
            raise KeyError(f"unknown indication {key!r}; available: {sorted(_BUILTIN_INDICATIONS)}") from None
        return _BUILTIN_INDICATIONS[key]


def default_coverage_of(nct: str) -> tuple[str, date | None]:
    """W5.1's labels until coverage.py lands: 'full history' when every version in changes.json is on disk,
    'snapshots since <date>' when the snapshot store has the trial, else 'current only'."""
    import json
    import os
    from pathlib import Path

    history = Path(os.environ.get("TRIALGRAPH_HISTORY_DIR", "/Users/vaibhaav/trialgraph-data/ctgov-history"))
    snapshots = Path(os.environ.get("TRIALGRAPH_SNAPSHOT_ROOT", "/Users/vaibhaav/trialgraph-data/ctgov-snapshots"))
    changes = history / nct / "changes.json"
    if changes.is_file():
        versions = [c["version"] for c in json.loads(changes.read_text()).get("changes", [])]
        if versions and all((history / nct / f"v{v}.json").is_file() for v in versions):
            return "full history", None
    firsts = sorted(p.parent.name for p in snapshots.glob(f"20*/{nct}.json"))
    if firsts:
        first = date.fromisoformat(firsts[0])
        return f"snapshots since {first.isoformat()}", first
    return "current only", None


async def _graph_for(ind: Indication):
    import asyncio

    from selfgraph import SelfGraph

    from trialgraph.config import Settings, make_store

    global _graphs_lock
    if _graphs_lock is None:
        _graphs_lock = asyncio.Lock()
    async with _graphs_lock:
        if ind.key not in _graphs:
            graph = SelfGraph(make_store(Settings.from_env().for_indication()), namespace=ind.namespace)
            await graph.__aenter__()
            _graphs[ind.key] = graph
        return _graphs[ind.key]


async def draft_check(draft_text: str, indication: str = "ckd", before: date | None = None) -> DraftCheckResponse:
    """Check draft eligibility text against the indication's precedent trials (read-only, indication node).

    Raises KeyError for an unknown indication and ValueError for empty text.
    """
    from trialgraph.criteria.normalize import normalize_sync

    if not draft_text or not draft_text.strip():
        raise ValueError("draft text is empty")
    ind = _load_indication(indication)
    graph = await _graph_for(ind)
    req = DraftCheckRequest(indication=ind.key, text=draft_text, before=before)
    return await run_draft_check(graph, ind, req, normalize=normalize_sync, coverage_of=default_coverage_of)


async def check_request(req: DraftCheckRequest) -> DraftCheckResponse:
    """`TRIALGRAPH_DRAFT_CHECK=trialgraph.draft_check:check_request`: the request-shaped form of draft_check, with the
    indication graph, the W2 normalizer and coverage labels bound."""
    return await draft_check(req.text, indication=req.indication, before=req.before)
