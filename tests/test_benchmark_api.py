"""Benchmark views and grading, on a small eval_results.json fixture."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from trialgraph import benchmark_api
from trialgraph.api import create_app
from trialgraph.compare import HybridBaseline, RequestGuard
from trialgraph.config import Settings
from trialgraph.models import Citation, GraphAnswer

Q1 = "Which intervention types appear in both A trials and B trials?"
Q2 = "Which outcome designation is most common in Drug trials?"


def _rec(qid, question, system, correct, predicted, trials, gold="Drug, Other", **kw):
    return {"id": qid, "question": question, "question_type": "Subset Reasoning", "qa_template": "subset_intersect",
            "gold": gold, "system": system, "reply": f"reasoning\nANSWER: {predicted}", "predicted": predicted,
            "correct": correct, "abstained": False, "trials_in_context": trials, "retrieved_tokens": 1600,
            "latency_ms": 7000.0, "cost_usd": 0.011, **kw}


def _summary(n, correct, trials):
    return {"n": n, "correct": correct, "accuracy": correct / n, "abstained": 0, "mean_trials_in_context": trials,
            "avg_retrieved_tokens": 1600.0, "cost_per_question_usd": 0.01, "latency_p50_ms": 7000.0,
            "latency_p95_ms": 9000.0, "citation_grounding_rate": 1.0,
            "by_question_type": {"Subset Reasoning": {"n": n, "correct": correct, "accuracy": correct / n,
                                                      "mean_trials_in_context": trials, "abstained": 0}}}


def _write_results(reports: Path) -> Path:
    data = {
        "meta": {"questions": 2, "corpus_trials": 13, "llm_model": "anthropic/claude-sonnet-4-6",
                 "llm_temperature": 0.0, "generated_at": "2026-12-13T13:17:47+00:00", "hybrid_target_tokens": 1649,
                 "corpus_context_tokens": 25987},
        "summary": {"trialgraph": {**_summary(2, 1, 13.0), "latency_p50_ms": 14000.0},
                    "hybrid": _summary(2, 1, 7.2), "dense": _summary(2, 0, 5.6)},
        "records": [
            _rec("q1", Q1, "trialgraph", True, "DRUG, OTHER", 13),
            _rec("q1", Q1, "hybrid", False, "OTHER", 5),
            _rec("q1", Q1, "dense", False, "", 4),
            _rec("q2", Q2, "trialgraph", False, "PRIMARY", 13, gold="Secondary"),
            _rec("q2", Q2, "hybrid", True, "SECONDARY", 6, gold="Secondary"),
            _rec("q2", Q2, "dense", False, "", 4, gold="Secondary"),
        ],
    }
    path = reports / "eval_results.json"
    path.write_text(json.dumps(data))
    return path


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    reports = tmp_path / "reports"
    reports.mkdir()
    path = _write_results(reports)
    calls = []

    async def fake_answer(question, *, as_of=None, options=None):
        calls.append(question)
        return GraphAnswer(
            answer="NCT01279954 uses a drug [1].\nANSWER: DRUG, OTHER",
            citations=[Citation(n=1, nct_id="NCT01279954", section="Interventions", text="Intervention: Abatacept")],
        )

    graded = []

    def fake_grade(item, reply):
        graded.append((item, reply))
        return NS(correct=reply.endswith("DRUG, OTHER"))

    item = NS(id="q1", answer="Drug, Other")
    monkeypatch.setattr(benchmark_api, "_qa_items", lambda: ({" ".join(Q1.split()).lower(): item}, "ready"))
    import trialgraph.grader
    monkeypatch.setattr(trialgraph.grader, "grade_deterministic", fake_grade)
    idle_hybrid = HybridBaseline(lambda: (None, 0), lambda: None)
    app = create_app(settings=Settings(data_dir=tmp_path, reports_dir=reports), graphs=NS(),
                     answer_fn=fake_answer, options_lookup=lambda q: None, hybrid=idle_hybrid,
                     guard=RequestGuard(0, 0))
    with TestClient(app) as client:
        yield NS(client=client, path=path, calls=calls, graded=graded, app=app)


def test_summary_reads_results_at_request_time(app_env):
    s = app_env.client.get("/benchmark/summary").json()
    assert [x["key"] for x in s["systems"]] == ["trialgraph", "hybrid", "dense"]
    assert s["systems"][0]["accuracy"] == 0.5
    assert s["llm_model"] == "claude-sonnet-4-6"
    assert s["latency_ratio_vs_hybrid"] == 2.0
    assert [loss["id"] for loss in s["losses"]] == ["q2"]
    assert s["losses"][0]["right"] == ["Hybrid RAG, token-matched"]
    # A rewritten file is picked up without a restart.
    data = json.loads(app_env.path.read_text())
    data["summary"]["trialgraph"]["correct"] = 2
    data["summary"]["trialgraph"]["accuracy"] = 1.0
    app_env.path.write_text(json.dumps(data))
    os.utime(app_env.path, (app_env.path.stat().st_atime, app_env.path.stat().st_mtime + 5))
    assert app_env.client.get("/benchmark/summary").json()["systems"][0]["accuracy"] == 1.0


def test_summary_missing_file_is_404_with_direction(app_env):
    app_env.path.unlink()
    r = app_env.client.get("/benchmark/summary")
    assert r.status_code == 404
    assert "not been produced" in r.json()["detail"]


def test_question_view(app_env):
    q = app_env.client.get("/benchmark/questions/q1").json()
    assert q["question"] == Q1 and q["gold"] == "Drug, Other"
    assert q["systems"]["hybrid"]["predicted"] == "OTHER"
    assert app_env.client.get("/benchmark/questions/nope").status_code == 404


def test_grade_benchmark_question_with_eval_rules(app_env):
    r = app_env.client.post("/benchmark/grade", json={
        "question": "  which intervention types appear in both A trials and B trials?",
        "replies": {"graph": "reasoning\nANSWER: DRUG, OTHER", "hybrid": "reasoning\nANSWER: OTHER", "empty": ""}})
    body = r.json()
    assert r.status_code == 200
    assert (body["question_id"], body["gold"]) == ("q1", "Drug, Other")
    assert body["correct"] == {"graph": True, "hybrid": False, "empty": False}
    assert [reply for _, reply in app_env.graded] == ["reasoning\nANSWER: DRUG, OTHER", "reasoning\nANSWER: OTHER"]


def test_grade_free_question_is_ungraded(app_env):
    body = app_env.client.post("/benchmark/grade", json={"question": "Which trials use a device?",
                                                         "replies": {"graph": "ANSWER: x"}}).json()
    assert body == {"question_id": None, "gold": None, "correct": {"graph": None}, "status": "ready"}
    assert app_env.graded == []


def test_eval_results_file_route(app_env):
    assert app_env.client.get("/reports/eval_results.json").json()["meta"]["questions"] == 2


def test_grade_dataset_unavailable_is_ungraded_and_not_retried(tmp_path, monkeypatch):
    """A failed dataset read degrades to ungraded replies, once; later requests do not retry the download."""
    import trialgraph.data_loader

    attempts = []

    def offline(split, settings=None):
        attempts.append(split)
        raise OSError("no network and no HF cache")

    monkeypatch.setattr(trialgraph.data_loader, "load_qa", offline)
    benchmark_api._qa_items.cache_clear()
    try:
        app = create_app(settings=Settings(data_dir=tmp_path, reports_dir=tmp_path), graphs=NS(),
                         answer_fn=None, options_lookup=lambda q: None,
                         hybrid=HybridBaseline(lambda: (None, 0), lambda: None), guard=RequestGuard(0, 0))
        with TestClient(app) as client:
            for _ in range(3):
                r = client.post("/benchmark/grade", json={"question": Q1, "replies": {"graph": "ANSWER: x"}})
                assert r.status_code == 200
                assert r.json() == {"question_id": None, "gold": None, "correct": {"graph": None},
                                    "status": "unavailable"}
        assert attempts == ["tier_a"]
    finally:
        benchmark_api._qa_items.cache_clear()


def test_summary_labels_the_live_v2_system_and_its_view_of_v1_losses():
    """D16: the pages must not contradict the live app; the summary carries the v2 figures and, per published loss,
    whether v2 gets it right."""
    from pathlib import Path

    from trialgraph.benchmark_api import EvalResults, summary_view

    reports = Path(__file__).resolve().parents[1] / "reports"
    s = summary_view(EvalResults(reports / "eval_results.json"))
    live = s["live"]
    assert (live["test"]["correct"], live["test"]["n"]) == (166, 173) and live["full"]["correct"] == 334
    assert live["routed"] == 163 and "correct_by_id" not in live
    assert all("live_correct" in loss for loss in s["losses"])
    by_id = {loss["id"]: loss["live_correct"] for loss in s["losses"]}
    assert by_id.get("fc6f7c80b45826f5") is True


def test_question_list_for_the_picker():
    from pathlib import Path

    from trialgraph.benchmark_api import EvalResults, questions_view, summary_view

    reports = Path(__file__).resolve().parents[1] / "reports"
    results = EvalResults(reports / "eval_results.json")
    qs = questions_view(results)
    assert len(qs) == 347 and len({q["id"] for q in qs}) == 347
    assert all(set(q) == {"id", "question", "question_type"} and q["question"] for q in qs)
    assert 0.99 < summary_view(results)["live"]["citation_grounding_rate"] <= 1


def test_live_grounding_counts_match_the_published_rate():
    from pathlib import Path

    from trialgraph.benchmark_api import EvalResults, summary_view

    live = summary_view(EvalResults(Path(__file__).resolve().parents[1] / "reports" / "eval_results.json"))["live"]
    assert (live["grounded_ok"], live["grounded_checked"]) == (181, 182)
    assert abs(live["grounded_ok"] / live["grounded_checked"] - live["citation_grounding_rate"]) < 1e-9
