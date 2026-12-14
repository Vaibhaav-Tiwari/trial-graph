"""W3.4: build_document(structural=True) writes the benchmark carry-over structure; the default stays unchanged."""

from __future__ import annotations

import json
from pathlib import Path

from trialgraph.contracts import outcome_source_id, start_date_id, title_id
from trialgraph.ingest import build_document
from trialgraph.schema import build_schema

FIXTURES = Path(__file__).parent / "fixtures"


def _study():
    return json.loads((FIXTURES / "NCT01279954.json").read_text())


def _rels(doc, rtype):
    return [r for r in doc.facts["relations"] if r["type"] == rtype]


def test_default_output_is_unchanged_by_the_structural_option():
    plain, explicit = build_document(_study()), build_document(_study(), structural=False)
    assert plain.markdown == explicit.markdown and plain.facts == explicit.facts
    for rtype in ("STARTED", "USES_INTERVENTION_TYPE", "HAS_SOURCE", "HAS_TITLE"):
        assert not _rels(plain, rtype)


def test_structural_edges():
    doc = build_document(_study(), structural=True)
    started = _rels(doc, "STARTED")
    assert len(started) == 1 and started[0]["to_entity"] == start_date_id("2012-01-01")
    types = {r["to_entity"] for r in _rels(doc, "USES_INTERVENTION_TYPE")}
    assert types == {"interventiontype:drug"} and all(r["from_entity"] == "trial:nct01279954"
                                                     for r in _rels(doc, "USES_INTERVENTION_TYPE"))
    sources = _rels(doc, "HAS_SOURCE")
    outcomes = {r["to_entity"] for r in _rels(doc, "HAS_OUTCOME")}
    assert {r["from_entity"] for r in sources} == outcomes  # every outcome measure has exactly one source
    by_id = {r["from_entity"]: r["to_entity"] for r in sources}
    for oid, src in by_id.items():
        assert src == outcome_source_id("results" if "-res-" in oid else "registered")
    titles = _rels(doc, "HAS_TITLE")
    study = _study()["protocolSection"]["identificationModule"]
    assert {r["to_entity"] for r in titles} == {title_id(study["officialTitle"]), title_id(study["briefTitle"])}
    # Every quote is a line of the markdown, as for every other relation.
    lines = {line.removeprefix("- ") for line in doc.markdown.splitlines()}
    assert all(e["quote"] in lines for r in sources + started + titles for e in r["evidence"])


def test_schema_declares_the_new_types():
    schema = build_schema()
    names = {e.name for e in schema.entities}
    rels = {r.type for r in schema.relations}
    assert {"StartDate", "OutcomeSource", "TrialTitle"} <= names
    assert {"STARTED", "USES_INTERVENTION_TYPE", "HAS_SOURCE", "HAS_TITLE"} <= rels
