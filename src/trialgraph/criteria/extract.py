"""SelfGraph LLM extraction for clauses the rules don't handle, with a clause-hash cache and a hard budget.

The model fills a strict output schema (variable, operator, value, unit, category, confidence) for a numbered
batch of clauses. Its reply is checked before anything is kept. A clause becomes unparsed when:
- the reply fails the schema, or leaves the clause out;
- any of its criteria is below ``CONFIDENCE_MIN``, or names a variable that is not a lowercase slug;
- a numeric value does not appear verbatim in the clause, so the model cannot convert or compute values;
- a present/absent criterion carries a value or unit;
- the clause splits into several criteria but says "or" (inclusion) or "and" (exclusion), so the split would
  change its logic;
- a number in the clause is used by no criterion, so a qualifier such as "in the past 6 months" was dropped.
A line ending in ":" introduces a list and is unparsed without a call.
One bad criterion makes the whole clause unparsed, so a clause is never half represented.

Cost control:
- every clause is cached by ``sha256(EXTRACTOR_VERSION, kind, text)``, so it is extracted once;
- ``estimate_cost`` prices the cache misses before a run;
- before each call the guard reserves the call's worst case (input tokens plus ``MAX_OUTPUT_TOKENS``) and
  raises if spend so far plus that reservation would pass ``budget_usd``. After the call the reservation is
  replaced by the call's actual cost when the client reports one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from trialgraph.config import Settings
from trialgraph.contracts import CONFIDENCE_MIN, Category, CriterionProps, Evidence, Kind, Operator

EXTRACTOR_VERSION = 2
MAX_OUTPUT_TOKENS = 4096
BATCH_SIZE = 15
CONCURRENCY = 4
# Claude tokenizes English a little less compactly than cl100k; the reservation pads the input count.
TOKEN_PAD = 1.25
UNPARSED_CONFIDENCE = 0.0
PROVIDER_ATTEMPTS = 3

Item = tuple[str, Kind, Evidence]
Price = Callable[[str, str], float]


# The wire format uses one- or two-letter keys (aliases) to keep output tokens, which dominate the cost, low.
# Code and the cache use the field names.
_WIRE = ConfigDict(extra="forbid", populate_by_name=True)


class ExtractedCriterion(BaseModel):
    model_config = _WIRE

    variable: str = Field(alias="v", description="variable: snake_case key, e.g. egfr, type_2_diabetes")
    operator: Operator = Field(alias="o")
    value: float | str | None = Field(default=None, alias="x", description="value exactly as written, or null")
    unit: str | None = Field(default=None, alias="u", description="unit exactly as written, or null")
    category: Category = Field(alias="k")
    confidence: float = Field(ge=0.0, le=1.0, alias="p", description="confidence 0-1")


class ClauseOut(BaseModel):
    model_config = _WIRE

    index: int = Field(alias="i")
    criteria: list[ExtractedCriterion] = Field(default_factory=list, alias="c")


class BatchOut(BaseModel):
    model_config = _WIRE

    clauses: list[ClauseOut] = Field(alias="r", description="only the clauses that can be represented exactly")


SYSTEM_PROMPT = """You normalize clinical trial eligibility clauses into typed criteria.

Return only the numbered clauses you can represent exactly (key i), each with its criteria (key c). Leave
out every other clause. For each criterion:
- variable: a lowercase snake_case name for what is tested (egfr, uacr, type_2_diabetes, kidney_transplant,
  prior_sglt2_inhibitor, dialysis, nyha_class).
- operator: one of < <= > >= == != present absent. Keep the direction written in the clause. The clause's
  kind (inclusion or exclusion) is given; do not invert it. "History of X" in an exclusion clause is
  variable x, operator present.
- value and unit: copy the number and unit exactly as written. Never convert units, never compute a value,
  never supply a unit that is not written. present/absent criteria have no value and no unit.
- category: demographic, lab, disease, prior_therapy, comorbidity, procedure or other.
- confidence: your probability, 0 to 1, that the criteria represent the clause exactly.

Split a clause into several criteria only when the split keeps its meaning: "A and B" in an inclusion
clause, "A or B" in an exclusion clause. Otherwise, and whenever the clause is vague, conditional ("unless",
"if", "in the investigator's opinion"), or not fully captured, leave the clause out. Every number in a
clause must appear in its criteria; if one would be dropped (for example "in the past 6 months"), leave the
clause out. Do not guess."""


def clause_key(text: str, kind: Kind) -> str:
    return hashlib.sha256(f"{EXTRACTOR_VERSION}\n{kind}\n{text}".encode()).hexdigest()


class ExtractCache:
    """Extraction results keyed by ``clause_key``, in one JSON file written atomically."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or Settings.from_env().cache_dir / "criteria" / f"extract_v{EXTRACTOR_VERSION}.json"
        self.entries: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("version") == EXTRACTOR_VERSION:
                self.entries = data["entries"]

    def __len__(self) -> int:
        return len(self.entries)

    def __contains__(self, key: str) -> bool:
        return key in self.entries

    def get(self, key: str, fp: str | None = None) -> dict[str, Any] | None:
        """The entry for ``key``; with ``fp``, only when it was made under that extractor fingerprint."""
        entry = self.entries.get(key)
        if entry is not None and fp is not None and entry.get("fp") != fp:
            return None
        return entry

    def put(self, key: str, entry: dict[str, Any]) -> None:
        self.entries[key] = entry

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".extract-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": EXTRACTOR_VERSION, "entries": self.entries}, f, sort_keys=True)
        os.replace(tmp, self.path)


def build_user_prompt(batch: Sequence[tuple[str, Kind]]) -> str:
    lines = [f"[{i}] ({kind}) | {' '.join(text.split())}" for i, (text, kind) in enumerate(batch)]
    return "Clauses:\n" + "\n".join(lines)


# --- pricing ----------------------------------------------------------------------------------------------


def _prices(model: str) -> tuple[float, float]:
    import litellm

    entry = litellm.model_cost.get(model.split("/", 1)[-1])
    if not entry or entry.get("input_cost_per_token") is None:
        raise RuntimeError(f"no price for {model} in litellm's table; set a price before extracting")
    return float(entry["input_cost_per_token"]), float(entry["output_cost_per_token"])


def worst_case_price(model: str = "claude-sonnet-4-6", *, output_tokens: int = MAX_OUTPUT_TOKENS) -> Price:
    """Upper bound of one call: padded input tokens plus ``output_tokens`` of output."""
    from trialgraph.llm import count_tokens

    in_price, out_price = _prices(model)
    return lambda system, user: (count_tokens(system + user) * TOKEN_PAD * in_price + output_tokens * out_price)


def expected_price(model: str = "claude-sonnet-4-6", *, output_tokens_per_clause: int = 50) -> Price:
    """Expected cost of one call, for the pre-run estimate: output sized by the number of clauses."""
    from trialgraph.llm import count_tokens

    in_price, out_price = _prices(model)

    def price(system: str, user: str) -> float:
        n = sum(1 for line in user.splitlines() if line.startswith("["))
        return count_tokens(system + user) * TOKEN_PAD * in_price + (40 + n * output_tokens_per_clause) * out_price

    return price


# --- LLM client -------------------------------------------------------------------------------------------


class ExtractionLLM:
    """A SelfGraph ``LLMClient`` (``generate(system=, user=, output=)``) with an output cap and per-call cost.

    It uses the same instructor-over-litellm path as SelfGraph's own client, built from the project's LLM
    settings (``LLM_PROVIDER``, ``LLM_MODEL``, ``LLM_API_KEY``). SelfGraph's client cannot cap output tokens
    or report cost, which the budget guard needs.
    """

    def __init__(self, settings: Settings | None = None, *, max_tokens: int = MAX_OUTPUT_TOKENS) -> None:
        import instructor
        import litellm

        settings = settings or Settings.from_env()
        self.api_key = settings.require_llm_key()
        model = settings.llm_model
        self.model = model if "/" in model else f"{settings.llm_provider}/{model}"
        self.max_tokens = max_tokens
        litellm.suppress_debug_info = True
        self._client = instructor.from_litellm(litellm.acompletion, mode=instructor.Mode.TOOLS)

    async def generate_with_cost(self, *, system: str, user: str, output: type[BaseModel]):
        import litellm

        from trialgraph.llm import supports_temperature_zero

        result, completion = await self._client.chat.completions.create_with_completion(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_model=output,
            max_tokens=self.max_tokens,
            max_retries=1,
            api_key=self.api_key,
            **({"temperature": 0.0} if supports_temperature_zero(self.model) else {}),
        )
        try:
            cost = float(litellm.completion_cost(completion_response=completion))
        except Exception:  # noqa: BLE001 - model missing from litellm's price table
            cost = None
        return result, cost

    async def generate(self, *, system: str, user: str, output: type[BaseModel]):
        result, _ = await self.generate_with_cost(system=system, user=user, output=output)
        return result


# --- validation -------------------------------------------------------------------------------------------

_SLUG = re.compile(r"^[a-z][a-z0-9_]*$")
_NUM = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?")


def _parse_error_types() -> tuple[type[BaseException], ...]:
    """Errors that mean the model's reply didn't parse or validate (instructor's retryable parse errors)."""
    types: list[type[BaseException]] = [PydanticValidationError, json.JSONDecodeError]
    try:
        from instructor.v2.core import errors as ie

        types += [t for t in (getattr(ie, "ValidationError", None), getattr(ie, "ResponseParsingError", None),
                              getattr(ie, "AsyncValidationError", None)) if t is not None]
    except ImportError:  # pragma: no cover - older instructor
        pass
    return tuple(types)


def _root_cause(exc: BaseException) -> BaseException:
    """The innermost exception: instructor wraps every final failure, API errors included, in
    ``InstructorRetryException`` and chains the real error as ``__cause__``."""
    seen = {id(exc)}
    while exc.__cause__ is not None and id(exc.__cause__) not in seen:
        exc = exc.__cause__
        seen.add(id(exc))
    return exc


def classify_failure(exc: BaseException) -> str:
    """"schema" when the reply didn't parse or validate; "provider" for everything else (rate limits,
    timeouts, 5xx), which is retried and never cached."""
    parse = _parse_error_types()
    if isinstance(_root_cause(exc), parse):
        return "schema"
    attempts = getattr(exc, "failed_attempts", None) or []
    if exc.__cause__ is None and attempts and all(isinstance(a.exception, parse) for a in attempts):
        return "schema"
    return "provider"


def _numbers_in(text: str) -> set[float]:
    return {float(m.group().replace(",", "")) for m in _NUM.finditer(text.replace("\\", ""))}


def _split_keeps_logic(text: str, kind: Kind) -> bool:
    """Several criteria from one clause are only valid as "A and B" (inclusion) or "A or B" (exclusion)."""
    words = set(re.findall(r"[a-z]+", text.lower().replace("and/or", "or")))
    return "or" not in words if kind == "inclusion" else "and" not in words


def _check(clause: ClauseOut | None, text: str, kind: Kind) -> list[dict[str, Any]] | None:
    """The clause's criteria as plain dicts, or None when the clause must be unparsed."""
    if clause is None or not clause.criteria:
        return None
    if len(clause.criteria) > 1 and not _split_keeps_logic(text, kind):
        return None
    numbers = _numbers_in(text)
    out = []
    for c in clause.criteria:
        if isinstance(c.value, str) and _NUM.fullmatch(c.value.strip()):
            # A number sent as text is still a number: it goes through the verbatim check and is stored as one.
            c = c.model_copy(update={"value": float(c.value.strip().replace(",", ""))})
        if c.confidence < CONFIDENCE_MIN or not _SLUG.match(c.variable):
            return None
        if c.operator in ("present", "absent"):
            if c.value is not None or c.unit is not None:
                return None
        elif isinstance(c.value, (int, float)):
            if float(c.value) not in numbers:
                return None
        elif c.value is None:
            return None
        out.append(c.model_dump())
    # Every number in the clause must be accounted for, or a qualifier was dropped ("in the past 6 months").
    used = {float(c["value"]) for c in out if isinstance(c["value"], (int, float))}
    used |= {float(n) for c in out for n in re.findall(r"\d+(?:\.\d+)?", f"{c['variable']} {c['value']} {c['unit']}")}
    if numbers - used:
        return None
    return out


def _props(entry: dict[str, Any] | None, kind: Kind, evidence: Evidence) -> list[CriterionProps]:
    criteria = (entry or {}).get("criteria")
    if not criteria:
        return [CriterionProps(kind=kind, category="other", parse_status="unparsed",
                               confidence=(entry or {}).get("confidence", UNPARSED_CONFIDENCE),
                               parser="selfgraph", evidence=evidence)]
    out = []
    for c in criteria:
        value = c["value"]
        out.append(CriterionProps(kind=kind, category=c["category"], parse_status="parsed",
                                  confidence=c["confidence"], variable=c["variable"], operator=c["operator"],
                                  value=float(value) if isinstance(value, int) else value, unit=c["unit"],
                                  parser="selfgraph", evidence=evidence))
    return out


# --- runs -------------------------------------------------------------------------------------------------


def is_lead_in(text: str) -> bool:
    """A line that introduces a list ("Patients must either:") is incomplete by itself; it is never sent."""
    return text.rstrip().endswith(":")


DEFAULT_MODEL = "anthropic/claude-sonnet-4-6"


def _GUARD_SOURCES() -> str:
    """The source of every check applied to a reply before it is cached."""
    import inspect

    return "".join(inspect.getsource(f) for f in (_check, _split_keeps_logic, _numbers_in, classify_failure,
                                                               _root_cause, _parse_error_types))


def extractor_fingerprint(model: str) -> str:
    """Hash of everything that decides a cached result: version, prompt, wire schema, guards and model.

    Each cache entry stores it; an entry with another fingerprint is a miss, so a change to any of these
    re-extracts the affected clauses instead of reusing results made under other rules.
    """
    parts = [str(EXTRACTOR_VERSION), SYSTEM_PROMPT, json.dumps(BatchOut.model_json_schema(by_alias=True),
             sort_keys=True), _GUARD_SOURCES(), model]
    return hashlib.sha256("\n\x1f".join(parts).encode()).hexdigest()[:16]


def _model_of(llm: Any) -> str:
    return str(getattr(llm, "model", None) or DEFAULT_MODEL)


def _batches(items: Sequence[Item], cache: ExtractCache, batch_size: int,
             fp: str | None = None) -> list[list[tuple[str, Kind]]]:
    """Distinct cache misses, in input order, cut into batches."""
    seen: set[str] = set()
    misses: list[tuple[str, Kind]] = []
    for text, kind, _ev in items:
        key = clause_key(text, kind)
        if is_lead_in(text):
            continue
        if cache.get(key, fp) is None and key not in seen:
            seen.add(key)
            misses.append((text, kind))
    return [misses[i:i + batch_size] for i in range(0, len(misses), batch_size)]


def estimate_cost(items: Sequence[Item], *, cache: ExtractCache, price: Price | None = None,
                  batch_size: int = BATCH_SIZE, model: str = DEFAULT_MODEL) -> float:
    """Cost of extracting the clauses not in the cache, priced per call by ``price``."""
    price = price or expected_price()
    return sum(price(SYSTEM_PROMPT, build_user_prompt(b)) for b in _batches(items, cache, batch_size,
                                                                     extractor_fingerprint(model)))


class BudgetExceeded(RuntimeError):
    pass


async def extract_clauses(
    items: list[Item],
    *,
    llm: Any,
    cache: ExtractCache,
    budget_usd: float = 25.0,
    price: Price | None = None,
    batch_size: int = BATCH_SIZE,
    concurrency: int = CONCURRENCY,
    stats: dict[str, Any] | None = None,
    retry_delay: float = 2.0,
) -> list[list[CriterionProps]]:
    """Criteria for each item, from the cache or the LLM. Raises ``BudgetExceeded`` before passing the cap.

    ``llm`` is a SelfGraph ``LLMClient``. When it also has ``generate_with_cost`` (``ExtractionLLM``), each
    call's actual cost replaces its reservation; otherwise the worst-case reservation stays as the spend.
    Batches finished before a stop are cached. A reply that fails the schema makes its batch's clauses unparsed
    (cached, with the reason). A provider error is retried ``PROVIDER_ATTEMPTS`` times with backoff; then the
    batch's clauses are unparsed for this run and left out of the cache, so a later run retries them.
    ``stats``, when given, receives ``calls``, ``spent_usd`` and ``failed_batches`` (one reason per batch).
    """
    price = price or worst_case_price()
    fp = extractor_fingerprint(_model_of(llm))
    batches = _batches(items, cache, batch_size, fp)
    state: dict[str, Any] = {"spent": 0.0, "calls": 0, "stopped": None, "failed": []}
    gate = asyncio.Semaphore(concurrency)

    async def run(batch: list[tuple[str, Kind]]) -> None:
        async with gate:
            if state["stopped"]:
                return
            user = build_user_prompt(batch)
            reserve = price(SYSTEM_PROMPT, user)
            if state["spent"] + reserve > budget_usd:
                state["stopped"] = (
                    f"extraction budget ${budget_usd:g} would be passed: spent ${state['spent']:.4f}, next call "
                    f"may cost up to ${reserve:.4f}. Raise budget_usd only with the human's approval."
                )
                return
            state["spent"] += reserve
            state["calls"] += 1
            cost = None
            reply: BatchOut | None = None
            reason = None
            failure: dict[str, str] = {}
            for attempt in range(PROVIDER_ATTEMPTS):
                try:
                    if hasattr(llm, "generate_with_cost"):
                        raw, cost = await llm.generate_with_cost(system=SYSTEM_PROMPT, user=user, output=BatchOut)
                    else:
                        raw = await llm.generate(system=SYSTEM_PROMPT, user=user, output=BatchOut)
                    reply = BatchOut.model_validate(raw, from_attributes=True)
                    break
                except Exception as exc:  # noqa: BLE001 - classified below; nothing escapes a batch
                    kind_of = classify_failure(exc)
                    root = _root_cause(exc)
                    reason = f"{kind_of}: {type(exc).__name__}"
                    failure = {"error": type(exc).__name__, "cause": type(root).__name__,
                               "message": str(root)[:200]}
                    if kind_of == "schema":
                        break
                    if attempt + 1 < PROVIDER_ATTEMPTS:
                        await asyncio.sleep(retry_delay * 2**attempt)
            if cost is not None and not math.isnan(cost):
                state["spent"] += cost - reserve
            if reply is None:
                state["failed"].append(f"{reason} <- {failure.get('cause')}: {failure.get('message')}")
                if reason and reason.startswith("provider"):
                    return  # not cached: a later run retries these clauses
                for text, kind in batch:
                    cache.put(clause_key(text, kind), {"criteria": None, "reason": reason, **failure, "fp": fp})
                return
            by_index = {c.index: c for c in reply.clauses}
            for i, (text, kind) in enumerate(batch):
                cache.put(clause_key(text, kind), {"criteria": _check(by_index.get(i), text, kind), "fp": fp})

    try:
        # Every batch settles (return_exceptions) before the cache is saved, so no paid result is lost.
        outcomes = await asyncio.gather(*(run(b) for b in batches), return_exceptions=True)
    finally:
        cache.save()
        if stats is not None:
            stats.update(calls=state["calls"], spent_usd=state["spent"], failed_batches=list(state["failed"]))
    errors = [o for o in outcomes if isinstance(o, BaseException)]
    if errors:
        raise errors[0]
    if state["stopped"]:
        raise BudgetExceeded(state["stopped"])

    return [_props(cache.get(clause_key(text, kind), fp), kind, ev) for text, kind, ev in items]


# --- targeted eGFR component extraction ----------------------------------------------------------------------
#
# For CKD clauses whose eGFR part the rules can't read ("15 ≤eGFR<60 ml/(min*1.73m2)", odd unit spellings), the
# model returns the exact span of the eGFR requirement and its bounds. It is kept only when it holds on its own,
# by the same clause-level checks as rules.parse_egfr_component, and when deterministic guards pass:
# - the span is a verbatim substring of the clause, and contains every value;
# - every number in the span outside the unit is used by a bound;
# - the unit is written in the span and converts to mL/min/1.73m2;
# - confidence >= CONFIDENCE_MIN; no range inside an exclusion clause.

EGFR_PROFILE = "egfr-component"

EGFR_PROMPT = """Each numbered clause is an eligibility clause that mentions eGFR (estimated glomerular filtration rate).

Return only the clauses whose eGFR requirement holds on its own, as a necessary condition of an inclusion
clause or a sufficient condition of an exclusion clause. For each, give:
- s: the exact text span, copied character for character from the clause, that states the eGFR threshold or
  range including its unit;
- c: the bounds, each with o (one of < <= > >=), x (the number exactly as written in the span), u (the unit
  exactly as written in the span) and p (your confidence 0-1).

Example: "Diagnosis of CKD stage 3 or 4 and eGFR 15-59 mL/min/1.73 m2 and UACR > 30 mg/g" (inclusion) has an
eGFR requirement that holds on its own: s = "eGFR 15-59 mL/min/1.73 m2", c = [>= 15, <= 59]. Return it even
when the clause also states other conditions joined by "and" or "with".

Leave a clause out when the eGFR requirement is one of several alternatives ("eGFR < 60 or UACR >= 30"),
depends on a condition, cohort, age or time trend, is a decline or change, or has no unit written. Never
convert units or compute values. Do not guess."""


class EgfrBound(BaseModel):
    model_config = _WIRE

    operator: Literal["<", "<=", ">", ">="] = Field(alias="o")
    value: float = Field(alias="x")
    unit: str = Field(alias="u")
    confidence: float = Field(ge=0.0, le=1.0, alias="p")


class EgfrClause(BaseModel):
    model_config = _WIRE

    index: int = Field(alias="i")
    span: str = Field(alias="s")
    bounds: list[EgfrBound] = Field(default_factory=list, alias="c")


class EgfrBatchOut(BaseModel):
    model_config = _WIRE

    clauses: list[EgfrClause] = Field(alias="r", description="only clauses whose eGFR requirement holds alone")


def _check_egfr(clause: EgfrClause | None, text: str, kind: Kind) -> list[dict[str, Any]] | None:
    from trialgraph.criteria import rules
    from trialgraph.criteria.units import normalize_unit, to_canonical

    if clause is None or not clause.bounds:
        return None
    # CT.gov escapes markdown characters ("m\\^2", "min\\*1.73"); the model copies them without the backslash.
    norm = " ".join(text.replace("\\", "").split())
    span = " ".join(clause.span.replace("\\", "").split())
    if not span or span not in norm or (kind == "exclusion" and len(clause.bounds) > 1):
        return None
    outside = rules._clean(norm.replace(span, " ", 1))
    whole = rules._clean(norm)
    if rules._refused(whole) or rules._TRAILING_CONNECTOR.search(whole):
        return None
    # Another eGFR value outside the span (the name alone may sit outside it: "eGFR of <span>").
    if re.search(r"1[.,]73", outside) or re.search(
            r"egfr[^.;]{0,25}?(?:[<>≤≥=]|less|greater|more|above|below|between|from|of)\s*\d", outside, re.IGNORECASE):
        return None
    blocked = {"or", "and/or"} if kind == "inclusion" else {"and", "with", "plus", "and/or"}
    # The span too: "eGFR >= 30 and < 60 or eGFR < 30" is an alternative even inside one span.
    span_words = set(re.findall(r"[a-z]+(?:/[a-z]+)?", span.lower()))
    if rules._outside_words(outside) & blocked or span_words & (blocked - {"and"} if kind == "inclusion" else blocked):
        return None
    # GFR is eGFR only when the clause says so or names an estimating equation (as in rules._clean).
    if "egfr" not in norm.lower() and not (rules._ESTIMATED_GFR.search(norm)
                                           and not re.search(r"measured|cockcroft", norm, re.IGNORECASE)):
        return None
    squash = re.sub(r"\s+", "", span)
    without_units = span
    out = []
    for b in clause.bounds:
        if b.confidence < CONFIDENCE_MIN or re.sub(r"\s+", "", b.unit) not in squash:
            return None
        unit = normalize_unit(b.unit)
        if unit is None or to_canonical("egfr", b.value, unit) is None:
            return None
        without_units = without_units.replace(b.unit, " ")
        out.append({"variable": "egfr", "operator": b.operator, "value": b.value, "unit": b.unit,
                    "category": "lab", "confidence": b.confidence})
    # The body-surface-area term of an eGFR unit ("1.73 m2", "1.73 square meters", "1.73 m^2") is not a value.
    without_units = re.sub(r"1[.,]73\s*(?:square\s*)?(?:m(?:eters?)?)?\s*(?:\^?\s*2|²|squared)?", " ", without_units,
                           flags=re.IGNORECASE)
    # Every number occurrence in the span (outside its unit) is one bound, and every bound is one occurrence.
    occurrences = sorted(float(m.group().replace(",", "")) for m in _NUM.finditer(without_units))
    if occurrences != sorted(o["value"] for o in out):
        return None
    return out


def rules_refuse_pattern() -> str:
    """The clause-level refusals _check_egfr shares with the rules; part of the eGFR fingerprint."""
    from trialgraph.criteria import rules

    return (rules._COMPONENT_REFUSE.pattern + rules._NEGATED_RRT.pattern + rules._TRAILING_CONNECTOR.pattern
            + inspect_source(rules._outside_words) + inspect_source(rules._refused))


def inspect_source(fn: Any) -> str:
    import inspect

    return inspect.getsource(fn)


def _egfr_fingerprint(model: str) -> str:
    import inspect

    parts = [str(EXTRACTOR_VERSION), EGFR_PROFILE, EGFR_PROMPT,
             json.dumps(EgfrBatchOut.model_json_schema(by_alias=True), sort_keys=True),
             inspect.getsource(_check_egfr), _GUARD_SOURCES(), model, rules_refuse_pattern()]
    return hashlib.sha256("\n\x1f".join(parts).encode()).hexdigest()[:16]


async def extract_egfr_components(
    items: list[Item],
    *,
    llm: Any,
    cache: ExtractCache,
    budget_usd: float = 2.0,
    price: Price | None = None,
    batch_size: int = BATCH_SIZE,
    stats: dict[str, Any] | None = None,
) -> list[list[CriterionProps] | None]:
    """The eGFR bounds of each clause that hold on their own, or None. Cached under its own profile key and
    fingerprint; raises ``BudgetExceeded`` before passing ``budget_usd``."""
    price = price or worst_case_price()
    fp = _egfr_fingerprint(_model_of(llm))

    def key(text: str, kind: Kind) -> str:
        return clause_key(f"{EGFR_PROFILE}\n{text}", kind)

    misses: list[tuple[str, Kind]] = []
    seen: set[str] = set()
    for text, kind, _ev in items:
        k = key(text, kind)
        if cache.get(k, fp) is None and k not in seen:
            seen.add(k)
            misses.append((text, kind))
    spent = 0.0
    calls = 0
    stopped = None
    try:
        for i in range(0, len(misses), batch_size):
            batch = misses[i:i + batch_size]
            user = build_user_prompt(batch)
            reserve = price(EGFR_PROMPT, user)
            if spent + reserve > budget_usd:
                stopped = (f"extraction budget ${budget_usd:g} would be passed: spent ${spent:.4f}, next call may "
                           f"cost up to ${reserve:.4f}.")
                break
            spent += reserve
            calls += 1
            cost = None
            try:
                raw, cost = await llm.generate_with_cost(system=EGFR_PROMPT, user=user, output=EgfrBatchOut)
                reply = EgfrBatchOut.model_validate(raw, from_attributes=True)
            except Exception as exc:  # noqa: BLE001 - one batch can't stop the run
                if classify_failure(exc) == "provider":
                    continue  # not cached: retried by a later run
                reply = EgfrBatchOut(clauses=[])
            if cost is not None and not math.isnan(cost):
                spent += cost - reserve
            by_index = {c.index: c for c in reply.clauses}
            for j, (text, kind) in enumerate(batch):
                cache.put(key(text, kind), {"criteria": _check_egfr(by_index.get(j), text, kind), "fp": fp})
    finally:
        cache.save()
        if stats is not None:
            stats.update(calls=calls, spent_usd=spent)
    if stopped:
        raise BudgetExceeded(stopped)
    out: list[list[CriterionProps] | None] = []
    for text, kind, ev in items:
        entry = cache.get(key(text, kind), fp)
        out.append(_props(entry, kind, ev) if entry and entry.get("criteria") else None)
    return out
