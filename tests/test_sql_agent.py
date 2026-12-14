"""Text-to-SQL agent and eval_runner merge mode, with fake LLMs (no API calls)."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path

import pytest

from trialgraph import eval_runner, sql_agent
from trialgraph.config import Settings
from trialgraph.data_loader import QAItem
from trialgraph.llm import LLMReply
from trialgraph.models import Citation
from trialgraph.sql_agent import SQLAgent, build_database, run_query, schema_prompt, study_rows

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def db(tmp_path_factory) -> Path:
    data = tmp_path_factory.mktemp("data")
    snaps = data / "ctgov" / "snapshots"
    snaps.mkdir(parents=True)
    for f in FIXTURES.glob("NCT*.json"):
        (snaps / f.name).write_text(f.read_text())
    return build_database(Settings(data_dir=data), data / "trials.sqlite")


def test_rows_keep_outcome_source_and_age_flags():
    rows = study_rows(json.loads((FIXTURES / "NCT01279954.json").read_text()))
    assert {r[4] for r in rows["outcomes"]} <= {"results", "registered"}
    assert rows["studies"][0][0] == "NCT01279954"
    assert all(v in (0, 1) for v in rows["eligibilities"][0][5:])


def test_schema_lists_enum_values_but_not_data(db):
    text = schema_prompt(db)
    assert "source TEXT  values: registered, results" in text or "values: results" in text
    assert re.search(r"official_title TEXT\n", text), "titles are data, not vocabulary"


def test_queries_are_read_only_and_time_limited(db):
    assert run_query(db, "SELECT COUNT(*) FROM studies").rows == [(2,)]
    for bad in ("DELETE FROM studies", "SELECT 1; DROP TABLE studies", "PRAGMA writable_schema = 1"):
        assert run_query(db, bad).error
    assert run_query(db, "SELECT 1 FROM studies").error is None
    slow = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c"
    assert run_query(db, slow, timeout_s=0.2).error == "query exceeded the time limit"
    assert run_query(db, "SELECT nct_id FROM studies").rows  # still readable afterwards


class ScriptLLM:
    """Replies from a script: SQL turns first, then the answer."""

    model = "fake"
    temperature = 0.0

    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    async def complete(self, system, user, *, cache_prefix=0):
        self.calls.append((system, user))
        return LLMReply(self.replies.pop(0), 50, 10, 0.001, 1.0)


def test_agent_runs_sql_then_answers_from_numbered_rows(db):
    llm = ScriptLLM([
        "```sql\nSELECT nct_id, intervention_type FROM interventions ORDER BY nct_id\n```",
        "DONE",
        "Drug [1].\nANSWER: Drug",
    ])
    run = asyncio.run(SQLAgent(db, llm).answer("Which intervention types?", ["DRUG", "OTHER"]))
    assert run.sql_steps == 1 and run.llm_calls == 3 and not run.final_error
    assert run.items[1].nct_id.startswith("NCT") and run.items[1].section == "SQL result row"
    assert [c.n for c in run.citations] == [1] and run.cost_usd == pytest.approx(0.003)
    answer_prompt = llm.calls[-1][1]
    assert "[1] nct_id=" in answer_prompt and "Answer options: DRUG, OTHER" in answer_prompt


def test_agent_retries_after_an_error_and_stops_at_the_step_limit(db):
    llm = ScriptLLM(["```sql\nSELECT nope FROM studies\n```"] * 4 + ["INSUFFICIENT EVIDENCE"])
    run = asyncio.run(SQLAgent(db, llm).answer("q?"))
    assert run.sql_steps == 4 and run.final_error and run.result_rows is None
    assert "ERROR:" in llm.calls[1][1] and run.abstained
    assert "No SQL query returned a result." in llm.calls[-1][1]


def test_no_dataset_answers_or_sql_reach_the_agent():
    """The agent module never reads the QA dataset or its SQL columns."""
    src = Path(sql_agent.__file__).read_text()
    code = src.split('"""', 2)[2]  # skip the module docstring, which names what it must not read
    for forbidden in ("sql_query", "sql_response", "load_qa", "possible_answers", ".answer)", "gold"):
        assert forbidden not in code, forbidden


# merge mode

def _rec(system: str, qid: str, correct: bool) -> dict:
    return {"id": qid, "question": f"q {qid}", "question_type": "Subset Reasoning", "qa_template": "t",
            "gold": "Drug", "system": system, "reply": "ANSWER: Drug", "predicted": "Drug", "correct": correct,
            "kind": "single", "abstained": False, "grounded": True, "retrieved_tokens": 10, "latency_ms": 5.0,
            "cost_usd": 0.01, "judged_by_llm": False, "trials_in_context": 3}


@pytest.fixture()
def reports(tmp_path) -> tuple[Settings, Path, dict]:
    settings = Settings(data_dir=tmp_path / "data", reports_dir=tmp_path / "reports")
    settings.reports_dir.mkdir()
    old = [_rec(s, q, s == "trialgraph") for s in ("dense", "hybrid", "trialgraph", "longctx") for q in ("a", "b")]
    summary = eval_runner.summarize(old)
    data = {"meta": {"generated_at": "then", "split": "tier_a", "questions": 2, "llm_model": "m",
                     "llm_temperature": 0.0, "concurrency": 4, "corpus_trials": 13, "hybrid_target_tokens": 10},
            "summary": summary, "records": old}
    path = settings.reports_dir / "eval_results.json"
    path.write_text(json.dumps(data, indent=2, default=str) + "\n")
    return settings, path, data


def _items() -> list[QAItem]:
    return [QAItem(id=q, question=f"q {q}", answer="Drug", question_type="Subset Reasoning", qa_template="t",
                   corpus_size=13, possible_answers=["DRUG", "OTHER"], sql_query="", sql_response=[], evidence_size=1)
            for q in ("a", "b")]


def _fake_sql_runner(answers: dict[str, str]):
    async def runner(settings, llm):
        async def fn(item):
            text = answers[item.id]
            items = {1: Citation(n=1, nct_id="NCT00000001", section="SQL result row", text="intervention_type=DRUG")}
            return {"reply": text, "cited": [1], "items": items, "abstained": False, "tokens": 40,
                    "latency_ms": 7.0, "cost_usd": 0.004, "input_tokens": 300, "output_tokens": 20, "grounded": None,
                    "extra": {"sql_steps": 1, "llm_calls": 3, "sql_final_error": False, "final_sql": "SELECT 1",
                              "sql_queries": [], "sql_rows": 1, "schema_tokens": 405, "cited_rows_valid": True}}

        return fn, {"database": "fake.sqlite"}

    return runner


def test_merge_adds_sql_and_keeps_existing_systems_byte_identical(reports, monkeypatch):
    settings, path, before = reports
    monkeypatch.setitem(eval_runner.MERGE_RUNNERS, "sql",
                        _fake_sql_runner({"a": "[1]\nANSWER: Drug", "b": "[1]\nANSWER: Other"}))
    args = argparse.Namespace(systems="sql", concurrency=2)
    asyncio.run(eval_runner.run_merge(args, settings, ScriptLLM([]), _items(), {}))
    after = json.loads(path.read_text())

    old_after = [r for r in after["records"] if r["system"] != "sql"]
    assert [json.dumps(r, sort_keys=False) for r in old_after] == [json.dumps(r) for r in before["records"]]
    for s in ("dense", "hybrid", "trialgraph", "longctx"):
        assert after["summary"][s] == before["summary"][s]
    sql = after["summary"]["sql"]
    assert (sql["n"], sql["correct"], sql["citation_grounding_rate"]) == (2, 1, None)
    assert sql["mean_sql_steps"] == 1 and sql["cited_rows_valid_rate"] == 1.0 and sql["mean_llm_calls"] == 3
    meta = after["meta"]["merged_systems"]["sql"]
    assert meta["database"] == "fake.sqlite" and meta["questions"] == 2 and meta["llm_model"] == "fake"
    assert after["meta"]["generated_at"] == "then"  # the original run's meta is untouched
    md = (settings.reports_dir / "eval_summary.md").read_text()
    assert "Text-to-SQL agent" in md and "| n/a |" in md
    assert (settings.reports_dir / "charts" / "accuracy_by_type.png").is_file()


def test_re_merge_replaces_the_systems_rows(reports, monkeypatch):
    settings, path, _ = reports
    args = argparse.Namespace(systems="sql", concurrency=1)
    for answer in ("Other", "Drug"):
        monkeypatch.setitem(eval_runner.MERGE_RUNNERS, "sql",
                            _fake_sql_runner({"a": f"ANSWER: {answer}", "b": f"ANSWER: {answer}"}))
        asyncio.run(eval_runner.run_merge(args, settings, ScriptLLM([]), _items(), {}))
    after = json.loads(path.read_text())
    sql = [r for r in after["records"] if r["system"] == "sql"]
    assert len(sql) == 2 and all(r["correct"] for r in sql)


def test_merge_refuses_published_systems(reports):
    settings, _, _ = reports
    with pytest.raises(SystemExit, match="--merge runs only"):
        asyncio.run(eval_runner.run_merge(argparse.Namespace(systems="trialgraph", concurrency=1), settings,
                                          ScriptLLM([]), _items(), {}))


def test_stratified_sample_is_proportional_and_reproducible():
    items = [QAItem(id=f"{t}{i}", question="q", answer="a", question_type=t, qa_template="t", corpus_size=13,
                    possible_answers=None, sql_query="", sql_response=[], evidence_size=1)
             for t, n in (("Cross-Comparison", 181), ("Evidence Synthesis", 96), ("Multi-Hop Reasoning", 16),
                          ("Subset Reasoning", 54)) for i in range(n)]
    a = eval_runner.stratified_sample(items, 100, seed=13)
    assert len(a) == 100 and a == eval_runner.stratified_sample(items, 100, seed=13)
    from collections import Counter
    counts = Counter(i.question_type for i in a)
    assert counts == {"Cross-Comparison": 52, "Evidence Synthesis": 28, "Multi-Hop Reasoning": 5, "Subset Reasoning": 15}
    assert a != eval_runner.stratified_sample(items, 100, seed=14)


def test_answer_sees_every_successful_query_numbered_across_results(db):
    llm = ScriptLLM([
        "```sql\nSELECT nct_id, start_date FROM studies ORDER BY nct_id LIMIT 1\n```",
        "```sql\nSELECT nope FROM studies\n```",
        "```sql\nSELECT nct_id, intervention_type FROM interventions ORDER BY nct_id\n```",
        "DONE",
        "ANSWER: Drug [1][2]",
    ])
    run = asyncio.run(SQLAgent(db, llm).answer("q?"))
    prompt = llm.calls[-1][1]
    assert prompt.index("start_date=") < prompt.index("intervention_type=")  # oldest first
    assert "nope" not in prompt  # failed queries are not context
    assert sorted(run.items) == list(range(1, len(run.items) + 1)) and len(run.items) >= 2
    assert run.items[1].text.startswith("nct_id=") and "start_date=" in run.items[1].text
    assert run.context_note == {"results_used": 2, "results_dropped": 0, "rows_dropped": 0}
    assert run.result_rows == len(run.items) and run.final_error is False


def test_token_cap_keeps_the_most_recent_results():
    from trialgraph.sql_agent import QueryResult, result_context

    old = QueryResult("SELECT old", ["nct_id", "x"], [("NCT00000001", "a" * 400)] * 20)
    new = QueryResult("SELECT new", ["nct_id", "y"], [("NCT00000002", "b")])
    ctx, items, note = result_context([old, new], token_cap=300)
    assert "SELECT new" in ctx and "SELECT old" not in ctx
    assert note["results_dropped"] == 1 and "older results" in ctx
    assert [c.nct_id for c in items.values()] == ["NCT00000002"]
    _, items2, note2 = result_context([old], token_cap=300)  # one large result: rows trimmed, not dropped
    assert note2["rows_dropped"] > 0 and 0 < len(items2) < 20


def test_merge_stops_at_max_cost_and_writes_nothing(reports, monkeypatch):
    settings, path, _ = reports
    before = path.read_text()
    monkeypatch.setitem(eval_runner.MERGE_RUNNERS, "sql", _fake_sql_runner({"a": "ANSWER: Drug", "b": "ANSWER: Drug"}))
    args = argparse.Namespace(systems="sql", concurrency=1, max_cost=0.003)  # each question costs 0.004
    with pytest.raises(SystemExit, match="max-cost"):
        asyncio.run(eval_runner.run_merge(args, settings, ScriptLLM([]), _items(), {}))
    assert path.read_text() == before
