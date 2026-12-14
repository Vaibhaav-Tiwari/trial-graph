"""A new criteria version replaces the old one: a changed threshold or a dropped criterion leaves no stale edge current.

Writes version a, then version b, which changes the eGFR cutoff (< 30 to < 25) and drops the HbA1c criterion, into a
scratch namespace on the indication node.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections import Counter
from types import SimpleNamespace

import pytest
from conftest import drop_entities, integration_node_up, scratch_namespace, write_settings

from trialgraph.contracts import parse_constraint_name
from trialgraph.criteria_ingest import ingest_criteria, variable_consistency
from trialgraph.ingest import open_graph

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689"),
]

NCT = "NCT09999901"


def _clause(index, text, variable, operator, value, unit):
    props = {"kind": "exclusion", "category": "lab", "parse_status": "parsed", "confidence": 1.0,
             "variable": variable, "operator": operator, "value": value, "unit": unit, "parser": "rules",
             "evidence": {"nct_id": NCT, "quote": text, "section": "exclusion"}}
    return {"nct_id": NCT, "index": index, "kind": "exclusion", "text": text, "parse_status": "parsed",
            "path": "rules", "reason": None, "criteria": [props]}


VERSION_A = [_clause(0, "eGFR < 30 mL/min/1.73m2", "egfr", "<", 30.0, "mL/min/1.73m2"),
             _clause(1, "HbA1c > 10%", "hba1c", ">", 10.0, "%")]
VERSION_B = [_clause(0, "eGFR < 25 mL/min/1.73m2", "egfr", "<", 25.0, "mL/min/1.73m2")]


async def _current(graph, rel: str) -> list[tuple[str, str]]:
    rows = (await graph.run_cypher(
        "MATCH (t)-[r:RELATES]->(x) WHERE r.etype = $rel AND NOT r.ns <> $ns AND r.is_current = true "
        "RETURN t.sid AS t, x.name AS x", {"rel": rel, "ns": graph.namespace})).rows
    return [(r["t"], r["x"]) for r in rows]


def test_new_criteria_version_retires_what_it_drops():
    settings = dataclasses.replace(write_settings(), namespace=scratch_namespace("trialgraph_test_criteria"))
    ind = SimpleNamespace(namespace=settings.namespace)

    async def run():
        async with open_graph(settings) as graph:
            try:
                await ingest_criteria(settings, ind, {NCT: VERSION_A}, [NCT], version="va", batch=3)
                assert len(await _current(graph, "HAS_CONSTRAINT")) == 2
                out = await ingest_criteria(settings, ind, {NCT: VERSION_B}, [NCT], version="vb", batch=3)
                assert out["retired"] > 0

                constraints = await _current(graph, "HAS_CONSTRAINT")
                keys = Counter((t, *parse_constraint_name(c)[:2]) for t, c in constraints)
                assert all(n == 1 for n in keys.values()), keys
                assert [parse_constraint_name(c)[:4] for _, c in constraints] == [("egfr", "exclusion", "<", 25.0)]
                assert [v for _, v in await _current(graph, "EXCLUDES_VARIABLE")] == ["egfr"]
                assert {c for _, c in await _current(graph, "CONSTRAINS")} == {c for _, c in constraints}

                per = await variable_consistency(graph)
                assert {k: v for k, v in per.items() if v[0] != v[1]} == {}
                assert per[("variable:egfr", "exclusion")] == ({"trial:nct09999901"}, {"trial:nct09999901"})
            finally:
                await drop_entities(graph)

    asyncio.run(run())
