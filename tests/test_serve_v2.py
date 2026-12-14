"""The served app runs TrialGraph v2: W3.4 aggregate routing for current-time questions in /query, /query/stream
and /compare, with the computed rows in the payload; as_of questions skip routing. Hand-built facts, no graph."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from test_compare import FakeEval, ready_hybrid
from test_streaming import Graph, StreamingLLM

from trialgraph import benchmark_aggregate as ba
from trialgraph import graph_rag
from trialgraph.api import BenchmarkOptions, create_app
from trialgraph.compare import RequestGuard
from trialgraph.config import Settings
from trialgraph.graph_rag import TrialGraphQA

QUESTION = ("Which outcome designation (priority level) is most frequently used in trials using Drug "
            "interventions?")
ROOT = Path(__file__).resolve().parents[1]


def _facts() -> ba.Facts:
    f = ba.Facts()
    f.interventions = {"A": {"Drug"}, "B": {"Drug"}, "C": {"Device"}}
    f.designations = {"A": Counter(Primary=1, Secondary=3), "B": Counter(Primary=1, Secondary=1),
                      "C": Counter(Primary=5)}
    return f


@pytest.fixture
def routed_qa(monkeypatch):
    async def load_facts(graph):
        return _facts()

    monkeypatch.setattr(ba, "load_facts", load_facts)
    return TrialGraphQA(Graph(), StreamingLLM(), aggregate_routing=True)


def test_run_routes_and_reports_what_was_computed(routed_qa):
    run = asyncio.run(routed_qa.run(QUESTION))
    computed = run.answer.computed
    assert run.verdict.startswith("aggregate:") and computed["answer"] == "Secondary"
    assert computed["template_ids"] and [r["value"] for r in computed["rows"]] == [4, 2]  # Secondary 4, Primary 2
    assert "Secondary" in computed["rows"][0]["label"]
    assert {m for r in computed["rows"] for m in r["members"]} == {"A", "B"}  # Drug trials only
    assert run.answer.citations == []  # counts, not protocol citations
    assert run.answer.trials_in_context == ["A", "B"]


def test_as_of_skips_routing(routed_qa):
    from datetime import datetime

    run = asyncio.run(routed_qa.run(QUESTION, as_of=datetime(2020, 1, 1)))
    assert run.answer.computed is None and not run.verdict.startswith("aggregate:")


def test_unrouted_questions_have_no_computed_block(routed_qa):
    run = asyncio.run(routed_qa.run("What is the official title of NCT01279954?"))
    assert run.answer.computed is None


def test_run_stream_routes_like_run(routed_qa):
    async def collect():
        return [e async for e in routed_qa.run_stream(QUESTION)]

    events = asyncio.run(collect())
    assert ("stage", "aggregate", "start") in events and any(e[0] == "text" for e in events)
    result = events[-1][1]
    assert events[-1][0] == "result" and result.answer.computed["answer"] == "Secondary"


def test_serve_defaults_are_v2_with_routing(monkeypatch):
    monkeypatch.delenv("TRIALGRAPH_SERVE_NAMESPACE", raising=False)
    monkeypatch.delenv("TRIALGRAPH_AGGREGATE_ROUTING", raising=False)
    assert graph_rag.serve_settings().namespace == "trialgraph_eval_v2" and graph_rag.serve_aggregate_routing()
    monkeypatch.setenv("TRIALGRAPH_AGGREGATE_ROUTING", "0")
    assert not graph_rag.serve_aggregate_routing()


def _app(routed_qa):
    async def answer_fn(question, *, as_of=None, options=None):
        return (await routed_qa.run(question, as_of=as_of, options=options)).answer

    opts = BenchmarkOptions.from_items([{"question": QUESTION, "id": "fc6f7c80b45826f5", "gold": "Secondary",
                                         "options": ["PRIMARY", "SECONDARY", "OTHER"]}])
    return create_app(settings=Settings(), graphs=NS(eval=FakeEval(), review=None), answer_fn=answer_fn,
                      options_lookup=opts, hybrid=ready_hybrid(), guard=RequestGuard(0, 0))


def test_query_and_compare_carry_the_computed_rows(routed_qa):
    with TestClient(_app(routed_qa)) as client:
        q = client.post("/query", json={"question": QUESTION}).json()
        c = client.post("/compare", json={"question": QUESTION}).json()
        old = client.post("/query", json={"question": QUESTION, "as_of": "2020-01-01"}).json()
    assert q["computed"]["answer"] == "Secondary" and q["citations"] == []
    assert c["graph"]["computed"] == q["computed"] and c["graph_trials_covered"] == ["A", "B"]
    assert old["computed"] is None


INTERNAL = re.compile(r"Baseline [AB]\b|\btier_a\b|trialgraph_eval|\bW\d(\.\d)?\b|selfgraph\b|\bPPR\b|"
                      r"graph_rag\b|_v2\b|neo4j://|bolt://|\bmake [a-z]|LLM_API_KEY|TRIALGRAPH_[A-Z]|\.env\b")


def _user_strings_in_js(text: str) -> list[str]:
    """String and template literals in the web app, minus lines that only compare API values."""
    out = []
    for line in text.splitlines():
        if re.search(r"===|!==|\.get\(|fetch\(|options_source|backend|querySelector|getElementById", line):
            continue
        out += re.findall(r'"([^"]*)"|`([^`]*)`', line)
    return [a or b for a, b in out]


def test_no_internal_names_in_user_facing_text():
    html = (ROOT / "web/index.html").read_text()
    visible = re.sub(r"<[^>]+>|https?://\S+", " ", html)
    hits = [m.group(0) for m in INTERNAL.finditer(visible)]
    for f in ("app.js", "strip.js", "graph.js"):
        hits += [s for s in _user_strings_in_js((ROOT / "web" / f).read_text()) if INTERNAL.search(s)]
    # API error details a user can see.
    for f in ("compare.py", "draft_api.py", "api.py", "benchmark_api.py", "public_errors.py"):
        src = (ROOT / "src/trialgraph" / f).read_text()
        for detail in re.findall(r"HTTPException\(\s*\d+,\s*(f?\"[^\n]*)", src):
            if INTERNAL.search(detail):
                hits.append(f"{f}: {detail}")
    from trialgraph.compare import INDEX_WARMING
    assert not INTERNAL.search(INDEX_WARMING)
    assert hits == [], hits


def test_compare_503_is_machine_readable(routed_qa):
    import threading

    from trialgraph.compare import HybridBaseline

    gate = threading.Event()
    hybrid = HybridBaseline(lambda: (gate.wait(10), 1649), lambda: None)
    app = create_app(settings=Settings(), graphs=NS(eval=FakeEval(), review=None),
                     answer_fn=lambda *a, **k: None, hybrid=hybrid, guard=RequestGuard(0, 0))
    with TestClient(app) as client:
        r = client.post("/compare", json={"question": QUESTION})
        gate.set()
    assert r.status_code == 503 and r.headers["X-Compare-Index"] == "warming" and r.headers["Retry-After"]
    assert json.loads(r.text)["detail"].startswith("The comparison index")


def test_a_slow_aggregate_load_is_retried_once(monkeypatch):
    from selfgraph.errors import StoreError

    calls = []

    async def load_facts(graph):
        calls.append(1)
        if len(calls) == 1:
            raise StoreError("cypher_metadata_hydration exceeded query timeout")
        return _facts()

    monkeypatch.setattr(ba, "load_facts", load_facts)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(graph_rag.asyncio, "sleep", lambda s: real_sleep(0))
    run = asyncio.run(TrialGraphQA(Graph(), StreamingLLM(), aggregate_routing=True).run(QUESTION))
    assert len(calls) == 2 and run.answer.computed["answer"] == "Secondary"
