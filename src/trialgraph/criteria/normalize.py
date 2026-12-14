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


_ULN_PHRASE = (r"(?:the\s+)?(?:(?:institutional\s+)?upper\s+(?:normal\s+)?limits?\s+of\s+(?:the\s+)?normal(?:\s+range)?|"
               r"upper\s+normal\s+limit|uln|unl)(?:\s*\((?:uln|unl)\))?")
_ULN_TEXT = re.compile(rf"^\s*(\d+(?:\.\d+)?)\s*(?:x|×|\*|-?times)?\s*{_ULN_PHRASE}\s*$", re.IGNORECASE)
_NUMBER_WORDS = {"once": 1.0, "one": 1.0, "twice": 2.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0,
                 "six": 6.0, "ten": 10.0}
_ULN_WORDS = re.compile(rf"^\s*(?:({'|'.join(_NUMBER_WORDS)})(?:[\s-]+times)?\s+)?{_ULN_PHRASE}\s*$", re.IGNORECASE)


def _uln_from_text(p: CriterionProps) -> CriterionProps:
    """"3 times the upper limit of normal" sent as text is the number 3 in xULN; "three times ..." is 3, a bare
    "upper limit of normal" is 1. The number (or word) must be in the clause as written: "3" is not in "3.5"."""
    if p.parse_status != "parsed" or not isinstance(p.value, str) or p.unit is not None:
        return p
    quote = p.evidence.quote
    m = _ULN_TEXT.match(p.value)
    if m:
        if re.search(rf"(?<![\d.]){re.escape(m.group(1))}(?!\d|\.\d)", quote):
            return p.model_copy(update={"value": float(m.group(1)), "unit": "xULN"})
        return p
    m = _ULN_WORDS.match(p.value)
    if not m:
        return p
    if m.group(1):
        if re.search(rf"\b{m.group(1)}\b", quote, re.IGNORECASE) and not re.search(r"\d\s*(?:x|×|times)", quote):
            return p.model_copy(update={"value": _NUMBER_WORDS[m.group(1).lower()], "unit": "xULN"})
        return p
    if not re.search(r"\d|\b(?:once|twice|one|two|three|four|five|six|ten)\b", quote, re.IGNORECASE):
        return p.model_copy(update={"value": 1.0, "unit": "xULN"})  # no multiplier anywhere in the clause
    return p


_CATEGORY_WORDS = {"type", "stage", "grade", "class", "phase", "tier", "level", "step", "category", "nyha", "ckd",
                   "kdigo", "gold", "child", "pugh", "tanner", "iga", "hla", "dm", "t2dm", "t1dm"}


def _measurement_in_text(value: str) -> bool:
    """A string value that carries a number with words around it ("3-times the upper limit of normal"), as opposed to
    a category that happens to use digits ("3 or 4", "3a", "III")."""
    if re.search(r"\b(?:times|twice|uln|unl|lln|(?:upper|lower)\s+limit\s+(?:of\s+)?normal|upper\s+(?:normal\s+)?(?:limit|reference|level)\w*|normal\s+range)\b",
                 value, re.IGNORECASE):
        return True  # a multiple of the normal range in words that _uln_from_text could not read
    if not re.search(r"\d", value):
        return False
    words = [w for w in re.findall(r"[a-z]+", value.lower())
             if len(w) > 1 and w not in ("or", "and", "to") and w not in _CATEGORY_WORDS]
    return bool(words)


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
        if isinstance(p.value, str) and _measurement_in_text(p.value):
            return None  # a number in text ("3-times the upper limit of normal") never goes in unchecked
        value, unit = p.value, None
    return p.model_copy(update={"variable": key, "category": category, "value": value, "unit": unit})


# --- clause-level guard: negation, exceptions, conditions ------------------------------------------------------
#
# Every path (rules, the eGFR component, the extractor, the targeted eGFR extraction) passes this check, because a
# criterion read out of a negated, excepted or conditional clause can state the opposite of the clause:
# - "except", "excluding", "other than", "unless", "if", "for participants with/without ...": the criterion would
#   drop its exception or condition, so the clause is refused;
# - a clause ending in a list connector continues in a sibling clause: refused when that changes its logic ("or"
#   after an inclusion item, "and" after an exclusion item), kept when it is list punctuation;
# - negation in an exclusion clause: "Women must not be breastfeeding" is a requirement written in the exclusion
#   list, and its literal reading excludes the opposite group. The two readings can't be told apart, so it is
#   refused (comparator phrasing such as "must not exceed" included);
# - negation in an inclusion clause is kept only when a criterion encodes it (operator absent or !=), or when it
#   is part of a comparator ("not more than 3 x ULN" reads as <=).
# Benign phrases are removed first: a negated dialysis/RRT/transplant ("not on dialysis"), "with or without",
# "gender is not limited", "no upper age limit".

_EXCEPTION = re.compile(
    r"\b(?:except|excepting|excluding|exception|other than|unless|if|does not include|do not include|"
    r"(?:is|are) not (?:an )?exclu\w*|not excluded|did not exclude|for (?:\w+ ){0,2}(?:participants|patients|"
    r"subjects|those|children|adults|women|men)(?: (?:with|without|who))?)\b",
    re.IGNORECASE,
)
_NEGATION = re.compile(r"\b(?:not|no|never|none|neither|nor|without|absence|absent|free of)\b|n't\b", re.IGNORECASE)
_NON = re.compile(r"\bnon[- ]?(\w+)|\bnegative\b|\bna[iï]ve\b|\bseronegative\b", re.IGNORECASE)
# "non-" inside a fixed name negates nothing ("Non-Steroidal Anti-Inflammatory Drugs", "non-Hodgkin lymphoma").
_NON_NAMES = {"steroidal", "hodgkin", "hodgkins", "small", "melanoma", "alcoholic", "mash", "nash", "masld", "nafld",
              "st", "q", "insulin", "valvular", "ischemic", "ischaemic", "proliferative", "obstructive",
              "invasive", "specific", "infectious", "hdl", "dihydropyridine", "selective", "vitamin"}


def _non_negates(raw: str, props: list[CriterionProps]) -> bool:
    """A negation cue from "non-X", "negative" or "naive", unless "non-X" is a fixed name or the variable's own name
    (non_mash_liver_disease from "non-MASH liver disease")."""
    own = {p.variable.lower().split("_")[1] for p in props
           if p.variable and p.variable.lower().startswith("non_") and "_" in p.variable[4:] + "_"}
    for m in _NON.finditer(raw):
        word = (m.group(1) or "").lower()
        if not word or (word not in _NON_NAMES and word not in own):
            return True
    return False
# Change phrasing. "Decreased kidney function (eGFR < 60)" states a level, so "decreased"/"reduced" alone is not one.
_CHANGE = re.compile(r"\b(?:declin\w*|(?:decrease|reduction|drop|fall|increase|rise)s?\s+(?:in|of|by|from)|rising|"
                     r"change[sd]?|slope|projected|progression|variab\w*)\b", re.IGNORECASE)
# A clause addressed to a subgroup ("ESA users: Hb >= 9", "Participants not on dialysis must have ..."): a
# criterion read from it would apply to everyone.
_SCOPE = re.compile(
    r"^\W*(?:[\w-]+\s+){0,3}(?:users|patients|participants|subjects|women|men|females|males|cohort|group|arm|part)"
    r"\s*:\s*\S|^\W*(?:participants|patients|subjects|those|women|men)\s+(?:not\s+)?(?:on|receiving|treated\s+with|"
    r"undergoing)\b.*\b(?:must|should|shall|need)\b",
    re.IGNORECASE,
)
_NEGATED_COMPARATOR = re.compile(
    r"\b(?:must |should |shall |to )?(?:not|no|never)\s+(?:exceed\w*|more|less|greater|lower|higher|above|below|"
    r"under|over)\b(?:\s+than)?",
    re.IGNORECASE,
)
_BENIGN = re.compile(
    r"\bwith or without\b|\bgender is not limited\b|\bno gender limit\w*|\bno upper age limit\b",
    re.IGNORECASE,
)


def _bounds_contradict_kind(kind: Kind, props: list[CriterionProps]) -> bool:
    """Bounds on one variable whose directions don't fit the clause kind.

    Exclusion: a lower bound below an upper bound is a band ("excluded if 20 <= weight <= 120"); as separate
    exclusions it would exclude everyone, and "weight < 20 or > 120" read that way excludes the normal range
    (W2.6, NCT07020832). Inclusion: bounds pointing outward ("BMI < 18 or > 40") are alternatives, not required
    conditions. Either way the clause is refused.
    """
    lows: dict[str, list[float]] = {}
    highs: dict[str, list[float]] = {}
    for p in props:
        if p.parse_status != "parsed" or not isinstance(p.value, (int, float)) or p.variable is None:
            continue
        # Compare in canonical units ("24 months" vs "18 years"); a bound that can't be converted is skipped.
        key = canonical_variable(p.variable) or canonical_variable(p.variable.replace("_", " ")) or p.variable
        unit = normalize_unit(p.unit) if p.unit else IMPLICIT_UNITS.get(key)
        conv = to_canonical(key, float(p.value), unit) if unit else None
        if conv is None:
            continue
        group = f"{key}|{conv[1]}"
        if p.operator in (">", ">="):
            lows.setdefault(group, []).append(conv[0])
        elif p.operator in ("<", "<="):
            highs.setdefault(group, []).append(conv[0])
    for var in lows.keys() & highs.keys():
        band = min(lows[var]) < max(highs[var])
        if (kind == "exclusion" and band) or (kind == "inclusion" and not band):
            return True
    return False


_LOWER_WORDS = re.compile(r"≥|>|at least|or (?:more|greater|higher|above|older)|not less than|minimum|greater|more than|"
                          r"above|\bover\b|exceed", re.IGNORECASE)
_UPPER_WORDS = re.compile(r"≤|<|or (?:less|lower|below|younger)|not more than|no more than|maximum|up to|less than|"
                          r"below|\bunder\b|lower than", re.IGNORECASE)


def _direction_contradicts_words(raw: str, props: list[CriterionProps]) -> bool:
    """One numeric bound whose direction the clause's comparator words contradict ("Under 18 years old" stored as
    age >= 18). Only when the words point one way; strictness wording ("< or =") is not a conflict."""
    nums = [p for p in props if isinstance(p.value, (int, float)) and p.operator in (">", ">=", "<", "<=")]
    if len(nums) != 1:
        return False
    if re.search(r"\d\s*(?:≤|≥|<|>|=<|=>)\s*[A-Za-z(]", raw):
        return False  # "15 ≤ eGFR": a comparator written before the name reverses the words; no verdict
    text = re.sub(r"(?:<|>)\s*(?:or\s*)?=|</=|>/=", lambda m: "≤" if m.group().startswith("<") else "≥", raw)
    # A negated comparator means the opposite word: "not exceeding" is ≤, "no less than" is ≥ (as the rules read them).
    text = re.sub(r"\b(?:must |should |shall |to )?(?:not|no|never)\s+(?:exceed\w*|more|greater|higher|above|over)\b"
                  r"(?:\s+than)?", " ≤ ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:must |should |shall |to )?(?:not|no|never)\s+(?:less|lower|below|under)\b(?:\s+than)?",
                  " ≥ ", text, flags=re.IGNORECASE)
    lower, upper = bool(_LOWER_WORDS.search(text)), bool(_UPPER_WORDS.search(text))
    if lower == upper:
        return False
    return (nums[0].operator in (">", ">=")) != lower


def clause_guard_refuses(text: str, kind: Kind, props: list[CriterionProps]) -> str | None:
    """Why a parsed clause must be refused ("bounds contradict clause kind", "absent without negation",
    "rate of change", "operator contradicts clause", "exception", "list continuation", "negated exclusion", "unencoded negation", "subgroup scope"), or None."""
    from trialgraph.criteria.rules import _NEGATED_RRT, _TRAILING_CONNECTOR

    if _bounds_contradict_kind(kind, props):
        return "bounds contradict clause kind"
    raw = " ".join(text.replace("\\", "").split())
    if _SCOPE.search(raw):
        return "subgroup scope"
    if any(p.operator == "absent" for p in props) and not (_NEGATION.search(raw) or _non_negates(raw, props)):
        return "absent without negation"  # nothing in the clause negates: the extraction inverted it
    if any(isinstance(p.value, (int, float)) for p in props) and _CHANGE.search(raw):
        return "rate of change"  # a threshold on a decline or change is not a threshold on the level
    if _direction_contradicts_words(raw, props):
        return "operator contradicts clause"
    t = _NEGATED_RRT.sub(" ", _BENIGN.sub(" ", " ".join(text.replace("\\", "").split())))
    if _EXCEPTION.search(t):
        return "exception"
    trailing = re.search(r"\b(or|and|and/or)\s*[:;,.]?\s*$", t.strip(), re.IGNORECASE)
    if trailing and _TRAILING_CONNECTOR.search(t):
        # "A; or" in an inclusion list makes A one alternative; "A; and" in an exclusion list makes A one of
        # several conditions that exclude together. The other two are list punctuation: the parts stand alone.
        word = trailing.group(1).lower()
        if (kind == "inclusion" and word in ("or", "and/or")) or (kind == "exclusion" and word in ("and", "and/or")):
            return "list continuation"
    if kind == "exclusion":
        return "negated exclusion" if (_NEGATION.search(t) or _NEGATED_COMPARATOR.search(t)) else None
    rest = _NEGATED_COMPARATOR.sub(" ", t)
    if _NEGATION.search(rest) and not any(p.operator in ("absent", "!=") for p in props):
        return "unencoded negation"
    return None


def _finish(props: list[CriterionProps], kind: Kind, evidence: Evidence) -> list[CriterionProps]:
    if "(scope:" in (evidence.section or ""):
        return _unparsed(kind, evidence, props[0].parser if props else None)  # a cohort's criterion, not the trial's
    props = [_uln_from_text(p) for p in props]  # before the guard: a recovered xULN number is checked like any other
    if props and props[0].parse_status == "parsed" and clause_guard_refuses(evidence.quote, kind, props):
        return _unparsed(kind, evidence, props[0].parser)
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
