"""Baseline B must match TrialGraph's average retrieved token budget within 5% (plan section 6.4)."""

from __future__ import annotations

import hashlib
import json
import statistics
from pathlib import Path

import pytest

from trialgraph.ingest import build_document
from trialgraph.llm import count_tokens
from trialgraph.vector_rag import BM25, VectorIndex, chunk_document, rrf

FIXTURES = Path(__file__).parent / "fixtures"
SNAPSHOTS = Path(__file__).resolve().parents[1] / "data" / "ctgov" / "snapshots"

QUESTIONS = [
    "Which intervention types appear in both Other Pre Specified and Primary outcome designation trials?",
    "Compare the adult eligibility status of the uveitis trial and the renal stone trial",
    "What percentage of trials using Drug interventions have outcome designation SECONDARY?",
    "Which trial from trials using Drug interventions started earliest?",
    "How many trials have both Device interventions and Secondary outcome designation?",
    "What intervention types were tested in trials that started between 2010 and 2015?",
]


def _fake_embed(texts):
    """Deterministic bag-of-hashed-words vectors; enough to rank without a model download."""
    out = []
    for t in texts:
        v = [0.0] * 64
        for w in t.lower().split():
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 64] += 1.0
        out.append(v)
    return out


@pytest.fixture(scope="module")
def index() -> VectorIndex:
    paths = sorted(SNAPSHOTS.glob("NCT*.json")) or sorted(FIXTURES.glob("NCT*.json"))
    docs = {p.stem: build_document(json.loads(p.read_text())).markdown for p in paths}
    return VectorIndex.from_documents(docs, _fake_embed, _fake_embed)


@pytest.mark.parametrize("target", [600, 1200, 1500, 2400])
def test_hybrid_mean_tokens_within_five_percent_of_target(index, target):
    tokens = [index.retrieve_hybrid(q, target).tokens for q in QUESTIONS]
    assert abs(statistics.fmean(tokens) / target - 1) <= 0.05, tokens


def test_reported_tokens_equal_count_of_context(index):
    r = index.retrieve_hybrid(QUESTIONS[0], 1200)
    assert r.tokens == count_tokens(r.context)
    d = index.retrieve_dense(QUESTIONS[0])
    assert d.tokens == count_tokens(d.context) and len(d.items) == 10


def test_hybrid_context_is_verbatim_document_text(index):
    docs = {c.nct_id for c in index.chunks}
    r = index.retrieve_hybrid(QUESTIONS[1], 1500)
    for cit in r.items.values():
        assert cit.nct_id in docs
        source = "\n".join(c.text for c in index.chunks if c.nct_id == cit.nct_id and c.section == cit.section)
        assert all(line in source for line in cit.text.splitlines())


def test_chunks_keep_sections_and_respect_size():
    study = json.loads((FIXTURES / "NCT01279954.json").read_text())
    chunks = chunk_document("NCT01279954", build_document(study).markdown, max_tokens=120)
    assert {"Identification", "Interventions", "Eligibility"} <= {c.section for c in chunks}
    assert all(c.tokens <= 120 or "\n" not in c.text for c in chunks)


def test_rrf_and_bm25():
    assert rrf([[0, 1], [1, 2]]) == [1, 0, 2]  # in both rankings beats first in one
    scores = BM25(["drug trial", "device study", "drug drug"]).scores("drug")
    assert scores[1] == 0 and scores[2] > scores[0] > 0


def test_eval_results_token_parity_if_present():
    """When reports/eval_results.json exists, its Baseline B mean must be within 5% of TrialGraph's."""
    path = Path(__file__).resolve().parents[1] / "reports" / "eval_results.json"
    if not path.exists():
        pytest.skip("reports/eval_results.json not generated yet (needs make eval)")
    summary = json.loads(path.read_text())["summary"]
    tg, hy = summary["trialgraph"]["avg_retrieved_tokens"], summary["hybrid"]["avg_retrieved_tokens"]
    gated = [r for r in json.loads(path.read_text())["records"]
             if r["system"] == "trialgraph" and r["retrieved_tokens"] == 0]
    # TrialGraph's mean over questions that reached generation; gate abstentions retrieve nothing.
    n = summary["trialgraph"]["n"]
    tg_generated = tg * n / (n - len(gated)) if n > len(gated) else tg
    assert abs(hy / tg_generated - 1) <= 0.05


def test_summary_renders_when_a_model_is_not_priced(tmp_path):
    """write_markdown must not fail when litellm cannot price the model (cost_per_question_usd is None)."""
    from trialgraph.eval_runner import summarize, write_markdown

    def rec(system, qt):
        return {"id": f"{system}-{qt}", "system": system, "question_type": qt, "qa_template": "t", "gold": "x",
                "correct": system == "trialgraph", "abstained": False, "grounded": True, "retrieved_tokens": 10,
                "latency_ms": 5.0, "cost_usd": None, "judged_by_llm": False, "predicted": "x", "reply": "",
                "trials_in_context": 1, "fact_table_tokens": 50, "fact_table_trials": 1}

    records = [rec(s, qt) for s in ("dense", "hybrid", "trialgraph", "longctx") for qt in ("A", "B")]
    summary = summarize(records)
    assert summary["longctx"]["cost_per_question_usd"] is None
    meta = {"generated_at": "now", "split": "tier_a", "questions": 2, "llm_model": "m", "llm_temperature": 0.0,
            "concurrency": 1, "corpus_trials": 1, "hybrid_target_tokens": 10}
    out = tmp_path / "summary.md"
    write_markdown(out, meta, summary, records)
    text = out.read_text()
    assert "not priced" in text and "| n/a |" in text
