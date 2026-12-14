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
from types import SimpleNamespace

import pytest
from conftest import drop_entities, integration_node_up, scratch_namespace, write_settings

from trialgraph import ingest
from trialgraph.criteria_ingest import ingest_criteria
from trialgraph.ingest import (
    check_id_fingerprint,
    ingest_trial,
    open_graph,
    selfgraph_id_fingerprint,
    stale_relations,
    trial_documents,
)

FIXTURE = Path(__file__).parent / "fixtures" / "NCT01279954.json"


def _CLAUSE(nct):
    text = "eGFR < 30 mL/min/1.73m2"
    props = {"kind": "exclusion", "category": "lab", "parse_status": "parsed", "confidence": 1.0, "variable": "egfr",
             "operator": "<", "value": 30.0, "unit": "mL/min/1.73m2", "parser": "rules",
             "evidence": {"nct_id": nct, "quote": text, "section": "exclusion"}}
    return {"nct_id": nct, "index": 0, "kind": "exclusion", "text": text, "parse_status": "parsed", "path": "rules",
            "reason": None, "criteria": [props]}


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


class _Page:
    def __init__(self, items, cursor):
        self.items, self.next_cursor = items, cursor


class _Trials:
    """entities.list over pages of Trial entities, the way SelfGraph pages them (by id)."""

    def __init__(self, pages):
        self.pages = pages

    async def list(self, *, type, limit, cursor=None):
        i = int(cursor or 0)
        return _Page(self.pages[i], str(i + 1) if i + 1 < len(self.pages) else None)


def _trial(eid, fingerprint=None):
    from types import SimpleNamespace

    return SimpleNamespace(id=eid, properties={"selfgraph_ids": fingerprint} if fingerprint else {})


def _graph(pages, ns="trialgraph_x"):
    from types import SimpleNamespace

    return SimpleNamespace(namespace=ns, entities=_Trials(pages))


def test_the_guard_finds_a_fingerprint_beyond_the_first_page(monkeypatch):
    # The PR #55 review case: only late-sorting trials carry the fingerprint.
    monkeypatch.setattr(ingest, "_recorded_ids", {})
    pages = [[_trial(f"trial:nct0{i}") for i in range(1000)], [_trial("trial:nct9", "ce3266556282")]]
    with pytest.raises(RuntimeError, match="duplicate entities"):
        asyncio.run(ingest.require_namespace_ids(_graph(pages)))


def test_the_guard_refuses_a_namespace_that_already_mixes_builds(monkeypatch):
    monkeypatch.setattr(ingest, "_recorded_ids", {})
    pages = [[_trial("trial:nct1", selfgraph_id_fingerprint())], [_trial("trial:nct2", "ce3266556282")]]
    with pytest.raises(RuntimeError, match="more than one"):
        asyncio.run(ingest.require_namespace_ids(_graph(pages)))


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
                nct = docs[0].nct_id
                await ingest_criteria(settings, SimpleNamespace(namespace=settings.namespace), {nct: [_CLAUSE(nct)]},
                                      [nct], version="vtest")
                tid = f"trial:{nct.lower()}"
                crit = {r.id for r in (await graph.neighbors(tid, direction="out", types=["HAS_CONSTRAINT"])).relations}
                assert crit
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
                # The PR #55 review case: the repair must not delete the criteria layer ingest_criteria wrote.
                after = {r.id for r in (await graph.neighbors(tid, direction="out", types=["HAS_CONSTRAINT"])).relations}
                assert after == crit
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


@pytest.mark.integration
@pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689")
def test_repairing_a_trial_with_history_adds_no_revisions_to_other_relations(monkeypatch):
    """The repair writes only the current document. Replaying the whole sequence would let v1 replace the current
    version and give every relation an amendment added a retire/reassert pair (PR #55 review)."""
    from selfgraph.errors import NotFoundError
    from selfgraph.ids import relation_id

    from trialgraph.data_loader import fetch_study, load_history

    monkeypatch.setattr(ingest, "_recorded_ids", {})
    settings = dataclasses.replace(write_settings(), namespace=scratch_namespace("trialgraph_test_history_repair"))
    docs = trial_documents(fetch_study("NCT02059408"), load_history("NCT02059408"))
    assert len(docs) > 1
    every = sorted({relation_id(r["from_entity"], r["type"], r["to_entity"])
                    for d in docs for r in d.facts["relations"]})

    async def versions(graph) -> dict[str, int]:
        out = {}
        for rid in every:
            try:
                out[rid] = len(await graph.relations.versions(rid))
            except NotFoundError:
                out[rid] = 0
        return out

    async def run():
        async with open_graph(settings) as graph:
            try:
                await ingest_trial(graph, docs)
                before = await versions(graph)
                final = docs[-1].facts["relations"]
                pick = [r for r in final if r["type"] in ("SPONSORED_BY", "HAS_MIN_AGE", "HAS_MAX_AGE", "HAS_STUDY_DESIGN")][:2]
                assert len(pick) == 2, [r["type"] for r in final]
                stale = {relation_id(r["from_entity"], r["type"], r["to_entity"]) for r in pick}
                await graph.relations.delete_many(sorted(stale))
                again = await ingest_trial(graph, docs)
                assert not again["skipped"] and again["repaired_relations"] == 2
                assert await stale_relations(graph, docs[-1]) == []
                after = await versions(graph)
                changed = {rid: (before[rid], after[rid]) for rid in every if rid not in stale and before[rid] != after[rid]}
                assert changed == {}
            finally:
                await drop_entities(graph)

    asyncio.run(run())
