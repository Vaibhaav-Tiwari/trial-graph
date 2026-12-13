import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("fill_article", ROOT / "scripts/fill_article.py")
fill_article = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fill_article)


def fake_results() -> dict:
    """A synthetic eval_results.json with every key the mapping reads. Values are test data only."""
    by_type = {t: 0.5 for t in fill_article.QUESTION_TYPES.values()}
    system = {
        "accuracy": 0.5,
        "accuracy_by_type": by_type,
        "avg_retrieved_tokens": 1000,
        "citation_grounding_rate": 0.25,
        "cost_per_question_usd": 0.001,
        "latency_ms": {"p50": 1200.0, "p95": 3400.0},
        "abstentions": 3,
    }
    return {
        "split": "tier_a",
        "n_questions": 347,
        "n_by_type": {t: 1 for t in fill_article.QUESTION_TYPES.values()},
        "llm_model": "fake-model",
        "token_budget": 2000,
        "indexing_cost_usd": {"trialgraph": 0.0, "vector": 0.01},
        "systems": {k: dict(system) for k in fill_article.SYSTEMS.values()},
        "example_trace": {
            "question": "q",
            "gold": "g",
            "baseline_b": {"answer": "b"},
            "trialgraph": {"answer": "t", "path_text": "Trial -> X"},
        },
    }


def test_fills_and_formats():
    out = fill_article.fill("{{acc_tg}} {{cost_b}} {{p95_a}} {{n_questions}} {{acc_tg_cross}}", fake_results())
    assert out == "50.0% $0.0010 3,400 ms 347 50.0%"


def test_unknown_placeholder_fails():
    with pytest.raises(ValueError, match="no_such: no mapping"):
        fill_article.fill("{{no_such}}", fake_results())


def test_missing_key_fails_and_names_path():
    results = fake_results()
    del results["systems"]["trialgraph"]["accuracy"]
    with pytest.raises(ValueError, match="systems.trialgraph.accuracy"):
        fill_article.fill("{{acc_tg}}", results)


def test_null_value_fails():
    results = fake_results()
    results["systems"]["baseline_b"]["latency_ms"]["p50"] = None
    with pytest.raises(ValueError, match="p50_b"):
        fill_article.fill("{{p50_b}}", results)


def test_article_template_fills_completely(tmp_path):
    results = tmp_path / "eval_results.json"
    results.write_text(json.dumps(fake_results()))
    out = tmp_path / "x_article.md"
    rc = fill_article.main(["--results", str(results), "--out", str(out)])
    assert rc == 0
    assert "{{" not in out.read_text()


def test_missing_results_file_exits_nonzero(tmp_path):
    assert fill_article.main(["--results", str(tmp_path / "nope.json"), "--out", str(tmp_path / "o.md")]) == 2
