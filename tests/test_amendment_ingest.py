from datetime import date

from trialgraph.amendment_ingest import build_amendment_facts, render_amendments
from trialgraph.contracts import Amendment, amendment_date_id, history_coverage_id, variable_amendment_id


def _a(change, day, vfrom, vto, before, after, variable="egfr", kind="inclusion"):
    return Amendment(nct_id="NCT00000001", date=date.fromisoformat(day), coverage="full history", variable=variable,
                     kind=kind, change=change, before_value=before, after_value=after, version_from=vfrom,
                     version_to=vto, before_text="eGFR >= 30" if before else None, after_text="eGFR >= 25" if after else None)


AMENDS = [_a("threshold_changed", "2021-06-30", 0, 3, ">= 30 mL/min/1.73m2", ">= 25 mL/min/1.73m2"),
          _a("threshold_changed", "2022-02-01", 3, 5, ">= 25 mL/min/1.73m2", ">= 20 mL/min/1.73m2"),
          _a("uncertain", "2022-02-01", 3, 5, "present", None, variable="caregiver", kind="exclusion"),
          _a("added", "2022-02-01", 3, 5, None, "> 85.79265 mmol/mol", variable="hba1c", kind="exclusion")]


def _rels(facts):
    return {(r["from_entity"], r["type"], r["to_entity"]) for r in facts["relations"]}


def test_full_history_trial_gets_one_variable_amendment_per_variable_and_kind():
    facts = build_amendment_facts("NCT00000001", "full history", AMENDS)
    rels = _rels(facts)
    va = variable_amendment_id("NCT00000001", "egfr", "inclusion")
    trial = "trial:nct00000001"
    assert (trial, "HAS_VARIABLE_AMENDMENT", va) in rels
    assert (va, "AMENDS_VARIABLE", "variable:egfr") in rels
    # the first counted change dates the variable amendment; both events are kept
    assert (va, "FIRST_AMENDED", amendment_date_id("2021-06-30")) in rels
    assert sum(1 for f, t, _ in rels if f == va and t == "HAS_EVENT") == 2
    assert (trial, "HAS_COVERAGE", history_coverage_id("full history")) in rels
    # uncertain changes are never written
    assert not any("caregiver" in x for r in rels for x in r)
    names = {e["id"]: e["name"] for e in facts["entities"]}
    assert names[va] == "egfr|inclusion"


def test_every_relation_quotes_a_line_of_the_rendered_source():
    facts = build_amendment_facts("NCT00000001", "full history", AMENDS)
    lines = set(render_amendments("NCT00000001", "full history", AMENDS, "ckd-amendments-v1").splitlines())
    for r in facts["relations"]:
        assert r["evidence"] and all(e["quote"] in lines for e in r["evidence"]), r


def test_partial_history_trial_gets_coverage_only():
    facts = build_amendment_facts("NCT00000001", "snapshots since 2026-12-14", AMENDS)
    assert _rels(facts) == {("trial:nct00000001", "HAS_COVERAGE", history_coverage_id("snapshots since 2026-12-14"))}
