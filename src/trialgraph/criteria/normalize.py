"""Normalizer: rules first, the extractor for the clauses no rule handles, then canonical variables and units.

Every parsed criterion leaves here with:
- a concept key for its variable when concepts.json knows the name. Extractor slugs it doesn't know (such as
  ``kidney_transplant``) pass through until reviewed into the table;
- for a variable with a canonical unit, its value converted into that unit by ``units.to_canonical``;
- no unit for present/absent and categorical criteria.

A numeric criterion whose unit can't be converted, or whose variable has no canonical unit, makes the whole
clause unparsed: values are never compared in units the table doesn't define. The clause text always stays in
``evidence``.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable

from trialgraph.contracts import CriterionProps, Evidence, Kind
from trialgraph.criteria.concepts import canonical_variable, load_concepts
from trialgraph.criteria.rules import IMPLICIT_UNITS, UNPARSED_CONFIDENCE, parse_egfr_component, parse_rules
from trialgraph.criteria.units import CANONICAL, normalize_unit, to_canonical

Item = tuple[str, Kind, Evidence]
Extractor = Callable[[list[Item]], Awaitable[list[list[CriterionProps]]]]


def _unparsed(kind: Kind, evidence: Evidence, parser=None) -> list[CriterionProps]:
    return [CriterionProps(kind=kind, category="other", parse_status="unparsed", confidence=UNPARSED_CONFIDENCE,
                           parser=parser, evidence=evidence)]


def _canonical(p: CriterionProps) -> CriterionProps | None:
    """The criterion with a canonical variable and unit, or None when it can't be made comparable."""
    if p.parse_status != "parsed":
        return p
    variable = p.variable or ""
    key = canonical_variable(variable) or canonical_variable(variable.replace("_", " ")) or variable
    concept = load_concepts().get(key)
    category = concept.category if concept else p.category
    if isinstance(p.value, (int, float)):
        if key not in CANONICAL:
            return None
        unit = normalize_unit(p.unit) if p.unit else IMPLICIT_UNITS.get(key)
        converted = to_canonical(key, float(p.value), unit) if unit else None
        if converted is None:
            return None
        value, unit = round(converted[0], 6), converted[1]
    else:
        if p.unit is not None:
            return None
        value, unit = p.value, None
    return p.model_copy(update={"variable": key, "category": category, "value": value, "unit": unit})


def _finish(props: list[CriterionProps], kind: Kind, evidence: Evidence) -> list[CriterionProps]:
    out = [_canonical(p) for p in props]
    if not out or any(p is None for p in out):
        return _unparsed(kind, evidence, props[0].parser if props else None)
    return out  # type: ignore[return-value]


def _component(text: str, kind: Kind, evidence: Evidence) -> list[CriterionProps] | None:
    """Last resort: the eGFR part of a compound clause, when it holds on its own (``rules.parse_egfr_component``)."""
    props = parse_egfr_component(text, kind, evidence)
    if props is None:
        return None
    done = _finish(props, kind, evidence)
    return done if done[0].parse_status == "parsed" else None


def normalize_sync(text: str, kind: Kind, evidence: Evidence) -> list[CriterionProps]:
    """Rules only, for ``ingest.build_document``: full rules, then the eGFR component; otherwise unparsed."""
    props = parse_rules(text, kind, evidence)
    done = _unparsed(kind, evidence) if props is None else _finish(props, kind, evidence)
    if done[0].parse_status == "unparsed":
        return _component(text, kind, evidence) or done
    return done


EgfrExtractor = Callable[[list[Item]], Awaitable[list[list[CriterionProps] | None]]]
_MENTIONS_EGFR = re.compile(r"egfr|glomerular filtration|\bgfr\b", re.IGNORECASE)


async def normalize_clauses(items: list[Item], *, extract: Extractor | None = None,
                            extract_egfr: EgfrExtractor | None = None) -> list[list[CriterionProps]]:
    """Criteria for each clause.

    ``extract`` (e.g. a partial of ``extract.extract_clauses``) sees every clause the rules didn't fully parse:
    clauses no rule applies to, and clauses a rule matched only partly ("CKD stage 3 or 4, with eGFR 15-59").
    A rule's partial match is never kept over the extractor's validated output. When neither represents the
    clause, the eGFR component rule may still read its eGFR part; otherwise it stays unparsed.
    """
    results: list[list[CriterionProps]] = []
    misses: list[int] = []
    for i, (text, kind, evidence) in enumerate(items):
        props = parse_rules(text, kind, evidence)
        done = _unparsed(kind, evidence) if props is None else _finish(props, kind, evidence)
        results.append(done)
        if done[0].parse_status == "unparsed":
            misses.append(i)
    if misses and extract is not None:
        extracted = await extract([items[i] for i in misses])
        for i, props in zip(misses, extracted, strict=True):
            finished = _finish(props, items[i][1], items[i][2])
            if finished[0].parse_status == "parsed":
                results[i] = finished
    # Last resort, after the extractor's full parse: the eGFR part of a compound clause.
    for i in misses:
        if results[i][0].parse_status == "unparsed":
            results[i] = _component(*items[i]) or results[i]
    # Optional: the targeted eGFR extraction (extract.extract_egfr_components) for eGFR clauses still unparsed.
    if extract_egfr is not None:
        left = [i for i in range(len(items))
                if results[i][0].parse_status == "unparsed" and _MENTIONS_EGFR.search(items[i][0])]
        if left:
            for i, props in zip(left, await extract_egfr([items[i] for i in left]), strict=True):
                if props:
                    finished = _finish(props, items[i][1], items[i][2])
                    if finished[0].parse_status == "parsed":
                        results[i] = finished
    return results
