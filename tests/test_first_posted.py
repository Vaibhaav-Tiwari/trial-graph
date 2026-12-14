"""FIRST_POSTED -> FirstPosted at indication ingest (Task 0b shape; the `before` filter's anchor)."""

from __future__ import annotations

import json
from pathlib import Path

from trialgraph.contracts import first_posted_id
from trialgraph.ingest import build_document, trial_documents
from trialgraph.schema import build_schema

FIXTURES = Path(__file__).parent / "fixtures"


def _study(nct: str) -> dict:
    return json.loads((FIXTURES / f"{nct}.json").read_text())


def _first_posted(doc):
    return [r for r in doc.facts["relations"] if r["type"] == "FIRST_POSTED"]


def test_first_posted_node_is_the_first_posted_date():
    doc = build_document(_study("NCT01279954"), first_posted=True)
    [rel] = _first_posted(doc)
    assert rel["from_entity"] == "trial:nct01279954" and rel["to_entity"] == first_posted_id("2011-01-20")
    node = next(e for e in doc.facts["entities"] if e["id"] == "firstposted:2011-01-20")
    assert node["type"] == "FirstPosted" and node["name"] == "2011-01-20"
    assert rel["evidence"] == [{"quote": "First posted: 2011-01-20"}]
    assert "First posted: 2011-01-20" in doc.markdown


def test_benchmark_documents_are_unchanged_by_default():
    study = _study("NCT01279954")
    plain, with_fp = build_document(study), build_document(study, first_posted=True)
    assert _first_posted(plain) == []
    assert plain.markdown == with_fp.markdown
    extra = [r for r in with_fp.facts["relations"] if r not in plain.facts["relations"]]
    assert [r["type"] for r in extra] == ["FIRST_POSTED"]


def test_history_versions_keep_the_original_first_posted_date():
    study = _study("NCT01279954")
    from trialgraph.data_loader import StudyVersion

    versions = [StudyVersion("NCT01279954", 0, "2011-01-14", [], study),
                StudyVersion("NCT01279954", 1, "2012-03-01", [], study)]
    docs = trial_documents(study, versions, first_posted=True)
    assert {r["to_entity"] for d in docs for r in _first_posted(d)} == {"firstposted:2011-01-20"}


def test_first_posted_facts_validate_against_the_schema():
    schema = build_schema()
    entities = {e.name for e in schema.entities}
    rels = {r.type for r in schema.relations}
    doc = build_document(_study("NCT06127823"), first_posted=True)
    assert {e["type"] for e in doc.facts["entities"]} <= entities
    assert {r["type"] for r in doc.facts["relations"]} <= rels
