"""Streaming answers: TrialGraphQA.run_stream and POST /query/stream (server-sent events)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace as NS

from fastapi.testclient import TestClient

from trialgraph.api import create_app
from trialgraph.compare import HybridBaseline, RequestGuard
from trialgraph.config import Settings
from trialgraph.graph_rag import TrialGraphQA
from trialgraph.llm import LLMReply
from trialgraph.models import Citation, GraphAnswer

REPLY = "Trial One uses Drug X [1].\nANSWER: DRUG"


class Graph:
    def __init__(self, verdict="partial"):
        self.verdict = verdict
        self.entities = NS(list=self._list)
        self.relations = NS(evidence=self._evidence)

    async def _list(self, type=None, limit=1000, cursor=None):
        return NS(items=[NS(id="trial:nct1")], next_cursor=None)

    async def _evidence(self, rid, limit=1):
        return NS(items=[])

    async def check_answerable(self, question, depth=3, as_of=None):
        await asyncio.sleep(0.01)
        return NS(verdict=self.verdict, missing=["x"], terms=[])

    async def retrieve(self, question, **kw):
        text = "[section: NCT00000001: Trial One > Interventions]\n- Intervention: Drug X (type: Drug)"
        return NS(evidence=[NS(kind="passage", id="p1", text=text)])

    async def neighbors(self, trial_id, **kw):
        return NS(relations=[], neighbors=[], start=None)


class StreamingLLM:
    model = "fake"

    def __init__(self):
        self.calls = 0

    async def complete(self, system, user, *, cache_prefix=0):
        self.calls += 1
        return LLMReply(text=REPLY, input_tokens=10, output_tokens=5, cost_usd=0.001, latency_ms=1.0)

    async def stream(self, system, user):
        self.calls += 1
        for part in ("Trial One uses ", "Drug X [1].", "\nANSWER: DRUG"):
            yield part
        yield LLMReply(text=REPLY, input_tokens=10, output_tokens=5, cost_usd=0.001, latency_ms=1.0)


def collect(agen):
    async def go():
        return [e async for e in agen]

    return asyncio.run(go())


def test_run_stream_orders_stages_text_and_result_like_run():
    events = collect(TrialGraphQA(Graph(), StreamingLLM()).run_stream("Which intervention types?"))
    stages = [(e[1], e[2]) for e in events if e[0] == "stage"]
    assert stages[:2] == [("gate", "start"), ("passages", "start")]  # started together
    assert stages.index(("gate", "done")) < stages.index(("facts", "start"))
    assert stages[-2:] == [("answer", "start"), ("answer", "done")]
    assert "".join(e[1] for e in events if e[0] == "text") == REPLY
    assert events[-1][0] == "result"
    streamed = events[-1][1]
    ran = asyncio.run(TrialGraphQA(Graph(), StreamingLLM()).run("Which intervention types?"))
    assert streamed.context == ran.context and streamed.raw_reply == ran.raw_reply
    assert [c.model_dump() for c in streamed.answer.citations] == [c.model_dump() for c in ran.answer.citations]


def test_run_stream_abstention_skips_the_model():
    llm = StreamingLLM()
    events = collect(TrialGraphQA(Graph(verdict="not_answerable"), llm).run_stream("Capital of France?"))
    assert events[-1][0] == "result" and events[-1][1].answer.abstained
    assert not any(e[0] == "text" for e in events)
    assert llm.calls == 0


def _app(stream_fn=None, answer_fn=None):
    async def default_answer(question, *, as_of=None, options=None):
        return GraphAnswer(answer=REPLY, citations=[Citation(n=1, nct_id="NCT00000001", section="Interventions",
                                                             text="Intervention: Drug X (type: Drug)")],
                           cost_usd=0.001)

    return create_app(settings=Settings(), graphs=NS(), answer_fn=answer_fn or default_answer,
                      options_lookup=lambda q: None, hybrid=HybridBaseline(lambda: (None, 0), lambda: None),
                      guard=RequestGuard(0, 0), answer_stream_fn=stream_fn)


def parse_sse(text):
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_query_stream_sends_stages_text_and_the_query_payload():
    async def stream(question, *, as_of=None, options=None):
        yield ("stage", "gate", "start")
        yield ("stage", "gate", "done")
        yield ("text", "Trial One uses Drug X [1].")
        yield ("text", "\nANSWER: DRUG")
        yield ("answer", GraphAnswer(answer=REPLY, cost_usd=0.001))

    with TestClient(_app(stream_fn=stream)) as client:
        r = client.post("/query/stream", json={"question": "Which intervention types?"})
        assert r.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(r.text)
        plain = client.post("/query", json={"question": "Which intervention types?"}).json()
    # Text is released a whole word at a time (the leak scrubber holds back a word still being written), so the
    # number of text events can differ from the model's chunks; their order and joined text cannot.
    kinds = [e for e, _ in events]
    assert kinds[:2] == ["stage", "stage"] and kinds[-1] == "done" and set(kinds[2:-1]) == {"text"}
    assert events[0][1] == {"name": "gate", "status": "start"}
    assert "".join(d["delta"] for e, d in events if e == "text") == REPLY
    done = events[-1][1]
    assert done["final_answer"] == "DRUG" and done["reasoning"] == "Trial One uses Drug X [1]."
    assert set(done) == set(plain)  # same payload shape as /query


def test_query_stream_adapts_a_non_streaming_answerer():
    with TestClient(_app()) as client:
        events = parse_sse(client.post("/query/stream", json={"question": "q"}).text)
    kinds = [e for e, _ in events]
    assert kinds[0] == "stage" and kinds[-1] == "done" and kinds.count("stage") == 2 and "text" in kinds
    assert "".join(d["delta"] for e, d in events if e == "text") == REPLY
    assert events[-1][1]["citations"][0]["nct_id"] == "NCT00000001"


def test_query_stream_reports_failures_as_an_error_event():
    async def broken(question, *, as_of=None, options=None):
        yield ("stage", "gate", "start")
        raise OSError("could not connect to neo4j://127.0.0.1:7687")

    with TestClient(_app(stream_fn=broken)) as client:
        events = parse_sse(client.post("/query/stream", json={"question": "q"}).text)
        assert client.post("/query/stream", json={"question": "  "}).status_code == 422
    # A plain cause, never the Bolt URI.
    assert events[-1][0] == "error" and events[-1][1]["kind"] == "graph"
    assert "not responding" in events[-1][1]["detail"] and "neo4j://" not in events[-1][1]["detail"]
