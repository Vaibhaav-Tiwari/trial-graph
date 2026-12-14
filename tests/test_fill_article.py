import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("fill_article", ROOT / "scripts/fill_article.py")
fill_article = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fill_article)

RESULTS_PATH = ROOT / "reports/eval_results.json"
needs_results = pytest.mark.skipif(not RESULTS_PATH.exists(), reason="reports/eval_results.json not present")


@pytest.fixture(scope="module")
def results():
    return json.loads(RESULTS_PATH.read_text())


@needs_results
def test_template_fills_completely(results):
    out = fill_article.fill((ROOT / "docs/x_article.template.md").read_text(), results)
    assert "{{" not in out
    assert "89.6%" in out and "82.1%" in out
    assert "<!--" not in out and "TEMPLATE" not in out
    assert out.startswith("# ")


@needs_results
def test_committed_article_matches_a_fresh_fill(results):
    fresh = fill_article.fill((ROOT / "docs/x_article.template.md").read_text(), results)
    assert (ROOT / "docs/x_article.md").read_text() == fresh, "run python scripts/fill_article.py"


@needs_results
def test_committed_article_and_readme_numbers_trace_to_results(results):
    article = (ROOT / "docs/x_article.md").read_text()
    readme = fill_article.readme_results((ROOT / "README.md").read_text())
    assert fill_article.check_numbers(article, results, "article") == []
    assert fill_article.check_numbers(readme, results, "README") == []


@needs_results
def test_benchmark_doc_results_trace_to_results_and_are_checked(results):
    doc = (ROOT / "docs/benchmark.md").read_text()
    full = fill_article.benchmark_results(doc)
    assert "| TrialGraph | 89.6%" in full  # the full table that moved out of the README is in the checked section
    assert fill_article.check_numbers(full, results, "docs/benchmark.md") == []
    stale = full.replace("34.9%", "34.7%")
    assert any("34.7%" in b for b in fill_article.check_numbers(stale, results, "docs/benchmark.md"))


@needs_results
def test_number_check_rejects_an_invented_number(results):
    bad = fill_article.check_numbers("TrialGraph scored 93.4% and cost $0.00999.", results, "t")
    assert len(bad) == 2 and "93.4%" in bad[0]


@needs_results
def test_number_check_rejects_raw_value_with_percent_and_suffixed_label_number(results):
    assert fill_article.check_numbers("1649%", results, "t")
    assert fill_article.check_numbers("10%", results, "t")
    assert fill_article.check_numbers("dense top-10 chunks", results, "t") == []


@needs_results
def test_claims_hold_and_fail_when_data_changes(results):
    assert fill_article.check_claims(results) == []
    changed = copy.deepcopy(results)
    changed["summary"]["longctx"]["by_question_type"]["Cross-Comparison"]["accuracy"] = 0.99
    assert any("one category" in m for m in fill_article.check_claims(changed))


@needs_results
def test_number_check_ignores_ids_code_and_citations(results):
    text = "Trial NCT01435018 [6][5], id `653d8a1dc9af87b2`, see [paper](https://arxiv.org/abs/2502.11371)."
    assert fill_article.check_numbers(text, results, "t") == []


@needs_results
def test_derived_values_match_eval_summary(results):
    d = fill_article.derived(results)
    assert d["baseline_right_tg_wrong"] == 6
    assert (d["posted_abstain_a"], d["posted_abstain_b"]) == (168, 133)
    assert round(d["fact_table_tokens"]) == 1226
    assert d["trace_answer_b"] == "OTHER" and d["trace_answer_tg"] == "DRUG, OTHER"


@needs_results
def test_missing_key_fails_and_names_path(results):
    broken = copy.deepcopy(results)
    del broken["summary"]["trialgraph"]["accuracy"]
    with pytest.raises(ValueError, match="summary.trialgraph.accuracy"):
        fill_article.fill("{{acc_tg}}", broken)


@needs_results
def test_missing_system_gives_a_listed_error(results):
    broken = copy.deepcopy(results)
    del broken["summary"]["longctx"]
    with pytest.raises(ValueError, match="missing"):
        fill_article.fill("{{acc_tg}}", broken)


def test_unknown_placeholder_fails():
    with pytest.raises(ValueError, match="no_such: no mapping"):
        fill_article.fill("{{no_such}}", {"summary": {}, "records": []} | {"summary": _min_summary()})


def _min_summary():
    s = {"latency_p50_ms": 1.0, "avg_retrieved_tokens": 1.0}
    return {k: dict(s) for k in ("trialgraph", "hybrid", "longctx", "dense")}


@needs_results
def test_fill_warns_on_stale_claims_and_readme_while_check_fails(results, tmp_path, capsys):
    rerun = copy.deepcopy(results)
    rerun["summary"]["dense"]["latency_p50_ms"] = 4321.0
    rerun["summary"]["longctx"]["by_question_type"]["Cross-Comparison"]["accuracy"] = 0.99
    path = tmp_path / "eval_results.json"
    path.write_text(json.dumps(rerun))
    out = tmp_path / "x_article.md"
    args = ["--results", str(path), "--out", str(out)]
    assert fill_article.main(args) == 0
    err = capsys.readouterr().err
    assert "warning:" in err and "Edit them by hand" in err
    assert "one category" in err and "5140 ms" in err
    assert "4321 ms" in out.read_text()
    assert fill_article.main([*args, "--check"]) == 1


def test_missing_results_file_exits_nonzero(tmp_path):
    assert fill_article.main(["--results", str(tmp_path / "nope.json")]) == 2


def test_stale_v2_compare_snapshot_fails_the_check(results):
    v2 = fill_article.load_v2()
    assert fill_article.stale_v2_compare(results, v2) == []
    changed = json.loads(json.dumps(results))
    test_ids = set(json.loads((fill_article.ROOT / "reports/split/test.json").read_text())["ids"])
    rec = next(r for r in changed["records"] if r["system"] == "sql" and r["id"] in test_ids and r["correct"])
    rec["correct"] = False  # as if a fresh make eval moved the SQL agent off the snapshot's 161/173
    msgs = fill_article.stale_v2_compare(changed, v2)
    assert any("sql test is stale" in m for m in msgs) and any("sql full is stale" in m for m in msgs)
    assert any("eval_v2_compare" in m for m in fill_article.check_claims(changed))


def test_mutated_v2_compare_snapshot_fails_the_check(results, monkeypatch):
    v2 = fill_article.load_v2()
    bad = json.loads(json.dumps(v2))
    bad["compare"]["accuracy"]["sql"]["test"]["correct"] = 160  # snapshot no longer matches the records
    monkeypatch.setattr(fill_article, "load_v2", lambda: bad)
    assert any("sql test is stale" in m for m in fill_article.check_claims(results))


def test_number_check_rejects_a_count_written_as_a_percent(results):
    assert fill_article.check_numbers("v2 scored 166% on the test half.", results, "x")
    assert not fill_article.check_numbers("v2 scored 96.0% (166 of 173) on the test half.", results, "x")
