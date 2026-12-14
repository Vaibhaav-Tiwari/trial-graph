from datetime import date

from trialgraph.amendment_ingest import build_amendment_facts, render_amendments
from trialgraph.contracts import Amendment, history_coverage_id, variable_amendment_id


def _a(change, day, vfrom, vto, before, after, variable="egfr", kind="inclusion"):
    return Amendment(nct_id="NCT00000001", date=date.fromisoformat(day), coverage="full eligibility history", variable=variable,
                     kind=kind, change=change, before_value=before, after_value=after, version_from=vfrom,
                     version_to=vto, before_text="eGFR >= 30" if before else None, after_text="eGFR >= 25" if after else None)


AMENDS = [_a("threshold_changed", "2021-06-30", 0, 3, ">= 30 mL/min/1.73m2", ">= 25 mL/min/1.73m2"),
          _a("threshold_changed", "2022-02-01", 3, 5, ">= 25 mL/min/1.73m2", ">= 20 mL/min/1.73m2"),
          _a("uncertain", "2022-02-01", 3, 5, "present", None, variable="caregiver", kind="exclusion"),
          _a("added", "2022-02-01", 3, 5, None, "> 85.79265 mmol/mol", variable="hba1c", kind="exclusion")]


def _rels(facts):
    return {(r["from_entity"], r["type"], r["to_entity"]) for r in facts["relations"]}


def test_full_history_trial_gets_one_variable_amendment_per_variable_and_kind():
    facts = build_amendment_facts("NCT00000001", "full eligibility history", AMENDS)
    rels = _rels(facts)
    va = variable_amendment_id("NCT00000001", "egfr", "inclusion")
    trial = "trial:nct00000001"
    assert (trial, "HAS_VARIABLE_AMENDMENT", va) in rels
    assert (va, "AMENDS_INCLUDED_VARIABLE", "variable:egfr") in rels
    hba1c = variable_amendment_id("NCT00000001", "hba1c", "exclusion")
    assert (hba1c, "AMENDS_EXCLUDED_VARIABLE", "variable:hba1c") in rels
    # both events are kept; the first counted change leads the variable amendment's name
    assert sum(1 for f, t, _ in rels if f == va and t == "HAS_EVENT") == 2
    assert (trial, "HAS_COVERAGE", history_coverage_id("full eligibility history")) in rels
    # uncertain changes are never written
    assert not any("caregiver" in x for r in rels for x in r)
    names = {e["id"]: e["name"] for e in facts["entities"]}
    assert names[va] == "2021-06-30|egfr|inclusion"
    assert all(n.startswith("20") for i, n in names.items() if i.startswith("amendmentevent:"))   # date first


def test_every_relation_quotes_a_line_of_the_rendered_source():
    facts = build_amendment_facts("NCT00000001", "full eligibility history", AMENDS)
    lines = set(render_amendments("NCT00000001", "full eligibility history", AMENDS, "ckd-amendments-v1").splitlines())
    for r in facts["relations"]:
        assert r["evidence"] and all(e["quote"] in lines for e in r["evidence"]), r


def test_partial_history_trial_gets_coverage_only():
    facts = build_amendment_facts("NCT00000001", "snapshots since 2026-12-14", AMENDS)
    assert _rels(facts) == {("trial:nct00000001", "HAS_COVERAGE", history_coverage_id("snapshots since 2026-12-14"))}


def test_amendment_templates_are_anchored_read_only_and_cut_both_dates():
    from trialgraph import aggregate

    for qid, start in [("amended.count", "MATCH (v:Variable)"), ("amended.members", "MATCH (v:Variable)"),
                       ("amendment_events.members", "MATCH (v:Variable)"),
                       ("covered.count", "MATCH (hc:HistoryCoverage)"), ("covered.members", "MATCH (hc:HistoryCoverage)")]:
        q = aggregate.TEMPLATES[qid]
        assert q.startswith(start), qid                      # starts at an indexed node, no full edge scan
        assert not aggregate._WRITE.search(q), qid
    assert "v.sid IN $variable_ids" in aggregate.TEMPLATES["amended.count"]
    assert "va.name < $before" in aggregate.TEMPLATES["amended.count"]          # amendment date
    assert "fp.name < $before" in aggregate.TEMPLATES["amended.count"]          # first-posted date
    assert "ev.name < $before" in aggregate.TEMPLATES["amendment_events.members"]
    assert "hc.sid = $coverage_id" in aggregate.TEMPLATES["covered.count"]


def test_expected_counts_and_loading(tmp_path):
    import json

    from trialgraph.amendment_ingest import expected_counts, load_amendments

    doc = {"version": "ckd-amendments-v1",
           "trials": {"NCT00000001": {"coverage": "full eligibility history", "pairs": 2},
                      "NCT00000002": {"coverage": "snapshots since 2026-12-14", "pairs": 0}},
           "amendments": [a.model_dump(mode="json") for a in AMENDS]
                         + [AMENDS[0].model_copy(update={"nct_id": "NCT00000002"}).model_dump(mode="json")]}
    p = tmp_path / "a.json"
    p.write_text(json.dumps(doc))
    meta, trials, amends = load_amendments(p)
    assert meta["version"] == "ckd-amendments-v1" and len(amends["NCT00000001"]) == 4
    exp = expected_counts(trials, amends)
    # NCT00000002 isn't full eligibility history: never counted; uncertain changes never counted
    assert exp == {"covered": 1, "amended": {"egfr|inclusion": ["NCT00000001"], "hba1c|exclusion": ["NCT00000001"]}}


def test_writes_need_the_stock_selfgraph():
    import pytest

    from trialgraph.amendment_ingest import require_stock_selfgraph

    require_stock_selfgraph()                      # the venv's release
    with pytest.raises(RuntimeError):
        require_stock_selfgraph("9.9.9")


def test_cli_refuses_a_namespace_it_was_not_asked_to_write(tmp_path):
    import pytest

    from trialgraph.amendment_ingest import _main

    with pytest.raises(SystemExit, match="confirm-namespace"):
        _main(["--indication", "ckd", "--amendments", str(tmp_path / "x.json"), "--confirm-namespace", "trialgraph_eval"])


def test_writer_is_recorded():
    from trialgraph.amendment_ingest import selfgraph_writer

    assert selfgraph_writer().startswith("selfgraph 0.3.0 (")


def test_ingest_awaits_mains_chunk_guard_for_its_single_call(monkeypatch):
    import asyncio

    from trialgraph import ingest
    from trialgraph.amendment_ingest import ingest_amendments

    seen = []

    async def guard(n):
        seen.append(n)
        raise RuntimeError("stop before opening a graph")

    monkeypatch.setattr(ingest, "require_chunk_safe_selfgraph", guard)
    import pytest

    from trialgraph.config import Settings
    with pytest.raises(RuntimeError, match="stop before"):
        asyncio.run(ingest_amendments(Settings(), "trialgraph_scratch_x", {}, {}, version="v"))
    assert seen == [1]
