"""W3.3: tier_a dev/test split and generic intent classification (no tier_a questions used as examples)."""

from __future__ import annotations

import random

from trialgraph.benchmark_split import SPLIT_SEED, split_tier_a
from trialgraph.data_loader import QAItem
from trialgraph.router import classify


def _item(i: int) -> QAItem:
    return QAItem(id=f"{i:016x}", question=f"q{i}", answer="a", question_type="t", qa_template="t", corpus_size=13,
                  possible_answers=None, sql_query="", sql_response=[], evidence_size=1)


def test_split_is_deterministic_and_disjoint():
    items = [_item(i) for i in range(347)]
    dev, test = split_tier_a(items)
    assert (len(dev), len(test)) == (174, 173)
    assert {i.id for i in dev}.isdisjoint({i.id for i in test})
    assert {i.id for i in dev} | {i.id for i in test} == {i.id for i in items}
    shuffled = items[:]
    random.Random(1).shuffle(shuffled)  # input order must not matter
    dev2, test2 = split_tier_a(shuffled)
    assert [i.id for i in dev2] == [i.id for i in dev] and [i.id for i in test2] == [i.id for i in test]
    assert SPLIT_SEED == 20261214


# Hand-written phrasings, deliberately not copied from tier_a (plan W3.3 leakage rule).
CASES = [
    ("How many studies enrol patients over 65?", "count"),
    ("Count the trials that test a vaccine.", "count"),
    ("What is the most common sponsor among phase 3 studies?", "rank"),
    ("Which comparator appears most often in placebo-controlled trials?", "rank"),
    ("What percentage of studies allow participants with prior chemotherapy?", "share"),
    ("What proportion of trials are double blind?", "share"),
    ("What is the range of minimum ages across the studies?", "distribution"),
    ("Which trials began after 2019?", "temporal"),
    ("List studies that started between 2012 and 2016.", "temporal"),
    ("Did any trial start before the first vaccine study?", "temporal"),
]


def test_classify_generic_wordings():
    for question, intent in CASES:
        got = classify(question)
        assert got is not None and got[0] == intent, (question, got)


def test_classify_extracts_years_for_temporal():
    intent, params = classify("List studies that started between 2012 and 2016.")
    assert intent == "temporal" and params == {"relation": "between", "from": "2012", "to": "2016"}
    assert classify("Which trials began after 2019?")[1] == {"relation": "after", "from": "2019"}


def test_non_aggregate_questions_are_not_routed():
    for q in ("What is the primary outcome of the uveitis trial?", "Describe the eligibility criteria of NCT01279954."):
        assert classify(q) is None, q


def test_write_split_files(tmp_path):
    import json

    from trialgraph.benchmark_split import write_split

    items = [_item(i) for i in range(11)]
    assert write_split(items, tmp_path) == {"dev": 6, "test": 5}
    dev = json.loads((tmp_path / "dev.json").read_text())
    assert dev["seed"] == SPLIT_SEED and dev["ids"] == [i.id for i in split_tier_a(items)[0]]
