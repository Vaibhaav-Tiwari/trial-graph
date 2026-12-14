"""Regression tests for QA phase 1 defects (D3, D4, D5, D8, D11, D12) and the aggregate facts cache: what the API
returns when the graph, the model or the server's capacity fails. Fakes only; no HydraDB, no LLM."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from test_compare import QUESTION, FakeEval, ready_hybrid, slow_graph
from test_serve_v2 import QUESTION as AGG_QUESTION
from test_serve_v2 import _facts
from test_streaming import Graph, StreamingLLM

from trialgraph import benchmark_aggregate as ba
from trialgraph import graph_rag
from trialgraph.api import BenchmarkOptions, _until_disconnect, create_app
from trialgraph.compare import RequestGuard
from trialgraph.config import Settings
from trialgraph.graph_rag import ROUTING_UNAVAILABLE, TrialGraphQA
from trialgraph.public_errors import BUSY, GRAPH_DOWN, NO_KEY, QuerySlots, public_error

LEAKS = ("neo4j://", "bolt://", "/tmp/", "/Users/", ".env", "make ", "Baseline", "LLM_API_KEY", "7687")


def _no_leak(text: str) -> None:
    for leak in LEAKS:
        assert leak not in text, (leak, text)


def make_app(answer_fn=slow_graph, *, graphs=None, slots=None, hybrid=None, stream_fn=None):
    opts = BenchmarkOptions.from_items([{"question": QUESTION, "id": "653d8a1dc9af87b2", "gold": "Drug, Other",
                                         "options": ["DRUG", "OTHER", "DEVICE"]}])
    return create_app(settings=Settings(), graphs=graphs or NS(eval=FakeEval(), review=None), answer_fn=answer_fn,
                      options_lookup=opts, hybrid=hybrid or ready_hybrid(), guard=RequestGuard(0, 0),
                      slots=slots, answer_stream_fn=stream_fn)


async def graph_down(question, **kw):
    raise OSError("Couldn't connect to neo4j://127.0.0.1:7687 (resolved to ('127.0.0.1:7687',))")


# D5: user-facing messages name the cause and leak nothing.
def test_public_errors_hide_internals():
    from selfgraph.errors import StoreError

    cases = [
        (OSError("could not connect to neo4j://127.0.0.1:7697"), 503, GRAPH_DOWN),
        (StoreError("HydraDB query failed: failed to obtain a connection from the pool within 10.0s"), 503,
         GRAPH_DOWN),
        (RuntimeError("LLM_API_KEY is not set. Put it in /tmp/qa7/nokey.env or export it"), 503, NO_KEY),
        (TimeoutError(), 504, None),
        (ValueError("x"), 500, None),
    ]
    for exc, status, detail in cases:
        got_status, got_detail, _ = public_error(exc)
        assert got_status == status and (detail is None or got_detail == detail)
        _no_leak(got_detail)


def test_query_with_graph_down_is_a_plain_503():
    with TestClient(make_app(graph_down)) as client:
        r = client.post("/query", json={"question": QUESTION})
    assert r.status_code == 503 and r.json()["detail"] == GRAPH_DOWN
    _no_leak(r.text)


def test_query_without_a_model_key_says_so():
    async def no_key(question, **kw):
        raise RuntimeError("LLM_API_KEY is not set. Put it in /tmp/qa7/nokey.env or export it before running.")

    with TestClient(make_app(no_key)) as client:
        r = client.post("/query", json={"question": QUESTION})
    assert r.status_code == 503 and r.json()["detail"] == NO_KEY
    _no_leak(r.text)


# D4: one side failing never hides the other.
def test_compare_renders_each_side_on_its_own():
    with TestClient(make_app(graph_down)) as client:
        r = client.post("/compare", json={"question": QUESTION})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["graph"] is None and body["graph_error"]["detail"] == GRAPH_DOWN
    assert body["hybrid"]["final_answer"] and body["hybrid_error"] is None
    _no_leak(json.dumps(body["graph_error"]))


def test_compare_hybrid_failure_keeps_the_graph_answer():
    hybrid = ready_hybrid()

    async def broken(question, options):
        raise RuntimeError("model exploded")

    hybrid.answer = broken
    with TestClient(make_app(hybrid=hybrid)) as client:
        body = client.post("/compare", json={"question": QUESTION}).json()
    assert body["graph"]["final_answer"] == "Drug, Other" and body["hybrid"] is None
    assert body["hybrid_error"]["status"] == 500 and "model exploded" not in body["hybrid_error"]["detail"]


# D3: bounded answers; extra requests get a "busy" 503 the UI retries, never a 500.
def test_answers_beyond_the_slots_get_busy_not_500():
    release = threading.Event()

    async def held(question, **kw):
        while not release.is_set():
            await asyncio.sleep(0.02)
        return await slow_graph(question)

    slots = QuerySlots(1, 0.3)
    with TestClient(make_app(held, slots=slots)) as client:
        results = []
        threads = [threading.Thread(target=lambda: results.append(client.post("/query", json={"question": QUESTION})))
                   for _ in range(3)]
        for t in threads:
            t.start()
        time.sleep(0.8)
        release.set()
        for t in threads:
            t.join(10)
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 503, 503], codes
    busy = [r for r in results if r.status_code == 503]
    assert all(r.headers["X-Busy"] == "1" and r.json()["detail"] == BUSY for r in busy)
    assert slots.in_use == 0  # every slot released


def test_stream_without_a_slot_sends_a_busy_event():
    slots = QuerySlots(1, 0.1)

    async def hold():
        async with slots.slot():
            await asyncio.sleep(1)

    async def scenario():
        task = asyncio.ensure_future(hold())
        await asyncio.sleep(0.05)
        app = make_app(slots=slots)
        from httpx import ASGITransport, AsyncClient

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            r = await client.post("/query/stream", json={"question": QUESTION})
        task.cancel()
        return r.text

    text = asyncio.run(scenario())
    assert "event: error" in text and '"kind": "busy"' in text


def test_a_disconnected_client_cancels_the_answer():
    cancelled = asyncio.Event()

    async def long_answer():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    class GoneRequest:
        async def is_disconnected(self):
            return True

    async def scenario():
        with pytest.raises(asyncio.CancelledError):
            await _until_disconnect(GoneRequest(), long_answer())
        return cancelled.is_set()

    assert asyncio.run(scenario())


# D8: /health never hangs; a slow graph reports degraded within the probe timeout.
def test_health_reports_degraded_instead_of_hanging():
    async def hang(**kw):
        await asyncio.sleep(30)

    graphs = NS(eval=NS(entities=NS(list=hang)), review=None)
    with TestClient(make_app(graphs=graphs)) as client:
        t = time.perf_counter()
        h = client.get("/health").json()
        elapsed = time.perf_counter() - t
    assert elapsed < 5 and h["status"] == "degraded" and h["hydradb"] is False
    _no_leak(h["hydradb_error"])


# D11 + D12: graph offline -> health says so, /trials is a readable 503 (not a bare 500).
def test_trials_with_graph_down_is_a_readable_503():
    async def down(**kw):
        raise OSError("Couldn't connect to neo4j://127.0.0.1:7697")

    graphs = NS(eval=NS(entities=NS(list=down)), review=None)
    with TestClient(make_app(graphs=graphs), raise_server_exceptions=False) as client:
        r = client.get("/trials")
        h = client.get("/health").json()
    assert r.status_code == 503 and r.json()["detail"] == GRAPH_DOWN
    assert h["hydradb"] is False
    _no_leak(r.text + json.dumps(h))


# Aggregate facts: disk cache, retry with backoff, and a labelled fallback when unavailable.
def test_facts_load_from_the_disk_cache_without_the_graph(tmp_path, monkeypatch):
    calls = []

    async def load_facts(graph):
        calls.append(1)
        return _facts()

    monkeypatch.setattr(ba, "load_facts", load_facts)
    graph = Graph()
    graph.namespace = "trialgraph_eval_v2"
    first = TrialGraphQA(graph, StreamingLLM(), aggregate_routing=True)
    first.facts_cache_dir = tmp_path
    assert asyncio.run(first.run(AGG_QUESTION)).answer.computed["answer"] == "Secondary"
    assert len(calls) == 1 and list(tmp_path.glob("trialgraph_eval_v2-*.json"))

    async def must_not_run(graph):
        raise AssertionError("the cold start read the graph instead of the cache")

    monkeypatch.setattr(ba, "load_facts", must_not_run)
    cold = TrialGraphQA(graph, StreamingLLM(), aggregate_routing=True)
    cold.facts_cache_dir = tmp_path
    assert asyncio.run(cold.run(AGG_QUESTION)).answer.computed["answer"] == "Secondary"


def test_unavailable_facts_fall_back_with_a_label(monkeypatch):
    from selfgraph.errors import StoreError

    async def always_fails(graph):
        raise StoreError("cypher_metadata_hydration exceeded query timeout")

    real_sleep = asyncio.sleep
    monkeypatch.setattr(ba, "load_facts", always_fails)
    monkeypatch.setattr(graph_rag.asyncio, "sleep", lambda s: real_sleep(0))
    qa = TrialGraphQA(Graph(), StreamingLLM(), aggregate_routing=True)
    run = asyncio.run(qa.run(AGG_QUESTION))
    assert run.answer.computed is None and run.answer.routing_note == ROUTING_UNAVAILABLE

    async def collect():
        return [e async for e in qa.run_stream(AGG_QUESTION)]

    result = asyncio.run(collect())[-1][1]
    assert result.answer.routing_note == ROUTING_UNAVAILABLE  # the stream says so too


def test_very_long_and_empty_questions_are_refused_plainly():
    with TestClient(make_app()) as client:
        for path in ("/query", "/compare", "/query/stream"):
            r = client.post(path, json={"question": "x" * 20000})
            assert r.status_code == 422 and "limit is 2,000" in r.json()["detail"], path
            r = client.post(path, json={"question": "   "})
            assert r.status_code == 422 and r.json()["detail"] == "Type a question first.", path


# D13: a failed index build never shows its raw error (paths, make targets); public mode hides internals.
def test_index_failure_is_never_shown_verbatim(monkeypatch):
    from trialgraph.compare import INDEX_FAILED, HybridBaseline

    def broken():
        raise RuntimeError("/srv/app/reports/eval_results.json is missing; run make eval")

    hybrid = HybridBaseline(broken, lambda: None)
    hybrid.start()
    assert hybrid.ready.wait(5)
    with TestClient(make_app(hybrid=hybrid)) as client:
        r = client.post("/compare", json={"question": QUESTION})
        h = client.get("/health").json()
    assert r.json()["detail"] == INDEX_FAILED and h["compare_index"] == "failed"
    _no_leak(r.text + json.dumps(h))
    assert "/srv/" not in json.dumps(h) and "make eval" not in json.dumps(h)


def test_public_health_hides_internals(monkeypatch):
    with TestClient(make_app()) as client:
        local = client.get("/health").json()
        monkeypatch.setenv("TRIALGRAPH_READ_ONLY", "1")
        public = client.get("/health").json()
    assert "namespace" in local  # local dev keeps them
    assert set(public) == {"status", "hydradb", "hydradb_error", "llm_key_present", "compare_index", "read_only"}
    assert public["read_only"] is True  # the UI hides Certify from this flag
    assert "trialgraph_" not in json.dumps(public)


# E: cached facts load without the graph, then refresh in the background; warm-up survives a failing read.
def test_cached_facts_refresh_in_the_background(tmp_path, monkeypatch):
    from trialgraph.graph_rag import facts_to_json

    graph = Graph()
    graph.namespace = "trialgraph_eval_v2"
    stale = _facts()
    stale.designations["A"]["Secondary"] = 99
    (tmp_path / "trialgraph_eval_v2-unversioned.json").write_text(json.dumps(facts_to_json(stale)))

    async def live(graph):
        return _facts()

    monkeypatch.setattr(ba, "load_facts", live)

    async def scenario():
        qa = TrialGraphQA(graph, StreamingLLM(), aggregate_routing=True)
        qa.facts_cache_dir = tmp_path
        first = await qa.aggregate_facts()  # served from disk at once
        assert first.designations["A"]["Secondary"] == 99
        await qa._refresh_task
        return qa._aggregate_facts

    refreshed = asyncio.run(scenario())
    assert refreshed.designations["A"]["Secondary"] == 3
    assert json.loads((tmp_path / "trialgraph_eval_v2-unversioned.json").read_text())["designations"]["A"][
        "Secondary"] == 3


def test_warm_up_survives_one_failing_read(monkeypatch):
    qa = TrialGraphQA(Graph(), StreamingLLM())
    calls = []

    async def trial_ids():
        return ["T1", "T2", "T3"]

    async def trial_facts(t, attrs, as_of):
        calls.append(t)
        if t == "T2":
            raise TimeoutError("cypher_relationship_edge_records exceeded query timeout")

    async def gate(q, as_of):
        return None

    monkeypatch.setattr(qa, "trial_ids", trial_ids)
    monkeypatch.setattr(qa, "trial_facts", trial_facts)
    monkeypatch.setattr(qa, "gate", gate)
    asyncio.run(qa.warm())  # no exception
    assert sorted(calls) == ["T1", "T2", "T3"]


# D15: source pseudo-ids (criteria:NCT...) count as their trial and never reach the payload.
def test_trials_in_context_are_distinct_real_nct_ids():
    from trialgraph.graph_rag import _Item, real_nct
    from trialgraph.models import Citation

    assert real_nct("criteria:NCT02683993") == "NCT02683993" and real_nct("") == ""
    qa = TrialGraphQA(Graph(), StreamingLLM())
    numbered = {1: _Item(Citation(n=1, nct_id="NCT02683993", section="Eligibility", text="a")),
                2: _Item(Citation(n=2, nct_id="criteria:NCT02683993", section="Eligibility", text="b")),
                3: _Item(Citation(n=3, nct_id="NCT01279954", section="Eligibility", text="c"))}
    from trialgraph.llm import LLMReply

    reply = LLMReply(text="x [2] [3]\\nANSWER: t", input_tokens=1, output_tokens=1, cost_usd=0.0, latency_ms=1.0)
    run = qa._finish(time.perf_counter(), reply, "partial", "ctx", numbered)
    assert run.answer.trials_in_context == ["NCT01279954", "NCT02683993"]
    assert all(c.nct_id.startswith("NCT") for c in run.answer.citations)
    assert "criteria:" not in run.answer.model_dump_json()


# D17: the hybrid index's chunk vectors are cached on disk; a restart embeds nothing and ranks identically.
def test_hybrid_index_cache_skips_embedding_and_ranks_the_same(tmp_path):
    from trialgraph.vector_rag import VectorIndex

    docs = {"NCT00000001": "# A\n## Interventions\nDrug X for adults.\n## Eligibility\nAge 18 or older.",
            "NCT00000002": "# B\n## Interventions\nDevice Y in children.\n## Eligibility\nAge 6 to 12."}
    calls = {"docs": 0}

    def fake_embedder():
        def vec(t):
            return [t.count(w) + 0.1 for w in ("Drug", "Device", "adults", "children", "Age")]

        def embed_docs(texts):
            calls["docs"] += 1
            return [vec(t) for t in texts]

        return embed_docs, lambda texts: [vec(t) for t in texts]

    fresh = VectorIndex.cached(docs, tmp_path, embedder=fake_embedder)
    again = VectorIndex.cached(docs, tmp_path, embedder=fake_embedder)
    assert calls["docs"] == 1 and len(list(tmp_path.glob("*.json"))) == 1
    for q in ("Which trials use a Drug for adults?", "children device"):
        assert again.dense_ranking(q) == fresh.dense_ranking(q)
        assert again.retrieve_hybrid(q, 200).context == fresh.retrieve_hybrid(q, 200).context
    docs["NCT00000002"] += " Changed."
    VectorIndex.cached(docs, tmp_path, embedder=fake_embedder)
    assert calls["docs"] == 2  # a changed corpus is a different key


# Review (compare.py:203): a busy Compare is refused before either side runs, so retries never re-bill hybrid RAG.
def test_busy_compare_makes_no_model_calls():
    hybrid = ready_hybrid()
    calls = {"hybrid": 0, "graph": 0}
    real = hybrid.answer

    async def counted(question, options):
        calls["hybrid"] += 1
        return await real(question, options)

    async def graph(question, **kw):
        calls["graph"] += 1
        return await slow_graph(question)

    hybrid.answer = counted
    slots = QuerySlots(1, 0.2)
    guard = RequestGuard(0, 0)

    async def scenario():
        from httpx import ASGITransport, AsyncClient

        app = create_app(settings=Settings(), graphs=NS(eval=FakeEval(), review=None), answer_fn=graph,
                         hybrid=hybrid, guard=guard, slots=slots)
        # the only slot is taken (e.g. an Ask answer running)
        async with slots.slot(), AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            return [await client.post("/compare", json={"question": QUESTION}) for _ in range(3)]

    rs = asyncio.run(scenario())
    assert all(r.status_code == 503 and r.headers["X-Busy"] == "1" for r in rs)
    assert calls == {"hybrid": 0, "graph": 0} and guard.spent_usd == 0
