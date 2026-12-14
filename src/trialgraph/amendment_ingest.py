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
    FULL_ELIGIBILITY_HISTORY,
    KIND_AMENDS_RELATION,
    Amendment,
    amendment_event_id,
    amendment_event_name,
    history_coverage_id,
    variable_amendment_id,
    variable_amendment_name,
    variable_id,
)

FULL = FULL_ELIGIBILITY_HISTORY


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
        first = events[0]
        va = entity(variable_amendment_id(nct_id, variable, kind), "VariableAmendment",
                    variable_amendment_name(first.date.isoformat(), variable, kind), trial=nct_id, variable=variable,
                    kind=kind, first_change=first.date.isoformat())
        relate(trial, "HAS_VARIABLE_AMENDMENT", va, _line(first))
        relate(va, KIND_AMENDS_RELATION[kind], entity(variable_id(variable), "Variable", variable), _line(first))
        for a in events:
            ev = entity(amendment_event_id(nct_id, a), "AmendmentEvent", amendment_event_name(a), trial=nct_id,
                        change=a.change, before_value=a.before_value, after_value=a.after_value,
                        before_text=a.before_text, after_text=a.after_text, version_from=a.version_from,
                        version_to=a.version_to, date=a.date.isoformat())
            relate(va, "HAS_EVENT", ev, _line(a))
    return {"entities": sorted(entities.values(), key=lambda e: e["id"]),
            "relations": sorted(relations.values(), key=lambda r: (r["from_entity"], r["type"], r["to_entity"]))}


def selfgraph_writer() -> str:
    """The installed SelfGraph, for source metadata: version, and the install source when it isn't the index."""
    import importlib.metadata as md

    dist = md.distribution("selfgraph")
    return f"selfgraph {dist.version} ({dist.read_text('direct_url.json') or 'package index'})"


async def _require_chunk_safe(chunks: int) -> None:
    """trialgraph.ingest.require_chunk_safe_selfgraph (PR #45, async) once it is on main; this ingest writes each
    trial in one call, so it never splits a source (the guard is a no-op for one chunk)."""
    import inspect

    try:
        from trialgraph.ingest import require_chunk_safe_selfgraph
    except ImportError:
        if chunks > 1:
            raise RuntimeError("a chunked write needs trialgraph.ingest.require_chunk_safe_selfgraph (PR #45)") from None
        return
    result = require_chunk_safe_selfgraph(chunks)
    if inspect.isawaitable(result):
        await result


async def ingest_amendments(settings: Any, namespace: str, trials: dict[str, str],
                            amendments: dict[str, list[Amendment]], *, version: str) -> dict[str, int]:
    """Write coverage and amendments for ``trials`` ({nct: coverage label}) into ``namespace`` on the indication
    node. Never the benchmark namespace."""
    from trialgraph.contracts import BENCHMARK_NAMESPACE
    from trialgraph.ingest import open_graph

    if namespace == BENCHMARK_NAMESPACE:
        raise ValueError(f"amendment ingest never writes to {BENCHMARK_NAMESPACE}")
    out = {"trials": 0, "relations": 0, "retired": 0}
    writer = selfgraph_writer()
    await _require_chunk_safe(1)  # one insert.text call per trial: the source is never split
    start = time.perf_counter()
    async with open_graph(dataclasses.replace(settings.for_indication(), namespace=namespace)) as graph:
        for nct, coverage in sorted(trials.items()):
            facts = build_amendment_facts(nct, coverage, amendments.get(nct, []))
            res = await graph.insert.text(render_amendments(nct, coverage, amendments.get(nct, []), version),
                                          source_id=amendments_source_id(nct), chunking="markdown",
                                          metadata={"nct_id": nct, "amendments_version": version,
                                                    "writer": writer},
                                          facts=facts, replace_source=True)
            out["trials"] += 1
            out["relations"] += len(res.relations)
            if res.source_diff is not None:
                out["retired"] += len(res.source_diff.retired)
    out["seconds"] = round(time.perf_counter() - start)
    return out


def require_stock_selfgraph(version: str = "0.3.0") -> None:
    """Writes to real namespaces use the released SelfGraph only (never a patched or local build)."""
    import importlib.metadata as md

    dist = md.distribution("selfgraph")
    if dist.version != version or dist.read_text("direct_url.json"):
        raise RuntimeError(f"selfgraph {dist.version} from {dist.read_text('direct_url.json') or 'an index'}: "
                           f"writes need the stock {version} release from the package index")


def load_amendments(path) -> tuple[dict[str, Any], dict[str, str], dict[str, list[Amendment]]]:
    """(metadata, {nct: coverage label}, {nct: amendments}) from W5.2's offline file."""
    import json
    from pathlib import Path

    doc = json.loads(Path(path).read_text())
    by_trial: dict[str, list[Amendment]] = defaultdict(list)
    for a in doc["amendments"]:
        by_trial[a["nct_id"]].append(Amendment.model_validate(a))
    trials = {nct: t["coverage"] for nct, t in doc["trials"].items()}
    return {k: v for k, v in doc.items() if k not in ("amendments", "trials")}, trials, dict(by_trial)


def expected_counts(trials: dict[str, str], amendments: dict[str, list[Amendment]]) -> dict[str, Any]:
    """What the graph must answer after the write (no `before` cut): M and N per (variable, kind)."""
    per: dict[tuple[str, str], set[str]] = defaultdict(set)
    for nct, label in trials.items():
        for a in _counted(label, amendments.get(nct, [])):
            per[(a.variable or "", a.kind or "")].add(nct)
    return {"covered": sum(1 for lbl in trials.values() if lbl == FULL),
            "amended": {f"{v}|{k}": sorted(m) for (v, k), m in sorted(per.items())}}


def _main(argv: list[str] | None = None) -> int:
    import argparse
    import asyncio
    import json

    from trialgraph.config import Settings
    from trialgraph.indications import load_indication

    p = argparse.ArgumentParser(description="Write W5.2 amendments into an indication namespace.")
    p.add_argument("--indication", required=True)
    p.add_argument("--amendments", required=True, help="W5.2 output, e.g. ckd_amendments_v1.json")
    p.add_argument("--confirm-namespace", required=True, help="must equal the indication's namespace")
    p.add_argument("--allow-patched-selfgraph", action="store_true",
                   help="approved only if stock 0.3.0 times out (keyed-seek patch); the build is recorded in metadata")
    args = p.parse_args(argv)
    ind = load_indication(args.indication)
    if args.confirm_namespace != ind.namespace:
        raise SystemExit(f"--confirm-namespace {args.confirm_namespace!r} != {ind.namespace!r}")
    if not args.allow_patched_selfgraph:
        require_stock_selfgraph()
    meta, trials, amendments = load_amendments(args.amendments)
    out = asyncio.run(ingest_amendments(Settings.from_env(), ind.namespace, trials, amendments,
                                        version=meta["version"]))
    print(json.dumps({"namespace": ind.namespace, "version": meta["version"], **out,
                      "expected": {"covered": expected_counts(trials, amendments)["covered"]}}))
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(_main())
