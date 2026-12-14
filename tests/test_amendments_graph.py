"""W5.2 amendments in a scratch namespace on the indication node: N, M, events and the `before` cut."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import date

import pytest
from conftest import drop_entities, integration_node_up, scratch_namespace, write_settings

from trialgraph import aggregate
from trialgraph.amendment_ingest import build_amendment_facts, render_amendments
from trialgraph.contracts import Amendment, first_posted_id
from trialgraph.ingest import open_graph

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689")]


def _a(nct, change, day, before, after, variable="egfr", kind="inclusion", vfrom=0, vto=1):
    return Amendment(nct_id=nct, date=date.fromisoformat(day), coverage="full eligibility history", variable=variable, kind=kind,
                     change=change, before_value=before, after_value=after, version_from=vfrom, version_to=vto,
                     before_text="old clause", after_text="new clause")


TRIALS = {  # nct: (first posted, coverage, amendments)
    "NCT90000001": ("2015-01-10", "full eligibility history",
                    [_a("NCT90000001", "threshold_changed", "2017-03-01", ">= 30 mL/min/1.73m2", ">= 25 mL/min/1.73m2"),
                     _a("NCT90000001", "threshold_changed", "2019-05-01", ">= 25 mL/min/1.73m2", ">= 20 mL/min/1.73m2",
                        vfrom=1, vto=4)]),
    "NCT90000002": ("2016-06-01", "full eligibility history",
                    [_a("NCT90000002", "added", "2020-02-02", None, "> 85.79265 mmol/mol", "hba1c", "exclusion")]),
    "NCT90000003": ("2016-07-01", "snapshots since 2026-12-14",   # partial history: never counted
                    [_a("NCT90000003", "threshold_changed", "2018-01-01", ">= 45 mL/min/1.73m2", ">= 30 mL/min/1.73m2")]),
    "NCT90000004": ("2021-01-01", "full eligibility history", []),            # first posted after the cut below
}


async def _write(graph):
    for nct, (posted, coverage, amends) in TRIALS.items():
        facts = build_amendment_facts(nct, coverage, amends)
        trial = f"trial:{nct.lower()}"
        line = f"First posted: {posted}"
        facts["entities"].append({"id": first_posted_id(posted), "type": "FirstPosted", "name": posted})
        facts["relations"].append({"from_entity": trial, "type": "FIRST_POSTED", "to_entity": first_posted_id(posted),
                                   "evidence": [{"quote": line}]})
        text = render_amendments(nct, coverage, amends, "test") + f"\n\n{line}\n"
        await graph.insert.text(text, source_id=f"amendments:{nct}", chunking="markdown", facts=facts,
                                replace_source=True)


def test_amendments_counted_with_members_events_and_the_before_cut():
    async def run():
        settings = dataclasses.replace(write_settings(), namespace=scratch_namespace("amend_test"))
        async with open_graph(settings) as graph:
            try:
                await _write(graph)
                keys = [("egfr", "inclusion"), ("hba1c", "exclusion"), ("age", "inclusion")]
                covered = await aggregate.history_covered(graph, before=None)
                amended = await aggregate.amended_variables(graph, keys, before=None, total=4)
                events = await aggregate.amendment_events(graph, keys, before=None)
                # cut at 2018-01-01: only NCT90000001's first eGFR change (2017) and trials posted before it
                covered_cut = await aggregate.history_covered(graph, before=date(2018, 1, 1))
                amended_cut = await aggregate.amended_variables(graph, keys, before=date(2018, 1, 1), total=3)
                events_cut = await aggregate.amendment_events(graph, keys, before=date(2018, 1, 1))
                single = await aggregate.amended_variable(graph, "egfr", before=None)
                return covered, amended, events, covered_cut, amended_cut, events_cut, single
            finally:
                await drop_entities(graph)

    covered, amended, events, covered_cut, amended_cut, events_cut, single = asyncio.run(run())
    assert (covered.value, covered.members) == (3, ["NCT90000001", "NCT90000002", "NCT90000004"])
    egfr = amended[("egfr", "inclusion")].rows[0]
    assert (egfr.value, egfr.members, len(egfr.evidence)) == (1, ["NCT90000001"], 1)   # NCT90000003 is partial
    assert amended[("hba1c", "exclusion")].rows[0].members == ["NCT90000002"]
    assert amended[("age", "inclusion")].rows[0].value == 0
    assert [(a.date.isoformat(), a.before_value, a.after_value, a.version_to) for a in events[("egfr", "inclusion")]] == [
        ("2019-05-01", ">= 25 mL/min/1.73m2", ">= 20 mL/min/1.73m2", 4),
        ("2017-03-01", ">= 30 mL/min/1.73m2", ">= 25 mL/min/1.73m2", 1)]
    assert all(a.evidence for a in events[("egfr", "inclusion")])
    assert covered_cut.value == 2 and amended_cut[("egfr", "inclusion")].rows[0].value == 1
    assert amended_cut[("hba1c", "exclusion")].rows[0].value == 0          # amended in 2020, after the cut
    assert [a.date.isoformat() for a in events_cut[("egfr", "inclusion")]] == ["2017-03-01"]
    assert {r.key: r.value for r in single.rows} == {"amended|exclusion": 0, "amended|inclusion": 1}
