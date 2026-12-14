"""W3.4 aggregate routing: fixed templates, and answers computed from their rows (hand-built facts, no graph)."""

from __future__ import annotations

import re
from collections import Counter

from trialgraph import benchmark_aggregate as ba


def _facts() -> ba.Facts:
    # A: Drug, Primary + Secondary results, started 2012. B: Drug + Device, Primary only, 2016.
    # C: Device, Secondary x4 + Primary, 2019. D: Behavioral, no posted results, 2021.
    f = ba.Facts()
    f.interventions = {"A": {"Drug"}, "B": {"Drug", "Device"}, "C": {"Device"}, "D": {"Behavioral"}}
    f.designations = {"A": Counter(Primary=1, Secondary=2), "B": Counter(Primary=2),
                      "C": Counter(Secondary=4, Primary=1)}
    f.started = {"A": "2012-01-01", "B": "2016-04-01", "C": "2019-06-01", "D": "2021-02-01"}
    f.titles = {"A": ["A Study of Alpha", "Alpha"], "B": ["Beta Trial", "Beta"], "C": ["Gamma"], "D": ["Delta"]}
    return f


def test_templates_are_read_only_and_current():
    for qid, q in ba.TEMPLATES.items():
        assert not re.search(r"\b(CREATE|MERGE|SET|DELETE|REMOVE|DETACH)\b", q, re.IGNORECASE), qid
        assert "$ns" in q, qid
        for alias in re.findall(r"\[(\w+):RELATES\]", q):
            assert f"{alias}.is_current = true" in q, (qid, alias)


def test_count_intersects_the_named_groups():
    r = ba.answer_aggregate("How many trials have both trials using Drug interventions and Secondary outcome "
                            "designation (priority level) trials?", _facts())
    assert r.intent == "count" and r.answer == "1" and r.rows[-1]["members"] == ["A"]


def test_share_counts_only_trials_with_results():
    q = "What percentage of trials using Behavioral interventions have outcome designation (priority level) as PRIMARY?"
    assert ba.answer_aggregate(q, _facts()) is None  # D has no results, so there is no denominator
    r = ba.answer_aggregate("What percentage of trials using Device interventions have outcome designation "
                            "(priority level) as SECONDARY?", _facts())
    assert r.answer == "50.0% (Common)" and r.rows[1]["members"] == ["C"]
    r = ba.answer_aggregate('How common is intervention type value "Drug" in Primary outcome designation '
                            "(priority level) trials?", _facts())
    assert r.answer == "66.7% (Common)"  # target is the quoted value, group the other


def test_rank_counts_measures_for_designations_and_trials_for_types():
    r = ba.answer_aggregate("Which outcome designation (priority level) is most common in trials using Device "
                            "interventions?", _facts())
    assert r.answer == "Secondary"  # 4 Secondary measures in C against 2 + 1 Primary across B and C
    r = ba.answer_aggregate("What is the most common intervention type in Primary outcome designation "
                            "(priority level) trials?", _facts())
    assert r.answer in ("Device", "Drug") and r.rows[0]["value"] == 2


def test_temporal_ranges_and_title_anchor():
    f = _facts()
    r = ba.answer_aggregate("What intervention types were tested in trials that started between 2016 and 2019?", f)
    assert r.answer == "Device, Drug"
    r = ba.answer_aggregate('What intervention types were tested in trials that started after "Beta Trial"?', f)
    assert r.answer == "Behavioral, Device" and r.rows[0]["members"] == ["C", "D"]
    assert ba.answer_aggregate('What intervention types were tested in trials that started after "Omega"?', f) is None


def test_non_aggregate_questions_fall_through():
    assert ba.answer_aggregate("What is the official title of NCT01279954?", _facts()) is None


def test_prevalence_labels():
    assert [ba.prevalence_label(p) for p in (0, 8.3, 10, 28.6, 50, 71.4)] == [
        "Very Rare", "Rare", "Uncommon", "Uncommon", "Common", "Very Common"]


def test_questions_naming_a_trial_are_never_routed():
    f = _facts()
    assert ba.answer_aggregate("How many outcome designation (priority level)s does NCT01279954 have?", f) is None
    assert ba.answer_aggregate("What intervention types were tested in trials that started between 2016 and 2019, "
                               "besides nct02683993?", f) is None
    assert ba.answer_aggregate("What intervention types were tested in trials that started between 2016 and 2019?",
                               f) is not None
