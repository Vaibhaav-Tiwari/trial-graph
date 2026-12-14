"""Schema and document-builder tests. Offline except the integration test at the bottom."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
from pathlib import Path

import pytest
from conftest import drop_entities, indication_up, scratch_namespace, write_settings
from selfgraph import Schema, SelfGraph

from trialgraph.config import Settings, make_store
from trialgraph.data_loader import QAItem, StudyVersion, history_trials, load_history, recover_nct_ids
from trialgraph.ingest import _parse_criteria, build_document, ingest_documents, trial_documents
from trialgraph.schema import (
    ENTITY_TYPES,
    INTERVENTION_TYPES,
    RELATION_TYPES,
    SINGLE_VALUED_RELATIONS,
    build_schema,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _study(nct: str) -> dict:
    return json.loads((FIXTURES / f"{nct}.json").read_text())


def test_schema_declares_plan_types():
    schema = build_schema()
    assert isinstance(schema, Schema)
    names = {e.name for e in schema.entities}
    assert names == {
        "Trial", "Intervention", "InterventionType", "Condition", "OutcomeMeasure",
        "OutcomeDesignation", "EligibilityCriterion", "Sponsor", "Phase", "StudyDesign", "Variable", "Constraint", "FirstPosted", "ParseStatus",
        # Shape A W5.2 amendments
        "VariableAmendment", "AmendmentEvent", "AmendmentDate", "HistoryCoverage",
    }
    rels = {r.type: (r.from_.types, r.to.types) for r in schema.relations}
    assert rels["USES_INTERVENTION"] == (["Trial"], ["Intervention"])
    assert rels["HAS_INTERVENTION_TYPE"] == (["Intervention"], ["InterventionType"])
    assert rels["TARGETS_CONDITION"] == (["Trial"], ["Condition"])
    assert rels["HAS_OUTCOME"] == (["Trial"], ["OutcomeMeasure"])
    assert rels["HAS_DESIGNATION"] == (["OutcomeMeasure"], ["OutcomeDesignation"])
    assert rels["REQUIRES_CRITERION"] == (["Trial"], ["EligibilityCriterion"])
    assert rels["HAS_PHASE"] == (["Trial"], ["Phase"])
    assert rels["SPONSORED_BY"] == (["Trial"], ["Sponsor"])
    assert rels["HAS_VARIABLE_AMENDMENT"] == (["Trial"], ["VariableAmendment"])
    assert rels["AMENDS_VARIABLE"] == (["VariableAmendment"], ["Variable"])
    assert rels["FIRST_AMENDED"] == (["VariableAmendment"], ["AmendmentDate"])
    assert rels["HAS_EVENT"] == (["VariableAmendment"], ["AmendmentEvent"])
    assert rels["EFFECTIVE"] == (["AmendmentEvent"], ["AmendmentDate"])
    assert rels["HAS_COVERAGE"] == (["Trial"], ["HistoryCoverage"])


def test_single_valued_relations_have_max_count_one():
    schema = build_schema()
    by_type = {r.type: r for r in schema.relations}
    assert {"HAS_PHASE", "HAS_DESIGNATION", "HAS_MIN_AGE", "HAS_MAX_AGE"} <= SINGLE_VALUED_RELATIONS
    for rel in SINGLE_VALUED_RELATIONS:
        assert by_type[rel].from_.max_count == 1
    # One intervention name can carry two types across trials, so this one must stay multi-valued.
    assert by_type["HAS_INTERVENTION_TYPE"].from_.max_count is None


def test_synonyms_map_plan_terms():
    by_name = {e["name"]: e for e in ENTITY_TYPES}
    assert "endpoint" in by_name["OutcomeMeasure"]["synonyms"]
    assert "priority level" in by_name["OutcomeDesignation"]["synonyms"]
    doc = build_document(_study("NCT01279954"))
    child = next(e for e in doc.facts["entities"] if e["id"] == "eligibilitycriterion:child")
    assert "pediatric" in child["aliases"]


def test_every_relation_quotes_its_document():
    for nct in ("NCT01279954", "NCT06127823"):
        doc = build_document(_study(nct))
        assert doc.facts["relations"]
        for rel in doc.facts["relations"]:
            assert rel["evidence"], rel
            for ev in rel["evidence"]:
                assert ev["quote"] in doc.markdown, ev["quote"]


def test_document_types_stay_on_schema():
    entity_names = {e["name"] for e in ENTITY_TYPES}
    rel_names = {r["type"] for r in RELATION_TYPES}
    for nct in ("NCT01279954", "NCT06127823"):
        doc = build_document(_study(nct))
        assert {e["type"] for e in doc.facts["entities"]} <= entity_names
        assert {r["type"] for r in doc.facts["relations"]} <= rel_names


def test_build_is_deterministic_with_stable_ids():
    study = _study("NCT01279954")
    a, b = build_document(study), build_document(json.loads(json.dumps(study)))
    assert a.markdown == b.markdown
    assert a.facts == b.facts
    ids = {e["id"] for e in a.facts["entities"]}
    assert "trial:nct01279954" in ids
    assert "interventiontype:drug" in ids
    assert any(i.startswith("outcomemeasure:nct01279954-res-") for i in ids)
    assert a.source_id == "ctgov:NCT01279954"


def test_document_has_markdown_sections_and_titles():
    doc = build_document(_study("NCT01279954"))
    for heading in ("## Interventions", "## Outcome Measures (posted results)", "## Eligibility"):
        assert heading in doc.markdown
    trial = next(e for e in doc.facts["entities"] if e["type"] == "Trial")
    assert trial["properties"]["start_date"] == "2012-01-01"
    assert any("Abatacept" in alias for alias in trial["aliases"])


def test_results_outcomes_include_designations():
    doc = build_document(_study("NCT01279954"))
    designations = {
        r["to_entity"] for r in doc.facts["relations"] if r["type"] == "HAS_DESIGNATION"
        and r["from_entity"].startswith("outcomemeasure:nct01279954-res-")
    }
    assert designations == {"outcomedesignation:primary", "outcomedesignation:secondary"}


def test_intervention_type_names_match_dataset_answers():
    assert INTERVENTION_TYPES["DIETARY_SUPPLEMENT"] == "Dietary Supplement"
    doc = build_document(_study("NCT06127823"))
    types = {r["to_entity"] for r in doc.facts["relations"] if r["type"] == "HAS_INTERVENTION_TYPE"}
    assert types == {"interventiontype:behavioral"}


def test_parse_criteria_splits_inclusion_and_exclusion():
    text = "Inclusion Criteria:\n\n* adults\n* consent\n\nExclusion Criteria:\n\n1. pregnancy\n"
    assert _parse_criteria(text) == [("inclusion", "adults"), ("inclusion", "consent"), ("exclusion", "pregnancy")]


def test_recover_nct_ids_from_sql_evidence():
    item = QAItem(
        id="x", question="q", answer="a", question_type="Cross-Comparison", qa_template="t", corpus_size=2,
        possible_answers=None, sql_query="WHERE nct_id = 'NCT00000002'",
        sql_response=[{"nct_id": "NCT00000001"}, {"nct_id": None}, {"intervention_type": "DRUG"}],
        evidence_size=1,
    )
    assert recover_nct_ids([item]) == ["NCT00000001", "NCT00000002"]


@pytest.mark.integration
@pytest.mark.skipif(not indication_up(), reason="the indication HydraDB node (make up-ind) is not on 7688")
def test_strict_ingest_round_trip_on_hydradb():
    """Write one trial into a fresh namespace in strict mode, retrieve with citations, then delete it."""
    settings = write_settings()
    namespace = scratch_namespace("trialgraph_test")  # never reused: see tests/conftest.py
    doc = build_document(_study("NCT01279954"))

    async def run():
        async with SelfGraph(make_store(settings), namespace=namespace, schema=build_schema(),
                             schema_mode="strict") as graph:
            try:
                totals = await ingest_documents(graph, [doc])
                assert totals["warnings"] == []
                again = await ingest_documents(graph, [doc])
                assert again["relations_written"] == totals["relations_written"]
                rel = (await graph.relations.list(from_entity="trial:nct01279954", type="HAS_PHASE")).items[0]
                assert [v.revision for v in await graph.relations.versions(rel.id)] == [1]
                result = await graph.retrieve("Which intervention does NCT01279954 use?", numbered=True)
                assert any(e.kind == "passage" for e in result.evidence)
                assert "Abatacept" in result.context
                ready = await graph.readiness()
                assert [i.code for i in ready.lint] == []
            finally:
                await drop_entities(graph)

    asyncio.run(run())





def _history_settings(tmp_path: Path) -> Settings:
    import shutil

    shutil.copytree(FIXTURES / "history", tmp_path / "ctgov" / "history")
    return dataclasses.replace(Settings.from_env(), data_dir=tmp_path)


def test_load_history_orders_versions_and_cleans_html(tmp_path):
    settings = _history_settings(tmp_path)
    assert history_trials(settings) == ["NCT01601847"]
    versions = load_history("NCT01601847", settings)
    assert [(v.version, v.effective_at) for v in versions] == [(0, "2012-05-17"), (1, "2013-01-23")]
    text = json.dumps(versions[0].study)
    assert "&#x2F;" not in text and "<li>" not in text
    criteria = versions[0].study["protocolSection"]["eligibilityModule"]["eligibilityCriteria"]
    assert "\n* " in criteria
    doc = build_document(versions[0].study, event_time=versions[0].effective_at)
    assert doc.event_time == "2012-05-17"
    assert any(r["type"] == "REQUIRES_CRITERION" and "-inc-" in r["to_entity"] for r in doc.facts["relations"])


def test_load_history_refuses_partial_download(tmp_path):
    settings = _history_settings(tmp_path)
    (tmp_path / "ctgov" / "history" / "NCT01601847" / "v1.json").unlink()
    with pytest.raises(FileNotFoundError):
        load_history("NCT01601847", settings)
    assert len(load_history("NCT01601847", settings, complete=False)) == 1


def test_trial_documents_put_current_record_last():
    study = _study("NCT01279954")
    versions = [
        StudyVersion("NCT01279954", 0, "2011-01-14", [], study),
        StudyVersion("NCT01279954", 1, "2012-03-01", [], study),
    ]
    docs = trial_documents(study, versions)
    assert [d.event_time for d in docs] == ["2011-01-14", "2012-03-01", "2019-02-21"]
    assert [d.event_time for d in trial_documents(study)] == ["2011-01-20"]


def test_amended_criterion_gets_a_new_entity_id():
    study = _study("NCT01279954")
    amended = copy.deepcopy(study)
    elig = amended["protocolSection"]["eligibilityModule"]
    elig["eligibilityCriteria"] = elig["eligibilityCriteria"].replace(
        "patients with vision-threatening autoimmune uveitis", "patients aged 6+ with autoimmune uveitis"
    )
    before = {e["id"] for e in build_document(study).facts["entities"] if "-inc-" in e["id"]}
    after = {e["id"] for e in build_document(amended).facts["entities"] if "-inc-" in e["id"]}
    assert len(before) == len(after) == 2
    assert len(before & after) == 1  # the unchanged criterion keeps its id
