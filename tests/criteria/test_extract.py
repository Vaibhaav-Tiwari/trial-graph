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
            if crit is not None:
                clauses.append({"index": idx, "criteria": crit})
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
        BatchOut.model_validate({"clauses": [{"index": 0, "criteria": [
            {**_crit("x", "present"), "extra": 1}]}]})


def test_wire_format_uses_short_keys():
    schema = json.dumps(BatchOut.model_json_schema(by_alias=True))
    for long_key in ('"clauses"', '"criteria"', '"variable"', '"confidence"', '"parseable"'):
        assert long_key not in schema
    reply = BatchOut.model_validate({"r": [{"i": 0, "c": [
        {"v": "egfr", "o": "<", "x": 30, "u": "mL/min/1.73m2", "k": "lab", "p": 0.9}]}]})
    assert reply.clauses[0].criteria[0].variable == "egfr"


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


CREAT = "Serum creatinine > 1.5 mg/dL"


@pytest.mark.parametrize(
    ("value", "status", "stored"),
    [
        ("1.5", "parsed", 1.5),        # a number sent as text is checked and stored as a number
        (1.5, "parsed", 1.5),
        ("132.6", "unparsed", None),   # computed (1.5 mg/dL x 88.4): not in the clause
        (132.6, "unparsed", None),
    ],
)
def test_numeric_values_are_verbatim_checked_and_stored_as_numbers(tmp_path, value, status, stored):
    llm = FakeLLM({CREAT: [_crit("creatinine", ">", value, "mg/dL", "lab")]})
    [[p]] = asyncio.run(extract_clauses([_item(CREAT, "inclusion")], llm=llm,
                                        cache=ExtractCache(tmp_path / "c.json"), price=_price(0.0)))
    assert p.parse_status == status
    assert p.value == stored and (stored is None or isinstance(p.value, float))


class Failing(FakeLLM):
    """Raises ``exc`` for clauses in ``bad``; answers the rest normally."""

    def __init__(self, answers, bad, exc):
        super().__init__(answers)
        self.bad, self.exc = bad, exc

    async def generate_with_cost(self, *, system, user, output):
        if any(b in user for b in self.bad):
            self.calls.append(user)
            raise self.exc
        return await super().generate_with_cost(system=system, user=user, output=output)


def _instructor_retry_error(cause=None):
    """What instructor raises after its last attempt: the real error is chained as ``__cause__``."""
    from instructor.v2.core.errors import InstructorRetryException

    if cause is None:
        try:
            BatchOut.model_validate({"r": "not a list"})
        except pydantic.ValidationError as exc:
            cause = exc
    err = InstructorRetryException("final attempt failed", n_attempts=1, total_usage=0)
    err.__cause__ = cause
    return err


def test_instructor_schema_failure_unparses_and_caches_with_reason(tmp_path):
    llm = Failing({DIABETES: [_crit("type_1_diabetes", "present")]}, [TRANSPLANT], _instructor_retry_error())
    cache = ExtractCache(tmp_path / "c.json")
    stats: dict = {}
    out = asyncio.run(extract_clauses([_item(DIABETES), _item(TRANSPLANT)], llm=llm, cache=cache,
                                      price=_price(0.0), batch_size=1, stats=stats, retry_delay=0))
    assert out[0][0].parse_status == "parsed" and out[1][0].parse_status == "unparsed"
    assert ExtractCache(tmp_path / "c.json").get(clause_key(TRANSPLANT, "exclusion"))["reason"].startswith("schema")
    assert len(stats["failed_batches"]) == 1


def test_provider_error_retries_then_unparses_without_caching(tmp_path):
    llm = Failing({DIABETES: [_crit("type_1_diabetes", "present")]}, [TRANSPLANT], TimeoutError("slow"))
    cache = ExtractCache(tmp_path / "c.json")
    out = asyncio.run(extract_clauses([_item(DIABETES), _item(TRANSPLANT)], llm=llm, cache=cache,
                                      price=_price(0.0), batch_size=1, retry_delay=0))
    assert out[1][0].parse_status == "unparsed"
    assert sum(TRANSPLANT in u for u in llm.calls) == 3
    reloaded = ExtractCache(tmp_path / "c.json")
    assert clause_key(TRANSPLANT, "exclusion") not in reloaded          # retried by a later run
    assert clause_key(DIABETES, "exclusion") in reloaded                 # the sibling's paid result is kept


def test_slow_sibling_is_cached_when_another_batch_fails(tmp_path):
    class Slow(Failing):
        async def generate_with_cost(self, *, system, user, output):
            if DIABETES in user:
                await asyncio.sleep(0.05)
            return await super().generate_with_cost(system=system, user=user, output=output)

    llm = Slow({DIABETES: [_crit("type_1_diabetes", "present")]}, [TRANSPLANT], _instructor_retry_error())
    asyncio.run(extract_clauses([_item(DIABETES), _item(TRANSPLANT)], llm=llm,
                                cache=ExtractCache(tmp_path / "c.json"), price=_price(0.0), batch_size=1,
                                retry_delay=0))
    assert clause_key(DIABETES, "exclusion") in ExtractCache(tmp_path / "c.json")



def test_wrapped_provider_error_is_retried_not_cached_as_schema(tmp_path):
    # A rate limit or timeout reaches us wrapped in InstructorRetryException, a subclass of InstructorError.
    wrapped = _instructor_retry_error(cause=TimeoutError("rate limited"))
    llm = Failing({DIABETES: [_crit("type_1_diabetes", "present")]}, [TRANSPLANT], wrapped)
    stats: dict = {}
    out = asyncio.run(extract_clauses([_item(DIABETES), _item(TRANSPLANT)], llm=llm,
                                      cache=ExtractCache(tmp_path / "c.json"), price=_price(0.0), batch_size=1,
                                      stats=stats, retry_delay=0))
    assert out[1][0].parse_status == "unparsed"
    assert sum(TRANSPLANT in u for u in llm.calls) == 3
    assert clause_key(TRANSPLANT, "exclusion") not in ExtractCache(tmp_path / "c.json")
    assert stats["failed_batches"][0].startswith("provider: InstructorRetryException <- TimeoutError")


def test_schema_failure_records_error_and_cause(tmp_path):
    llm = Failing({}, [TRANSPLANT], _instructor_retry_error())
    asyncio.run(extract_clauses([_item(TRANSPLANT)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                price=_price(0.0), retry_delay=0))
    entry = ExtractCache(tmp_path / "c.json").get(clause_key(TRANSPLANT, "exclusion"))
    assert entry["reason"] == "schema: InstructorRetryException"
    assert (entry["error"], entry["cause"]) == ("InstructorRetryException", "ValidationError")
    assert len(llm.calls) == 1


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (TimeoutError("slow"), "provider"),
        (json.JSONDecodeError("bad", "x", 0), "schema"),
    ],
)
def test_classify_failure(exc, kind):
    from trialgraph.criteria.extract import classify_failure

    assert classify_failure(exc) == kind
    assert classify_failure(_instructor_retry_error(cause=exc)) == kind


@pytest.mark.parametrize(
    ("text", "kind", "status"),
    [
        ("Diabetes Mellitus type 1 or 2", "inclusion", "unparsed"),          # either one qualifies
        ("Type 1 and/or type 2 diabetes", "inclusion", "unparsed"),
        ("Type 1 or type 2 diabetes", "exclusion", "parsed"),                 # either one excludes
        ("Protein C and protein S deficiency", "exclusion", "unparsed"),      # both, or either? unclear
        ("Type 1 and type 2 diabetes", "inclusion", "parsed"),
    ],
)
def test_split_must_keep_the_clause_logic(tmp_path, text, kind, status):
    llm = FakeLLM({text: [_crit("type_1_diabetes", "present"), _crit("type_2_diabetes", "present")]})
    out = asyncio.run(extract_clauses([_item(text, kind)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                      price=_price(0.0)))
    assert out[0][0].parse_status == status


def test_entries_carry_a_fingerprint_and_mismatches_are_misses(tmp_path):
    from trialgraph.criteria.extract import extractor_fingerprint

    path = tmp_path / "c.json"
    llm = FakeLLM({DIABETES: [_crit("type_1_diabetes", "present")]})
    llm.model = "anthropic/claude-sonnet-4-6"
    asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    entry = ExtractCache(path).get(clause_key(DIABETES, "exclusion"))
    assert entry["fp"] == extractor_fingerprint("anthropic/claude-sonnet-4-6")
    # Same fingerprint: reused. Another model: a miss, extracted again.
    asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    assert len(llm.calls) == 1
    llm.model = "anthropic/claude-other"
    asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    assert len(llm.calls) == 2


def test_fingerprint_covers_prompt_schema_guards_and_model(monkeypatch):
    from trialgraph.criteria import extract as X

    base = X.extractor_fingerprint("m")
    assert X.extractor_fingerprint("m2") != base
    monkeypatch.setattr(X, "SYSTEM_PROMPT", X.SYSTEM_PROMPT + " ")
    assert X.extractor_fingerprint("m") != base
    monkeypatch.undo()
    monkeypatch.setattr(X, "_GUARD_SOURCES", lambda: "changed guard")
    assert X.extractor_fingerprint("m") != base


def test_entry_without_fingerprint_is_a_miss(tmp_path):
    path = tmp_path / "c.json"
    cache = ExtractCache(path)
    cache.put(clause_key(DIABETES, "exclusion"), {"criteria": [_crit("stale", "present")]})
    cache.save()
    llm = FakeLLM({DIABETES: [_crit("type_1_diabetes", "present")]})
    [[p]] = asyncio.run(extract_clauses([_item(DIABETES)], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    assert p.variable == "type_1_diabetes" and len(llm.calls) == 1


# --- targeted eGFR component extraction ----------------------------------------------------------------------

from trialgraph.criteria.extract import EgfrBatchOut, extract_egfr_components


class FakeEgfrLLM:
    model = "anthropic/claude-sonnet-4-6"

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    async def generate_with_cost(self, *, system, user, output):
        self.calls.append(user)
        out = []
        for line in user.splitlines():
            if line.startswith("["):
                i = int(line[1:line.index("]")]); text = line.split("| ", 1)[1]
                if text in self.answers:
                    span, crit = self.answers[text]
                    out.append({"i": i, "s": span, "c": crit})
        return output.model_validate({"r": out}), 0.0


def _b(o, x, u="mL/min/1.73m2", p=0.95):
    return {"o": o, "x": x, "u": u, "p": p}


STAGE34 = "Meet the diagnostic criteria for CKD stage 3-4 (15 ≤eGFR<60 ml/(min*1.73m2)) in the 2012 KDIGO guideline."


@pytest.mark.parametrize(
    ("text", "kind", "answer", "expected"),
    [
        (STAGE34, "inclusion", ("15 ≤eGFR<60 ml/(min*1.73m2)", [_b(">=", 15, "ml/(min*1.73m2)"), _b("<", 60, "ml/(min*1.73m2)")]),
         [(">=", 15.0), ("<", 60.0)]),
        # CT.gov escapes; restated unit with its 1.73 m^2 term
        (("Diagnosis of CKD with an estimated glomerular filtration rate ≤60 milliliters per minute per 1.73 square meter "
         "(mL/min/1.73 m\\^2) at Screening"), "inclusion",
         ("≤60 milliliters per minute per 1.73 square meter (mL/min/1.73 m^2)", [_b("<=", 60, "mL/min/1.73 m^2")]),
         [("<=", 60.0)]),
        # a second eGFR value outside the span
        ("eGFR ≥ 15 mL/min/1.73m2 at screening and eGFR of 20 at baseline", "inclusion",
         ("eGFR ≥ 15 mL/min/1.73m2", [_b(">=", 15)]), None),
        # an alternative inside the span: 30 occurs twice but maps to one bound
        ("CKD stage III-V (eGFR ≥30 and <60 mL/min/1.73 m2 or eGFR <30 mL/min/1.73 m2)", "inclusion",
         ("eGFR ≥30 and <60 mL/min/1.73 m2 or eGFR <30 mL/min/1.73 m2", [_b(">=", 30), _b("<", 60)]), None),
        # GFR without "estimated", "eGFR" or an equation
        ("CKD stages 3 or 4 (GFR:15-59 ml/min/1.73 m2)", "inclusion",
         ("15-59 ml/min/1.73 m2", [_b(">=", 15, "ml/min/1.73 m2"), _b("<=", 59, "ml/min/1.73 m2")]), None),
        # negated clause: the model path refuses it too (review P1)
        ("Subjects must not have an eGFR < 45 mL/min/1.73m2", "inclusion",
         ("eGFR < 45 mL/min/1.73m2", [_b("<", 45)]), None),
        # span not verbatim
        (STAGE34, "inclusion", ("15 <= eGFR < 60", [_b(">=", 15), _b("<", 60)]), None),
        # a number in the span unused (the bound 60 dropped)
        (STAGE34, "inclusion", ("15 ≤eGFR<60 ml/(min*1.73m2)", [_b(">=", 15, "ml/(min*1.73m2)")]), None),
        # value not in the span (computed)
        (STAGE34, "inclusion", ("15 ≤eGFR<60 ml/(min*1.73m2)", [_b(">=", 15, "ml/(min*1.73m2)"), _b("<", 59, "ml/(min*1.73m2)")]), None),
        # unit not written in the span
        (STAGE34, "inclusion", ("15 ≤eGFR<60", [_b(">=", 15), _b("<", 60)]), None),
        # inclusion joined by "or" outside the span
        ("eGFR of 15 to 60 mL/min/1.73m2 or UACR ≥30 mg/g", "inclusion",
         ("eGFR of 15 to 60 mL/min/1.73m2", [_b(">=", 15), _b("<=", 60)]), None),
        # range in an exclusion clause
        ("Stage 4 CKD (eGFR of 15 to 29 mL/min/1.73m2)", "exclusion",
         ("eGFR of 15 to 29 mL/min/1.73m2", [_b(">=", 15), _b("<=", 29)]), None),
        # low confidence
        (STAGE34, "inclusion", ("15 ≤eGFR<60 ml/(min*1.73m2)", [_b(">=", 15, "ml/(min*1.73m2)", 0.7), _b("<", 60, "ml/(min*1.73m2)")]), None),
    ],
)
def test_egfr_component_extraction_guards(tmp_path, text, kind, answer, expected):
    llm = FakeEgfrLLM({text: answer})
    [out] = asyncio.run(extract_egfr_components([_item(text, kind)], llm=llm, cache=ExtractCache(tmp_path / "c.json"),
                                                price=_price(0.0)))
    got = None if out is None else [(p.operator, p.value) for p in out]
    assert got == expected
    if out is not None:
        assert all(p.variable == "egfr" and p.parser == "selfgraph" and p.unit in answer[0] for p in out)


def test_egfr_component_extraction_is_cached_and_budgeted(tmp_path):
    llm = FakeEgfrLLM({STAGE34: ("15 ≤eGFR<60 ml/(min*1.73m2)", [_b(">=", 15, "ml/(min*1.73m2)"), _b("<", 60, "ml/(min*1.73m2)")])})
    path = tmp_path / "c.json"
    asyncio.run(extract_egfr_components([_item(STAGE34, "inclusion")], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    asyncio.run(extract_egfr_components([_item(STAGE34, "inclusion")], llm=llm, cache=ExtractCache(path), price=_price(0.0)))
    assert len(llm.calls) == 1
    with pytest.raises(RuntimeError, match=r"\$0\.01"):
        asyncio.run(extract_egfr_components([_item("eGFR stage 3 other clause 30 mL/min/1.73m2", "inclusion")], llm=llm,
                                            cache=ExtractCache(path), price=_price(0.02), budget_usd=0.01))
    assert EgfrBatchOut.model_json_schema(by_alias=True)
