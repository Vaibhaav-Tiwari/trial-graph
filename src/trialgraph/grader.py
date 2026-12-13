"""Grading for Parexel/clinical-trials-qa answers.

Every system's reply ends with an ``ANSWER:`` line (shared prompt in ``trialgraph.llm``); only that line is
graded. Each question gets one answer kind from its gold answer, ``possible_answers`` and template:

| kind | rule |
|---|---|
| ``set`` | the set of answer options named equals the gold set (order ignored) |
| ``single`` | as ``set``, but the gold names one option (e.g. "most common type") |
| ``tf_set`` | two-trial t/f comparison; the gold lists distinct values (``t`` = both true), so the set of yes/no values named must equal it |
| ``yesno`` | Yes/No; ``INCREASED`` counts as Yes, ``DECREASED``/``STABLE`` as No (the trend options these questions list) |
| ``count`` | integer equality |
| ``percentage`` | a stated percentage within 0.5 points of the gold value; with no percentage stated, the one option named from ``possible_answers`` (NONE ... ALL) equals the SQL row's ``proportion_label`` |
| ``prevalence`` | a stated percentage within 0.5 points of the SQL row's ``percentage``, or the gold label |
| ``title`` | the named trial title matches the gold title (normalized; difflib ratio >= 0.9 or containment) |
| ``free_text`` | fixed-rubric LLM judge; no tier_a question falls here |

An abstention is graded incorrect.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

from trialgraph.data_loader import QAItem
from trialgraph.llm import LLM, final_answer, is_abstention

JUDGE_RUBRIC = """You grade one answer to a question about clinical trials against the gold answer.
Reply CORRECT if the answer states the same fact as the gold answer, ignoring wording, order and case.
Reply INCORRECT if it states a different fact, omits part of the gold answer, adds a wrong value, or does not
answer. Reply with one word: CORRECT or INCORRECT."""

# The labels tier_a's prevalence answers use; possible_answers lists a different set (VERY_FEW ... VERY_COMMON).
PREVALENCE_LABELS = ["Very Rare", "Rare", "Uncommon", "Common", "Very Common"]

_YES = {"yes", "true", "t", "increased"}
_NO = {"no", "false", "f", "decreased", "stable"}


@dataclass
class Grade:
    kind: str
    correct: bool
    predicted: str
    detail: str = ""
    judged_by_llm: bool = False


def _norm(text: str) -> str:
    """Lowercase alphanumeric words. Apostrophes are dropped first, so "doesn't" is one word, not "doesn t"."""
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"['\u2019]", "", text.lower())).strip()


def _enum(value: str) -> str:
    return _norm(value).upper().replace(" ", "_")


def answer_kind(item: QAItem) -> str:
    gold = item.answer.strip()
    opts = {o.lower() for o in item.possible_answers or []}
    if item.qa_template == "cross_comparison_temporal":
        return "title"
    if item.qa_template == "cross_comparison_prevalence":
        return "prevalence"
    if re.fullmatch(r"-?\d+(\.\d+)?%", gold):
        return "percentage"
    if re.fullmatch(r"\d+", gold) and not opts:
        return "count"
    if opts and opts <= {"t", "f"}:
        return "tf_set"
    if gold.lower() in {"yes", "no"}:
        return "yesno"
    if opts:
        return "single" if len(gold.split(",")) == 1 else "set"
    return "free_text"


def options_named(text: str, vocab: list[str]) -> set[str]:
    """Enum values from ``vocab`` named in ``text``; longest first, so OTHER does not match OTHER_PRE_SPECIFIED."""
    rest = " " + _norm(text) + " "
    found = set()
    for value in sorted(set(vocab), key=lambda v: -len(_norm(v))):
        phrase = " " + _norm(value) + " "
        if phrase.strip() and phrase in rest:
            found.add(_enum(value))
            rest = rest.replace(phrase, " | ")
    return found


def _percentages(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"(-?\d+(?:\.\d+)?)\s*%", text)]


def _yesno_values(text: str) -> set[str]:
    words = set(_norm(text).split())
    return ({"yes"} if words & _YES else set()) | ({"no"} if words & _NO else set())


def grade_deterministic(item: QAItem, reply: str) -> Grade:
    kind = answer_kind(item)
    pred = final_answer(reply)
    if not reply.strip() or is_abstention(reply):
        return Grade(kind, False, pred, "abstained")
    gold = item.answer.strip()

    if kind in ("set", "single"):
        gold_set = {_enum(g) for g in gold.split(",") if g.strip()}
        vocab = list(item.possible_answers or []) + [g.strip() for g in gold.split(",")]
        got = options_named(pred, vocab)
        return Grade(kind, got == gold_set, pred, f"gold={sorted(gold_set)} got={sorted(got)}")
    if kind == "tf_set":
        gold_set = {"yes" if g.strip() == "t" else "no" for g in gold.split(",")}
        got = _yesno_values(pred)
        return Grade(kind, got == gold_set, pred, f"gold={sorted(gold_set)} got={sorted(got)}")
    if kind == "yesno":
        got = _yesno_values(pred)
        return Grade(kind, got == {gold.lower()}, pred, f"got={sorted(got)}")
    if kind == "count":
        nums = re.findall(r"-?\d+", pred)
        return Grade(kind, bool(nums) and int(nums[0]) == int(gold), pred)
    if kind == "percentage":
        pcts = _percentages(pred)
        by_pct = bool(pcts) and abs(pcts[0] - float(gold.rstrip("%"))) <= 0.5
        # possible_answers offers proportion labels; the SQL row names the right one.
        row_label = next((r["proportion_label"] for r in item.sql_response if "proportion_label" in r), None)
        by_label = not pcts and row_label is not None and \
            options_named(pred, list(item.possible_answers or [])) == {_enum(row_label)}
        return Grade(kind, by_pct or by_label, pred, f"proportion_label={row_label}")
    if kind == "prevalence":
        row_pct = next((r.get("percentage") for r in item.sql_response if "percentage" in r), None)
        pcts = _percentages(pred)
        by_pct = bool(pcts) and row_pct is not None and abs(pcts[0] - float(row_pct)) <= 0.5
        by_label = options_named(pred, PREVALENCE_LABELS + list(item.possible_answers or [])) == {_enum(gold)}
        return Grade(kind, by_pct or by_label, pred, f"sql_percentage={row_pct}")
    if kind == "title":
        a, b = _norm(pred), _norm(gold)
        ratio = difflib.SequenceMatcher(None, a, b).ratio()
        ok = ratio >= 0.9 or (len(b) > 20 and b in a) or (len(a) > 20 and a in b)
        return Grade(kind, ok, pred, f"ratio={ratio:.2f}")
    return Grade(kind, False, pred, "needs LLM judge")


async def grade(item: QAItem, reply: str, judge: LLM | None = None) -> Grade:
    g = grade_deterministic(item, reply)
    if g.kind != "free_text" or g.detail == "abstained" or judge is None:
        return g
    verdict = await judge.complete(
        JUDGE_RUBRIC, f"Question: {item.question}\nGold answer: {item.answer}\nAnswer: {g.predicted}"
    )
    return Grade(g.kind, verdict.text.strip().upper().startswith("CORRECT"), g.predicted, "llm judge", True)
