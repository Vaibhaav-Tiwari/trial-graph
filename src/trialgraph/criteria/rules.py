"""Rules-first criterion parser: deterministic patterns for high-volume, numeric and yes/no clauses.

A clause is parsed only when every word in it is explained: a known variable name, a comparator, a number with
a unit, a range, a connector, or a listed qualifier ("at screening", "serum"). Any word left over means the
rule matched only part of the clause, and the clause is returned unparsed. Nothing is guessed:

- a number without a unit is unparsed, except for variables whose scale has one unit by definition
  (ECOG score, Karnofsky %, BMI kg/m2, eGFR mL/min/1.73m2);
- an operator keeps the direction written in the clause, for inclusion and exclusion alike;
- several criteria in one clause are split only when the split keeps the clause's logic: "A and B" in an
  inclusion clause, "A or B" in an exclusion clause. A range inside an exclusion clause is not split.

``parse_rules`` returns None when no rule keyword occurs in the clause, which hands it to the extractor.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from trialgraph.contracts import CONFIDENCE_MIN, Category, CriterionProps, Evidence, Kind, Operator
from trialgraph.criteria.concepts import load_concepts
from trialgraph.criteria.units import normalize_unit, to_canonical

UNPARSED_CONFIDENCE = 0.5
assert UNPARSED_CONFIDENCE < CONFIDENCE_MIN

# Variables whose scale has one unit by definition, so a bare number is not ambiguous.
IMPLICIT_UNITS = {"ecog": "score", "karnofsky": "%", "bmi": "kg/m2", "egfr": "mL/min/1.73m2"}

# Variables the numeric rules handle (keys of concepts.json with a numeric scale).
NUMERIC_VARIABLES = (
    "age", "bmi", "ecog", "karnofsky", "egfr", "creatinine", "bilirubin", "alt", "ast", "glucose",
    "hemoglobin", "hba1c", "platelets", "anc", "uacr", "upcr", "potassium", "bicarbonate", "sbp", "dbp", "crcl",
    "calcium", "ipth", "phosphorus", "albumin", "ferritin", "tsat", "weight",
)

# Extra spellings the rules recognize beyond concepts.json (inflections and short forms).
_EXTRA_NAMES = {
    "age": ["age"],
    "platelets": ["platelet count", "platelet"],
    "hemoglobin": ["hemoglobin", "haemoglobin"],
    "alt": ["alanine aminotransferase", "alanine transaminase"],
    "ast": ["aspartate aminotransferase", "aspartate transaminase"],
    "egfr": ["estimated glomerular filtration rate"],
    "sbp": ["systolic blood pressure"],
    "dbp": ["diastolic blood pressure"],
    "calcium": ["Ca"],
}

# Clauses that name a requirement without a checkable threshold. They are recognized (so not sent to the
# extractor) and left unparsed.
_VAGUE = re.compile(
    r"\badequate (?:organ|renal|hepatic|liver|bone marrow|hematologic|haematologic) function\b"
    r"|\bclinically significant (?:laboratory|lab) abnormalit",
    re.IGNORECASE,
)

# Phrases that qualify when or how a value is measured without changing the threshold.
_QUALIFIERS = [
    r"at (?:the )?time of (?:screening|consent|(?:signing )?(?:the )?informed consent|randomi[sz]ation|enrol?lment)",
    r"on the (?:date|day) of (?:signing )?(?:the )?(?:informed consent|consent)(?: form)?",
    r"at (?:the )?screen(?:ing)?/visit \d+",
    r"\(visit \d+\)",
    (r"(?:at|during|prior to|before) (?:the )?(?:screening|screen|randomi[sz]ation|enrol?lment|baseline)"
    r"(?: visit| period)?"),
    (r"within (?:the )?(?:last |past )?\d+ (?:days|weeks|months) (?:of|prior to|before) (?:the )?"
    r"(?:screening|randomi[sz]ation|enrol?lment)(?: visit)?"),
    r"on (?:at least )?(?:two|2) (?:consecutive )?(?:occasions|measurements|visits|determinations)",
    r"(?:according to|by|using) (?:the )?(?:ckd[- ]?epi|mdrd)(?: formula| equation)?",
    r"(?:ckd[- ]?epi|mdrd)(?: formula| equation)?",
    r"(?:by |using )?(?:the )?chronic kidney disease epidemiology collaboration(?: equation| formula)?",
    # The estimating equation is a measurement detail; the threshold and variable stay the same.
    (r"\(?(?:as )?(?:calculated |estimated |determined |assessed |measured )?(?:by|using|with|based on|per)"
     r" (?:the )?(?:[a-z0-9(),-]+ ){0,12}?(?:equations?|formula|method|calculation)\)?"),
    r"\(?(?:mdrd,? )?modification of diet in renal disease(?: study group)?(?: \(mdrd\))?\)?",
    (r"\(?(?:calculated |estimated |determined )?(?:according to|by|using|per|with) (?:the )?(?:bedside |modified )?"
     r"schwartz(?: formula| equation)?\)?"),
    r"\(?inclusive\)?",
    r",?\s*(?:gender is not limited|no gender limit\w*|there will be no upper age limit|no upper age limit)",
    r"within (?:the )?(?:past|last|prior|previous) \d+ (?:days|weeks|months)",
    r"\(?(?:per |by |at )?(?:the )?(?:local or central|central or local|central|local) laborator(?:y|ies)(?: values?)?\)?",
    r"at screening and baseline",
    r"as determined at screening",
    r"laboratory values?",
    r"within the range",
]
_QUALIFIER_RE = re.compile("|".join(f"(?:{q})" for q in _QUALIFIERS), re.IGNORECASE)

# Words that carry no criterion content around a threshold.
_FILLER = {
    "a", "an", "the", "of", "with", "has", "have", "had", "must", "be", "is", "are", "was", "were", "level",
    "levels", "value", "values", "count", "serum", "plasma", "blood", "total", "patients", "patient",
    "subjects", "subject", "participants", "participant", "screening", "at", "visit", "estimated", "any",
    "aged", "old", "glomerular", "filtration", "rate", "egfr", "_ckd-epi", "using", "according", "to", "by",
    "formula", "equation", "screen", "during", "adult", "adults", "baseline", "gfr", "calculated", "acr", "pcr",
}
_ALL_SEXES = re.compile(r"\b(?:men|males?) (?:and|or) (?:women|females?)\b|\b(?:women|females?) (?:and|or) (?:men|males?)\b",
                        re.IGNORECASE)

_OPS: list[tuple[str, Operator]] = [
    ((r"greater than or equal to|greater or equal to|greater or equal than|more or equal than|more or equal to"
      r"|higher or equal to|higher than or equal to|more than or equal to|at least|not less than"
     r"|no less than|≥|>\s*or\s*=|>=|=>|>/="), ">="),
    ((r"less than or equal to|less or equal to|lower than or equal to|not more than|no more than|must not exceed|not exceed"
     r"|not exceeding|not greater than|no greater than|≤|<\s*or\s*=|<=|=<|</="), "<="),
    (r"greater than|more than|higher than|above|exceeding|over|>|＞|˃", ">"),
    (r"less than|lower than|below|under|<|＜|˂", "<"),
]
_OP_RE = re.compile("|".join(f"(?P<op{i}>{p})" for i, (p, _) in enumerate(_OPS)), re.IGNORECASE)
_POST_RE = re.compile(r"\b(?:or|and) (?:more|greater|higher|above|older)\b|\bor (?:less|lower|below|younger)\b", re.IGNORECASE)
_NUM_RE = re.compile(r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d+)?)")
_FLIP: dict[str, Operator] = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}


@dataclass
class _Tok:
    kind: str  # "op", "num", "sep", "conn", "word"
    text: str
    value: float | None = None
    unit: str | None = None
    op: Operator | None = None


_ESTIMATED_GFR = re.compile(r"ckd[- ]?epi|mdrd|schwartz|ckid|modification of diet|epidemiology collaboration"
                            r"|\bestimated\b|\bcalculated\b", re.IGNORECASE)


def _clean(text: str) -> str:
    t = html.unescape(text.replace("\\", "")).replace("’", "'")
    t = re.sub(r"milliequivalents?/l", "mEq/L", t, flags=re.IGNORECASE)
    t = re.sub(r"(?<=/)1,73(?=\s*m)", "1.73", t)  # decimal comma in the BSA term
    if not re.search(r"\bage[ds]?\b", t, re.IGNORECASE):
        t = re.sub(r"\byears?[- ]old\b", "years of age", t, flags=re.IGNORECASE)  # "18 years old" names the age
    t = re.sub(r"\(\s*(?:>=|<=|≥|≤|<|>)\s*\)", " ", t)  # "greater than or equal to (>=) 15": the operator twice
    # "Glomerular filtration rate (calculated according to Schwartz)" is an estimated GFR by definition. Read GFR as
    # eGFR only when the clause names an estimating equation or says estimated/calculated, never when it says
    # measured, or names Cockcroft-Gault (which estimates creatinine clearance).
    if _ESTIMATED_GFR.search(t) and not re.search(r"measured|cockcroft|creatinine clearance", t, re.IGNORECASE):
        t = re.sub(r"(?<![A-Za-z])(?:glomerular filtration rate|GFR)(?![A-Za-z])(?!\s*(?:calculator|estimat|equation))", "eGFR", t, flags=re.IGNORECASE)
        t = re.sub(r"\bestimated eGFR\b", "eGFR", t, flags=re.IGNORECASE)
    # "500 mg/g creatinine": the ratio's denominator, not a creatinine threshold.
    t = re.sub(r"((?:mg|mcg|ug|µg|μg)/(?:g|mg))\s+(?:of\s+)?creatinine\b", r"\1", t, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", t).strip()


def _names() -> list[tuple[str, str]]:
    """(name, variable) pairs, longest name first, for the numeric variables."""
    concepts = load_concepts()
    pairs: list[tuple[str, str]] = []
    for var in NUMERIC_VARIABLES:
        c = concepts[var]
        for name in {var, c.label, *c.synonyms, *_EXTRA_NAMES.get(var, [])}:
            # "years of age" carries the unit; the rules read "18 years" as the value and "age" as the name.
            if not name.lower().startswith("years"):
                pairs.append((name, var))
    return sorted(set(pairs), key=lambda p: -len(p[0]))


def _name_re(name: str) -> re.Pattern[str]:
    flags = 0 if (len(name) <= 4 and name.upper() == name and name.isalpha()) else re.IGNORECASE
    if name in ("Hb", "Hgb", "K+", "Ca"):
        flags = 0
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", flags)


_NAME_RES: list[tuple[re.Pattern[str], str]] | None = None


def _mentions(text: str) -> list[tuple[int, int, str]]:
    global _NAME_RES
    if _NAME_RES is None:
        _NAME_RES = [(_name_re(n), v) for n, v in _names()]
    taken: list[tuple[int, int, str]] = []
    for rx, var in _NAME_RES:
        for m in rx.finditer(text):
            if any(m.start() < e and s < m.end() for s, e, _ in taken):
                continue
            taken.append((m.start(), m.end(), var))
    return sorted(taken)


def _take_unit(words: list[str], i: int) -> tuple[str | None, int]:
    """Longest run of words from ``i`` that spells a known unit; (unit, next index)."""
    best: tuple[str | None, int] = (None, i)
    for j in range(i + 1, min(len(words), i + 8) + 1):
        unit = normalize_unit(" ".join(words[i:j]))
        if unit is not None:
            best = (unit, j)
    return best


RESTATE_TOLERANCE = 0.02


def _restatements(body: str, var: str | None) -> tuple[str, list[_Tok]] | None:
    """Replace "(> 79 mg/mmol)" after a threshold by a marker; None when a restatement can't be checked."""
    found: list[_Tok] = []

    def sub(m: re.Match[str]) -> str:
        inner = _tokens(m.group(1), None)
        if inner and [x.kind for x in inner] in (["num"], ["op", "num"]) and inner[-1].unit:
            found.append(_Tok("restate", m.group(0), value=inner[-1].value, unit=inner[-1].unit,
                              op=inner[0].op if inner[0].kind == "op" else None))
            return f" RESTATE{len(found) - 1} "
        return m.group(0)

    s = re.sub(r"\(([^()]*\d[^()]*)\)", sub, body)
    if found and var is None:
        return None
    return s, found


def _agrees(var: str, num: _Tok, alt: _Tok) -> bool:
    a = to_canonical(var, num.value, num.unit) if num.unit else None
    b = to_canonical(var, alt.value, alt.unit)
    if a is None or b is None or a[1] != b[1]:
        return False
    return abs(a[0] - b[0]) <= RESTATE_TOLERANCE * max(abs(a[0]), abs(b[0]))


def _tokens(body: str, var: str | None = None) -> list[_Tok] | None:
    """Tokenize a segment body; None when a content word is left over.

    A value restated in another unit in brackets ("UACR > 700 mg/g (> 79 mg/mmol)") is accepted only when both
    convert to the same canonical value within ``RESTATE_TOLERANCE`` (and the same operator, if one is given).
    """
    restated = _restatements(body, var)
    if restated is None:
        return None
    body, alts = restated
    s = _QUALIFIER_RE.sub(" ", body)
    s = _ALL_SEXES.sub(" ", s)
    s = _POST_RE.sub(lambda m: " POSTGE " if re.search(r"more|greater|higher|above|older", m.group(), re.IGNORECASE)
                     else " POSTLE ", s)
    s = _OP_RE.sub(lambda m: f" OP{next(i for i, g in enumerate(m.groups()) if g)} ", s)
    s = _NUM_RE.sub(r" \1 ", s)
    s = re.sub(r"(?<=\d) ?- ?(?=\d)", " - ", s)
    s = re.sub(r"[()\[\],;:.]+(?=\s|$)|(?<=\s)[()\[\]]+|^[()\[\]]+", " ", s)
    words = s.split()
    out: list[_Tok] = []
    i = 0
    while i < len(words):
        w = words[i]
        low = w.lower()
        if re.fullmatch(r"RESTATE\d+", w):
            alt = alts[int(w[7:])]
            prev_op = out[-2].op if len(out) >= 2 and out[-2].kind == "op" else None
            if (not out or out[-1].kind != "num" or var is None or not _agrees(var, out[-1], alt)
                    or (alt.op is not None and alt.op != prev_op)):
                return None
        elif re.fullmatch(r"OP\d", w):
            out.append(_Tok("op", w, op=_OPS[int(w[2])][1]))
        elif w in ("POSTGE", "POSTLE"):
            out.append(_Tok("post", w, op=">=" if w == "POSTGE" else "<="))
        elif _NUM_RE.fullmatch(w):
            unit, j = _take_unit(words, i + 1)
            out.append(_Tok("num", w, value=float(w.replace(",", "")), unit=unit))
            i = j
            continue
        elif low in ("-", "to", "between", "from"):
            out.append(_Tok("sep", low))
        elif low in ("and", "or", "and/or", "plus"):
            out.append(_Tok("conn", low))
        elif low in _FILLER or not re.search(r"[a-z0-9]", low):
            pass
        else:
            unit, j = _take_unit(words, i)
            if unit is not None and out and out[-1].kind == "num" and out[-1].unit is None:
                out[-1].unit = unit
                i = j
                continue
            return None
        i += 1
    return out


@dataclass
class _Bound:
    op: Operator
    value: float
    unit: str | None


def _threshold(toks: list[_Tok], kind: Kind) -> list[_Bound] | None:
    """The bounds a token run states, or None when it is not one of the accepted shapes."""
    t = [x for x in toks if not (x.kind == "sep" and x.text in ("between", "from"))]
    shape = " ".join(x.kind if x.kind != "sep" else "sep" for x in t)
    if shape == "op num":
        return [_Bound(t[0].op, t[1].value, t[1].unit)]
    if shape == "num post":
        return [_Bound(t[1].op, t[0].value, t[0].unit)]
    if shape in ("num sep num", "num conn num") and (shape == "num sep num" or t[1].text == "and"):
        if kind == "exclusion":
            return None
        lo, hi = t[0], t[2]
        if lo.unit and hi.unit and lo.unit != hi.unit:
            return None
        unit = hi.unit or lo.unit
        if lo.value >= hi.value:
            return None
        return [_Bound(">=", lo.value, unit), _Bound("<=", hi.value, unit)]
    if shape in ("num conn op num", "num sep op num") and (t[1].kind == "sep" or t[1].text == "and"):
        # "between 15 and < 60": the lower bound is inclusive, the upper one is as written.
        if kind == "exclusion" or t[2].op not in ("<", "<="):
            return None
        lo, hi = t[0], t[3]
        if (lo.unit and hi.unit and lo.unit != hi.unit) or lo.value >= hi.value:
            return None
        unit = hi.unit or lo.unit
        return [_Bound(">=", lo.value, unit), _Bound(t[2].op, hi.value, unit)]
    if shape == "op num sep op num":
        # "of ≥15 to <60"
        if kind == "exclusion" or t[0].op not in (">", ">=") or t[3].op not in ("<", "<="):
            return None
        lo, hi = t[1], t[4]
        if (lo.unit and hi.unit and lo.unit != hi.unit) or lo.value >= hi.value:
            return None
        unit = hi.unit or lo.unit
        return [_Bound(t[0].op, lo.value, unit), _Bound(t[3].op, hi.value, unit)]
    if shape == "op num conn op num":
        if (kind == "inclusion" and t[2].text != "and") or (kind == "exclusion" and t[2].text != "or"):
            return None
        a, b = t[1], t[4]
        if a.unit and b.unit and a.unit != b.unit:
            return None
        unit = b.unit or a.unit
        return [_Bound(t[0].op, a.value, unit), _Bound(t[3].op, b.value, unit)]
    return None


def _unparsed(kind: Kind, evidence: Evidence, category: Category = "other") -> list[CriterionProps]:
    return [CriterionProps(kind=kind, category=category, parse_status="unparsed",
                           confidence=UNPARSED_CONFIDENCE, parser="rules", evidence=evidence)]


def _parsed(kind: Kind, evidence: Evidence, variable: str, op: Operator, value, unit) -> CriterionProps:
    return CriterionProps(kind=kind, category=load_concepts()[variable].category, parse_status="parsed",
                          confidence=1.0, variable=variable, operator=op, value=value, unit=unit,
                          parser="rules", evidence=evidence)


_CKD_DESCRIPTOR = re.compile(
    r"\b(?:(?:a )?diagnosis of |diagnosed with )?(?:chronic kidney disease|ckd)(?! epidemiology)(?![- ]?epi)(?: \(ckd\))?"
    r"(?: patients)?(?:,? (?:defined as|as defined by|with))?\b",
    re.IGNORECASE,
)


# --- yes/no rules -----------------------------------------------------------------------------------------

_PREG = r"pregnan(?:t|cy)"
_LACT = r"lactating|lactation|breast-?feeding|nursing"
_SEX_ONLY = r"^(?:(?:men|males?) (?:or|and) (?:women|females?)|(?:women|females?) (?:or|and) (?:men|males?)" \
    r"|(?:male|female)(?: sex)?(?: at birth)?)[.;]?$"
_YESNO_KEYWORDS = re.compile(rf"{_PREG}|{_LACT}|contracept|birth[- ]control|{_SEX_ONLY}", re.IGNORECASE)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9'-]*", text.lower())


def _only(words: list[str], allowed: set[str]) -> bool:
    return all(w in allowed for w in words)


def _yes_no(text: str, kind: Kind, evidence: Evidence) -> list[CriterionProps] | None:
    """Pregnancy, breastfeeding, pregnancy test, contraception and sex clauses."""
    low = text.lower().strip(" .;")
    words = _words(low)
    if re.fullmatch(r"(?:men|males?) (?:or|and) (?:women|females?)|(?:women|females?) (?:or|and) (?:men|males?)", low):
        return [_parsed(kind, evidence, "sex", "==", "all", None)]
    m = re.fullmatch(r"(male|female)(?: sex)?(?: at birth)?", low)
    if m:
        return [_parsed(kind, evidence, "sex", "==", m.group(1), None)]
    if "negative" in words and "pregnancy" in words and "test" in words and kind == "inclusion":
        allowed = {"negative", "serum", "urine", "pregnancy", "test", "result", "females", "female", "women",
                   "of", "childbearing", "child-bearing", "child", "bearing", "potential", "wocbp", "all", "must",
                   "have", "a", "at", "screening", "for", "subjects", "patients", "in"}
        if _only(words, allowed):
            return [_parsed(kind, evidence, "pregnancy_test", "==", "negative", None)]
        return None
    if re.search(r"contracept|birth[- ]control", low):
        allowed = {"effective", "adequate", "highly", "acceptable", "reliable", "method", "methods", "of",
                   "contraception", "contraceptive", "contraceptives", "use", "must", "agree", "to", "in",
                   "women", "child-bearing", "childbearing", "age", "potential", "wocbp", "female", "females",
                   "patients", "subjects"}
        if kind == "inclusion" and _only(words, allowed):
            return [_parsed(kind, evidence, "contraception", "present", None, None)]
        return None
    if re.search(rf"{_PREG}|{_LACT}", low) and kind == "exclusion":
        allowed = {"pregnant", "pregnancy", "lactating", "lactation", "breastfeeding", "breast-feeding",
                   "nursing", "women", "woman", "females", "female", "who", "are", "or", "patients", "subjects",
                   "current", "currently"}
        if not _only(words, allowed) or "and" in words:
            return None
        out: list[CriterionProps] = []
        for w in words:
            var = "pregnancy" if re.fullmatch(_PREG, w) else "breastfeeding" if re.fullmatch(_LACT, w) else None
            if var and all(p.variable != var for p in out):
                out.append(_parsed(kind, evidence, var, "present", None, None))
        return out
    return None


# --- entry point ------------------------------------------------------------------------------------------


def parse_rules(text: str, kind: Kind, evidence: Evidence) -> list[CriterionProps] | None:
    """Criteria parsed from one clause; unparsed when a rule matches only partly; None when no rule applies."""
    t = _clean(text)
    if _VAGUE.search(t):
        return _unparsed(kind, evidence)
    if _YESNO_KEYWORDS.search(t):
        return _yes_no(t, kind, evidence) or _unparsed(kind, evidence)
    mentions = _mentions(t)
    if not mentions:
        return None
    if any(var == "egfr" for _s, _e, var in mentions):
        # "Chronic kidney disease patients (eGFR < 60 ...)": the population name around an eGFR threshold.
        t = _CKD_DESCRIPTOR.sub(" ", t)
        mentions = _mentions(t)

    # One group per run of mentions of the same variable ("alanine aminotransferase (ALT)").
    groups: list[tuple[str, int, int]] = []  # (variable, first mention start, last mention end)
    for s, e, var in mentions:
        if groups and groups[-1][0] == var and _tokens(t[groups[-1][2]:s]) == []:
            groups[-1] = (var, groups[-1][1], e)
        else:
            groups.append((var, s, e))
    category = load_concepts()[groups[0][0]].category if len({g[0] for g in groups}) == 1 else "other"

    lead = _tokens(t[: groups[0][1]], groups[0][0])
    if lead and kind == "inclusion" and all(x.kind == "conn" and x.text == "and" for x in lead):
        lead = []  # "Participants with CKD and eGFR ...": the descriptor was dropped, its "and" goes too
    if lead is None:
        return _unparsed(kind, evidence, category)
    segments: list[tuple[str, list[_Tok]]] = []
    for i, (var, _s, e) in enumerate(groups):
        end = groups[i + 1][1] if i + 1 < len(groups) else len(t)
        toks = _tokens(t[e:end], var)
        if toks is None:
            return _unparsed(kind, evidence, category)
        segments.append((var, toks))

    # A leading threshold belongs to the first variable: "30 < eGFR" is egfr > 30; "≥ 18 years of age" is >= 18.
    lead_bounds: list[_Bound] = []
    if lead:
        shape = " ".join(x.kind for x in lead)
        if shape == "num op":
            lead_bounds = [_Bound(_FLIP[lead[1].op], lead[0].value, lead[0].unit)]
        else:
            lead_bounds = _threshold(lead, kind) or []
        if not lead_bounds:
            return _unparsed(kind, evidence, category)
        if len(lead_bounds) > 1 and any(x.kind != "conn" for x in segments[0][1]):
            return _unparsed(kind, evidence, category)  # a range before the name and more after it

    allowed_conn = "and" if kind == "inclusion" else "or"
    results: list[tuple[str, list[_Bound]]] = []
    pending: list[str] = []  # variables waiting for a shared threshold ("AST and ALT < 3 x ULN")
    for idx, (var, toks) in enumerate(segments):
        conn = None
        if idx + 1 < len(segments) and toks and toks[-1].kind == "conn":
            conn = toks[-1].text
            toks = toks[:-1]
        if idx + 1 < len(segments) and conn not in (allowed_conn, None):
            return _unparsed(kind, evidence, category)
        if idx + 1 < len(segments) and conn is None:
            return _unparsed(kind, evidence, category)
        if not toks and idx + 1 < len(segments):
            pending.append(var)
            continue
        bounds = _threshold(toks, kind) if toks else []
        if idx == 0 and lead_bounds:
            if bounds is None or (bounds and kind == "exclusion"):
                return _unparsed(kind, evidence, category)
            unit = next((b.unit for b in (*bounds, *lead_bounds) if b.unit), None)
            bounds = [_Bound(b.op, b.value, b.unit or unit) for b in (*lead_bounds, *bounds)]
        if not bounds:
            return _unparsed(kind, evidence, category)
        for v in (*pending, var):
            results.append((v, bounds))
        pending = []
    if pending:
        return _unparsed(kind, evidence, category)

    out: list[CriterionProps] = []
    for var, bounds in results:
        for b in bounds:
            unit = b.unit or IMPLICIT_UNITS.get(var)
            if unit is None or to_canonical(var, b.value, unit) is None:
                return _unparsed(kind, evidence, category)
            out.append(_parsed(kind, evidence, var, b.op, b.value, unit))
    return out



# --- eGFR component rule ------------------------------------------------------------------------------------
#
# Many CKD clauses state the eGFR threshold inside a larger condition: "CKD stage 3-4 (eGFR 15-59 mL/min/1.73m2)",
# "Diagnosed with CKD stage 3 or 4, with eGFR of 15-59". When the parts of an inclusion clause are joined by
# "and" ("with", a comma, brackets), every part is a required condition, so the eGFR part holds on its own; in an
# exclusion clause joined by "or", any part alone excludes. The rule emits only that eGFR part, and only when:
# - the part parses completely by the rules above (units, operators, ranges in exclusion still refused);
# - the clause has no "or" (inclusion) or "and"/"with" (exclusion) outside the part, except inside a stage list
#   such as "stage 3 or 4";
# - the clause has no conditional, permissive or rate-of-change wording and doesn't end with a list connector.
# The other parts are not represented; the whole clause stays in the evidence quote.

_COMPONENT_REFUSE = re.compile(
    # Negation turns the requirement around ("must not have an eGFR < 45"): never read the eGFR part alone.
    r"\b(?:not|no|never|none|neither|nor|without|absence|absent|free of|excluding)\b|n't\b|"
    r"\b(?:if|unless|when|where|whereas|allowed|permitted|except|either|one of|following|history|prior|previous|"
    r"(?:for|in) (?:participants|patients|subjects) with|for (?:children|adults|women|men|those|participants|patients|"
    r"subjects)|once|cohorts?|groups?|part [a-z])\b|declin|decreas|reduction|change|variab|slope|drop|\bloss\b|increas",
    re.IGNORECASE,
)
# A negation whose object is dialysis, renal replacement or transplant ("not on dialysis", "no expected need for
# dialysis") scopes over that object, not over eGFR; it is removed before the refusal check. Any other negation
# still refuses the clause.
_NEGATED_RRT = re.compile(
    r"\b(?:not|no|without)\b(?:\s+(?:yet|currently|been|expected|receiving|requiring|required|require|on|in|need|"
    r"for|to|start|starting|undergoing|chronic|maintenance|regular|any))*\s+(?:renal\s+|kidney\s+)?(?:dialy\w*|"
    r"hemodialy\w*|haemodialy\w*|renal replacement therapy|rrt|kidney transplant\w*|transplant\w*)\b",
    re.IGNORECASE,
)


def _refused(text: str) -> bool:
    """True when a clause-level word makes reading the eGFR part alone unsafe (see _COMPONENT_REFUSE)."""
    return bool(_COMPONENT_REFUSE.search(_NEGATED_RRT.sub(" ", text)))


_TRAILING_CONNECTOR = re.compile(r"\b(?:or|and|and/or)\s*[:;,.]?\s*$", re.IGNORECASE)
_STAGE_LIST = re.compile(
    r"\b(?:stages?\s+)?(?:g?[0-9][ab]?|[ivx]+)\s*(?:,\s*(?:g?[0-9][ab]?|[ivx]+)\s*)*(?:,?\s*(?:or|and|to)\s+)"
    r"(?:stage\s+)?(?:g?[0-9][ab]?|[ivx]+)\b",
    re.IGNORECASE,
)


def _outside_words(text: str) -> set[str]:
    text = re.sub(r"\bwith or without\b", " ", text, flags=re.IGNORECASE)  # no constraint either way
    return set(re.findall(r"[a-z]+(?:/[a-z]+)?", _STAGE_LIST.sub(" ", text).lower()))


def _unit_follows(rest: str) -> bool:
    """True when the text after a cut starts with a unit, or with a word that looks like one (a known unit with
    a trailing period, or a misspelt one such as "ml/m2" or "cc/minute")."""
    words = [w.strip(".:") for w in re.sub(r"[()\[\],;]", " ", rest).split()]
    if words and (re.search(r"/|^(?:ml|mls|cc|mg|g|m2|millilit|milliliter)", words[0], re.IGNORECASE)):
        return True
    return any(normalize_unit(" ".join(words[:n])) for n in range(1, min(6, len(words)) + 1))


def parse_egfr_component(text: str, kind: Kind, evidence: Evidence) -> list[CriterionProps] | None:
    """The eGFR part of a compound clause, when it holds on its own (see above); None otherwise."""
    t = _clean(text)
    if _refused(t) or _TRAILING_CONNECTOR.search(t):
        return None
    best: tuple[int, int, list[CriterionProps]] | None = None
    for s, e, var in _mentions(t):
        if var != "egfr":
            continue
        # A number before the name starts the part only with a comparator between them ("15 ≤ eGFR"), never a
        # stage list ("stage 3-4 (eGFR ...").
        starts = [s] + [i for i in range(max(0, s - 40), s)
                        if t[i].isdigit() and (i == 0 or not (t[i - 1].isalnum() or t[i - 1] in ".,"))
                        and _OP_RE.search(t[i:s]) and not re.search(r"-|\bto\b|\band\b", t[i:s])]
        ends = [j for j in range(e + 1, min(len(t), e + 160) + 1) if j == len(t) or t[j] in " ,;)]"]
        for a in starts:
            for b in ends:
                if _unit_follows(t[b:]):
                    continue  # cut before its written unit: the implicit unit would be a guess
                props = parse_rules(t[a:b], kind, evidence)
                if not props or any(p.parse_status != "parsed" or p.variable != "egfr" for p in props):
                    continue
                if best is None or (b - a) > (best[1] - best[0]):
                    best = (a, b, props)
    if best is None:
        return None
    a, b, props = best
    rest = t[:a] + " " + t[b:]
    if any(v == "egfr" for _s, _e, v in _mentions(rest)) or re.search(r"1[.,]73|ml\s*/\s*min", rest, re.IGNORECASE):
        return None  # another eGFR value outside the part: reading one of them alone could drop a bound
    outside = _outside_words(rest)
    blocked = {"or", "and/or"} if kind == "inclusion" else {"and", "with", "plus", "and/or"}
    if outside & blocked:
        return None
    return props
