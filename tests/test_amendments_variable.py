import json
from datetime import date

from trialgraph.amendments import diff_states, eligibility_states, normalize_state
from trialgraph.criteria.normalize import normalize_sync

V0 = "Inclusion Criteria:\n* Age ≥ 18 years\n* eGFR ≥ 30 mL/min/1.73m2\nExclusion Criteria:\n* Pregnancy"
V1 = "Inclusion Criteria:\n* Age ≥ 18 years\n* eGFR ≥ 25 mL/min/1.73m2\nExclusion Criteria:\n* Pregnancy\n* HbA1c > 10%"


def _state(text, version=0, day="2020-01-01"):
    return normalize_state("NCT00000001", version, date.fromisoformat(day), text, normalize=normalize_sync)


def _changes(old, new):
    return {(a.variable, a.kind, a.change): (a.before_value, a.after_value)
            for a in diff_states(old, new, coverage="full eligibility history")}


def test_threshold_change_addition_and_dates():
    out = diff_states(_state(V0, 0, "2020-01-01"), _state(V1, 3, "2021-06-30"), coverage="full eligibility history")
    got = {(a.variable, a.kind, a.change): (a.before_value, a.after_value) for a in out}
    assert got == {
        ("egfr", "inclusion", "threshold_changed"): (">= 30 mL/min/1.73m2", ">= 25 mL/min/1.73m2"),
        ("hba1c", "exclusion", "added"): (None, "> 85.79265 mmol/mol"),
    }
    egfr = next(a for a in out if a.variable == "egfr")
    assert (egfr.date, egfr.version_from, egfr.version_to, egfr.nct_id) == (date(2021, 6, 30), 0, 3, "NCT00000001")
    assert egfr.before_text == "eGFR ≥ 30 mL/min/1.73m2" and egfr.after_text == "eGFR ≥ 25 mL/min/1.73m2"
    assert egfr.coverage == "full eligibility history"


def test_removal_and_unchanged_text_produce_nothing_else():
    assert _changes(_state(V1), _state(V1)) == {}
    assert _changes(_state(V1), _state(V0)) == {
        ("egfr", "inclusion", "threshold_changed"): (">= 25 mL/min/1.73m2", ">= 30 mL/min/1.73m2"),
        ("hba1c", "exclusion", "removed"): ("> 85.79265 mmol/mol", None),
    }


def test_variable_moving_into_an_unparsed_clause_is_uncertain_not_removed():
    old = "Exclusion Criteria:\n* HbA1c > 10%"
    new = "Exclusion Criteria:\n* Poorly controlled diabetes (HbA1c > 10% on two occasions unless treated)"
    assert _changes(_state(old), _state(new)) == {("hba1c", "exclusion", "uncertain"): ("> 85.79265 mmol/mol", None)}


def test_kind_is_part_of_the_key():
    old = "Inclusion Criteria:\n* eGFR ≥ 30 mL/min/1.73m2"
    new = "Exclusion Criteria:\n* eGFR < 30 mL/min/1.73m2"
    assert set(_changes(_state(old), _state(new))) == {("egfr", "inclusion", "removed"), ("egfr", "exclusion", "added")}


def _version(d, v, text):
    (d / f"v{v}.json").write_text(json.dumps({"studyVersion": v, "study": {"protocolSection": {
        "identificationModule": {"nctId": "NCT00000001"}, "eligibilityModule": {"eligibilityCriteria": text}}}}))


def test_eligibility_states_only_pair_versions_with_nothing_missing_between(tmp_path):
    d = tmp_path / "NCT00000001"
    d.mkdir()
    changes = [{"version": 0, "date": "2020-01-01", "moduleLabels": []},
               {"version": 2, "date": "2020-05-01", "moduleLabels": ["Eligibility"]},
               {"version": 5, "date": "2021-01-01", "moduleLabels": ["Eligibility"]},
               {"version": 8, "date": "2022-01-01", "moduleLabels": ["Eligibility"]}]
    (d / "changes.json").write_text(json.dumps({"changes": changes}))
    for v, t in [(0, V0), (2, V1), (8, V0)]:   # version 5 is missing
        _version(d, v, t)
    pairs = eligibility_states("NCT00000001", history_dir=tmp_path)
    assert [(a.version, b.version) for a, b in pairs] == [(0, 2)]   # 2 -> 8 skips the missing 5
    assert pairs[0][1].date == date(2020, 5, 1) and pairs[0][1].text == V1


def test_add_or_remove_of_a_free_text_variable_is_uncertain():
    # extractor slugs are not stable identities: a reworded clause can come back under another slug
    def norm(text, kind, ev):
        from trialgraph.contracts import CriterionProps
        var = "previously_entered_study" if "entered" in text else "previously_entered_this_study"
        return [CriterionProps(kind=kind, category="other", parse_status="parsed", confidence=0.9, variable=var,
                               operator="present", parser="selfgraph", evidence=ev)]
    old = normalize_state("NCT1", 0, date(2020, 1, 1), "Exclusion Criteria:\n* Previously entered this study", normalize=norm)
    new = normalize_state("NCT1", 1, date(2021, 1, 1), "Exclusion Criteria:\n* Prior participation in this study",
                          normalize=norm)
    assert {(a.variable, a.change) for a in diff_states(old, new, coverage="full eligibility history")} == {
        ("previously_entered_study", "uncertain"), ("previously_entered_this_study", "uncertain")}
