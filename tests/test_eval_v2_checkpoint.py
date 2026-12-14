"""scripts/eval_v2.py: a resume retries failed questions instead of counting them wrong for good."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location("eval_v2", Path(__file__).parents[1] / "scripts" / "eval_v2.py")
eval_v2 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eval_v2)


def test_failed_questions_are_not_resumed(tmp_path):
    ck = tmp_path / "ck.jsonl"
    ck.write_text("\n".join(json.dumps(r) for r in [
        {"id": "a", "correct": True}, {"id": "b", "correct": False},
        {"id": "c", "correct": False, "error": "RateLimitError: 429"}]) + "\n")
    assert sorted(eval_v2.load_checkpoint(ck)) == ["a", "b"]
    assert eval_v2.load_checkpoint(tmp_path / "missing.jsonl") == {}


def test_results_carry_full_and_test_summaries(tmp_path):
    (tmp_path / "split").mkdir()
    (tmp_path / "split" / "test.json").write_text(json.dumps({"ids": ["b"]}))
    recs = [{"id": i, "system": "trialgraph_v2", "question_type": "t", "correct": ok, "abstained": False,
             "retrieved_tokens": 10, "latency_ms": 5.0, "cost_usd": 0.01, "grounded": False,
             "route": "aggregate:count", "judged_by_llm": False} for i, ok in (("a", True), ("b", False))]
    out = tmp_path / "res.json"
    eval_v2.write_results(out, {}, recs)
    data = json.loads(out.read_text())
    assert data["summary"]["trialgraph_v2"]["n"] == 2 and data["summary"]["trialgraph_v2_test"]["n"] == 1
    assert data["meta"]["errors"] == 0 and data["meta"]["routed_to_templates"] == 2
    # Routed answers cite template rows, so grounding doesn't apply to them and they leave the rate out.
    assert all(r["grounded"] is None for r in data["records"])
    assert data["summary"]["trialgraph_v2"]["citation_grounding_rate"] is None
