"""POST /compare and the request guard, with fake graph answers, a fake index and a fake LLM."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from trialgraph.api import BenchmarkOptions, create_app
from trialgraph.compare import INDEX_FAILED, INDEX_WARMING, HybridBaseline, RequestGuard
from trialgraph.config import Settings
from trialgraph.llm import LLMReply
from trialgraph.models import Citation, GraphAnswer
from trialgraph.vector_rag import Chunk, Retrieval

TRIALS = [f"NCT0000000{i}" for i in range(1, 6)]
QUESTION = "Which intervention types appear in both Primary and Secondary trials?"
DELAY = 0.3


class FakeIndex:
    """Holds chunks for five trials; Baseline B 'retrieves' two of them."""

    def __init__(self) -> None:
        self.chunks = [Chunk(n, "Interventions", f"- Intervention: X{n} (type: Drug)", 10) for n in TRIALS]
        self.targets: list[int] = []

    def retrieve_hybrid(self, query: str, target_tokens: int) -> Retrieval:
        self.targets.append(target_tokens)
        items = {i + 1: Citation(n=i + 1, nct_id=c.nct_id, section=c.section, text=c.text)
                 for i, c in enumerate(self.chunks[:2])}
        return Retrieval("\n".join(f"[{k}] {v.text}" for k, v in items.items()), items, 20, 1.0)


class SlowLLM:
    model = "fake"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def complete(self, system, user, *, cache_prefix=0):
        self.prompts.append(user)
        await asyncio.sleep(DELAY)
        return LLMReply("Drug [1].\nANSWER: Drug", 100, 10, 0.002, DELAY * 1000)


async def slow_graph(question, *, as_of=None, options=None):
    await asyncio.sleep(DELAY)
    return GraphAnswer(answer="Drug and Other [1].\nANSWER: Drug, Other", trials_in_context=TRIALS,
                       citations=[Citation(n=1, nct_id=TRIALS[0], section="Interventions", text="q")],
                       retrieved_tokens=30, cost_usd=0.003)


class FakeEval:
    entities = NS(list=lambda **kw: _done(NS(items=[])))


async def _done(value):
    return value


def ready_hybrid(index=None, llm=None) -> HybridBaseline:
    index, llm = index or FakeIndex(), llm or SlowLLM()
    h = HybridBaseline(lambda: (index, 1649), lambda: llm)
    h.start()
    assert h.ready.wait(5)
    return h


def make_app(hybrid=None, guard=None, answer_fn=slow_graph):
    opts = BenchmarkOptions.from_items([{"question": QUESTION, "id": "653d8a1dc9af87b2", "gold": "Drug, Other",
                                         "options": ["DRUG", "OTHER", "DEVICE"]}])
    return create_app(settings=Settings(), graphs=NS(eval=FakeEval(), review=None), answer_fn=answer_fn,
                      options_lookup=opts, hybrid=hybrid or ready_hybrid(), guard=guard or RequestGuard(0, 0))


def test_compare_contract_for_a_benchmark_question():
    index, llm = FakeIndex(), SlowLLM()
    with TestClient(make_app(hybrid=ready_hybrid(index, llm))) as client:
        r = client.post("/compare", json={"question": "which intervention types appear in both primary and "
                                                      "secondary   trials?", "as_of": None})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) >= {"question_id", "gold", "options", "options_source", "graph", "hybrid",
                         "graph_trials_covered", "corpus_trials"}
    assert (body["question_id"], body["gold"]) == ("653d8a1dc9af87b2", "Drug, Other")
    assert body["options"] == ["DRUG", "OTHER", "DEVICE"] and body["options_source"] == "benchmark:tier_a"
    assert set(body["hybrid"]) == {"answer", "final_answer", "abstained", "citations", "trials_covered",
                                   "retrieved_tokens", "latency_ms", "cost_usd"}
    assert body["hybrid"]["final_answer"] == "Drug" and body["hybrid"]["trials_covered"] == TRIALS[:2]
    assert body["graph"]["final_answer"] == "Drug, Other" and body["graph"]["path_meta"] == []
    assert body["graph_trials_covered"] == TRIALS and body["corpus_trials"] == 5
    # Same rules as make eval: the eval's token target, and the options in the shared prompt.
    assert index.targets == [1649] and "Answer options: DRUG, OTHER, DEVICE" in llm.prompts[0]


def test_free_question_gets_nulls_and_no_options():
    llm = SlowLLM()
    with TestClient(make_app(hybrid=ready_hybrid(llm=llm))) as client:
        body = client.post("/compare", json={"question": "Which trials enrol children?"}).json()
    assert (body["question_id"], body["gold"], body["options"], body["options_source"]) == (None, None, None, None)
    assert "Answer options" not in llm.prompts[0]


def test_graph_and_hybrid_run_concurrently():
    with TestClient(make_app()) as client:
        start = time.perf_counter()
        assert client.post("/compare", json={"question": QUESTION}).status_code == 200
        elapsed = time.perf_counter() - start
    assert elapsed < DELAY * 1.8, f"{elapsed:.2f}s: the two {DELAY}s calls ran one after the other"


def test_503_while_the_index_warms_and_health_stays_up():
    release = threading.Event()

    def slow_build():
        release.wait(10)
        return FakeIndex(), 1649

    hybrid = HybridBaseline(slow_build, SlowLLM)
    with TestClient(make_app(hybrid=hybrid)) as client:
        r = client.post("/compare", json={"question": QUESTION})
        assert r.status_code == 503 and r.headers["X-Compare-Index"] == "warming"
        assert r.json()["detail"] == INDEX_WARMING
        t = time.perf_counter()
        health = client.get("/health")
        assert time.perf_counter() - t < 2
        assert health.json()["compare_index"] == "warming"
        release.set()
        assert hybrid.ready.wait(5)
        assert client.post("/compare", json={"question": QUESTION}).status_code == 200


def test_503_names_the_error_when_the_index_fails():
    def broken():
        raise RuntimeError("reports/eval_results.json is missing")

    hybrid = HybridBaseline(broken, SlowLLM)
    hybrid.start()
    assert hybrid.ready.wait(5)
    with TestClient(make_app(hybrid=hybrid)) as client:
        r = client.post("/compare", json={"question": QUESTION})
    assert r.status_code == 503 and r.json()["detail"] == INDEX_FAILED  # cause logged, no file paths shown
    assert r.headers["X-Compare-Index"] == "failed"  # a real failure, so the UI shows it instead of waiting


def test_rate_limit_applies_to_compare_and_query():
    now = [0.0]
    guard = RequestGuard(2, 0, clock=lambda: now[0])
    with TestClient(make_app(guard=guard)) as client:
        assert client.post("/compare", json={"question": QUESTION}).status_code == 200
        assert client.post("/query", json={"question": QUESTION}).status_code == 200
        r = client.post("/query", json={"question": QUESTION})
        assert r.status_code == 429 and "rate limit" in r.json()["detail"] and "TRIALGRAPH" not in r.json()["detail"]
        assert client.post("/compare", json={"question": QUESTION}).status_code == 429
        now[0] = 61.0  # the window has passed
        assert client.post("/compare", json={"question": QUESTION}).status_code == 200


def test_spend_cap_counts_both_answers():
    guard = RequestGuard(0, 0.005)
    with TestClient(make_app(guard=guard)) as client:
        assert client.post("/compare", json={"question": QUESTION}).status_code == 200
        assert guard.spent_usd == pytest.approx(0.005)  # graph 0.003 + Baseline B 0.002
        r = client.post("/compare", json={"question": QUESTION})
        assert r.status_code == 429 and "spending limit" in r.json()["detail"] and "TRIALGRAPH" not in r.json()["detail"]
        assert client.get("/health").json()["spend_usd"] == pytest.approx(0.005)


def test_unpriced_cost_adds_nothing():
    guard = RequestGuard(0, 1.0)
    guard.add(float("nan"), None, 0.25)
    assert guard.spent_usd == 0.25
