"""W5.2: write amendments per variable into an indication namespace (structure in contracts.py).

Input is W5.2's offline output (ckd_amendments_v<N>.json). For each trial it writes ``Trial -[HAS_COVERAGE]->
HistoryCoverage``, and, for trials with full eligibility history, one ``VariableAmendment`` per changed
(variable, kind) with its first change date and every counted change as an ``AmendmentEvent``. Each trial's facts
quote lines of a rendered source ``amendments:<NCT>``, written with replace_source so a rerun retires what it no
longer states. "uncertain" changes are never written. No LLM call.
"""

from __future__ import annotations

import dataclasses
import time
from collections import defaultdict
from typing import Any

from trialgraph.amendments import COUNTED
from trialgraph.contracts import (
    Amendment,
    amendment_date_id,
    amendment_event_id,
    amendment_event_name,
    history_coverage_id,
    variable_amendment_id,
    variable_amendment_name,
    variable_id,
)

FULL = "full history"


def amendments_source_id(nct_id: str) -> str:
    return f"amendments:{nct_id}"


def _line(a: Amendment) -> str:
    return (f"- {a.date.isoformat()} {a.variable} ({a.kind}) {a.change}: {a.before_value or 'none'} -> "
            f"{a.after_value or 'none'} (v{a.version_from} -> v{a.version_to})")


def _counted(coverage: str, amendments: list[Amendment]) -> list[Amendment]:
    return sorted((a for a in amendments if a.change in COUNTED), key=lambda a: (a.date, a.variable or "")) \
        if coverage == FULL else []


def render_amendments(nct_id: str, coverage: str, amendments: list[Amendment], version: str) -> str:
    lines = [f"# {nct_id} eligibility amendments ({version})", "", f"Coverage: {coverage}", ""]
    lines += [_line(a) for a in _counted(coverage, amendments)]
    return "\n".join(lines)


def build_amendment_facts(nct_id: str, coverage: str, amendments: list[Amendment]) -> dict[str, list[dict[str, Any]]]:
    trial = f"trial:{nct_id.lower()}"
    entities: dict[str, dict[str, Any]] = {trial: {"id": trial, "type": "Trial", "name": nct_id,
                                                   "properties": {"nct_id": nct_id}}}
    relations: dict[tuple[str, str, str], dict[str, Any]] = {}

    def entity(eid: str, etype: str, name: str, **props: Any) -> str:
        rec = entities.setdefault(eid, {"id": eid, "type": etype, "name": name})
        if props:
            rec.setdefault("properties", {}).update({k: v for k, v in props.items() if v is not None})
        return eid

    def relate(src: str, rtype: str, dst: str, quote: str) -> None:
        rec = relations.setdefault((src, rtype, dst), {"from_entity": src, "type": rtype, "to_entity": dst,
                                                       "evidence": []})
        if all(e["quote"] != quote for e in rec["evidence"]):
            rec["evidence"].append({"quote": quote})

    relate(trial, "HAS_COVERAGE", entity(history_coverage_id(coverage), "HistoryCoverage", coverage),
           f"Coverage: {coverage}")
    by_key: dict[tuple[str, str], list[Amendment]] = defaultdict(list)
    for a in _counted(coverage, amendments):
        by_key[(a.variable or "", a.kind or "")].append(a)
    for (variable, kind), events in sorted(by_key.items()):
        va = entity(variable_amendment_id(nct_id, variable, kind), "VariableAmendment",
                    variable_amendment_name(variable, kind), trial=nct_id, variable=variable, kind=kind)
        first = events[0]
        relate(trial, "HAS_VARIABLE_AMENDMENT", va, _line(first))
        relate(va, "AMENDS_VARIABLE", entity(variable_id(variable), "Variable", variable), _line(first))
        relate(va, "FIRST_AMENDED", entity(amendment_date_id(first.date.isoformat()), "AmendmentDate",
                                           first.date.isoformat()), _line(first))
        for a in events:
            ev = entity(amendment_event_id(nct_id, a), "AmendmentEvent", amendment_event_name(a), trial=nct_id,
                        change=a.change, before_value=a.before_value, after_value=a.after_value,
                        before_text=a.before_text, after_text=a.after_text, version_from=a.version_from,
                        version_to=a.version_to, date=a.date.isoformat())
            relate(va, "HAS_EVENT", ev, _line(a))
            relate(ev, "EFFECTIVE", entity(amendment_date_id(a.date.isoformat()), "AmendmentDate", a.date.isoformat()),
                   _line(a))
    return {"entities": sorted(entities.values(), key=lambda e: e["id"]),
            "relations": sorted(relations.values(), key=lambda r: (r["from_entity"], r["type"], r["to_entity"]))}


async def ingest_amendments(settings: Any, namespace: str, trials: dict[str, str],
                            amendments: dict[str, list[Amendment]], *, version: str) -> dict[str, int]:
    """Write coverage and amendments for ``trials`` ({nct: coverage label}) into ``namespace`` on the indication
    node. Never the benchmark namespace."""
    from trialgraph.contracts import BENCHMARK_NAMESPACE
    from trialgraph.ingest import open_graph

    if namespace == BENCHMARK_NAMESPACE:
        raise ValueError(f"amendment ingest never writes to {BENCHMARK_NAMESPACE}")
    out = {"trials": 0, "relations": 0, "retired": 0}
    start = time.perf_counter()
    async with open_graph(dataclasses.replace(settings.for_indication(), namespace=namespace)) as graph:
        for nct, coverage in sorted(trials.items()):
            facts = build_amendment_facts(nct, coverage, amendments.get(nct, []))
            res = await graph.insert.text(render_amendments(nct, coverage, amendments.get(nct, []), version),
                                          source_id=amendments_source_id(nct), chunking="markdown",
                                          metadata={"nct_id": nct, "amendments_version": version},
                                          facts=facts, replace_source=True)
            out["trials"] += 1
            out["relations"] += len(res.relations)
            if res.source_diff is not None:
                out["retired"] += len(res.source_diff.retired)
    out["seconds"] = round(time.perf_counter() - start)
    return out
