import asyncio
import json

import pydantic
import pytest

from trialgraph.contracts import Evidence
from trialgraph.criteria.extract import (
    BatchOut,
    ExtractCache,
    clause_key,
    estimate_cost,
    extract_clauses,
)

DIABETES = "History of type 1 diabetes mellitus"
TRANSPLANT = "Prior kidney transplant"
STAGE = "CKD stage 3 or 4 with eGFR 15 to 59 mL/min/1.73m2"


def _item(text, kind="exclusion"):
    return (text, kind, Evidence(nct_id="NCT01234567", quote=text, section="eligibility"))


class FakeLLM:
    """Answers each numbered clause from ``answers`` (clause text -> list of criteria dicts or None)."""

    def __init__(self, answers, cost=0.001):
        self.answers = answers
        self.cost = cost
        self.calls: list[str] = []

    async def generate_with_cost(self, *, system, user, output):
        self.calls.append(user)
        clauses = []
        for line in user.splitlines():
            if not line.startswith("["):
                continue
            idx = int(line[1:line.index("]")])
            text = line.split("| ", 1)[1]
            crit = self.answers.get(text)
            clauses.append({"index": idx, "parseable": crit is not None, "criteria": crit or []})
        return output.model_validate({"clauses": clauses}), self.cost


def _crit(variable, operator, value=None, unit=None, category="disease", confidence=0.95):
    return {"variable": variable, "operator": operator, "value": value, "unit": unit,
            "category": category, "confidence": confidence}


def _price(cost):
    return lambda system, user: cost


def test_extracts_and_marks_parser(tmp_path):
    llm = FakeLLM({DIABETES: [_crit("type_1_diabetes", "present")]})
    cache = ExtractCache(tmp_path / "c.json")
    out = asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=cache, price=_price(0.0)))
    [[p]] = out
    assert (p.parse_status, p.variable, p.operator, p.parser, p.kind) == (
        "parsed", "type_1_diabetes", "present", "selfgraph", "exclusion")
    assert p.evidence.quote == DIABETES


def test_cache_hit_makes_no_call(tmp_path):
    llm = FakeLLM({DIABETES: [_crit("type_1_diabetes", "present")]})
    path = tmp_path / "c.json"
    asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    assert len(llm.calls) == 1
    again = asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    assert len(llm.calls) == 1
    assert again[0][0].variable == "type_1_diabetes"


def test_cache_key_covers_version_kind_and_text():
    assert clause_key("a", "inclusion") != clause_key("a", "exclusion")
    assert clause_key("a", "inclusion") != clause_key("b", "inclusion")
    assert len(clause_key("a", "inclusion")) == 64


def test_budget_guard_raises_before_passing_cap(tmp_path):
    llm = FakeLLM({DIABETES: [_crit("type_1_diabetes", "present")]}, cost=0.02)
    with pytest.raises(RuntimeError, match=r"\$0\.01"):
        asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                    budget_usd=0.01, price=_price(0.02)))
    assert llm.calls == []


def test_budget_counts_actual_spend(tmp_path):
    # Each call reserves 0.02 and costs 0.02; a 0.05 cap allows two calls, then stops before the third.
    llm = FakeLLM({f"clause {i}": [_crit("x", "present")] for i in range(3)}, cost=0.02)
    items = [_item(f"clause {i}") for i in range(3)]
    cache = ExtractCache(tmp_path / "c.json")
    with pytest.raises(RuntimeError):
        asyncio.run(extract_clauses(items, llm=llm, cache=cache, budget_usd=0.05, price=_price(0.02),
                                    batch_size=1, concurrency=1))
    assert len(llm.calls) == 2
    # Finished batches are cached even though the run stopped.
    assert len(ExtractCache(tmp_path / "c.json")) == 2


@pytest.mark.parametrize(
    "crit",
    [
        _crit("type_1_diabetes", "present", confidence=0.79),       # below CONFIDENCE_MIN
        _crit("Type 1 Diabetes", "present"),                        # variable is not a slug
        _crit("egfr", ">=", 20, "mL/min/1.73m2", category="lab"),   # 20 is not in the clause text
        _crit("type_1_diabetes", "present", value=1),               # present/absent carry no value
    ],
)
def test_low_confidence_or_invalid_becomes_unparsed(tmp_path, crit):
    llm = FakeLLM({DIABETES: [crit]})
    [[p]] = asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                        price=_price(0.0)))
    assert p.parse_status == "unparsed" and p.variable is None and p.evidence.quote == DIABETES


def test_schema_invalid_reply_becomes_unparsed(tmp_path):
    class Broken(FakeLLM):
        async def generate_with_cost(self, *, system, user, output):
            self.calls.append(user)
            return output.model_validate({"clauses": []}), 0.0

    llm = Broken({})
    [[p]] = asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                        price=_price(0.0)))
    assert p.parse_status == "unparsed"


def test_one_bad_criterion_unparses_the_whole_clause(tmp_path):
    llm = FakeLLM({STAGE: [_crit("ckd_stage", "==", "3"), _crit("egfr", ">=", 16, "mL/min/1.73m2", "lab")]})
    [[p]] = asyncio.run(extract_clauses([_item(STAGE, "inclusion")], llm=llm,
                                        cache=ExtractCache(tmp_path / "c.json"), price=_price(0.0)))
    assert p.parse_status == "unparsed"


def test_numbers_must_appear_in_the_clause(tmp_path):
    text = "eGFR 15 to 59 mL/min/1.73m2 at screening"
    llm = FakeLLM({text: [_crit("egfr", ">=", 15, "mL/min/1.73m2", "lab"),
                          _crit("egfr", "<=", 59, "mL/min/1.73m2", "lab")]})
    out = asyncio.run(extract_clauses([_item(text, "inclusion")], llm=llm,
                                      cache=ExtractCache(tmp_path / "c.json"), price=_price(0.0)))
    assert [(p.operator, p.value) for p in out[0]] == [(">=", 15.0), ("<=", 59.0)]


def test_estimate_counts_only_cache_misses(tmp_path):
    cache = ExtractCache(tmp_path / "c.json")
    items = [_item(DIABETES), _item(TRANSPLANT)]
    assert estimate_cost(items, cache=cache, price=_price(1.0), batch_size=1) == 2.0
    llm = FakeLLM({DIABETES: [_crit("type_1_diabetes", "present")]})
    asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=cache, price=_price(0.0)))
    assert estimate_cost(items, cache=cache, price=_price(1.0), batch_size=1) == 1.0


def test_cache_file_is_json_keyed_by_clause_hash(tmp_path):
    path = tmp_path / "c.json"
    llm = FakeLLM({DIABETES: [_crit("type_1_diabetes", "present")]})
    asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    data = json.loads(path.read_text())
    assert list(data["entries"]) == [clause_key(DIABETES, "exclusion")]


def test_output_model_is_strict():
    with pytest.raises(pydantic.ValidationError):
        BatchOut.model_validate({"clauses": [{"index": 0, "parseable": True, "criteria": [
            {**_crit("x", "present"), "extra": 1}]}]})


def test_dropped_number_unparses_the_clause(tmp_path):
    text = "History of stroke or myocardial infarction in the past 6 months"
    llm = FakeLLM({text: [_crit("stroke", "present"), _crit("myocardial_infarction", "present")]})
    [[p]] = asyncio.run(extract_clauses([_item(text)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                        price=_price(0.0)))
    assert p.parse_status == "unparsed"


def test_numbers_in_variable_names_count_as_used(tmp_path):
    text = "Type 2 diabetes mellitus"
    llm = FakeLLM({text: [_crit("type_2_diabetes", "present")]})
    [[p]] = asyncio.run(extract_clauses([_item(text)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                        price=_price(0.0)))
    assert p.variable == "type_2_diabetes"


def test_stats_report_calls_and_spend(tmp_path):
    llm = FakeLLM({DIABETES: [_crit("type_1_diabetes", "present")]}, cost=0.003)
    stats: dict = {}
    asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                price=_price(0.05), stats=stats))
    assert stats["calls"] == 1 and stats["spent_usd"] == pytest.approx(0.003)


def test_lead_in_line_is_unparsed_without_a_call(tmp_path):
    text = "Female subjects must meet one of the following:"
    llm = FakeLLM({})
    [[p]] = asyncio.run(extract_clauses([_item(text, "inclusion")], llm=llm,
                                        cache=ExtractCache(tmp_path / "c.json"), price=_price(0.0)))
    assert p.parse_status == "unparsed" and llm.calls == []
