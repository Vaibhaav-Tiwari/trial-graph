"""Ingest the 13 tier_a trials into trialgraph_eval_v2 on the benchmark node with the W3.4 structure.

trialgraph_eval, which holds the published results, is never touched: this script refuses that namespace. Per trial
it writes the same documents as `make ingest` (every protocol version in order, then the current record), plus:
- Trial -[FIRST_POSTED]-> FirstPosted (the aggregation scope);
- the benchmark carry-over structure (contracts.py): STARTED, USES_INTERVENTION_TYPE, HAS_SOURCE;
- the W1.5 criteria structure for the current eligibility clauses, normalized by the W2 rules normalizer
  (normalize_sync, no LLM call): HAS_CONSTRAINT, INCLUDES/EXCLUDES_VARIABLE, CONSTRAINS, OF_VARIABLE,
  HAS_PARSE_STATUS.

    python scripts/ingest_eval_v2.py [--namespace trialgraph_eval_v2]
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
import time

from trialgraph.config import Settings
from trialgraph.contracts import BENCHMARK_NAMESPACE, Evidence
from trialgraph.criteria.normalize import normalize_sync
from trialgraph.criteria_ingest import build_criteria_facts, criteria_source_id, render_criteria
from trialgraph.data_loader import fetch_studies, history_trials, load_history, split_nct_ids
from trialgraph.ingest import (
    _parse_criteria,
    ingest_trial,
    open_graph,
    report_unrepaired_shared,
    run_lint,
    trial_documents,
)

CRITERIA_VERSION = "eval_v2-rules"


def criteria_records(nct: str, study: dict) -> list[dict]:
    """W2-format clause records for the trial's current eligibility text (rules normalizer only)."""
    text = (study["protocolSection"].get("eligibilityModule") or {}).get("eligibilityCriteria", "")
    out = []
    for index, (kind, clause) in enumerate(_parse_criteria(text)):
        props = normalize_sync(clause, kind, Evidence(nct_id=nct, quote=clause, section="Eligibility"))
        parsed = [p for p in props if p.parse_status == "parsed"]
        out.append({"nct_id": nct, "index": index, "text": clause, "kind": kind,
                    "parse_status": "parsed" if parsed else "unparsed",
                    "criteria": [p.model_dump(mode="json") for p in parsed], "path": "rules", "reason": None})
    return out


async def run(namespace: str, only: list[str] | None = None) -> int:
    if namespace == BENCHMARK_NAMESPACE:
        raise SystemExit(f"refusing to write {BENCHMARK_NAMESPACE}: it holds the published benchmark")
    settings = dataclasses.replace(Settings.from_env(), namespace=namespace)
    ids = [n for n in split_nct_ids("tier_a", settings) if not only or n in only]
    studies = fetch_studies(ids, settings)
    with_history = set(history_trials(settings))
    start = time.perf_counter()
    totals = {"documents": 0, "relations_written": 0, "criteria_relations": 0, "parsed": 0, "unparsed": 0}
    async with open_graph(settings) as graph:
        async def write_criteria(nct: str) -> int:
            """Write the trial's criteria layer; ingest_trial also calls this after rebuilding a trial from v1."""
            records = criteria_records(nct, studies[nct])
            totals["parsed"] += sum(r["parse_status"] == "parsed" for r in records)
            totals["unparsed"] += sum(r["parse_status"] == "unparsed" for r in records)
            facts = build_criteria_facts(nct, records, CRITERIA_VERSION)
            text = render_criteria(nct, records, CRITERIA_VERSION)
            rels = facts["relations"]
            chunks = [rels[i:i + 25] for i in range(0, len(rels), 25)] or [[]]
            for i, chunk in enumerate(chunks):
                out = await graph.insert.text(
                    text, source_id=criteria_source_id(nct), metadata={"nct_id": nct, "criteria_version": CRITERIA_VERSION},
                    chunking="markdown", facts={"entities": facts["entities"] if i == 0 else [], "relations": chunk},
                    replace_source=i == len(chunks) - 1)
                totals["criteria_relations"] += len(out.relations)
            return len(records)

        unrepaired: dict[str, dict[str, list[str]]] = {}
        for nct in ids:
            versions = load_history(nct, settings) if nct in with_history else None
            docs = trial_documents(studies[nct], versions, first_posted=True, structural=True)
            res = await ingest_trial(graph, docs, rebuild_criteria=write_criteria)
            totals["documents"] += res["documents"]
            totals["relations_written"] += res["relations_written"]
            if res.get("unrepaired_shared"):
                unrepaired[nct] = res["unrepaired_shared"]
            if not res.get("criteria_rebuilt"):
                await write_criteria(nct)
            print(f"  {nct}: {len(docs)} documents", flush=True)
        report_unrepaired_shared(unrepaired)
        report = await run_lint(graph, settings, filename=f"lint_{namespace}.json")
    c = report["counts"]
    print(f"{namespace}: {len(ids)} trials, {totals} in {time.perf_counter() - start:.0f} s; "
          f"{c['entities']} entities, {c['relations']} relations, {c['sources']} sources; "
          f"critical lint {report['critical_issue_count']}")
    return 1 if report["critical_issue_count"] else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--namespace", default="trialgraph_eval_v2")
    p.add_argument("--nct", action="append", help="only these trials (repeatable); each trial's write is idempotent")
    args = p.parse_args(argv)
    return asyncio.run(run(args.namespace, args.nct))


if __name__ == "__main__":
    sys.exit(main())
