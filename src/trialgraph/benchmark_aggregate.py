"""W3.4: answer aggregate-intent benchmark questions from fixed Cypher templates (trialgraph_eval_v2).

The router (router.classify) decides the intent: count, rank, share, distribution or temporal. This module runs
fixed, read-only Cypher templates over the structure build_document(structural=True) writes, then picks and
counts the returned rows:
    Trial -[USES_INTERVENTION_TYPE]-> InterventionType
    Trial -[HAS_OUTCOME]-> OutcomeMeasure -[HAS_DESIGNATION]-> OutcomeDesignation, with
    OutcomeMeasure -[HAS_SOURCE]-> OutcomeSource 'results' (an outcome designation is a posted-results one)
    Trial -[STARTED]-> StartDate, Trial -[HAS_TITLE]-> TrialTitle
Every number is computed here from the returned rows and carries its member trials. The LLM only phrases the
result. A question this module can't map to a template returns None and goes down the normal TrialGraph path.

Definitions, developed on the dev half of tier_a only (benchmark_split, seed 20261214):
- "<designation> trials" are trials with a posted-results outcome measure of that designation;
- shares and counts are over trials; a share counts only trials with both an intervention type and posted
  results, since a trial without results has no designation to share; ranking designations counts outcome measures, ranking intervention
  types counts trials;
- "between Y1 and Y2" includes both years; "after <trial>" means a later start date;
- prevalence labels: 0% very rare, under 10% rare, under 40% uncommon, under 70% common, else very common.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from trialgraph.router import classify
from trialgraph.schema import INTERVENTION_TYPES, OUTCOME_DESIGNATIONS

TEMPLATES: dict[str, str] = {
    "intervention_types": (
        "MATCH (t)-[r:RELATES]->(x) WHERE r.etype = 'USES_INTERVENTION_TYPE' AND NOT r.ns <> $ns "
        "AND r.is_current = true RETURN DISTINCT t.name AS trial, x.name AS value"),
    "outcome_designations": (
        "MATCH (t)-[h:RELATES]->(o)-[d:RELATES]->(g) WHERE h.etype = 'HAS_OUTCOME' AND d.etype = 'HAS_DESIGNATION' "
        "AND NOT h.ns <> $ns AND NOT d.ns <> $ns AND h.is_current = true AND d.is_current = true "
        "RETURN DISTINCT t.name AS trial, o.sid AS measure, g.name AS value"),
    "results_measures": (
        "MATCH (o)-[s:RELATES]->(src) WHERE s.etype = 'HAS_SOURCE' AND src.sid = 'outcomesource:results' "
        "AND NOT s.ns <> $ns AND s.is_current = true RETURN DISTINCT o.sid AS measure"),
    "start_dates": (
        "MATCH (t)-[r:RELATES]->(d) WHERE r.etype = 'STARTED' AND NOT r.ns <> $ns AND r.is_current = true "
        "RETURN DISTINCT t.name AS trial, d.name AS value"),
    "titles": (
        "MATCH (t)-[r:RELATES]->(x) WHERE r.etype = 'HAS_TITLE' AND NOT r.ns <> $ns AND r.is_current = true "
        "RETURN DISTINCT t.name AS trial, x.name AS value"),
}

_NCT = re.compile(r"\bNCT\d{8}\b", re.IGNORECASE)

FIELDS = {"intervention": "intervention type", "designation": "outcome designation"}
_FIELD_WORDS = {"intervention": re.compile(r"\bintervention types?\b", re.IGNORECASE),
                "designation": re.compile(r"\boutcome designation", re.IGNORECASE)}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def prevalence_label(pct: float) -> str:
    if pct == 0:
        return "Very Rare"
    if pct < 10:
        return "Rare"
    if pct < 40:
        return "Uncommon"
    if pct < 70:
        return "Common"
    return "Very Common"


@dataclass
class Facts:
    """Per-trial values returned by the templates."""

    interventions: dict[str, set[str]] = field(default_factory=dict)
    designations: dict[str, Counter] = field(default_factory=dict)  # results outcome measures per designation
    started: dict[str, str] = field(default_factory=dict)
    titles: dict[str, list[str]] = field(default_factory=dict)

    def trials(self, fld: str, value: str) -> set[str]:
        if fld == "intervention":
            return {t for t, vs in self.interventions.items() if value in vs}
        return {t for t, c in self.designations.items() if c.get(value)}

    def joined(self) -> set[str]:
        """Trials with both an intervention type and a posted-results outcome designation."""
        return {t for t in self.interventions if any(self.designations.get(t, Counter()).values())}

    def values(self, fld: str, trials: set[str]) -> set[str]:
        if fld == "intervention":
            return {v for t in trials for v in self.interventions.get(t, ())}
        return {v for t in trials for v, n in self.designations.get(t, Counter()).items() if n}


async def load_facts(graph) -> Facts:
    """Run the templates one after the other (HydraDB serializes concurrent queries)."""
    ns = graph.namespace
    rows = {qid: (await graph.run_cypher(q, {"ns": ns})).rows for qid, q in TEMPLATES.items()}
    facts = Facts()
    for r in rows["intervention_types"]:
        facts.interventions.setdefault(r["trial"], set()).add(r["value"])
    results = {r["measure"] for r in rows["results_measures"]}
    for r in rows["outcome_designations"]:
        if r["measure"] in results:
            facts.designations.setdefault(r["trial"], Counter())[r["value"]] += 1
    facts.started = {r["trial"]: r["value"] for r in rows["start_dates"]}
    for r in rows["titles"]:
        facts.titles.setdefault(r["trial"], []).append(r["value"])
    return facts


@dataclass
class AggregateResult:
    intent: str
    template_ids: list[str]
    answer: str
    rows: list[dict[str, Any]]

    def context(self) -> str:
        """The numbered context the LLM phrases: one item per result row, then the computed answer."""
        lines = [f"[{i}] {row['label']}: {row['value']} (trials: {', '.join(row['members']) or 'none'})"
                 for i, row in enumerate(self.rows, 1)]
        lines.append(f"[{len(self.rows) + 1}] Computed result ({self.intent}, from Cypher templates "
                     f"{', '.join(self.template_ids)}): {self.answer}")
        return "Aggregate query result over the benchmark graph:\n" + "\n".join(lines)


def _mentions(question: str, facts: Facts) -> list[tuple[int, str, str]]:
    """(position, field, value) for every intervention type or designation named in the question, in order.
    Longest names first, so "Other" never matches inside "Other Pre Specified"."""
    vocab = {("intervention", v) for v in INTERVENTION_TYPES.values()} | {
        ("intervention", v) for vs in facts.interventions.values() for v in vs} | {
        ("designation", v) for v in OUTCOME_DESIGNATIONS.values()}
    text = " " + _norm(question) + " "
    found: list[tuple[int, str, str]] = []
    for fld, value in sorted(vocab, key=lambda fv: -len(fv[1])):
        phrase = " " + _norm(value) + " "
        pos = text.find(phrase)
        if pos >= 0:
            found.append((pos, fld, value))
            text = text[:pos] + " " + "#" * (len(phrase) - 2) + " " + text[pos + len(phrase):]
    return sorted(found)


def _other(fld: str) -> str:
    return "designation" if fld == "intervention" else "intervention"


def _group_label(fld: str, value: str) -> str:
    return f"trials using {value} interventions" if fld == "intervention" else f"{value} outcome designation trials"


def _count(question: str, facts: Facts) -> AggregateResult | None:
    found = _mentions(question, facts)
    if not found:
        return None
    rows, members = [], None
    for _, fld, value in found:
        group = facts.trials(fld, value)
        rows.append({"label": _group_label(fld, value), "value": len(group), "members": sorted(group)})
        members = group if members is None else members & group
    rows.append({"label": "trials in all of these groups", "value": len(members), "members": sorted(members)})
    return AggregateResult("count", ["intervention_types", "outcome_designations", "results_measures"],
                           str(len(members)), rows)


def _share(question: str, facts: Facts) -> AggregateResult | None:
    found = _mentions(question, facts)
    if len(found) != 2 or found[0][1] == found[1][1]:
        return None
    quoted = re.search(r"\"([^\"]+)\"", question)
    # The target is the quoted value ("How common is X value "Y" in Z trials") or else the last one named
    # ("What percentage of Z trials have X as Y"); the group is the other one.
    target = next((m for m in found if quoted and _norm(m[2]) == _norm(quoted.group(1))), found[-1])
    group_m = found[0] if target is found[1] else found[1]
    group = facts.trials(group_m[1], group_m[2]) & facts.joined()
    if not group:
        return None
    hits = group & facts.trials(target[1], target[2])
    pct = round(100 * len(hits) / len(group), 1)
    rows = [{"label": _group_label(group_m[1], group_m[2]), "value": len(group), "members": sorted(group)},
            {"label": f"of those, {_group_label(target[1], target[2])}", "value": len(hits), "members": sorted(hits)}]
    return AggregateResult("share", ["intervention_types", "outcome_designations", "results_measures"],
                           f"{pct}% ({prevalence_label(pct)})", rows)


def _rank(question: str, facts: Facts) -> AggregateResult | None:
    found = _mentions(question, facts)
    if len(found) != 1:
        return None
    _, fld, value = found[0]
    group = facts.trials(fld, value)
    target = _other(fld)
    counts: Counter = Counter()
    members: dict[str, set[str]] = {}
    for t in group:
        if target == "designation":
            for v, n in facts.designations.get(t, Counter()).items():
                counts[v] += n
                members.setdefault(v, set()).add(t)
        else:
            for v in facts.interventions.get(t, ()):
                counts[v] += 1
                members.setdefault(v, set()).add(t)
    if not counts:
        return None
    unit = "outcome measures" if target == "designation" else "trials"
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    if re.search(r"\bleast\b", question, re.IGNORECASE):
        ordered = sorted(counts.items(), key=lambda kv: (kv[1], kv[0]))
    rows = [{"label": f"{FIELDS[target]} {v} in {_group_label(fld, value)} ({unit})", "value": n,
             "members": sorted(members[v])} for v, n in ordered]
    return AggregateResult("rank", ["intervention_types", "outcome_designations", "results_measures"],
                           ordered[0][0], rows)


def _named_trial(question: str, facts: Facts) -> str | None:
    """The trial whose official or brief title the question quotes."""
    quoted = re.search(r"\"(.+)\"", question)
    if not quoted:
        return None
    q = _norm(quoted.group(1))
    for trial, titles in facts.titles.items():
        for title in titles:
            t = _norm(title.removesuffix("..."))
            if t == q or (title.endswith("...") and q.startswith(t)):
                return trial
    return None


def _temporal(question: str, params: dict[str, str], facts: Facts) -> AggregateResult | None:
    flds = [f for f, rx in _FIELD_WORDS.items() if rx.search(question)]
    if len(flds) != 1:
        return None
    fld = flds[0]
    relation = params.get("relation")
    if relation == "between" and "from" in params and "to" in params:
        lo, hi = int(params["from"]), int(params["to"])
        trials = {t for t, d in facts.started.items() if lo <= int(d[:4]) <= hi}
        label = f"trials that started between {lo} and {hi}"
        templates = ["start_dates"]
    elif relation in ("after", "before") and "from" in params:
        year = int(params["from"])
        trials = {t for t, d in facts.started.items()
                  if (int(d[:4]) > year if relation == "after" else int(d[:4]) < year)}
        label = f"trials that started {relation} {year}"
        templates = ["start_dates"]
    elif relation in ("after", "before"):
        anchor = _named_trial(question, facts)
        if anchor is None or anchor not in facts.started:
            return None
        day = facts.started[anchor]
        trials = {t for t, d in facts.started.items() if (d > day if relation == "after" else d < day)}
        label = f"trials that started {relation} {anchor} (started {day})"
        templates = ["titles", "start_dates"]
    else:
        return None
    templates += ["intervention_types"] if fld == "intervention" else ["outcome_designations", "results_measures"]
    values = sorted(facts.values(fld, trials))
    rows = [{"label": label, "value": len(trials), "members": sorted(trials)}]
    rows += [{"label": f"{FIELDS[fld]} {v}", "value": len(facts.trials(fld, v) & trials),
              "members": sorted(facts.trials(fld, v) & trials)} for v in values]
    return AggregateResult("temporal", templates, ", ".join(values) if values else "none", rows)


def answer_aggregate(question: str, facts: Facts) -> AggregateResult | None:
    """The template result for an aggregate-intent question, or None when no template fits. A question that names
    an NCT id is about that trial, not the corpus, so it's never routed."""
    if _NCT.search(question):
        return None
    cls = classify(question)
    if cls is None:
        return None
    intent, params = cls
    if intent == "count":
        return _count(question, facts)
    if intent == "share":
        return _share(question, facts)
    if intent == "rank":
        return _rank(question, facts)
    if intent == "temporal":
        return _temporal(question, params, facts)
    return None
