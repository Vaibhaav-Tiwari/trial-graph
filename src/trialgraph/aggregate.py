"""Read-only aggregation over an indication namespace (Shape A plan, W3.1).

HydraDB 0.5.0 Cypher can't read SelfGraph entity or relation properties (they are stored as JSON) and has no
count(DISTINCT). So normalized criteria are encoded structurally (see W1.5 and contracts.py), and the shape has
exactly one current path per (trial, key):

    Trial -[FIRST_POSTED]-> FirstPosted{name: 'YYYY-MM-DD'}
    Trial -[INCLUDES_VARIABLE | EXCLUDES_VARIABLE]-> Variable{sid: 'variable:<key>'}
    Trial -[HAS_CONSTRAINT]-> Constraint{name: '<variable>|<kind>|<op>|<value>|<unit>'}
    Constraint -[OF_VARIABLE]-> Variable
    EligibilityCriterion -[HAS_PARSE_STATUS]-> ParseStatus{sid: 'parsestatus:unparsed' | 'parsestatus:parsed'}

Node ids, names and relation types come from `trialgraph.contracts` (Task 0b), which W1.5 writes with.

Every count is `count(*)` in Cypher. Every member list comes from `RETURN DISTINCT`. Python only selects groups
by the fixed Constraint name format and formats results; it never counts. Each template filters `ns`, `etype` and
`is_current = true` on every relation, and the `before` date on FirstPosted (strictly before).

Benchmark functions (`count_trials`, `rank_values`, `share_of`) read `trialgraph_eval`, which is read-only and
predates the structural encoding: a trial can reach one intervention type through two interventions. There the
value is the number of distinct members Cypher returned, counted in Python, and the result says so in
`params["counted_by"]`.
"""

from __future__ import annotations

import asyncio
import re
from datetime import date
from typing import Any, Literal

from trialgraph.contracts import (
    KIND_VARIABLE_RELATION,
    AggResult,
    AggRow,
    Kind,
    parse_constraint_name,
    parse_status_id,
    variable_id,
)

OperatorFamily = Literal["lower", "upper", "equal"]

# One scope for every query: trials with a current FIRST_POSTED edge whose date sorts before $before (no date
# filter -> NO_BEFORE, after every date). Ingest writes FIRST_POSTED for every documented trial, so a bare Trial
# node left by an interrupted criteria run (constraints but no document) is out of scope for every query alike;
# share, thresholds and position always come from the same trial set.
NO_BEFORE = "9999-12-31"
_DATED = ("MATCH (fp:FirstPosted)<-[f:RELATES]-(t:Trial){tail} "
          "WHERE f.ns = $ns AND f.etype = 'FIRST_POSTED' AND f.is_current = true AND fp.name < $before{extra}")

_SHARE = ("-[r:RELATES]->(v:Variable {sid: $variable_id})", " AND r.etype = $kind_rel AND r.is_current = true")
_DIST = ("-[r:RELATES]->(c:Constraint)-[o:RELATES]->(v:Variable {sid: $variable_id})",
         " AND r.etype = 'HAS_CONSTRAINT' AND r.is_current = true AND o.etype = 'OF_VARIABLE' AND o.is_current = true")
_UNPARSED = ("-[r:RELATES]->(e:EligibilityCriterion)-[p:RELATES]->(s:ParseStatus {sid: $unparsed_id})",
             (" AND r.etype = 'REQUIRES_CRITERION' AND r.is_current = true AND p.etype = 'HAS_PARSE_STATUS' "
              "AND p.is_current = true"))
_SCOPED: dict[str, tuple[tuple[str, str], str]] = {
    "in_scope.count": (("", ""), " RETURN count(*) AS n"),
    "in_scope.members": (("", ""), " RETURN DISTINCT t.sid AS t"),
    "share.count": (_SHARE, " RETURN count(*) AS n"),
    "share.members": (_SHARE, " RETURN DISTINCT t.sid AS t, r.sid AS rid"),
    "distribution.count": (_DIST, " RETURN c.name AS k, count(*) AS n"),
    "distribution.members": (_DIST, " RETURN DISTINCT c.name AS k, t.sid AS t, r.sid AS rid"),
    "unparsed.count": (_UNPARSED, " RETURN count(*) AS n"),
    # Grouped forms: one query for every variable a draft names. HydraDB 0.5.0 runs concurrent queries one at a time,
    # so fewer, wider queries are what keeps a draft check fast.
    "shares.count": (("-[r:RELATES]->(v:Variable)", " AND r.is_current = true AND v.sid IN $variable_ids"),
                     " RETURN v.sid AS v, r.etype AS e, count(*) AS n"),
    "shares.members": (("-[r:RELATES]->(v:Variable)", " AND r.is_current = true AND v.sid IN $variable_ids"),
                       " RETURN DISTINCT v.sid AS v, r.etype AS e, t.sid AS t, r.sid AS rid"),
    "thresholds.count": (("-[r:RELATES]->(c:Constraint)-[o:RELATES]->(v:Variable)",
                          (" AND r.etype = 'HAS_CONSTRAINT' AND r.is_current = true AND o.etype = 'OF_VARIABLE' "
                           "AND o.is_current = true AND v.sid IN $variable_ids")),
                         " RETURN v.sid AS v, c.name AS k, count(*) AS n"),
    "thresholds.members": (("-[r:RELATES]->(c:Constraint)-[o:RELATES]->(v:Variable)",
                            (" AND r.etype = 'HAS_CONSTRAINT' AND r.is_current = true AND o.etype = 'OF_VARIABLE' "
                             "AND o.is_current = true AND v.sid IN $variable_ids")),
                           " RETURN DISTINCT c.name AS k, t.sid AS t, r.sid AS rid"),
}

TEMPLATES: dict[str, str] = {
    **{qid: _DATED.format(tail=tail, extra=extra) + ret for qid, ((tail, extra), ret) in _SCOPED.items()},
    # Benchmark (trialgraph_eval): no FirstPosted nodes there, so no before filter.
    "bench.trials.members": "MATCH (t:Trial) WHERE t.ns = $ns RETURN DISTINCT t.sid AS t",
    "bench.intervention_type.members": (
        "MATCH (t:Trial)-[r:RELATES]->(i:Intervention)-[s:RELATES]->(k:InterventionType) "
        "WHERE r.ns = $ns AND r.etype = 'USES_INTERVENTION' AND r.is_current = true "
        "AND s.etype = 'HAS_INTERVENTION_TYPE' AND s.is_current = true "
        "RETURN DISTINCT k.name AS k, t.sid AS t, s.sid AS rid"),
}

_WRITE = re.compile(r"\b(CREATE|MERGE|SET|DELETE|REMOVE|DETACH|DROP|LOAD|FOREACH)\b|CALL\s+dbms", re.IGNORECASE)
FAMILY = {">": "lower", ">=": "lower", "<": "upper", "<=": "upper", "==": "equal", "!=": "equal",
          "present": "equal", "absent": "equal"}


def _nct(sid: str) -> str:
    return sid.split(":", 1)[1].upper() if ":" in sid else sid


def _before(before: date | None) -> str:
    return before.isoformat() if before else NO_BEFORE


async def _run(graph, query_id: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    query = TEMPLATES[query_id]
    if _WRITE.search(query):  # templates are fixed, but never run anything that writes
        raise ValueError(f"{query_id} is not read-only")
    res = await graph.run_cypher(query, {"ns": graph.namespace, **params})
    return res.rows


async def trials_in_scope(graph, *, before: date | None) -> list[str]:
    rows = await _run(graph, "in_scope.members", {"before": _before(before)})
    return sorted({_nct(r["t"]) for r in rows})


async def _total(graph, before: date | None) -> int:
    return int((await _run(graph, "in_scope.count", {"before": _before(before)}))[0]["n"])


async def variable_share(graph, variable: str, kind: Kind, *, before: date | None,
                         total: int | None = None) -> AggResult:
    """Trials (first posted before `before`) with an `kind` criterion on `variable`: one row, key 'uses'."""
    params = {"before": _before(before), "variable_id": variable_id(variable),
              "kind_rel": KIND_VARIABLE_RELATION[kind]}
    count_rows, rows = await asyncio.gather(_run(graph, "share.count", params), _run(graph, "share.members", params))
    n = int(count_rows[0]["n"])
    members = sorted({_nct(r["t"]) for r in rows})
    if len(members) != n:  # the shape guarantees one path per trial; a mismatch means the encoding broke
        raise RuntimeError(f"share.count {n} != {len(members)} distinct members for {variable}/{kind}")
    return AggResult(query_id="share", params={"variable": variable, "kind": kind}, before=before,
                     total_trials=total if total is not None else await _total(graph, before),
                     rows=[AggRow(key="uses", value=n, members=members, evidence=sorted({r["rid"] for r in rows}))])


def parse_constraint(name: str) -> dict[str, object]:
    """A Constraint name's parts as a dict (contracts.parse_constraint_name; numbers come back as float)."""
    variable, kind, op, value, unit = parse_constraint_name(name)
    return {"variable": variable, "kind": kind, "operator": op, "value": value, "unit": unit or ""}


def select_distribution(rows: list[AggRow], kind: Kind, family: OperatorFamily, unit: str) -> list[AggRow]:
    """Keep the groups for one kind, operator family and unit; sorted by threshold value. No counting."""
    out = []
    for row in rows:
        p = parse_constraint(row.key)
        if p["kind"] == kind and FAMILY.get(p["operator"]) == family and p["unit"] == unit:
            out.append(row)

    def sort_key(row: AggRow):
        v = parse_constraint(row.key)["value"]
        return (0, v, row.key) if isinstance(v, float) else (1, 0.0, row.key)

    return sorted(out, key=sort_key)


async def all_thresholds(graph, variable: str, *, before: date | None, total: int | None = None) -> AggResult:
    """Every threshold (Constraint) on `variable`, all kinds, operators and units: one row per Constraint name."""
    params = {"before": _before(before), "variable_id": variable_id(variable)}
    count_rows, member_rows = await asyncio.gather(_run(graph, "distribution.count", params),
                                                   _run(graph, "distribution.members", params))
    counts = {r["k"]: int(r["n"]) for r in count_rows}
    members: dict[str, set[str]] = {}
    evidence: dict[str, set[str]] = {}
    for r in member_rows:
        members.setdefault(r["k"], set()).add(_nct(r["t"]))
        evidence.setdefault(r["k"], set()).add(r["rid"])
    rows = []
    for key, n in counts.items():
        if len(members.get(key, ())) != n:
            raise RuntimeError(f"distribution.count {n} != {len(members.get(key, ()))} members for {key}")
        rows.append(AggRow(key=key, value=n, members=sorted(members[key]), evidence=sorted(evidence[key])))
    return AggResult(query_id="distribution", params={"variable": variable}, before=before,
                     total_trials=total if total is not None else await _total(graph, before),
                     rows=sorted(rows, key=lambda r: r.key))


async def threshold_distribution(graph, variable: str, kind: Kind, operator_family: OperatorFamily, unit: str, *,
                                 before: date | None) -> AggResult:
    """One row per threshold (Constraint) on `variable` for this kind, operator family and canonical unit."""
    every = await all_thresholds(graph, variable, before=before)
    return every.model_copy(update={
        "params": {"variable": variable, "kind": kind, "operator_family": operator_family, "unit": unit},
        "rows": select_distribution(every.rows, kind, operator_family, unit)})


async def variable_shares(graph, keys: list[tuple[str, Kind]], *, before: date | None,
                          total: int) -> dict[tuple[str, Kind], AggResult]:
    """variable_share for many (variable, kind) keys in two queries (counts, members), run one after the other."""
    params = {"before": _before(before), "variable_ids": sorted({variable_id(v) for v, _ in keys})}
    counts = {(r["v"], r["e"]): int(r["n"]) for r in await _run(graph, "shares.count", params)}
    members: dict[tuple[str, str], set[str]] = {}
    evidence: dict[tuple[str, str], set[str]] = {}
    for r in await _run(graph, "shares.members", params):
        members.setdefault((r["v"], r["e"]), set()).add(_nct(r["t"]))
        evidence.setdefault((r["v"], r["e"]), set()).add(r["rid"])
    out = {}
    for variable, kind in keys:
        key = (variable_id(variable), KIND_VARIABLE_RELATION[kind])
        n, m = counts.get(key, 0), sorted(members.get(key, ()))
        if len(m) != n:
            raise RuntimeError(f"shares.count {n} != {len(m)} distinct members for {variable}/{kind}")
        out[(variable, kind)] = AggResult(
            query_id="share", params={"variable": variable, "kind": kind}, before=before, total_trials=total,
            rows=[AggRow(key="uses", value=n, members=m, evidence=sorted(evidence.get(key, ())))])
    return out


async def thresholds_for(graph, variables: list[str], *, before: date | None, total: int) -> dict[str, AggResult]:
    """all_thresholds for many variables in two queries (counts, members), run one after the other."""
    params = {"before": _before(before), "variable_ids": sorted({variable_id(v) for v in variables})}
    counts: dict[str, dict[str, int]] = {}
    for r in await _run(graph, "thresholds.count", params):
        counts.setdefault(r["v"], {})[r["k"]] = int(r["n"])
    members: dict[str, set[str]] = {}
    evidence: dict[str, set[str]] = {}
    for r in await _run(graph, "thresholds.members", params):
        members.setdefault(r["k"], set()).add(_nct(r["t"]))
        evidence.setdefault(r["k"], set()).add(r["rid"])
    out = {}
    for variable in variables:
        rows = []
        for key, n in counts.get(variable_id(variable), {}).items():
            if len(members.get(key, ())) != n:
                raise RuntimeError(f"thresholds.count {n} != {len(members.get(key, ()))} members for {key}")
            rows.append(AggRow(key=key, value=n, members=sorted(members[key]), evidence=sorted(evidence[key])))
        out[variable] = AggResult(query_id="distribution", params={"variable": variable}, before=before,
                                  total_trials=total, rows=sorted(rows, key=lambda r: r.key))
    return out


async def unparsed_clauses(graph, *, before: date | None) -> int:
    params = {"before": _before(before), "unparsed_id": parse_status_id("unparsed")}
    return int((await _run(graph, "unparsed.count", params))[0]["n"])


async def amended_variable(graph, variable: str, *, before: date | None) -> AggResult:
    raise NotImplementedError("amended_variable is filled in by Shape A W5.2")


# Benchmark (trialgraph_eval)

_BENCH_ATTRS = {"intervention_type": "bench.intervention_type.members"}


async def _bench_groups(graph, attribute: str) -> dict[str, tuple[set[str], set[str]]]:
    if attribute not in _BENCH_ATTRS:
        raise KeyError(f"no benchmark template for {attribute!r}; available: {sorted(_BENCH_ATTRS)}")
    groups: dict[str, tuple[set[str], set[str]]] = {}
    for r in await _run(graph, _BENCH_ATTRS[attribute], {}):
        m, e = groups.setdefault(r["k"], (set(), set()))
        m.add(_nct(r["t"]))
        e.add(r["rid"])
    return groups


def _bench_params(**kw) -> dict[str, Any]:
    return {**kw, "counted_by": "python: distinct members of Cypher RETURN DISTINCT rows (no count(DISTINCT) in "
                                "HydraDB 0.5.0; trialgraph_eval predates the one-path encoding)"}


async def count_trials(graph, filters: dict[str, str], *, before: date | None = None) -> AggResult:
    """Trials matching every filter (attribute -> value), e.g. {"intervention_type": "Drug"}."""
    members = set(await _bench_members(graph))
    evidence: set[str] = set()
    for attribute, value in filters.items():
        m, e = (await _bench_groups(graph, attribute)).get(value, (set(), set()))
        members &= m
        evidence |= e
    return AggResult(query_id="bench.count", params=_bench_params(filters=filters), before=before,
                     total_trials=len(await _bench_members(graph)),
                     rows=[AggRow(key="count", value=len(members), members=sorted(members), evidence=sorted(evidence))])


async def rank_values(graph, attribute: str, filters: dict[str, str], *, before: date | None = None) -> AggResult:
    """Values of `attribute` ranked by the number of (filtered) trials using them, most first."""
    scope = (await count_trials(graph, filters)).rows[0].members if filters else await _bench_members(graph)
    rows = []
    for value, (m, e) in (await _bench_groups(graph, attribute)).items():
        inside = sorted(set(m) & set(scope))
        if inside:
            rows.append(AggRow(key=value, value=len(inside), members=inside, evidence=sorted(e)))
    rows.sort(key=lambda r: (-int(r.value), r.key))
    return AggResult(query_id="bench.rank", params=_bench_params(attribute=attribute, filters=filters),
                     before=before, total_trials=len(scope), rows=rows)


async def share_of(graph, attribute: str, value: str, filters: dict[str, str], *,
                   before: date | None = None) -> AggResult:
    """Share of the (filtered) trials whose `attribute` includes `value`; value is the matching count."""
    scope = (await count_trials(graph, filters)).rows[0].members if filters else await _bench_members(graph)
    m, e = (await _bench_groups(graph, attribute)).get(value, (set(), set()))
    inside = sorted(set(m) & set(scope))
    return AggResult(query_id="bench.share", params=_bench_params(attribute=attribute, value=value, filters=filters),
                     before=before, total_trials=len(scope),
                     rows=[AggRow(key=value, value=len(inside), members=inside, evidence=sorted(e))])


async def _bench_members(graph) -> list[str]:
    return sorted({_nct(r["t"]) for r in await _run(graph, "bench.trials.members", {})})
