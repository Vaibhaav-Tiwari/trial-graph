"""W3.1 aggregation templates: read-only checks, a scratch-namespace fixture in the agreed shape, and a read-only
cross-check of the benchmark counts against an independent SQLite count from the same snapshots."""

from __future__ import annotations

import asyncio
import re
from datetime import date

import pytest
from conftest import drop_entities, hydradb_up, integration_node_up, scratch_namespace, write_settings

from trialgraph import aggregate as agg
from trialgraph.config import Settings, make_store
from trialgraph.contracts import (
    KIND_VARIABLE_RELATION,
    AggRow,
    CriterionProps,
    Evidence,
    constraint_id,
    constraint_name,
    first_posted_id,
    parse_status_id,
    variable_id,
)

live = pytest.mark.skipif(not hydradb_up(), reason="HydraDB not reachable on 127.0.0.1:7687")
# Scratch writes go to the indication node only (PR #27); `make up-ind` starts it.
writes = pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689")


def test_templates_are_read_only_and_namespaced():
    for qid, q in agg.TEMPLATES.items():
        assert not re.search(r"\b(CREATE|MERGE|SET|DELETE|REMOVE|DETACH)\b|CALL\s+dbms", q, re.IGNORECASE), qid
        assert "$ns" in q, qid
        rels = re.findall(r"\[(\w+):RELATES\]", q)
        for alias in rels:  # every relation is filtered to its current revision
            assert f"{alias}.is_current = true" in q, (qid, alias)


def test_distribution_groups_by_kind_and_operator_family():
    rows = [AggRow(key=k, value=1, members=["NCT1"]) for k in (
        "egfr|inclusion|>=|30|mL/min/1.73m2", "egfr|inclusion|>|15|mL/min/1.73m2",
        "egfr|inclusion|<|90|mL/min/1.73m2", "egfr|exclusion|<|30|mL/min/1.73m2",
        "egfr|inclusion|>=|45|mL/s", "egfr|inclusion|>=|60|mL/min/1.73m2")]
    lower = agg.select_distribution(rows, "inclusion", "lower", "mL/min/1.73m2")
    assert [r.key.split("|")[3] for r in lower] == ["15", "30", "60"]  # numeric order, not text order  # sorted by value, other unit excluded
    upper_excl = agg.select_distribution(rows, "exclusion", "upper", "mL/min/1.73m2")
    assert [r.key for r in upper_excl] == ["egfr|exclusion|<|30|mL/min/1.73m2"]  # never mixed with inclusion


# A tiny indication in the agreed W1.5 shape (3 trials):
#   A (2012): eGFR >= 30 and eGFR < 90 (inclusion), one unparsed clause
#   B (2015): eGFR >= 30 (inclusion), stated by two clauses -> still one HAS_CONSTRAINT edge
#   C (2020): eGFR < 15 (exclusion)
def _props(kind: str, op: str, value: float) -> CriterionProps:
    return CriterionProps(kind=kind, category="lab", parse_status="parsed", confidence=0.95, variable="egfr",
                          operator=op, value=value, unit="mL/min/1.73m2", parser="rules",
                          evidence=Evidence(nct_id="fixture", quote="q", section="Eligibility"))


def _fixture():
    """The W1.5 shape, with every id and name built by trialgraph.contracts helpers."""
    ents, rels = [], []

    def ent(eid, etype, name):
        ents.append({"id": eid, "type": etype, "name": name})

    def rel(src, rtype, dst, quote):
        rels.append({"from_entity": src, "type": rtype, "to_entity": dst, "evidence": [{"quote": quote}]})

    ent(variable_id("egfr"), "Variable", "egfr")
    ent(parse_status_id("unparsed"), "ParseStatus", "unparsed")
    ent(parse_status_id("parsed"), "ParseStatus", "parsed")
    cons = {"ge30": _props("inclusion", ">=", 30.0), "lt90": _props("inclusion", "<", 90.0),
            "lt15x": _props("exclusion", "<", 15.0)}
    for props in cons.values():
        ent(constraint_id(props), "Constraint", constraint_name(props))
        rel(constraint_id(props), "OF_VARIABLE", variable_id("egfr"), constraint_name(props))
    trials = {"A": ("2012-03-01", ["ge30", "lt90"], 1), "B": ("2015-06-01", ["ge30", "ge30"], 0),
              "C": ("2020-01-15", ["lt15x"], 0)}
    for t, (posted, cs, unparsed) in trials.items():
        tid = f"trial:nct0000000{ord(t) - 64}"
        ent(tid, "Trial", tid.split(":")[1].upper())
        ent(first_posted_id(posted), "FirstPosted", posted)
        rel(tid, "FIRST_POSTED", first_posted_id(posted), f"First posted: {posted}")
        for i, c in enumerate(cs):
            props = cons[c]
            crit = f"eligibilitycriterion:{t.lower()}-{i}"
            ent(crit, "EligibilityCriterion", f"{t} clause {i}")
            rel(tid, "REQUIRES_CRITERION", crit, f"{t} clause {i}")
            rel(crit, "HAS_PARSE_STATUS", parse_status_id("parsed"), f"{t} clause {i}")
            rel(crit, "CONSTRAINS", constraint_id(props), f"{t} clause {i}")
            rel(tid, "HAS_CONSTRAINT", constraint_id(props), f"{t} clause {i}")
            rel(tid, KIND_VARIABLE_RELATION[props.kind], variable_id("egfr"), f"{t} clause {i}")
        for j in range(unparsed):
            crit = f"eligibilitycriterion:{t.lower()}-u{j}"
            ent(crit, "EligibilityCriterion", f"{t} unparsed {j}")
            rel(tid, "REQUIRES_CRITERION", crit, f"{t} unparsed {j}")
            rel(crit, "HAS_PARSE_STATUS", parse_status_id("unparsed"), f"{t} unparsed {j}")
    # D: a bare Trial left by an interrupted criteria run (like NCT05687890 in trialgraph_ckd): a current
    # HAS_CONSTRAINT edge, but no INCLUDES_VARIABLE, no FIRST_POSTED and no document. Every query must ignore it.
    ent("trial:nct00000004", "Trial", "NCT00000004")
    rel("trial:nct00000004", "HAS_CONSTRAINT", constraint_id(cons["ge30"]), "D leftover")
    return ents, rels


@pytest.fixture(scope="module")
def scratch():
    from selfgraph import SelfGraph

    async def setup():
        ns = scratch_namespace("w3agg")
        graph = SelfGraph(make_store(write_settings()), namespace=ns)
        await graph.__aenter__()
        ents, rels = _fixture()
        for i in range(0, len(rels), 25):  # ingest.WRITE_BATCH
            await graph.insert.text("fixture", source_id="fixture", facts={
                "entities": ents if i == 0 else [], "relations": rels[i:i + 25]})
        return graph

    loop = asyncio.new_event_loop()
    graph = loop.run_until_complete(setup())
    yield loop, graph
    loop.run_until_complete(drop_entities(graph))
    loop.run_until_complete(graph.__aexit__(None, None, None))
    loop.close()


@pytest.mark.integration
@writes
def test_every_row_lists_members(scratch):
    loop, graph = scratch
    share = loop.run_until_complete(agg.variable_share(graph, "egfr", "inclusion", before=None))
    assert share.rows[0].value == 2 and share.rows[0].members == ["NCT00000001", "NCT00000002"]
    assert share.rows[0].evidence and share.total_trials == 3
    # The bare trial D is in scope for no query, so thresholds never name a trial the share leaves out.
    assert loop.run_until_complete(agg.trials_in_scope(graph, before=None)) == [
        "NCT00000001", "NCT00000002", "NCT00000003"]
    dist = loop.run_until_complete(
        agg.threshold_distribution(graph, "egfr", "inclusion", "lower", "mL/min/1.73m2", before=None))
    assert [(r.key.split("|")[3], r.value, r.members) for r in dist.rows] == [
        ("30", 2, ["NCT00000001", "NCT00000002"])]  # B states it twice but counts once
    assert loop.run_until_complete(agg.unparsed_clauses(graph, before=None)) == 1


@pytest.mark.integration
@writes
def test_before_excludes_trials_first_posted_on_or_after(scratch):
    loop, graph = scratch
    assert loop.run_until_complete(agg.trials_in_scope(graph, before=date(2015, 6, 1))) == ["NCT00000001"]
    share = loop.run_until_complete(agg.variable_share(graph, "egfr", "inclusion", before=date(2015, 6, 2)))
    assert share.rows[0].members == ["NCT00000001", "NCT00000002"] and share.total_trials == 2
    excl = loop.run_until_complete(agg.variable_share(graph, "egfr", "exclusion", before=date(2020, 1, 15)))
    assert excl.rows[0].value == 0 and excl.rows[0].members == []


@pytest.mark.integration
@live
def test_benchmark_counts_match_an_independent_count_from_the_snapshots():
    """Read-only on trialgraph_eval; the expected counts come straight from the frozen CT.gov snapshot files."""
    import json

    from trialgraph.ingest import open_graph
    from trialgraph.schema import INTERVENTION_TYPES

    settings = Settings.from_env()
    by_type: dict[str, set[str]] = {}
    for path in sorted((settings.data_dir / "ctgov" / "snapshots").glob("NCT*.json")):
        study = json.loads(path.read_text())
        for iv in study["protocolSection"].get("armsInterventionsModule", {}).get("interventions", []):
            by_type.setdefault(INTERVENTION_TYPES[iv["type"]], set()).add(path.stem)

    async def go():
        async with open_graph(settings) as graph:
            return await agg.rank_values(graph, "intervention_type", {})

    ranked = asyncio.run(go())
    assert {r.key: r.value for r in ranked.rows} == {t: len(n) for t, n in by_type.items()}
    assert {r.key: set(r.members) for r in ranked.rows} == by_type
    assert ranked.params["counted_by"].startswith("python")
    assert all(len(r.members) == r.value for r in ranked.rows)


def test_parse_constraint_round_trip():
    name = constraint_name(_props("exclusion", "<", 30.0))
    assert name == "egfr|exclusion|<|30|mL/min/1.73m2"
    assert agg.parse_constraint(name) == {
        "variable": "egfr", "kind": "exclusion", "operator": "<", "value": 30.0, "unit": "mL/min/1.73m2"}


@pytest.mark.integration
@writes
def test_grouped_queries_equal_the_per_variable_ones(scratch):
    loop, graph = scratch
    keys = [("egfr", "inclusion"), ("egfr", "exclusion")]
    grouped = loop.run_until_complete(agg.variable_shares(graph, keys, before=None, total=3))
    for variable, kind in keys:
        single = loop.run_until_complete(agg.variable_share(graph, variable, kind, before=None))
        assert grouped[(variable, kind)].rows == single.rows
    th = loop.run_until_complete(agg.thresholds_for(graph, ["egfr"], before=date(2016, 1, 1), total=2))
    single_th = loop.run_until_complete(agg.all_thresholds(graph, "egfr", before=date(2016, 1, 1)))
    assert th["egfr"].rows == single_th.rows
