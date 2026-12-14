"""TrialGraph pipeline with a fake SelfGraph and a fake LLM; one live read-only test when HydraDB is up."""

from __future__ import annotations

import asyncio
import socket
from types import SimpleNamespace as NS

import pytest

from trialgraph.graph_rag import TrialGraphQA, select_attributes, split_passage
from trialgraph.llm import LLMReply, cited_numbers, final_answer
from trialgraph.models import GraphAnswer


def ent(eid, etype, name, **props):
    return NS(id=eid, type=etype, name=name, properties=props)


def rel(rid, src, rtype, dst):
    return NS(id=rid, from_entity=src, type=rtype, to_entity=dst)


TRIAL = ent("trial:nct1", "Trial", "NCT00000001", nct_id="NCT00000001", official_title="Trial One",
            start_date="2012-03-01")
ENTS = [
    ent("intervention:x", "Intervention", "Drug X"),
    ent("interventiontype:drug", "InterventionType", "Drug"),
    ent("interventiontype:other", "InterventionType", "Other"),
    ent("om:res", "OutcomeMeasure", "Response", source="results"),
    ent("om:reg", "OutcomeMeasure", "Registered only", source="registered"),
    ent("outcomedesignation:primary", "OutcomeDesignation", "Primary"),
    ent("outcomedesignation:other", "OutcomeDesignation", "Other Pre Specified"),
    ent("eligibilitycriterion:adult", "EligibilityCriterion", "Adult", kind="age_group"),
]
RELS = [
    rel("r1", "trial:nct1", "USES_INTERVENTION", "intervention:x"),
    rel("r2", "intervention:x", "HAS_INTERVENTION_TYPE", "interventiontype:drug"),
    rel("r3", "trial:nct1", "HAS_OUTCOME", "om:res"),
    rel("r4", "om:res", "HAS_DESIGNATION", "outcomedesignation:primary"),
    rel("r5", "trial:nct1", "HAS_OUTCOME", "om:reg"),
    rel("r6", "om:reg", "HAS_DESIGNATION", "outcomedesignation:other"),
    rel("r7", "trial:nct1", "REQUIRES_CRITERION", "eligibilitycriterion:adult"),
    # The shared Intervention also has an Other type, stated only by another trial's record.
    rel("r8", "intervention:x", "HAS_INTERVENTION_TYPE", "interventiontype:other"),
]
QUOTES = {"r2": "Intervention: Drug X (type: Drug)", "r4": "Primary outcome: Response",
          "r6": "Other Pre Specified outcome: Registered only", "r7": "Eligible age group: Adult"}


class FakeGraph:
    def __init__(self, verdict="partial"):
        self.verdict = verdict
        self.calls: list[str] = []
        self.entities = NS(list=self._list)
        self.relations = NS(evidence=self._evidence)

    async def _list(self, type=None, limit=1000, cursor=None):
        return NS(items=[TRIAL], next_cursor=None)

    async def _evidence(self, rid, limit=1):
        if rid == "r8":
            return NS(items=[NS(quote="Intervention: Drug X (type: Other)", source_id="ctgov:NCT00000002")])
        return NS(items=[NS(quote=QUOTES[rid], source_id="ctgov:NCT00000001")] if rid in QUOTES else [])

    async def check_answerable(self, question, depth=3, as_of=None):
        self.calls.append("check_answerable")
        return NS(verdict=self.verdict, missing=["capital"] if self.verdict == "not_answerable" else [],
                  hub_only=[], connected=[], terms=[])

    async def retrieve(self, question, **kw):
        self.calls.append("retrieve")
        assert kw["strategy"] == "ppr" and kw["skip_hubs"] is True and kw["numbered"] is True
        text = "[section: NCT00000001: Trial One > Eligibility]\n- Eligible age group: Adult"
        return NS(evidence=[NS(kind="passage", id="p1", text=text)])

    async def search(self, query, kinds=None, k=20, as_of=None):
        text = "## Status\n- Start date: 2012-03\n- First posted: 2012-04"
        return NS(hits=[NS(passage=NS(source_id="ctgov:NCT00000001", text=text))])

    async def neighbors(self, eid, depth=2, direction="out", limit=1000, as_of=None):
        self.calls.append("neighbors")
        return NS(start=TRIAL, neighbors=[NS(entity=e) for e in ENTS], relations=RELS)


class FakeLLM:
    model = "fake"

    def __init__(self, text):
        self.text = text
        self.prompts: list[str] = []

    async def complete(self, system, user, *, cache_prefix=0):
        self.prompts.append(user)
        self.cache_prefix = cache_prefix
        return LLMReply(self.text, 100, 10, 0.001, 5.0)


def run(coro):
    return asyncio.run(coro)


def test_gate_abstains_without_calling_llm():
    graph, llm = FakeGraph("not_answerable"), FakeLLM("unused")
    out = run(TrialGraphQA(graph, llm).run("What is the capital of France?"))
    assert out.answer.abstained and "capital" in out.answer.abstain_reason
    assert llm.prompts == [] and graph.calls == ["check_answerable"]
    assert isinstance(out.answer, GraphAnswer)


def test_designations_use_results_outcomes_only():
    llm = FakeLLM("x")
    run(TrialGraphQA(FakeGraph(), llm).run("Which outcome designations are used in Drug intervention trials?"))
    ctx = llm.prompts[0]
    assert "outcome designations (posted results): Primary [" in ctx
    assert "Other Pre Specified" not in ctx.split("Retrieved protocol evidence")[0]


def test_citations_and_path_follow_cited_items():
    llm = FakeLLM("Trial One uses a drug [2] and reports Primary outcomes [3].\nANSWER: Drug")
    out = run(TrialGraphQA(FakeGraph(), llm).run("What intervention types do primary outcome trials use?")).answer
    assert [c.n for c in out.citations] == [2, 3]
    assert out.citations[0].text == "Intervention: Drug X (type: Drug)" and out.citations[0].nct_id == "NCT00000001"
    assert {e.rel_type for e in out.path} == {"USES_INTERVENTION", "HAS_INTERVENTION_TYPE", "HAS_OUTCOME",
                                              "HAS_DESIGNATION"}
    assert out.retrieved_tokens > 0 and out.cost_usd == 0.001 and not out.abstained


def test_start_date_cites_the_protocol_line_not_the_padded_property():
    llm = FakeLLM("x")
    run(TrialGraphQA(FakeGraph(), llm).run("Which trial started earliest?"))
    qa = TrialGraphQA(FakeGraph(), llm)
    _, items, _ = run(qa.build_context("Which trial started earliest?", None, set()))
    status = [i.citation for i in items.values() if i.citation.section == "Status"]
    assert [c.text for c in status] == ["Start date: 2012-03"]


def test_llm_abstention_is_reported():
    out = run(TrialGraphQA(FakeGraph(), FakeLLM("INSUFFICIENT EVIDENCE")).run("What dose of drug X?")).answer
    assert out.abstained and out.abstain_reason


def test_attribute_selection_and_parsing():
    assert select_attributes("Compare the adult eligibility status of A and B") == ["ages"]
    assert set(select_attributes("Which trial using Drug interventions started earliest?")) == {"interventions",
                                                                                                "start"}
    assert split_passage("[section: NCT01234567: T > Eligibility]\n- a") == ("NCT01234567", "Eligibility", "- a")
    assert cited_numbers("a [2][1] b [1, 3]") == [2, 1, 3]
    assert final_answer("blah\nANSWER: Drug, Other") == "Drug, Other"


def _hydradb_up() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 7687), timeout=1):
            return True
    except OSError:
        return False


@pytest.mark.integration
@pytest.mark.skipif(not _hydradb_up(), reason="HydraDB not reachable on 127.0.0.1:7687")
def test_live_context_reads_trialgraph_eval():
    """Read-only: the fact table covers all 13 tier_a trials and every fact citation is a stored quote."""
    from trialgraph.config import Settings
    from trialgraph.ingest import open_graph

    async def go():
        async with open_graph(Settings.from_env()) as graph:
            qa = TrialGraphQA(graph, None)
            q = "Which intervention types appear in both Other Pre Specified and Primary outcome designation trials?"
            ctx, items, attrs = await qa.build_context(q, None, set())
            return ctx, items, attrs

    ctx, items, attrs = run(go())
    assert {"interventions", "designations"} <= set(attrs)
    assert ctx.count("\nTrial NCT") == 13
    assert all(i.citation.text and i.citation.nct_id.startswith("NCT") for i in items.values())


def test_intervention_types_are_scoped_to_the_trial_that_states_them():
    llm = FakeLLM("x")
    run(TrialGraphQA(FakeGraph(), llm).run("Which intervention types does the trial use?"))
    assert "intervention types: Drug (Drug X) [" in llm.prompts[0]
    assert "Other" not in llm.prompts[0].split("outcome designations")[0]


def test_qa_singleton_opens_one_graph_under_concurrent_first_calls(monkeypatch):
    import trialgraph.graph_rag as gr
    import trialgraph.llm as llm_mod
    from trialgraph import ingest

    opened = []

    class G:
        async def __aenter__(self):
            await asyncio.sleep(0.01)
            return self

    monkeypatch.setattr(ingest, "open_graph", lambda settings, **kw: opened.append(1) or G())
    monkeypatch.setattr(llm_mod, "LiteLLM", lambda settings: FakeLLM("x"))
    monkeypatch.setattr(gr, "_default", None)
    monkeypatch.setattr(gr, "_default_lock", asyncio.Lock())

    async def go():
        return await asyncio.gather(*(gr._qa() for _ in range(5)))

    qas = run(go())
    assert len(opened) == 1 and len({id(q) for q in qas}) == 1
