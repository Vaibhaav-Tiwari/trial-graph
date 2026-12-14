"""Amendments per variable (Shape A W5.2): how a trial's eligibility criteria changed between versions.

Each eligibility state of a trial (version 0 and every version that changed eligibility, from the history store)
is split with ``criteria.split_clauses`` and normalized with the same W2 normalizer as the current records. Two
consecutive states are compared only when no eligibility version between them is missing, so a change is never
dated to the wrong version. The diff is per (variable, kind):

- "added" / "removed": the variable appears in only one of the two states;
- "threshold_changed": both have it, with different bounds; ``before_value``/``after_value`` describe them in
  canonical units ("egfr >= 30 mL/min/1.73m2" becomes ">= 30 mL/min/1.73m2");
- "uncertain": an apparent add/remove that may not be one. Either the other state has an unparsed clause of either
  kind that mentions the variable (it may only have moved into a clause the normalizer can't read, or to the other
  list with its polarity flipped), or the other state splits its criteria by cohort (a cohort's clauses are not
  read), or the variable is not in the concept table (an extractor slug, which can change when a clause is merely
  reworded; any change to a slug is uncertain). Shown with that caveat, never counted as an amendment.

Before that, a variable is dropped from the diff when both states admit the same set of patients for it: inclusion
"BP <= 155/95" and exclusion "SBP > 155 or DBP > 95" are one rule written in two lists. And two states whose texts
differ only in whitespace, list markers or numbering have no changes.

No arithmetic is done on values: they are compared as the normalizer stored them.
"""

from __future__ import annotations

import itertools
import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from trialgraph.contracts import Amendment, CriterionProps, Evidence, Kind, canonical_value
from trialgraph.coverage import default_history_dir, eligibility_versions
from trialgraph.criteria.concepts import load_concepts
from trialgraph.criteria.split import split_clauses_scoped

Normalize = Callable[[str, Kind, Evidence], list[CriterionProps]]
COUNTED = ("added", "removed", "threshold_changed")


@dataclass(frozen=True)
class RawState:
    version: int
    date: date
    text: str


@dataclass
class NormalizedState:
    nct_id: str
    version: int
    date: date
    bounds: dict[tuple[str, str], set[tuple[str, str, str]]] = field(default_factory=dict)  # (var, kind) -> bounds
    quotes: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    unparsed: list[tuple[str, str]] = field(default_factory=list)  # (kind, clause)
    scoped: bool = False  # criteria split by cohort: some clauses hold only for a cohort and are not read
    text_key: str = ""  # the text without whitespace, list markers or numbering


def _text_of(path: Path) -> str:
    study = json.loads(path.read_text())["study"]
    return ((study.get("protocolSection") or {}).get("eligibilityModule") or {}).get("eligibilityCriteria") or ""


def eligibility_states(nct_id: str, *, history_dir: Path | None = None) -> list[tuple[RawState, RawState]]:
    """Consecutive pairs of eligibility states on disk with no eligibility version missing between them."""
    folder = (history_dir or default_history_dir()) / nct_id
    versions = eligibility_versions(folder)
    if not versions:
        return []
    dates = {c["version"]: c["date"] for c in json.loads((folder / "changes.json").read_text())["changes"]}
    pairs = []
    for a, b in itertools.pairwise(versions):
        pa, pb = folder / f"v{a}.json", folder / f"v{b}.json"
        if pa.is_file() and pb.is_file():
            pairs.append((RawState(a, date.fromisoformat(dates[a]), _text_of(pa)),
                          RawState(b, date.fromisoformat(dates[b]), _text_of(pb))))
    return pairs


def _describe(op: str, value, unit: str) -> str:
    if op in ("present", "absent"):
        return op
    return " ".join(x for x in (op, canonical_value(value), unit) if x)


def normalize_state(nct_id: str, version: int, day: date, text: str, *, normalize: Normalize) -> NormalizedState:
    state = NormalizedState(nct_id, version, day, text_key=text_key(text))
    for kind, clause, scope in split_clauses_scoped(text):
        state.scoped |= scope is not None
        if scope:  # a cohort's or an alternative's clause: never read as the whole trial's, whatever normalize does
            state.unparsed.append((kind, clause))
            continue
        section = f"eligibility (scope: {scope})" if scope else "eligibility"
        props = normalize(clause, kind, Evidence(nct_id=nct_id, quote=clause, section=section, version_date=day))
        if not props or props[0].parse_status != "parsed":
            state.unparsed.append((kind, clause))
            continue
        for p in props:
            key = (p.variable, p.kind)
            state.bounds.setdefault(key, set()).add((p.operator or "", canonical_value(p.value), p.unit or ""))
            if clause not in state.quotes.setdefault(key, []):
                state.quotes[key].append(clause)
    return state


def text_key(text: str) -> str:
    """The eligibility text with HTML, whitespace, punctuation, list markers and numbering removed."""
    from trialgraph.criteria.split import html_to_text

    t = html_to_text(text).lower()
    t = re.sub(r"(?m)^\s*(?:[*\-•>]+|\(?\d+\s?[.)]|\(?[a-z]\s?[.)]|[ivx]+\s?[.)])\s*", " ", t)
    # Comparators and decimal points carry meaning ("> 15" vs "≥ 15", "1.5" vs "15"): one symbol each, kept.
    for pat, sym in ((r"&gt;\s*=|>\s*(?:or\s*)?=|=>|≥|>/=", "≥"), (r"&lt;\s*=|<\s*(?:or\s*)?=|=<|≤|</=", "≤"),
                     (r"&gt;|>|＞", ">"), (r"&lt;|<|＜", "<")):
        t = re.sub(pat, sym, t)
    t = re.sub(r"(?<=\d)[.,](?=\d)", "d", t)  # a decimal point between digits stays (as a letter-safe mark)
    return re.sub(r"[^a-z0-9<>≤≥]+", "", t)


_EXTRA_NAMES = {"sbp": ("blood pressure", "BP"), "dbp": ("blood pressure", "BP"),
                "pregnancy_test": ("pregnancy test",), "age": ("years old", "years of age")}


def _names(variable: str) -> list[str]:
    c = load_concepts().get(variable)
    names = {variable, variable.replace("_", " "), *_EXTRA_NAMES.get(variable, ())}
    if c:
        names |= {c.label, *c.synonyms}
    return sorted(names, key=len, reverse=True)


def _mentioned_in_unparsed(variable: str, state: NormalizedState) -> bool:
    """An unparsed clause of either kind names the variable: a clause can move to the other list, polarity flipped."""
    rx = re.compile("|".join(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])" for n in _names(variable)),
                    re.IGNORECASE)
    return any(rx.search(clause) for _k, clause in state.unparsed)


# --- admitted set per variable -----------------------------------------------------------------------------------
#
# Which values of a variable a state lets in, from its inclusion bounds (all must hold) and exclusion bounds (none
# may hold). Values are compared as stored; nothing is computed from them. None when it can't be told (mixed units,
# a category outside a known two-value domain).

_DOMAINS = {"pregnancy_test": frozenset({"positive", "negative"}), "sex": frozenset({"male", "female"})}
_INF = float("inf")
Interval = tuple[float, bool, float, bool]  # (low, low closed, high, high closed)


def _interval(op: str, v: float) -> Interval | None:
    return {">": (v, False, _INF, False), ">=": (v, True, _INF, False), "<": (-_INF, False, v, False),
            "<=": (-_INF, False, v, True), "==": (v, True, v, True)}.get(op)


def _intersect(a: Interval, b: Interval) -> Interval | None:
    lo, lc = max((a[0], not a[1]), (b[0], not b[1]))
    hi, hc = min((a[2], a[3]), (b[2], b[3]))
    lc = not lc
    if lo > hi or (lo == hi and not (lc and hc)):
        return None
    return (lo, lc, hi, hc)


def _subtract(pieces: list[Interval], cut: Interval) -> list[Interval]:
    out = []
    for p in pieces:
        if _intersect(p, cut) is None:
            out.append(p)
            continue
        left = _intersect(p, (-_INF, False, cut[0], not cut[1])) if cut[0] > -_INF else None
        right = _intersect(p, (cut[2], not cut[3], _INF, False)) if cut[2] < _INF else None
        out += [x for x in (left, right) if x is not None]
    return sorted(out)


def _admitted(state: NormalizedState, variable: str):
    inc, exc = state.bounds.get((variable, "inclusion"), set()), state.bounds.get((variable, "exclusion"), set())
    bounds = [("inclusion", b) for b in inc] + [("exclusion", b) for b in exc]
    if not bounds:
        return "any"
    ops = {op for _, (op, _v, _u) in bounds}
    if ops <= {"present", "absent"}:
        allowed = {"present", "absent"}
        for kind, (op, _v, _u) in bounds:
            allowed &= {op} if kind == "inclusion" else {"present", "absent"} - {op}
        return frozenset(allowed)
    if variable in _DOMAINS and ops <= {"==", "!="}:
        allowed = set(_DOMAINS[variable])
        for kind, (op, v, _u) in bounds:
            v = str(v).lower()
            if v not in _DOMAINS[variable]:
                return None
            hit = {v} if op == "==" else _DOMAINS[variable] - {v}
            allowed &= hit if kind == "inclusion" else _DOMAINS[variable] - hit
        return frozenset(allowed)
    units = {u for _, (_o, _v, u) in bounds}
    if len(units) != 1:
        return None
    pieces: list[Interval] = [(-_INF, False, _INF, False)]
    for kind, (op, v, _u) in bounds:
        try:
            iv = _interval(op, float(v))
        except ValueError:
            return None
        if iv is None:
            return None
        if kind == "inclusion":
            pieces = [x for x in (_intersect(p, iv) for p in pieces) if x is not None]
        else:
            pieces = _subtract(pieces, iv)
    return (units.pop(), tuple(pieces))


def _render(bounds: set[tuple[str, str, str]]) -> str:
    return "; ".join(_describe(op, value, unit) for op, value, unit in sorted(bounds))


def diff_states(old: NormalizedState, new: NormalizedState, *, coverage: str) -> list[Amendment]:
    """The changes from ``old`` to ``new``, one Amendment per changed (variable, kind), dated at ``new``."""
    out: list[Amendment] = []
    if old.text_key and old.text_key == new.text_key:
        return out  # only whitespace, list markers or numbering changed
    for key in sorted(set(old.bounds) | set(new.bounds)):
        variable, kind = key
        b0, b1 = old.bounds.get(key), new.bounds.get(key)
        if b0 == b1:
            continue
        a0 = _admitted(old, variable)
        if a0 is not None and a0 == _admitted(new, variable):
            continue  # the same patients are admitted: the rule moved between the lists or was reworded
        concept = variable in load_concepts()
        if not concept:
            change = "uncertain"  # extractor slugs aren't stable identities across rewordings: never counted
        elif b0 and b1:
            change = "threshold_changed"
        elif b1:
            change = "uncertain" if old.scoped or _mentioned_in_unparsed(variable, old) else "added"
        else:
            change = "uncertain" if new.scoped or _mentioned_in_unparsed(variable, new) else "removed"
        out.append(Amendment(
            nct_id=new.nct_id, date=new.date, coverage=coverage, variable=variable, kind=kind, change=change,
            before_text=" | ".join(old.quotes.get(key, [])) or None, after_text=" | ".join(new.quotes.get(key, [])) or None,
            before_value=_render(b0) if b0 else None, after_value=_render(b1) if b1 else None,
            version_from=old.version, version_to=new.version,
        ))
    return out


def amendments_by_variable(amendments: list[Amendment]) -> dict[tuple[str, str], list[Amendment]]:
    out: dict[tuple[str, str], list[Amendment]] = defaultdict(list)
    for a in amendments:
        out[(a.variable, a.kind)].append(a)
    return out
