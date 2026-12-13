"""Grader regressions from the PR #4 review."""

from __future__ import annotations

from trialgraph.data_loader import QAItem
from trialgraph.grader import grade_deterministic
from trialgraph.llm import is_abstention


def item(answer: str, options: list[str] | None, template: str = "cross_comparison_two_trials") -> QAItem:
    return QAItem(id="x", question="q", answer=answer, question_type="Cross-Comparison", qa_template=template,
                  corpus_size=13, possible_answers=options, sql_query="", sql_response=[], evidence_size=2)


# Shape of record f27ec7db962b09c2 (hybrid): the marker appears in the reasoning, then a real answer.
MARKER_THEN_ANSWER = (
    "NCT01279954's child eligibility is not stated here, INSUFFICIENT EVIDENCE for that line alone, but [3] "
    "lists it.\n\nANSWER: NCT01279954: t, NCT04671017: f"
)


def test_marker_in_reasoning_is_not_an_abstention():
    assert not is_abstention(MARKER_THEN_ANSWER)
    assert grade_deterministic(item("t, f", ["f", "t"]), MARKER_THEN_ANSWER).correct


def test_final_marker_is_an_abstention():
    assert is_abstention("Nothing here.\nANSWER: INSUFFICIENT EVIDENCE")
    assert is_abstention("INSUFFICIENT EVIDENCE")  # no ANSWER line: the whole reply decides
    g = grade_deterministic(item("t, f", ["f", "t"]), "INSUFFICIENT EVIDENCE")
    assert not g.correct and g.detail == "abstained"


def test_contractions_do_not_read_as_yes():
    assert grade_deterministic(item("NO", ["YES", "NO"], "cross_comparison_equality"), "ANSWER: No, it doesn't").correct
    assert not grade_deterministic(item("YES", ["YES", "NO"], "cross_comparison_equality"),
                                   "ANSWER: No, they don't").correct
