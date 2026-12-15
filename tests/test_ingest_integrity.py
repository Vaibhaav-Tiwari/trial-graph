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
def test_repairing_a_trial_with_history_matches_a_clean_write(monkeypatch):
    """A trial with protocol history is rebuilt like a fresh ingest. After repairing relations v1 already stated, every
    relation's full version list (revision, valid from, invalidated at/by, current) and as_of at every version date
    equal a clean write of the same trial, and rebuild_criteria restores the criteria layer (PR #55 review)."""
    from collections import Counter

    from selfgraph.errors import NotFoundError
    from selfgraph.ids import relation_id

    from trialgraph.data_loader import fetch_study, load_history

    monkeypatch.setattr(ingest, "_recorded_ids", {})
    base = write_settings()
    repaired_ns = dataclasses.replace(base, namespace=scratch_namespace("trialgraph_test_history_repair"))
    clean_ns = dataclasses.replace(base, namespace=scratch_namespace("trialgraph_test_history_clean"))
    docs = trial_documents(fetch_study("NCT02059408"), load_history("NCT02059408"))
    assert len(docs) > 1
    nct, tid = docs[0].nct_id, f"trial:{docs[0].nct_id.lower()}"
    every = sorted({relation_id(r["from_entity"], r["type"], r["to_entity"]) for d in docs for r in d.facts["relations"]})
    v1 = {relation_id(r["from_entity"], r["type"], r["to_entity"]) for r in docs[0].facts["relations"]}
    times = sorted({d.event_time for d in docs if d.event_time})

    async def view(graph) -> dict:
        out = {}
        for at in [*times, None]:
            nb = await graph.neighbors(tid, direction="out", limit=1000, as_of=at)
            out[f"as_of {at}"] = sorted(Counter(r.type for r in nb.relations).items())
            for iv in sorted({r.to_entity for r in nb.relations if r.type == "USES_INTERVENTION"}):
                types = await graph.neighbors(iv, direction="out", types=["HAS_INTERVENTION_TYPE"], as_of=at)
                out[f"as_of {at} {iv}"] = sorted(r.to_entity for r in types.relations)
        for rid in every:
            try:
                versions = await graph.relations.versions(rid)
            except NotFoundError:
                versions = []
            out[rid] = sorted((v.revision, str(v.event_time), str(v.invalidated_at), v.invalidated_by, v.is_current)
                              for v in versions)
        return out

    async def run():
        async with open_graph(repaired_ns) as graph, open_graph(clean_ns) as clean:
            calls = []

            async def rebuild(n):
                calls.append(n)
                await ingest_criteria(repaired_ns, SimpleNamespace(namespace=repaired_ns.namespace), {n: [_CLAUSE(n)]},
                                      [n], version="vtest")

            try:
                await ingest_trial(clean, docs)
                await ingest_criteria(clean_ns, SimpleNamespace(namespace=clean_ns.namespace), {nct: [_CLAUSE(nct)]},
                                      [nct], version="vtest")
                await ingest_trial(graph, docs)
                await rebuild(nct)
                crit = sorted(r.id for r in (await graph.neighbors(tid, direction="out", types=["HAS_CONSTRAINT"])).relations)
                assert crit
                calls.clear()
                final = docs[-1].facts["relations"]
                pick = [r for r in final if relation_id(r["from_entity"], r["type"], r["to_entity"]) in v1
                        and r["from_entity"] == tid][:2]
                assert len(pick) == 2
                await graph.relations.delete_many([relation_id(r["from_entity"], r["type"], r["to_entity"]) for r in pick])
                again = await ingest_trial(graph, docs, rebuild_criteria=rebuild)
                assert not again["skipped"] and again["repaired_relations"] == 2
                assert again["criteria_cleared"] and again["criteria_rebuilt"] and calls == [nct]
                assert await stale_relations(graph, docs[-1]) == []
                assert await view(graph) == await view(clean)
                after = sorted(r.id for r in (await graph.neighbors(tid, direction="out", types=["HAS_CONSTRAINT"])).relations)
                assert after == crit
            finally:
                await drop_entities(graph)
                await drop_entities(clean)

    asyncio.run(run())


@pytest.mark.integration
@pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689")
def test_a_stale_edge_another_trial_evidences_is_never_deleted(monkeypatch):
    """Two trials share an intervention, so both evidence its Intervention -> InterventionType edge. Repairing one
    must not delete that edge: SelfGraph would drop the other trial's evidence with it (PR #55 review)."""
    import copy

    from selfgraph.ids import relation_id

    monkeypatch.setattr(ingest, "_recorded_ids", {})
    settings = dataclasses.replace(write_settings(), namespace=scratch_namespace("trialgraph_test_shared_edge"))
    study_a = json.loads(FIXTURE.read_text())
    study_b = copy.deepcopy(study_a)
    study_b["protocolSection"]["identificationModule"]["nctId"] = "NCT09999902"
    docs_a = trial_documents(study_a, first_posted=True)
    docs_b = trial_documents(study_b, first_posted=True)
    shared = next(r for r in docs_a[-1].facts["relations"] if r["type"] == "HAS_INTERVENTION_TYPE")
    rid = relation_id(shared["from_entity"], shared["type"], shared["to_entity"])

    async def sources(graph):
        return {e.source_id for e in (await graph.relations.evidence(rid, limit=100)).items}

    async def run():
        async with open_graph(settings) as graph:
            try:
                await ingest_trial(graph, docs_a)
                await ingest_trial(graph, docs_b)
                both = await sources(graph)
                assert {docs_a[0].source_id, docs_b[0].source_id} <= both
                # Make the shared edge stale the way an incompatible build did: retired, evidence kept.
                await graph.run_cypher("MATCH ()-[r:RELATES {sid: $sid}]->() WHERE NOT r.ns <> $ns SET r.is_current = false",
                                       {"sid": rid, "ns": settings.namespace})
                assert rid in await stale_relations(graph, docs_a[-1])
                res = await ingest_trial(graph, docs_a)
                # Nothing else is stale and a rewrite would not bring the shared edge back, so A is skipped, not
                # rewritten on every run, and the edge is reported (PR #55 review).
                assert res["skipped"] and res["unrepaired_shared"] == {rid: [docs_b[0].source_id]}
                assert await sources(graph) == both  # trial B's evidence is still there
                again = await ingest_trial(graph, docs_a)
                assert again["skipped"] and again["unrepaired_shared"] == {rid: [docs_b[0].source_id]}
            finally:
                await drop_entities(graph)

    asyncio.run(run())


def test_ingest_indication_reports_unrepaired_shared_edges(monkeypatch, capsys):
    import contextlib

    from trialgraph.config import Settings
    from trialgraph.contracts import Indication

    @contextlib.asynccontextmanager
    async def fake_open(settings):
        yield SimpleNamespace()

    async def fake_trial(graph, docs, *, batch=None):
        return {"skipped": True, "entities_written": 0, "relations_written": 0,
                "unrepaired_shared": {"relation:x": ["ctgov:NCT09999902"]}}

    monkeypatch.setattr(ingest, "open_graph", fake_open)
    monkeypatch.setattr(ingest, "ingest_trial", fake_trial)
    monkeypatch.setattr(ingest, "require_seek_patched_selfgraph", lambda: None)
    study = json.loads(FIXTURE.read_text())
    out = asyncio.run(ingest.ingest_indication(Settings(), Indication(key="ckd", label="CKD", conditions=["x"]),
                                               {"NCT01279954": study}))
    assert out["unrepaired_shared"] == {"NCT01279954": {"relation:x": ["ctgov:NCT09999902"]}}
    ingest.report_unrepaired_shared(out["unrepaired_shared"])
    assert "NCT01279954: relation:x (also evidenced by ctgov:NCT09999902)" in capsys.readouterr().out


@pytest.mark.integration
@pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689")
def test_repair_restores_or_reports_criteria_evidence_on_a_clause_edge(monkeypatch):
    """A clause's REQUIRES_CRITERION edge carries evidence from the document and from criteria:<NCT>. Deleting it as
    stale drops both rows and the document rewrite restores only its own, so the repair must rebuild the criteria
    (rebuild_criteria) or say criteria_cleared (PR #55 review)."""
    monkeypatch.setattr(ingest, "_recorded_ids", {})
    settings = dataclasses.replace(write_settings(), namespace=scratch_namespace("trialgraph_test_clause_edge"))
    docs = trial_documents(json.loads(FIXTURE.read_text()), first_posted=True)
    nct, tid = docs[0].nct_id, f"trial:{docs[0].nct_id.lower()}"
    req = next(r for r in docs[-1].facts["relations"] if r["type"] == "REQUIRES_CRITERION"
               and r["to_entity"].startswith(f"eligibilitycriterion:{nct.lower()}-"))  # a clause, not an age group
    clause = next(e for e in docs[-1].facts["entities"] if e["id"] == req["to_entity"])
    kind = "inclusion" if "-inc-" in clause["id"] else "exclusion"
    records = {nct: [{"nct_id": nct, "index": 0, "kind": kind, "text": clause["name"], "parse_status": "unparsed",
                      "path": None, "reason": "test", "criteria": []}]}
    from selfgraph.ids import relation_id

    rid = relation_id(tid, "REQUIRES_CRITERION", req["to_entity"])
    ind = SimpleNamespace(namespace=settings.namespace)

    async def sources(graph):
        return {e.source_id for e in (await graph.relations.evidence(rid, limit=100)).items}

    async def retire(graph):
        await graph.run_cypher("MATCH ()-[r:RELATES {sid: $sid}]->() WHERE NOT r.ns <> $ns SET r.is_current = false",
                               {"sid": rid, "ns": settings.namespace})

    async def rebuild(n):
        await ingest_criteria(settings, ind, records, [n], version="vtest")

    async def run():
        async with open_graph(settings) as graph:
            try:
                await ingest_trial(graph, docs)
                await rebuild(nct)
                both = await sources(graph)
                assert both == {docs[0].source_id, f"criteria:{nct}"}

                await retire(graph)
                res = await ingest_trial(graph, docs)  # no callback: the loss is reported
                assert not res["skipped"] and res["criteria_cleared"] and not res["criteria_rebuilt"]
                assert await sources(graph) == {docs[0].source_id}

                await rebuild(nct)
                await retire(graph)
                res = await ingest_trial(graph, docs, rebuild_criteria=rebuild)  # with callback: restored
                assert res["criteria_cleared"] and res["criteria_rebuilt"]
                assert await sources(graph) == both and await stale_relations(graph, docs[-1]) == []
            finally:
                await drop_entities(graph)

    asyncio.run(run())
