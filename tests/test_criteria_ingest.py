"""W1.5: normalized criteria (W2's ckd_criteria output) written as the Task 0b graph structure."""

from __future__ import annotations

from trialgraph.contracts import KIND_VARIABLE_RELATION
from trialgraph.criteria_ingest import build_criteria_facts, clause_entity_id
from trialgraph.schema import build_schema

NCT = "NCT00000001"
TEXT = "eGFR < 30 mL/min/1.73m2"


def _props(variable="egfr", operator="<", value=30.0, unit="mL/min/1.73m2", kind="exclusion", quote=TEXT):
    return {"kind": kind, "category": "lab", "parse_status": "parsed", "confidence": 1.0, "variable": variable,
            "operator": operator, "value": value, "unit": unit, "parser": "rules",
            "evidence": {"nct_id": NCT, "quote": quote, "section": kind}}


def _clause(index, text, kind="exclusion", criteria=None, status="parsed", reason=None):
    return {"nct_id": NCT, "index": index, "kind": kind, "text": text, "parse_status": status,
            "path": "rules" if criteria else None, "reason": reason, "criteria": criteria or []}


def _rels(facts, rtype):
    return [r for r in facts["relations"] if r["type"] == rtype]


def test_clause_ids_match_ingest_content_ids():
    from trialgraph.ingest import _Builder

    b = _Builder(NCT)
    assert clause_entity_id(NCT, "exclusion", TEXT, 1) == b.content_id("EligibilityCriterion", "exc", TEXT)
    assert clause_entity_id(NCT, "exclusion", TEXT, 2) == b.content_id("EligibilityCriterion", "exc", TEXT)


def test_parsed_clause_becomes_constraint_structure():
    facts = build_criteria_facts(NCT, [_clause(0, TEXT, criteria=[_props()])])
    clause = clause_entity_id(NCT, "exclusion", TEXT, 1)
    constraint = "constraint:egfr|exclusion|<|30|ml/min/1.73m2"
    names = {e["id"]: e["name"] for e in facts["entities"]}
    assert names[constraint] == "egfr|exclusion|<|30|mL/min/1.73m2" and names["variable:egfr"] == "egfr"
    pairs = {(r["type"], r["from_entity"], r["to_entity"]) for r in facts["relations"]}
    trial = "trial:nct00000001"
    assert ("HAS_CONSTRAINT", trial, constraint) in pairs
    assert (KIND_VARIABLE_RELATION["exclusion"], trial, "variable:egfr") in pairs
    assert ("CONSTRAINS", clause, constraint) in pairs
    assert ("OF_VARIABLE", constraint, "variable:egfr") in pairs
    assert ("HAS_PARSE_STATUS", clause, "parsestatus:parsed") in pairs
    assert ("REQUIRES_CRITERION", trial, clause) in pairs
    assert all(r["evidence"] == [{"quote": TEXT}] for r in facts["relations"])


def test_two_clauses_same_constraint_give_one_trial_edge():
    facts = build_criteria_facts(NCT, [_clause(0, TEXT, criteria=[_props()]),
                                       _clause(1, "eGFR<30", criteria=[_props(quote="eGFR<30")])])
    assert len(_rels(facts, "HAS_CONSTRAINT")) == 1 and len(_rels(facts, "EXCLUDES_VARIABLE")) == 1
    assert len(_rels(facts, "CONSTRAINS")) == 2


def test_unparsed_clause_has_only_parse_status():
    facts = build_criteria_facts(NCT, [_clause(0, "adequate organ function", status="unparsed", reason="lead-in")])
    assert {r["type"] for r in facts["relations"]} == {"HAS_PARSE_STATUS", "REQUIRES_CRITERION"}
    assert _rels(facts, "HAS_PARSE_STATUS")[0]["to_entity"] == "parsestatus:unparsed"
    clause = next(e for e in facts["entities"] if e["type"] == "EligibilityCriterion")
    assert clause["properties"]["parse_reason"] == "lead-in"


def test_facts_stay_on_schema():
    schema = build_schema()
    facts = build_criteria_facts(NCT, [_clause(0, TEXT, criteria=[_props()]),
                                       _clause(1, "be pregnant", kind="inclusion", status="unparsed")])
    assert {e["type"] for e in facts["entities"]} <= {e.name for e in schema.entities}
    assert {r["type"] for r in facts["relations"]} <= {r.type for r in schema.relations}


def test_rendered_text_quotes_every_clause_and_names_the_version():
    from trialgraph.criteria_ingest import render_criteria

    text = render_criteria(NCT, [_clause(0, TEXT), _clause(1, "be  18\nor older", kind="inclusion")], "v9")
    assert "(v9)" in text and f"- {TEXT}" in text and "- be 18 or older" in text
    assert text.index("## Inclusion") < text.index("## Exclusion")


def test_criteria_writes_supersede_a_changed_parse_status(monkeypatch):
    """A new criteria version can change a clause's parse status; HAS_PARSE_STATUS has max_count 1, so the write must
    supersede the old edge instead of being rejected (seen on the v3 -> v4 CKD rewrite)."""
    import asyncio
    import contextlib
    from types import SimpleNamespace

    import trialgraph.ingest as ing
    from trialgraph import criteria_ingest

    calls = []

    class Insert:
        async def text(self, text, **kw):
            calls.append(kw)
            return SimpleNamespace(entities=[], relations=[], source_diff=None)

    class Graph:
        namespace = "trialgraph_x"
        insert = Insert()

    @contextlib.asynccontextmanager
    async def fake_open(settings):
        yield Graph()

    async def no_probe(chunks):
        return None

    monkeypatch.setattr(ing, "open_graph", fake_open)
    monkeypatch.setattr(ing, "require_chunk_safe_selfgraph", no_probe)

    async def any_ids(graph):
        return "test"

    monkeypatch.setattr(ing, "require_namespace_ids", any_ids)
    settings = SimpleNamespace(for_indication=lambda: SimpleNamespace(namespace="x"))
    monkeypatch.setattr(criteria_ingest.dataclasses, "replace", lambda s, **kw: s)
    asyncio.run(criteria_ingest.ingest_criteria(settings, SimpleNamespace(namespace="trialgraph_x"),
                                                {NCT: [_clause(0, TEXT, criteria=[_props()])]}, [NCT], version="v9"))
    assert calls and all(kw.get("contradiction") == "supersede" for kw in calls)
