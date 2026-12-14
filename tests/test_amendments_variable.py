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


def test_a_rule_moved_to_the_other_list_admitting_the_same_patients_is_no_change():
    old = "Inclusion Criteria:\n* eGFR ≥ 30 mL/min/1.73m2"
    new = "Exclusion Criteria:\n* eGFR < 30 mL/min/1.73m2"
    assert _changes(_state(old), _state(new)) == {}


def test_a_move_that_changes_the_admitted_patients_still_counts():
    old = "Inclusion Criteria:\n* eGFR ≥ 30 mL/min/1.73m2"
    new = "Exclusion Criteria:\n* eGFR < 25 mL/min/1.73m2"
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


# --- QA false amendments (abridged real texts); each flagged change must not be counted ---------------------------

COUNTED = {"added", "removed", "threshold_changed"}

QA_CASES = {
    # v27 -> v45: the pregnancy test line moved under Exclusion Criteria, inside a run-on clause
    "NCT01305200": ("Inclusion Criteria:\n* Age >= 18 years\n* Negative pregnancy test\nExclusion Criteria:\n* HIV",
                    ("Inclusion Criteria:\n* Age >= 18 years\nExclusion Criteria:\n* HIV\n* Females of childbearing "
                    "potential must have a negative pregnancy test; patients must agree to use birth control"),
                    ("pregnancy_test", "inclusion")),
    # v0 -> v1: "1 ." numbering and "> or =" made the same line unreadable
    "NCT01356849": ("Inclusion Criteria:\n1. Patient is >= 18 years old.\nExclusion Criteria:\n* Pregnancy",
                    "Inclusion Criteria:\n1 .Patient is > or = 18 years old.\nExclusion Criteria:\n* Pregnancy",
                    ("age", "inclusion")),
    # v1 -> v2: line breaks lost; the exclusion list ran into the inclusion list
    "NCT01617681": ("Inclusion Criteria:\n* Body weight >= 8 kg\nExclusion Criteria:\n* Serum potassium >5.3 mmol/L;",
                    ("Inclusion Criteria:\n* Body weight >= 8 kg; Exclusion Criteria: Serum potassium >5.3 mmol/L; "
                    "Uncontrolled diabetes mellitus, as defined by the investigator;"),
                    ("potassium", "exclusion")),
    # v0 -> v1: v0's exclusion list sat in one inclusion line
    "NCT01986855": (("Inclusion Criteria:\n* Type 2 diabetes Exclusion Criteria: - History of type 1 diabetes - Has a "
                    "positive urine pregnancy test - Other"),
                    ("Inclusion Criteria:\n* Type 2 diabetes\nExclusion Criteria:\n* History of type 1 diabetes\n"
                    "* Has a positive urine pregnancy test"),
                    ("pregnancy_test", "exclusion")),
    # v11 -> v13: "blood pressure less than 150/90" in both; v13 split by study part
    "NCT02836574": (("Inclusion Criteria:\n1. The subject has blood pressure less than 150/90 at the Screening Visit, "
                    "prior to renal biopsy.\nExclusion Criteria:\n1. Type 1 diabetes"),
                    ("<p>Inclusion Criteria for Study Part 1:</p><ol><li>The subject has systolic blood pressure less "
                    "than 150 mmHg at the Screening Visit.</li></ol><p>Exclusion Criteria for Study Part 1:</p><ol>"
                    "<li>Type 1 diabetes</li></ol><p>Inclusion Criteria for Study Part 2:</p><ol><li>Enrolled in "
                    "Part 1.</li></ol><p>Exclusion Criteria for Study Part 2:</p><ol><li>Dialysis</li></ol>"),
                    ("sbp", "inclusion")),
    # v4 -> v7: exclusion "SBP >155 or DBP >95" became inclusion "Blood pressure <=155/95"
    "NCT06217302": (("Inclusion Criteria:\n* Age >= 18 years\nExclusion Criteria:\n* Systolic blood pressure >155 mmHg "
                    "or diastolic blood pressure >95 mmHg at screening;"),
                    ("Inclusion Criteria:\n* Age >= 18 years\n* Blood pressure ≤155/95 mmHg at screening\n"
                    "Exclusion Criteria:\n* Pregnancy"),
                    ("dbp", "exclusion")),
}


def test_qa_false_amendments_are_not_counted():
    for nct, (old, new, flagged) in QA_CASES.items():
        got = _changes(_state(old), _state(new, 1))
        counted = {k for k in got if k[2] in COUNTED}
        assert not {k for k in counted if k[:2] == flagged}, (nct, got)
        assert not [k for k in counted if k[0] in ("sbp", "dbp", "age", "pregnancy_test", "potassium")], (nct, got)


def test_formatting_only_changes_are_not_amendments():
    old = "Inclusion Criteria:\n1. Age >= 18 years\n2. eGFR >= 30 mL/min/1.73m2"
    new = "<p>Inclusion Criteria:</p><ul><li>Age &gt;= 18 years</li><li>eGFR &gt;=  30 mL/min/1.73m2</li></ul>"
    assert _changes(_state(old), _state(new, 1)) == {}


def test_real_changes_still_count():
    # NCT01601847 v4 -> v5: vitamin D cutoff < 15 -> < 10 ng/mL; an eGFR floor lowered; a new exclusion
    old = "Inclusion Criteria:\n* eGFR >= 30 mL/min/1.73m2\nExclusion Criteria:\n* Pregnancy"
    new = "Inclusion Criteria:\n* eGFR >= 20 mL/min/1.73m2\nExclusion Criteria:\n* Pregnancy\n* HbA1c > 10%"
    got = _changes(_state(old), _state(new, 1))
    assert ("egfr", "inclusion", "threshold_changed") in got and ("hba1c", "exclusion", "added") in got
    moved = "Exclusion Criteria:\n* eGFR < 15 mL/min/1.73m2\n* Pregnancy"
    assert ("egfr", "exclusion", "added") in _changes(_state(old), _state(moved, 1))


def test_scoped_clauses_never_reach_the_bounds_even_if_normalize_ignores_the_section():
    def blind(clause, kind, ev):  # like build_amendments' lookup: answers from a cache keyed by text only
        return normalize_sync(clause, kind, ev.model_copy(update={"section": "eligibility"}))

    def state(text, v):
        return normalize_state("NCT00000001", v, date(2020, 1, 1 + v), text, normalize=blind)

    old = ("Inclusion Criteria for Part A:\n* eGFR >= 30 mL/min/1.73m2\nInclusion Criteria for Part B:\n"
           "* eGFR >= 20 mL/min/1.73m2")
    new = old.replace(">= 20", ">= 15")
    assert state(old, 0).bounds == {}
    assert [a for a in diff_states(state(old, 0), state(new, 1), coverage="x") if a.change in COUNTED] == []


def test_comparator_and_decimal_changes_are_not_formatting():
    from trialgraph.amendments import text_key

    for old, new in [("* eGFR > 15 mL/min/1.73m2", "* eGFR ≥ 15 mL/min/1.73m2"), ("Age < 18", "Age > 18"),
                     ("ALT ≤ 1.5 x ULN", "ALT ≤ 15 x ULN")]:
        assert text_key(old) != text_key(new), (old, new)
    assert text_key("* eGFR >= 15") == text_key("1. eGFR &gt;= 15") == text_key("eGFR ≥ 15")
    old, new = "Inclusion Criteria:\n* eGFR > 15 mL/min/1.73m2", "Inclusion Criteria:\n* eGFR ≥ 15 mL/min/1.73m2"
    assert ("egfr", "inclusion", "threshold_changed") in _changes(_state(old), _state(new, 1))
