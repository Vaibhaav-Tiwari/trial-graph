"""No host, port, Bolt URI or server path in any /query, /query/stream or /compare response, whatever the graph
raises and wherever its error text lands (QA: ':7687' was seen inside a 200 /query answer under load)."""

from __future__ import annotations

import asyncio
import re

import pytest
from fastapi.testclient import TestClient
from selfgraph.errors import StoreError
from test_compare import QUESTION, ready_hybrid
from test_failure_modes import make_app
from test_serve_v2 import QUESTION as AGG_QUESTION
from test_streaming import Graph, StreamingLLM

from trialgraph import benchmark_aggregate as ba
from trialgraph import graph_rag
from trialgraph.graph_rag import TrialGraphQA
from trialgraph.models import Citation, GraphAnswer
from trialgraph.public_errors import GRAPH_DOWN, scrub

LEAK = ("HydraDB query failed: failed to obtain a connection from neo4j://trialgraph-hydradb:7687 "
        "(trialgraph-hydradb:7687, /Users/x/trial-graph/.env)")
LEAK_RE = re.compile(r"[\w.-]+:\d{4}\b|neo4j://|bolt://|/Users/|/tmp/|HydraDB query failed")


def assert_clean(text: str) -> None:
    assert not LEAK_RE.search(text), LEAK_RE.search(text).group(0)


def qa_fns(qa):
    async def answer_fn(question, *, as_of=None, options=None):
        return (await qa.run(question, as_of=as_of, options=options)).answer

    async def stream_fn(question, *, as_of=None, options=None):
        async for event in qa.run_stream(question, as_of=as_of, options=options):
            yield ("answer", event[1].answer) if event[0] == "result" else event

    return answer_fn, stream_fn


def all_responses(app, question=QUESTION) -> list[str]:
    with TestClient(app, raise_server_exceptions=False) as client:
        return [client.post(path, json={"question": question}).text for path in ("/query", "/query/stream", "/compare")]


class FailingGraph(Graph):
    def __init__(self, where):
        super().__init__()
        self.where = where

    async def check_answerable(self, question, depth=3, as_of=None):
        if self.where == "check_answerable":
            raise StoreError(LEAK)
        return await super().check_answerable(question, depth, as_of)

    async def retrieve(self, question, **kw):
        if self.where == "retrieval":
            raise StoreError(LEAK)
        return await super().retrieve(question, **kw)


@pytest.mark.parametrize("where", ["check_answerable", "retrieval"])
def test_graph_errors_in_each_path_never_leak(where):
    qa = TrialGraphQA(FailingGraph(where), StreamingLLM())
    answer_fn, stream_fn = qa_fns(qa)
    for text in all_responses(make_app(answer_fn, stream_fn=stream_fn)):
        assert_clean(text)


def test_aggregate_facts_load_failure_never_leaks(monkeypatch):
    async def fails(graph):
        raise StoreError(LEAK)

    real_sleep = asyncio.sleep
    monkeypatch.setattr(ba, "load_facts", fails)
    monkeypatch.setattr(graph_rag.asyncio, "sleep", lambda s: real_sleep(0))
    qa = TrialGraphQA(Graph(), StreamingLLM(), aggregate_routing=True)
    answer_fn, stream_fn = qa_fns(qa)
    texts = all_responses(make_app(answer_fn, stream_fn=stream_fn), AGG_QUESTION)
    for text in texts:
        assert_clean(text)
    assert "Counting from the graph is unavailable" in texts[0]  # the labelled fallback, no cause text


def test_warm_up_failure_never_leaks(monkeypatch):
    qa = TrialGraphQA(FailingGraph("check_answerable"), StreamingLLM())

    async def trial_ids():
        raise StoreError(LEAK)

    monkeypatch.setattr(qa, "trial_ids", trial_ids)
    asyncio.run(qa.warm())  # logged, not raised
    answer_fn, stream_fn = qa_fns(qa)
    for text in all_responses(make_app(answer_fn, stream_fn=stream_fn)):
        assert_clean(text)


def test_error_text_inside_a_200_answer_is_scrubbed():
    """The QA case: the error text arrives inside fields of a successful answer."""

    async def echoing(question, **kw):
        return GraphAnswer(answer=f"The graph said {LEAK} [1].\nANSWER: none", abstained=True, abstain_reason=LEAK,
                           citations=[Citation(n=1, nct_id="NCT00000001", section="x", text=f"see {LEAK}")],
                           routing_note=LEAK, computed={"note": "host trialgraph-hydradb:7687", "rows": []})

    hybrid = ready_hybrid()

    async def hybrid_echo(question, options):
        return {"answer": f"ANSWER: x {LEAK}", "final_answer": "x", "abstained": False, "citations": [],
                "trials_covered": [], "retrieved_tokens": 1, "latency_ms": 1, "cost_usd": 0.0}

    hybrid.answer = hybrid_echo
    for text in all_responses(make_app(echoing, hybrid=hybrid)):
        assert_clean(text)


def test_scrub_keeps_ordinary_text_and_links():
    assert scrub(LEAK) == GRAPH_DOWN
    keep = "Week 48: see https://clinicaltrials.gov/study/NCT01435018 for BV+ART vs. PTX+ART (ratio 1:2)."
    assert scrub(keep) == keep
    assert scrub("connect to trialgraph-hydradb:7687 now") == "connect to [server address] now"
    assert scrub("file /tmp/qa7/nokey.env missing") == "file [server path] missing"


def _stream_text(app, question=QUESTION) -> tuple[str, str]:
    """(raw SSE body, the concatenated text deltas as the UI's live text shows them)."""
    import json as _json

    with TestClient(app) as client:
        body = client.post("/query/stream", json={"question": question}).text
    deltas = [_json.loads(b.split("data: ", 1)[1])["delta"] for b in body.split("\n\n")
              if b.startswith("event: text")]
    return body, "".join(deltas)


@pytest.mark.parametrize("leak", ["the node trialgraph-hydradb:7687 is slow", "see neo4j://trialgraph-hydradb:7687 x",
                                  "file /Users/x/trial-graph/.env here", LEAK])
def test_a_leak_split_across_stream_chunks_is_scrubbed(leak):
    """Review on #59: provider chunks are a few tokens each, so no single delta matches; the live text is joined."""
    reply = f"Trial one uses Drug X [1]. Note: {leak}.\nANSWER: DRUG"

    async def chunked(question, *, as_of=None, options=None):
        yield ("stage", "answer", "start")
        for i in range(0, len(reply), 3):  # 3-character chunks
            yield ("text", reply[i:i + 3])
        yield ("answer", GraphAnswer(answer=reply))

    async def answer_fn(question, **kw):
        return GraphAnswer(answer=reply)

    body, live = _stream_text(make_app(answer_fn, stream_fn=chunked))
    assert_clean(body)
    assert_clean(live)
    assert live.startswith("Trial one uses Drug X [1].")  # ordinary text still streams


def test_stream_scrubber_releases_whole_words_only():
    from trialgraph.public_errors import StreamScrubber

    s = StreamScrubber()
    out = "".join(s.feed(c) for c in ["Hello ", "world ", "trialgraph", "-hydr", "adb", ":76", "87", " done"])
    out += s.flush()
    assert out == "Hello world [server address] done"
