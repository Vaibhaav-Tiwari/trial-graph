"""API tests against in-memory fake graphs; the live HydraDB check is marked integration."""

from __future__ import annotations

import json
import socket
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from trialgraph.api import Graphs, _parse_as_of, create_app, redline
from trialgraph.config import Settings
from trialgraph.models import Citation, GraphAnswer, PathEdge


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def _entity(eid: str, etype: str, name: str, **props):
    return NS(id=eid, type=etype, name=name, aliases=[], properties=props)


def _rel(rid, src, rtype, dst, start, end=None):
    return NS(id=rid, from_entity=src, type=rtype, to_entity=dst, event_time=_dt(start), is_current=end is None,
              certified_at=None, certified_by=None, _end=end)


class ReadOnly(Exception):
    pass


class FakeResource:
    def __init__(self, graph, kind):
        self.g, self.kind = graph, kind

    async def list(self, **kw):
        if self.kind == "entities":
            items = [e for e in self.g.entities.values() if kw.get("type") in (None, e.type)]
        else:
            items = [r for r in self.g.relations.values()
                     if all(kw.get(k) in (None, getattr(r, k)) for k in ("from_entity", "type", "to_entity"))]
        return NS(items=items[: kw.get("limit", 50)])

    async def get(self, ident):
        store = self.g.entities if self.kind == "entities" else self.g.relations
        return store.get(ident)

    async def evidence(self, rid, limit=50):
        return NS(items=[NS(source_id="ctgov:NCT00000001", quote=f"quote for {rid}")])

    def _write(self):
        if self.g.read_only:
            raise ReadOnly(f"write to read-only namespace {self.g.ns}")
        self.g.writes += 1

    async def create(self, *args, **kw):
        self._write()
        if self.kind == "entities":
            name, etype = args
            self.g.entities[kw["id"]] = _entity(kw["id"], etype, name)
            return self.g.entities[kw["id"]]
        src, rtype, dst = args
        rel = NS(id=kw["id"], from_entity=src, type=rtype, to_entity=dst, certified_at=None, certified_by=None,
                 evidence=kw["evidence"], properties=kw["properties"])
        self.g.relations[kw["id"]] = rel
        return rel

    async def certify(self, rid, *, by):
        self._write()
        rel = self.g.relations[rid]
        rel.certified_by, rel.certified_at = by, datetime(2026, 12, 13, tzinfo=UTC)
        return rel


class FakeGraph:
    def __init__(self, ns, read_only=False):
        self.ns, self.read_only, self.writes = ns, read_only, 0
        self.entities: dict = {}
        self.relations: dict = {}
        self.entities_api = FakeResource(self, "entities")
        self.relations_api = FakeResource(self, "relations")

    async def neighbors(self, eid, *, depth=1, direction="both", limit=100, as_of=None):
        at = as_of or datetime.now(UTC)
        rels = [r for r in self.relations.values() if r.from_entity == eid and r.event_time <= at
                and (r._end is None or _dt(r._end) > at)]
        return NS(relations=rels, neighbors=[NS(entity=self.entities[r.to_entity]) for r in rels])

    async def find_path(self, src, dst, *, max_depth=4, as_of=None):
        for r in self.relations.values():
            if r.from_entity == src and r.to_entity == dst:
                return NS(found=True, start=self.entities[src], steps=[NS(relation=r, entity=self.entities[dst])])
        return NS(found=False, start=None, steps=[])


class Handles:
    """Stands in for api.Graphs: `.eval` and `.review` with SelfGraph-like resources."""

    def __init__(self, eval_graph, review_graph):
        self.eval = _wrap(eval_graph)
        self.review = _wrap(review_graph)


def _wrap(g):
    return NS(raw=g, entities=g.entities_api, relations=g.relations_api, neighbors=g.neighbors,
              find_path=g.find_path)


def _seed(g: FakeGraph):
    g.entities["trial:nct00000001"] = _entity("trial:nct00000001", "Trial", "NCT00000001", brief_title="Demo")
    for eid, name in [
        ("eligibilitycriterion:nct00000001-inc-aaa", "30 0/7-36 6/7 weeks gestational age (GA) at birth;"),
        ("eligibilitycriterion:nct00000001-inc-bbb", "28 0/7-36 6/7 weeks gestational age (GA) at birth;"),
        ("eligibilitycriterion:nct00000001-exc-ccc", "major congenital anomaly"),
        ("outcomemeasure:nct00000001-res-ddd", "Bone Density"),
    ]:
        g.entities[eid] = _entity(eid, eid.split(":")[0].title(), name)
    t = "trial:nct00000001"
    g.relations["relation:1"] = _rel("relation:1", t, "REQUIRES_CRITERION",
                                     "eligibilitycriterion:nct00000001-inc-aaa", "2012-05-17", end="2014-01-01")
    g.relations["relation:2"] = _rel("relation:2", t, "REQUIRES_CRITERION",
                                     "eligibilitycriterion:nct00000001-inc-bbb", "2014-01-01")
    g.relations["relation:3"] = _rel("relation:3", t, "REQUIRES_CRITERION",
                                     "eligibilitycriterion:nct00000001-exc-ccc", "2012-05-17", end="2015-01-01")
    g.relations["relation:4"] = _rel("relation:4", t, "HAS_OUTCOME", "outcomemeasure:nct00000001-res-ddd",
                                     "2016-01-01")


@pytest.fixture
def env(tmp_path: Path):
    hist = tmp_path / "data" / "ctgov" / "history" / "NCT00000001"
    hist.mkdir(parents=True)
    (hist / "changes.json").write_text(json.dumps({"changes": [{"date": "2012-05-17"}, {"date": "2014-01-01"}]}))
    reports = tmp_path / "reports"
    settings = Settings(data_dir=tmp_path / "data", reports_dir=reports)
    eval_g, review_g = FakeGraph("trialgraph_eval", read_only=True), FakeGraph("trialgraph_review")
    _seed(eval_g)
    calls = []

    async def fake_answer(question, *, as_of=None, options=None):
        calls.append((question, as_of, options))
        return GraphAnswer(
            answer="NCT00000001 uses a drug [1].\nANSWER: DRUG [1]",
            abstained=False,
            citations=[Citation(n=1, nct_id="NCT00000001", section="Interventions", text="Intervention: X")],
            path=[PathEdge(src_id="trial:nct00000001", src_type="Trial", src_label="NCT00000001",
                           rel_type="HAS_OUTCOME", dst_id="outcomemeasure:nct00000001-res-ddd",
                           dst_type="OutcomeMeasure", dst_label="Bone Density")],
            retrieved_tokens=120, latency_ms=5.0, cost_usd=0.001,
        )

    known = {"which types?": ["DRUG", "OTHER"]}
    app = create_app(settings=settings, graphs=Handles(eval_g, review_g), answer_fn=fake_answer,
                     options_lookup=lambda q: known.get(" ".join(q.split()).lower()))
    with TestClient(app) as client:
        yield NS(client=client, eval=eval_g, review=review_g, calls=calls, reports=reports)


def test_parse_as_of_bare_date_is_end_of_day_utc():
    assert _parse_as_of("2014-01-01") == datetime(2014, 1, 1, 23, 59, 59, tzinfo=UTC)
    assert _parse_as_of(None) is None


def test_redline_pairs_edits_by_kind_and_similarity():
    before = [
        {"relation_id": "r1", "rel_type": "REQUIRES_CRITERION", "dst_id": "e:nct00000001-inc-a",
         "text": "30 0/7-36 6/7 weeks gestational age (GA) at birth;"},
        {"relation_id": "r3", "rel_type": "REQUIRES_CRITERION", "dst_id": "e:nct00000001-exc-c",
         "text": "baseline 25(OH) D level < 15 ng/ml."},
    ]
    after = [
        {"relation_id": "r2", "rel_type": "REQUIRES_CRITERION", "dst_id": "e:nct00000001-inc-b",
         "text": "28 0/7-36 6/7 weeks gestational age (GA) at birth;"},
        # Similar text but an inclusion clause: must not pair with the exclusion clause r3.
        {"relation_id": "r4", "rel_type": "REQUIRES_CRITERION", "dst_id": "e:nct00000001-inc-d",
         "text": "baseline 25(OH) D level < 10 ng/ml."},
    ]
    out = redline(before, after)
    assert [(r["before"]["relation_id"], r["after"]["relation_id"]) for r in out["revised"]] == [("r1", "r2")]
    assert [r["relation_id"] for r in out["added"]] == ["r4"]
    assert [r["relation_id"] for r in out["retired"]] == ["r3"]


def test_health_reports_backend_and_namespaces(env):
    body = env.client.get("/health").json()
    assert body["hydradb"] is True
    assert body["namespace"] == "trialgraph_eval"
    assert body["review_namespace"] == "trialgraph_review"
    assert body["answer_backend"] == "injected"


def test_trials_marks_amendment_history(env):
    [t] = env.client.get("/trials").json()
    assert t["nct_id"] == "NCT00000001"
    assert t["has_history"] is True
    assert t["version_dates"] == ["2012-05-17", "2014-01-01"]


def test_query_passes_question_and_as_of(env):
    r = env.client.post("/query", json={"question": "Which types?", "as_of": "2014-01-01"})
    assert r.status_code == 200
    body = r.json()
    assert body["citations"][0]["nct_id"] == "NCT00000001"
    assert body["path"][0]["rel_type"] == "HAS_OUTCOME"
    assert env.calls == [("Which types?", datetime(2014, 1, 1, 23, 59, 59, tzinfo=UTC), ["DRUG", "OTHER"])]
    assert body["options"] == ["DRUG", "OTHER"]
    assert body["options_source"] == "benchmark:tier_a"
    assert body["final_answer"] == "DRUG [1]"
    assert body["reasoning"] == "NCT00000001 uses a drug [1]."
    assert body["answer"].endswith("ANSWER: DRUG [1]")  # the full reply is still returned
    assert env.client.post("/query", json={"question": "  "}).status_code == 422
    assert env.client.post("/query", json={"question": "x", "as_of": "not-a-date"}).status_code == 422


def test_diff_is_dated_redline_from_two_as_of_reads(env):
    d = env.client.get("/diff", params={"nct_id": "nct00000001", "since": "2013-01-01", "until": "2016-06-01"}).json()
    assert d["counts"] == {"before": 2, "after": 2}
    assert [r["after"]["relation_id"] for r in d["revised"]] == ["relation:2"]
    assert [r["relation_id"] for r in d["added"]] == ["relation:4"]
    assert d["added"][0]["kind"] == "results"
    assert [r["relation_id"] for r in d["retired"]] == ["relation:3"]
    bad = env.client.get("/diff", params={"nct_id": "NCT00000001", "since": "2016-01-01", "until": "2013-01-01"})
    assert bad.status_code == 422
    for params in ({"since": "", "until": "2016-01-01"}, {"since": "2013-01-01", "until": ""}):
        assert env.client.get("/diff", params={"nct_id": "NCT00000001", **params}).status_code == 422


def test_snapshot_as_of(env):
    s = env.client.get("/trials/NCT00000001/snapshot", params={"as_of": "2013-01-01"}).json()
    assert sorted(r["relation_id"] for r in s["relations"]) == ["relation:1", "relation:3"]


def test_path_returns_typed_edges_with_relation_ids(env):
    p = env.client.get("/path", params={"src": "trial:nct00000001",
                                        "dst": "outcomemeasure:nct00000001-res-ddd"}).json()
    assert p["found"] is True
    assert p["edges"][0]["relation_id"] == "relation:4"
    assert p["edges"][0]["src_type"] == "Trial"
    assert env.client.get("/path", params={"src": "trial:nct00000001", "dst": "nope"}).json()["found"] is False


def test_certify_writes_only_to_review_namespace(env):
    r = env.client.post("/certify", json={"relation_id": "relation:4", "by": "dr.monitor"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["namespace"] == "trialgraph_review"
    assert body["certified_by"] == "dr.monitor"
    assert env.eval.writes == 0
    copy = env.review.relations["relation:4"]
    assert copy.from_entity == "trial:nct00000001"
    assert copy.evidence == [{"source_id": "ctgov:NCT00000001", "quote": "quote for relation:4"}]
    assert copy.properties == {"copied_from_namespace": "trialgraph_eval"}
    assert set(env.review.entities) == {"trial:nct00000001", "outcomemeasure:nct00000001-res-ddd"}
    # Certifying again reuses the copy instead of creating it twice.
    writes = env.review.writes
    env.client.post("/certify", json={"relation_id": "relation:4", "by": "dr.monitor"})
    assert env.review.writes == writes + 1
    status = env.client.get("/certifications", params={"ids": "relation:4,relation:2"}).json()
    assert list(status["certified"]) == ["relation:4"]
    edge = "trial:nct00000001|HAS_OUTCOME|outcomemeasure:nct00000001-res-ddd"
    by_edge = env.client.get("/certifications", params={"edges": edge}).json()["certified"]
    assert by_edge[edge]["relation_id"] == "relation:4"
    assert env.client.get("/certifications", params={"edges": "bad"}).status_code == 422


def test_certify_by_edge_triple(env):
    r = env.client.post("/certify", json={"src_id": "trial:nct00000001", "rel_type": "HAS_OUTCOME",
                                          "dst_id": "outcomemeasure:nct00000001-res-ddd"})
    assert r.json()["relation_id"] == "relation:4"
    assert env.client.post("/certify", json={"src_id": "trial:nct00000001"}).status_code == 422
    missing = env.client.post("/certify", json={"src_id": "a", "rel_type": "B", "dst_id": "c"})
    assert missing.status_code == 404


def test_reports_endpoints(env):
    assert env.client.get("/reports/eval_summary.md").status_code == 404
    assert env.client.get("/reports/charts").json() == []
    charts = env.reports / "charts"
    charts.mkdir(parents=True)
    (env.reports / "eval_summary.md").write_text("| a | b |\n|---|---|\n| 1 | 2 |\n")
    (charts / "accuracy_by_type.png").write_bytes(b"\x89PNG\r\n")
    (env.reports / "secret.txt").write_text("no")
    assert env.client.get("/reports/eval_summary.md").text.startswith("| a | b |")
    assert env.client.get("/reports/charts").json() == ["accuracy_by_type.png"]
    assert env.client.get("/reports/charts/accuracy_by_type.png").status_code == 200
    assert env.client.get("/reports/charts/..%2Fsecret.txt").status_code == 404


def test_review_namespace_must_differ_from_eval():
    graphs = Graphs(Settings(namespace="trialgraph_eval"), "trialgraph_eval")
    with pytest.raises(RuntimeError):
        _ = graphs.review


def _hydradb_up() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", 7687)) == 0


@pytest.mark.integration
@pytest.mark.skipif(not _hydradb_up(), reason="HydraDB not running on 127.0.0.1:7687")
def test_live_redline_nct01601847_gestational_age_amendment():
    with TestClient(create_app()) as client:
        d = client.get("/diff", params={"nct_id": "NCT01601847", "since": "2012-06-01",
                                        "until": "2018-12-31"}).json()
        pairs = [(r["before"]["text"], r["after"]["text"]) for r in d["revised"]]
        assert ("30 0/7-36 6/7 weeks gestational age (GA) at birth;",
                "28 0/7-36 6/7 weeks gestational age (GA) at birth;") in pairs
        assert client.get("/health").json()["answer_backend"] == "graph_rag"


def test_certify_unknown_relation_is_404(env):
    assert env.client.post("/certify", json={"relation_id": "relation:missing"}).status_code == 404
    assert env.review.writes == 0


def test_certifications_ignores_malformed_ids():
    from selfgraph.errors import ValidationError

    from trialgraph.api import _get_or_none

    class Raises:
        async def get(self, ident):
            raise ValidationError(f"relation id must start with 'relation:', got {ident!r}")

    import asyncio

    assert asyncio.run(_get_or_none(Raises(), "x")) is None


def test_query_free_question_gets_no_options_and_explicit_options_win(env):
    free = env.client.post("/query", json={"question": "Something not in the benchmark"}).json()
    explicit = env.client.post("/query", json={"question": "Which types?", "options": ["YES", "NO"]}).json()
    assert [c[2] for c in env.calls] == [None, ["YES", "NO"]]
    assert (free["options"], free["options_source"]) == (None, None)
    assert explicit["options_source"] == "request"


def test_benchmark_options_match_tier_a_question_text(monkeypatch):
    from trialgraph import api, data_loader

    item = NS(question="Which  intervention types\nappear?", possible_answers=["DRUG", "OTHER"])
    monkeypatch.setattr(data_loader, "load_qa", lambda split, settings=None: [item])
    opts = api.BenchmarkOptions.from_settings(Settings())
    opts.start()
    assert opts.ready.wait(5)
    assert opts.get("which intervention types appear?") == (["DRUG", "OTHER"], "ready")
    assert opts.get("a question of my own") == (None, "ready")


def test_benchmark_options_unavailable_dataset_passes_none(monkeypatch):
    from trialgraph import api, data_loader

    def fail(split, settings=None):
        raise OSError("offline")

    monkeypatch.setattr(data_loader, "load_qa", fail)
    opts = api.BenchmarkOptions.from_settings(Settings())
    opts.start()
    assert opts.ready.wait(5)
    assert opts.get("anything") == (None, "unavailable")


def test_slow_options_load_never_blocks_health_or_query(tmp_path):
    """While the dataset read hangs, /health and /query answer at once; /query runs without options."""
    import threading
    import time

    from trialgraph.api import BenchmarkOptions

    release = threading.Event()

    def slow_load():
        release.wait(30)  # stands in for a stalled hf_hub_download
        return {"which types?": ["DRUG", "OTHER"]}

    calls = []

    async def fake_answer(question, *, as_of=None, options=None):
        calls.append(options)
        return GraphAnswer(answer="ANSWER: x", abstained=False)

    opts = BenchmarkOptions(slow_load)
    app = create_app(settings=Settings(data_dir=tmp_path, reports_dir=tmp_path), graphs=Handles(
        FakeGraph("trialgraph_eval", read_only=True), FakeGraph("trialgraph_review")),
        answer_fn=fake_answer, options_lookup=opts)
    try:
        with TestClient(app) as client:
            t0 = time.perf_counter()
            assert client.get("/health").status_code == 200
            body = client.post("/query", json={"question": "Which types?"}).json()
            assert time.perf_counter() - t0 < 2
            assert (body["options"], body["options_status"]) == (None, "loading")
            release.set()
            assert opts.ready.wait(5)
            body = client.post("/query", json={"question": "Which types?"}).json()
            assert (body["options"], body["options_status"]) == (["DRUG", "OTHER"], "ready")
            assert body["options_source"] == "benchmark:tier_a"
        assert calls == [None, ["DRUG", "OTHER"]]
    finally:
        release.set()


def test_split_answer_final_and_reasoning():
    from trialgraph.api import split_answer

    assert split_answer("step one [1]\n**ANSWER:** Drug, Other") == ("Drug, Other", "step one [1]")
    assert split_answer("step\nANSWER:\nYes\ntrailing") == ("Yes", "step\ntrailing")
    assert split_answer("step\n**ANSWER:**\nDrug") == ("Drug", "step")
    assert split_answer("no marker here") == ("", "no marker here")
    assert split_answer("") == ("", "")


def test_annotate_path_groups_by_trial_and_marks_cited_edges():
    from trialgraph.api import annotate_path

    def edge(src, st, rel, dst, dt):
        return {"src_id": src, "src_type": st, "src_label": src.split(":")[1].upper() if st == "Trial" else src,
                "rel_type": rel, "dst_id": dst, "dst_type": dt, "dst_label": dst}

    path = [
        edge("trial:nct00000001", "Trial", "HAS_OUTCOME", "outcomemeasure:nct00000001-res-a", "OutcomeMeasure"),
        edge("outcomemeasure:nct00000001-res-a", "OutcomeMeasure", "HAS_DESIGNATION", "outcomedesignation:primary",
             "OutcomeDesignation"),
        edge("trial:nct00000001", "Trial", "USES_INTERVENTION", "intervention:x", "Intervention"),
        edge("intervention:x", "Intervention", "HAS_INTERVENTION_TYPE", "interventiontype:drug", "InterventionType"),
        edge("trial:nct00000002", "Trial", "USES_INTERVENTION", "intervention:y", "Intervention"),
    ]
    citations = [
        {"n": 1, "nct_id": "NCT00000001", "section": "Outcome Measures (posted results)", "text": "a"},
        {"n": 2, "nct_id": "NCT00000002", "section": "Interventions", "text": "y"},
        {"n": 3, "nct_id": "NCT00000001", "section": "Interventions", "text": "x"},
    ]
    meta = annotate_path(path, citations, "outcomes [1] and y [2]")  # [3] retrieved but not cited
    assert [m["trial"] for m in meta] == ["NCT00000001"] * 4 + ["NCT00000002"]
    assert [m["cited_by"] for m in meta] == [[1], [1], [], [], [2]]
    assert meta[1]["section"] == "Outcome Measures"


def test_web_keeps_clause_line_breaks_and_renders_final_answer_and_path_groups():
    web = Path(__file__).resolve().parents[1] / "web"
    css, js = (web / "style.css").read_text(), (web / "app.js").read_text()
    clause = css[css.index(".clause {"):]
    assert "white-space: pre-wrap" in clause[: clause.index("}")]
    for needle in ("r.final_answer", "Show reasoning", "trial-group", "toggle-all", "r.path_meta",
                   'r.options_source !== "benchmark:tier_a"', "Answer options supplied from the 13-trial benchmark set",
                   'r.options_status === "loading"'):
        assert needle in js
