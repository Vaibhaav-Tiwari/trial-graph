"""Amendments per variable (Shape A W5.2): how a trial's eligibility criteria changed between versions.

Each eligibility state of a trial (version 0 and every version that changed eligibility, from the history store)
is split with ``criteria.split_clauses`` and normalized with the same W2 normalizer as the current records. Two
consecutive states are compared only when no eligibility version between them is missing, so a change is never
dated to the wrong version. The diff is per (variable, kind):

- "added" / "removed": the variable appears in only one of the two states;
- "threshold_changed": both have it, with different bounds; ``before_value``/``after_value`` describe them in
  canonical units ("egfr >= 30 mL/min/1.73m2" becomes ">= 30 mL/min/1.73m2");
- "uncertain": an apparent add/remove that may not be one. Either the other state has an unparsed clause that
  mentions the variable (it may only have moved into a clause the normalizer can't read), or the variable is not in
  the concept table (an extractor slug, which can change when a clause is merely reworded; any change to a slug is
  uncertain). Shown with that caveat, never counted as an amendment.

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
from trialgraph.criteria.split import split_clauses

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
    state = NormalizedState(nct_id, version, day)
    for kind, clause in split_clauses(text):
        props = normalize(clause, kind, Evidence(nct_id=nct_id, quote=clause, section="eligibility", version_date=day))
        if not props or props[0].parse_status != "parsed":
            state.unparsed.append((kind, clause))
            continue
        for p in props:
            key = (p.variable, p.kind)
            state.bounds.setdefault(key, set()).add((p.operator or "", canonical_value(p.value), p.unit or ""))
            if clause not in state.quotes.setdefault(key, []):
                state.quotes[key].append(clause)
    return state


def _names(variable: str) -> list[str]:
    c = load_concepts().get(variable)
    names = {variable, variable.replace("_", " ")}
    if c:
        names |= {c.label, *c.synonyms}
    return sorted(names, key=len, reverse=True)


def _mentioned_in_unparsed(variable: str, kind: str, state: NormalizedState) -> bool:
    rx = re.compile("|".join(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])" for n in _names(variable)),
                    re.IGNORECASE)
    return any(k == kind and rx.search(clause) for k, clause in state.unparsed)


def _render(bounds: set[tuple[str, str, str]]) -> str:
    return "; ".join(_describe(op, value, unit) for op, value, unit in sorted(bounds))


def diff_states(old: NormalizedState, new: NormalizedState, *, coverage: str) -> list[Amendment]:
    """The changes from ``old`` to ``new``, one Amendment per changed (variable, kind), dated at ``new``."""
    out = []
    for key in sorted(set(old.bounds) | set(new.bounds)):
        variable, kind = key
        b0, b1 = old.bounds.get(key), new.bounds.get(key)
        if b0 == b1:
            continue
        concept = variable in load_concepts()
        if not concept:
            change = "uncertain"  # extractor slugs aren't stable identities across rewordings: never counted
        elif b0 and b1:
            change = "threshold_changed"
        elif b1:
            change = "added" if concept and not _mentioned_in_unparsed(variable, kind, old) else "uncertain"
        else:
            change = "removed" if concept and not _mentioned_in_unparsed(variable, kind, new) else "uncertain"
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
