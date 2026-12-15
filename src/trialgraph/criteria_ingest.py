"""W1.5: write W2's normalized criteria into an indication namespace as the Task 0b graph structure.

Input is W2's versioned output (for example ckd_criteria_v1.json): one record per clause, keyed by (nct_id, index),
with the verbatim text, kind, parse status, reason and its CriterionProps. For each trial this writes
    Trial -[HAS_CONSTRAINT]-> Constraint, Trial -[INCLUDES_VARIABLE | EXCLUDES_VARIABLE]-> Variable,
    EligibilityCriterion -[CONSTRAINS]-> Constraint -[OF_VARIABLE]-> Variable,
    EligibilityCriterion -[HAS_PARSE_STATUS]-> ParseStatus, and Trial -[REQUIRES_CRITERION]-> EligibilityCriterion,
each quoting the clause text, under the stable source ``criteria:<NCT>``. The source's text renders the clauses and
names the criteria version, and the last write of a trial passes replace_source, so a new version retires the
relations it no longer states (a changed threshold or a dropped criterion) instead of leaving them current next to
the new ones. The version is also recorded as the clause property ``criteria_version``. Clause nodes get the content-hash id
``ingest`` gives them, so the structure attaches to the clause nodes the trial's document already wrote.
Unparsed clauses get only HAS_PARSE_STATUS (and REQUIRES_CRITERION). No LLM call.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from trialgraph.contracts import (
    KIND_VARIABLE_RELATION,
    CriterionProps,
    constraint_id,
    constraint_name,
    parse_status_id,
    variable_id,
)

_MAX_NAME = 300


def _one_line(text: str) -> str:
    return " ".join(text.split())


def clause_entity_id(nct_id: str, kind: str, text: str, occurrence: int) -> str:
    """The id ingest's content_id gives this clause; ``occurrence`` counts repeats of the text (1 = first)."""
    digest = hashlib.sha1(_one_line(text).lower().encode()).hexdigest()[:12]
    base = f"eligibilitycriterion:{nct_id.lower()}-{kind[:3]}-{digest}"
    return base if occurrence == 1 else f"{base}-{occurrence}"


def criteria_source_id(nct_id: str) -> str:
    """One source per trial across criteria versions, so replace_source can retire what a new version drops."""
    return f"criteria:{nct_id}"


def render_criteria(nct_id: str, clauses: list[dict[str, Any]], version: str) -> str:
    """The source text for one trial's criteria version; every relation's evidence quote is a line of it."""
    lines = [f"# {nct_id} eligibility criteria ({version})", ""]
    for kind in ("inclusion", "exclusion"):
        quotes = [_one_line(c["text"]) for c in sorted(clauses, key=lambda c: c["index"]) if c["kind"] == kind]
        if quotes:
            lines += [f"## {kind.capitalize()}", "", *(f"- {q}" for q in quotes), ""]
    return "\n".join(lines)


def build_criteria_facts(nct_id: str, clauses: list[dict[str, Any]],
                         version: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """SelfGraph facts for one trial's normalized clauses, in clause-index order."""
    trial = f"trial:{nct_id.lower()}"
    entities: dict[str, dict[str, Any]] = {}
    relations: dict[tuple[str, str, str], dict[str, Any]] = {}
    seen: dict[tuple[str, str], int] = defaultdict(int)

    def entity(eid: str, etype: str, name: str, **props: Any) -> str:
        rec = entities.setdefault(eid, {"id": eid, "type": etype, "name": name})
        if props:
            rec.setdefault("properties", {}).update({k: v for k, v in props.items() if v is not None})
        return eid

    def relate(src: str, rtype: str, dst: str, quote: str) -> None:
        rec = relations.setdefault((src, rtype, dst), {"from_entity": src, "type": rtype, "to_entity": dst,
                                                       "evidence": []})
        if all(e["quote"] != quote for e in rec["evidence"]):
            rec["evidence"].append({"quote": quote})

    for c in sorted(clauses, key=lambda c: c["index"]):
        quote = _one_line(c["text"])
        key = (c["kind"], quote.lower())
        seen[key] += 1
        props = [CriterionProps.model_validate(p) for p in c["criteria"]]
        display = props[0].model_dump(mode="json", exclude={"evidence"}) if props else {}
        clause = entity(
            clause_entity_id(nct_id, c["kind"], c["text"], seen[key]), "EligibilityCriterion",
            quote if len(quote) <= _MAX_NAME else quote[: _MAX_NAME - 3].rstrip() + "...",
            **{**display, "kind": c["kind"], "trial": nct_id, "parse_status": c["parse_status"],
               "parse_path": c.get("path"), "parse_reason": c.get("reason"), "clause_index": c["index"],
               "criteria_version": version},
        )
        relate(trial, "REQUIRES_CRITERION", clause, quote)
        relate(clause, "HAS_PARSE_STATUS",
               entity(parse_status_id(c["parse_status"]), "ParseStatus", c["parse_status"]), quote)
        for p in props:
            cid = entity(constraint_id(p), "Constraint", constraint_name(p))
            vid = entity(variable_id(p.variable or ""), "Variable", p.variable or "")
            relate(trial, "HAS_CONSTRAINT", cid, quote)
            relate(trial, KIND_VARIABLE_RELATION[p.kind], vid, quote)
            relate(clause, "CONSTRAINS", cid, quote)
            relate(cid, "OF_VARIABLE", vid, quote)
    entities[trial] = {"id": trial, "type": "Trial", "name": nct_id, "properties": {"nct_id": nct_id}}
    return {"entities": sorted(entities.values(), key=lambda e: e["id"]),
            "relations": sorted(relations.values(), key=lambda r: (r["from_entity"], r["type"], r["to_entity"]))}


def load_criteria(path: Path) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    data = json.loads(path.read_text())
    by_trial: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in data["clauses"]:
        by_trial[c["nct_id"]].append(c)
    return {k: v for k, v in data.items() if k != "clauses"}, by_trial


async def ingest_criteria(settings: Any, ind: Any, criteria: dict[str, list[dict[str, Any]]], ncts: list[str], *,
                          version: str, batch: int = 100, progress_every: int = 25) -> dict[str, int]:
    """Write the criteria structure for ``ncts`` into the indication namespace on the indication node."""
    from trialgraph.contracts import BENCHMARK_NAMESPACE
    from trialgraph.ingest import (
        open_graph,
        require_chunk_safe_selfgraph,
        require_namespace_ids,
        require_seek_patched_selfgraph,
        selfgraph_install,
    )

    if ind.namespace == BENCHMARK_NAMESPACE:
        raise ValueError(f"criteria ingest never writes to {BENCHMARK_NAMESPACE}")
    require_seek_patched_selfgraph()
    out = {"trials": 0, "entities": 0, "relations": 0, "retired": 0}
    start = time.perf_counter()
    async with open_graph(dataclasses.replace(settings.for_indication(), namespace=ind.namespace)) as graph:
        await require_namespace_ids(graph)
        for i, nct in enumerate(ncts, 1):
            clauses = criteria.get(nct, [])
            facts = build_criteria_facts(nct, clauses, version)
            text = render_criteria(nct, clauses, version)
            rels = facts["relations"]
            chunks = [rels[j:j + batch] for j in range(0, len(rels), batch)] or [[]]
            await require_chunk_safe_selfgraph(len(chunks))
            for j, chunk in enumerate(chunks):
                # Only the last call replaces: by then every relation of this version is attached to the source.
                res = await graph.insert.text(
                    text, source_id=criteria_source_id(nct), metadata={"nct_id": nct, "criteria_version": version,
                                                                 "selfgraph_install": selfgraph_install()},
                    chunking="markdown", facts={"entities": facts["entities"] if j == 0 else [], "relations": chunk},
                    replace_source=j == len(chunks) - 1, contradiction="supersede",
                )
                out["entities"] += len(res.entities)
                out["relations"] += len(res.relations)
                if res.source_diff is not None:
                    out["retired"] += len(res.source_diff.retired)
            out["trials"] += 1
            if progress_every and i % progress_every == 0:
                print(f"  {i}/{len(ncts)} trials, {out['relations']} relations, {time.perf_counter() - start:.0f} s",
                      flush=True)
    return out


async def variable_consistency(graph) -> dict[tuple[str, str], tuple[set[str], set[str]]]:
    """Per (variable, kind), the trials reached via current HAS_CONSTRAINT -> OF_VARIABLE and via the current
    INCLUDES_VARIABLE / EXCLUDES_VARIABLE edge. The two sets must be equal; any difference is a mismatch."""
    from trialgraph.contracts import parse_constraint_name

    ns = graph.namespace
    rows = (await graph.run_cypher(
        "MATCH (t)-[h:RELATES]->(c)-[o:RELATES]->(v) WHERE h.etype = 'HAS_CONSTRAINT' AND o.etype = 'OF_VARIABLE' "
        "AND NOT h.ns <> $ns AND h.is_current = true AND o.is_current = true "
        "RETURN DISTINCT t.sid AS t, c.name AS c, v.sid AS v", {"ns": ns})).rows
    per: dict[tuple[str, str], tuple[set[str], set[str]]] = defaultdict(lambda: (set(), set()))
    for r in rows:
        per[(r["v"], parse_constraint_name(r["c"])[1])][0].add(r["t"])
    for kind, rel in KIND_VARIABLE_RELATION.items():
        rows = (await graph.run_cypher(
            "MATCH (t)-[r:RELATES]->(v) WHERE r.etype = $rel AND NOT r.ns <> $ns AND r.is_current = true "
            "RETURN DISTINCT t.sid AS t, v.sid AS v", {"rel": rel, "ns": ns})).rows
        for r in rows:
            per[(r["v"], kind)][1].add(r["t"])
    return dict(per)


async def _main(args: argparse.Namespace) -> int:
    from trialgraph.config import Settings
    from trialgraph.indications import load_indication
    from trialgraph.ingest import open_graph, run_lint

    settings = Settings.from_env()
    ind = load_indication(args.indication)
    meta, criteria = load_criteria(Path(args.criteria))
    ncts = [line.strip() for line in Path(args.ncts).read_text().split()] if args.ncts else sorted(criteria)
    t = time.perf_counter()
    out = await ingest_criteria(settings, ind, criteria, ncts, version=meta["version"], batch=args.batch)
    print(f"{ind.namespace}: criteria for {out['trials']} trials ({out['entities']} entity writes, "
          f"{out['relations']} relation writes, {out['retired']} retired) in {time.perf_counter() - t:.0f} s")
    scoped = dataclasses.replace(settings.for_indication(), namespace=ind.namespace)
    async with open_graph(scoped) as graph:
        report = await run_lint(graph, scoped, filename=f"lint_{ind.key}.json")
    c = report["counts"]
    print(f"namespace {ind.namespace}: {c['entities']} entities, {c['relations']} relations, {c['sources']} sources; "
          f"lint {[(i['code'], i['count']) for i in report['lint']] or 'no issues'}; "
          f"critical {report['critical_issue_count']}")
    return 1 if report["critical_issue_count"] else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--indication", required=True)
    p.add_argument("--criteria", required=True, help="W2 output, e.g. ckd_criteria_v1.json")
    p.add_argument("--ncts", help="file with one NCT id per line; default: every trial in the criteria file")
    p.add_argument("--batch", type=int, default=100)
    return asyncio.run(_main(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
