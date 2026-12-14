"""ingest_trial repairs a trial whose key matches but whose current relations are incomplete, and the id-fingerprint
guard keeps two SelfGraph builds that spell entity ids differently from writing one namespace.

On 2026-12-14 an upstream-main build retired relations of 167 CKD trials; their ingest_key still matched, so a rerun
skipped them and the damage stayed until a repair deleted the stale relations and rewrote each trial.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path

import pytest
from conftest import drop_entities, integration_node_up, scratch_namespace, write_settings

from trialgraph import ingest
from trialgraph.ingest import (
    check_id_fingerprint,
    ingest_trial,
    open_graph,
    selfgraph_id_fingerprint,
    stale_relations,
    trial_documents,
)

FIXTURE = Path(__file__).parent / "fixtures" / "NCT01279954.json"


def test_id_fingerprint_of_the_pinned_selfgraph():
    # selfgraph 0.3.0 (and the local 0.3.0 keyed-seek build). Upstream main 33e692b8 gives ce3266556282.
    assert selfgraph_id_fingerprint() == "7d3f57269448"


def test_a_namespace_refuses_a_build_that_spells_ids_differently(monkeypatch):
    check_id_fingerprint(None, "aaa")  # nothing recorded yet: the first writer records it
    check_id_fingerprint("aaa", "aaa")
    with pytest.raises(RuntimeError, match="duplicate entities"):
        check_id_fingerprint("aaa", "bbb")
    monkeypatch.setenv("TRIALGRAPH_ALLOW_ID_CHANGE", "1")
    check_id_fingerprint("aaa", "bbb")  # a deliberate migration


@pytest.mark.integration
@pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689")
def test_a_matching_key_with_stale_relations_is_repaired_not_skipped(monkeypatch):
    monkeypatch.setattr(ingest, "_recorded_ids", {})
    settings = dataclasses.replace(write_settings(), namespace=scratch_namespace("trialgraph_test_integrity"))
    docs = trial_documents(json.loads(FIXTURE.read_text()), first_posted=True)

    async def run():
        async with open_graph(settings) as graph:
            try:
                first = await ingest_trial(graph, docs)
                assert not first["skipped"] and await stale_relations(graph, docs[-1]) == []
                assert (await ingest_trial(graph, docs))["skipped"]  # complete and same key: skipped

                # Damage it the way the 167 trials were damaged: relations of the current document gone, including
                # a shared entity's edge (Intervention -> InterventionType), which clearing the trial does not touch.
                from selfgraph.ids import relation_id

                rels = docs[-1].facts["relations"]
                pick = [r for r in rels if r["type"] in ("HAS_INTERVENTION_TYPE", "HAS_PHASE", "FIRST_POSTED")]
                assert any(r["type"] == "HAS_INTERVENTION_TYPE" for r in pick)
                await graph.relations.delete_many([relation_id(r["from_entity"], r["type"], r["to_entity"]) for r in pick])
                assert len(await stale_relations(graph, docs[-1])) == len(pick)

                again = await ingest_trial(graph, docs)
                assert not again["skipped"] and again["repaired_relations"] == len(pick)
                assert await stale_relations(graph, docs[-1]) == []
                trial = await graph.entities.get(f"trial:{docs[0].nct_id.lower()}")
                assert trial.properties["selfgraph_ids"] == selfgraph_id_fingerprint()
            finally:
                await drop_entities(graph)

    asyncio.run(run())


@pytest.mark.integration
@pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689")
def test_ingest_trial_refuses_a_namespace_written_by_another_build(monkeypatch):
    monkeypatch.setattr(ingest, "_recorded_ids", {})
    settings = dataclasses.replace(write_settings(), namespace=scratch_namespace("trialgraph_test_idguard"))
    docs = trial_documents(json.loads(FIXTURE.read_text()), first_posted=True)

    async def run():
        async with open_graph(settings) as graph:
            try:
                await ingest_trial(graph, docs)
                monkeypatch.setattr(ingest, "_recorded_ids", {})
                monkeypatch.setattr(ingest, "selfgraph_id_fingerprint", lambda: "ce3266556282")
                with pytest.raises(RuntimeError, match="duplicate entities"):
                    await ingest_trial(graph, docs)
            finally:
                await drop_entities(graph)

    asyncio.run(run())
