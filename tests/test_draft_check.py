"""W3.2 draft check, with fake aggregation results (no graph) and the real W2 normalizer."""

from __future__ import annotations

import asyncio
from datetime import date

from trialgraph.contracts import AggResult, AggRow, DraftCheckRequest, Indication
from trialgraph.criteria.normalize import normalize_sync
from trialgraph.draft_check import position, run_draft_check, split_draft

IND = Indication(key="ckd", label="Chronic Kidney Disease", conditions=["Chronic Kidney Disease"])
SCOPE = [f"NCT{i:08d}" for i in range(1, 11)]


def row(name: str, members: list[str]) -> AggRow:
    return AggRow(key=name, value=len(members), members=members, evidence=[f"relation:{name}"])


class FakeAgg:
    """Stands in for trialgraph.aggregate: shares and thresholds per variable, all from fixed rows."""

    def __init__(self, uses: dict[tuple[str, str], list[str]], thresholds: dict[str, list[AggRow]]) -> None:
        self.uses, self.thresholds = uses, thresholds
        self.calls: list[str] = []

    async def trials_in_scope(self, graph, *, before):
        return SCOPE

    async def variable_share(self, graph, variable, kind, *, before, total=None):
        self.calls.append(f"share:{variable}:{kind}")
        members = self.uses.get((variable, kind), [])
        return AggResult(query_id="share", params={"variable": variable, "kind": kind}, before=before,
                         total_trials=len(SCOPE),
                         rows=[AggRow(key="uses", value=len(members), members=members,
                                      evidence=[f"relation:{variable}-{m}" for m in members])])

    async def variable_shares(self, graph, keys, *, before, total):
        return {k: await self.variable_share(graph, *k, before=before, total=total) for k in keys}

    async def thresholds_for(self, graph, variables, *, before, total):
        return {v: await self.all_thresholds(graph, v, before=before, total=total) for v in variables}

    async def all_thresholds(self, graph, variable, *, before, total=None):
        self.calls.append(f"thresholds:{variable}")
        return AggResult(query_id="distribution", params={"variable": variable}, before=before,
                         total_trials=len(SCOPE), rows=self.thresholds.get(variable, []))


def coverage_of(nct: str):
    return ("full eligibility history", None) if nct in SCOPE[:3] else ("current only", None)


def check(text: str, agg: FakeAgg, before: date | None = None):
    req = DraftCheckRequest(indication="ckd", text=text, before=before)
    return asyncio.run(run_draft_check(None, IND, req, normalize=normalize_sync, coverage_of=coverage_of,
                                       aggregate=agg))


EGFR = "mL/min/1.73m2"


def test_position_stricter_than():
    rows = [row(f"egfr|inclusion|>=|{v}|{EGFR}", m) for v, m in
            (("15", ["A"]), ("30", ["B", "C"]), ("45", ["D"]), ("60", ["E"]))]
    p = position(45.0, "lower", rows, "inclusion")
    assert (p.stricter_than, p.looser_than, p.comparable) == (0.6, 0.2, 5)  # ties (45) count as neither
    assert position(1.0, "equal", rows, "inclusion") is None


# Stricter = admits fewer patients. Real CKD criteria shapes, one test per kind and bound direction.
def test_inclusion_lower_bound_higher_is_stricter():  # "eGFR >= 30" (inclusion)
    rows = [row(f"egfr|inclusion|>=|{v}|{EGFR}", [f"T{v}"]) for v in ("15", "20", "30", "45")]
    p = position(30.0, "lower", rows, "inclusion")
    assert (p.stricter_than, p.looser_than) == (0.5, 0.25)  # stricter than >=15 and >=20, looser than >=45


def test_inclusion_upper_bound_lower_is_stricter():  # "eGFR <= 60" (inclusion)
    rows = [row(f"egfr|inclusion|<=|{v}|{EGFR}", [f"T{v}"]) for v in ("45", "60", "75", "90")]
    p = position(60.0, "upper", rows, "inclusion")
    assert (p.stricter_than, p.looser_than) == (0.5, 0.25)  # stricter than <=75 and <=90, looser than <=45


def test_exclusion_greater_than_lower_is_stricter():  # "exclude potassium > 5.5"
    rows = [row(f"potassium|exclusion|>|{v}|mmol/L", [f"T{v}"]) for v in ("5", "5.5", "6", "6.5")]
    p = position(5.5, "lower", rows, "exclusion")
    # Excluding above 5.5 excludes more patients than excluding above 6 or 6.5 (stricter), fewer than above 5.
    assert (p.stricter_than, p.looser_than) == (0.5, 0.25)


def test_exclusion_less_than_higher_is_stricter():  # "exclude eGFR < 15"
    rows = [row(f"egfr|exclusion|<|{v}|{EGFR}", [f"T{v}"]) for v in ("10", "15", "20", "30")]
    p = position(15.0, "upper", rows, "exclusion")
    # Excluding below 15 excludes more than below 10 (stricter), fewer than below 20 or 30 (looser).
    assert (p.stricter_than, p.looser_than) == (0.25, 0.5)


def test_kinds_and_bound_directions_are_never_mixed():
    agg = FakeAgg(uses={("potassium", "exclusion"): SCOPE[:3]},
                  thresholds={"potassium": [row("potassium|inclusion|<=|5|mmol/L", SCOPE[:2]),
                                            row("potassium|exclusion|<|3.5|mmol/L", SCOPE[2:3])]})
    c = check("Exclusion Criteria:\n* Serum potassium > 5.5 mmol/L", agg).criteria[0]
    assert c.distribution == [] and c.position is None and c.note == "not comparable"


def test_draft_position_converts_units_and_refuses_unknown():
    agg = FakeAgg(
        uses={("creatinine", "inclusion"): SCOPE[:4], ("alt", "inclusion"): SCOPE[:3]},
        thresholds={
            "creatinine": [row("creatinine|inclusion|<=|132.6|umol/L", SCOPE[:2]),
                           row("creatinine|inclusion|<=|176.8|umol/L", SCOPE[2:4])],
            "alt": [row("alt|inclusion|<=|120|U/L", SCOPE[:3])],
        })
    res = check("Inclusion Criteria:\n* Serum creatinine <= 1.5 mg/dL\n* ALT <= 3 x ULN", agg)
    creat, alt = res.criteria
    assert creat.draft.unit == "umol/L" and creat.draft.value == 132.6  # converted, then compared
    assert [r.key for r in creat.distribution] == ["creatinine|inclusion|<=|132.6|umol/L",
                                                    "creatinine|inclusion|<=|176.8|umol/L"]
    assert creat.position.comparable == 4 and creat.position.stricter_than == 0.5 and creat.note is None
    assert alt.note == "no comparable unit" and alt.distribution == [] and alt.position is None  # never raw


def test_draft_check_handles_no_precedents():
    res = check("Inclusion Criteria:\n* eGFR >= 30 mL/min/1.73m2", FakeAgg(uses={}, thresholds={}))
    c = res.criteria[0]
    assert c.share.value == 0 and c.share.members == [] and c.of_trials == 10
    assert c.note == "no precedents" and c.position is None and c.distribution == []


def test_unparsed_draft_lines_are_listed_not_guessed():
    text = ("Inclusion Criteria:\n* eGFR >= 30 mL/min/1.73m2\n"
            "Exclusion Criteria:\n* Patients deemed unsuitable by the investigator")
    agg = FakeAgg(uses={("egfr", "inclusion"): SCOPE[:2]}, thresholds={})
    res = check(text, agg)
    assert res.unparsed == ["Patients deemed unsuitable by the investigator"]
    assert [c.draft.variable for c in res.criteria] == ["egfr"]
    assert all(c.draft.parse_status == "parsed" for c in res.criteria)


def test_every_number_has_query_id_and_members():
    agg = FakeAgg(uses={("egfr", "inclusion"): SCOPE[:5], ("age", "inclusion"): SCOPE},
                  thresholds={"egfr": [row(f"egfr|inclusion|>=|30|{EGFR}", SCOPE[:5])],
                              "age": [row("age|inclusion|>=|18|years", SCOPE),
                                      row("age|inclusion|<=|75|years", SCOPE[:6])]})
    res = check("Inclusion Criteria:\n* eGFR >= 30 mL/min/1.73m2\n* Age 18 to 75 years", agg)
    assert len(res.criteria) == 3  # the age range is two criteria
    for c in res.criteria:
        assert "share" in c.query_ids and c.share.value == len(c.share.members)
        for r in c.distribution:
            assert "distribution" in c.query_ids and r.value == len(r.members) and r.members
    assert res.coverage.full_history == 3 and res.coverage.current_only == 7 and res.coverage.total == 10


def test_split_draft_keeps_kind():
    text = "Inclusion Criteria:\n* Age >= 18\nExclusion Criteria:\n* eGFR < 15"
    assert split_draft(text) == [("Age >= 18", "inclusion"), ("eGFR < 15", "exclusion")]


def test_entry_point_rejects_empty_text_and_unknown_indication():
    import pytest

    from trialgraph.draft_check import draft_check

    with pytest.raises(ValueError):
        asyncio.run(draft_check("   "))
    with pytest.raises(KeyError):
        asyncio.run(draft_check("Age >= 18", indication="no-such-indication"))


def test_default_coverage_labels(tmp_path, monkeypatch):
    import json

    from trialgraph.draft_check import default_coverage_of

    hist, snaps = tmp_path / "h", tmp_path / "s"
    (hist / "NCT1").mkdir(parents=True)
    (hist / "NCT1" / "changes.json").write_text(json.dumps({"changes": [{"version": 0}, {"version": 1}]}))
    (hist / "NCT1" / "v0.json").write_text("{}")
    (hist / "NCT1" / "v1.json").write_text("{}")
    (hist / "NCT2").mkdir()
    (hist / "NCT2" / "changes.json").write_text(json.dumps({"changes": [{"version": 0}, {"version": 1}]}))
    (hist / "NCT2" / "v0.json").write_text("{}")  # partial history is not full
    (snaps / "2026-12-14").mkdir(parents=True)
    (snaps / "2026-12-14" / "NCT2.json").write_text("{}")
    monkeypatch.setenv("TRIALGRAPH_HISTORY_DIR", str(hist))
    monkeypatch.setenv("TRIALGRAPH_SNAPSHOT_ROOT", str(snaps))
    assert default_coverage_of("NCT1") == ("full eligibility history", None)
    # one of two eligibility versions on disk: partial, which says more than the snapshot date would
    assert default_coverage_of("NCT2") == ("eligibility history partial (1 of 2 eligibility versions)", None)
    assert default_coverage_of("NCT3") == ("current only", None)


def test_check_request_wiring_matches_entry_point():
    import importlib

    import pytest

    module, func = ["trialgraph.draft_check", "check_request"]
    fn = getattr(importlib.import_module(module), func)
    with pytest.raises(ValueError):
        asyncio.run(fn(DraftCheckRequest(indication="ckd", text="  ")))
    with pytest.raises(KeyError):
        asyncio.run(fn(DraftCheckRequest(indication="no-such", text="Age >= 18")))


def test_a_trial_with_two_thresholds_counts_once_at_its_binding_one():
    # Trial A states age >= 18 in one clause and age >= 20 in another; its binding (strictest) bound is >= 20.
    rows = [row("age|inclusion|>=|18|years", ["A", "B"]), row("age|inclusion|>=|20|years", ["A"]),
            row("age|inclusion|>=|21|years", ["C"])]
    p = position(19.0, "lower", rows, "inclusion")
    assert p.comparable == 3  # distinct trials, not 4 trial-threshold pairs
    # Draft >= 19 is stricter than B (>= 18) and looser than A (>= 20) and C (>= 21); A is not counted twice.
    assert (p.stricter_than, p.looser_than) == (round(1 / 3, 4), round(2 / 3, 4))
    q = position(20.0, "lower", rows, "inclusion")  # ties with A's binding bound
    assert (q.stricter_than, q.looser_than, q.comparable) == (round(1 / 3, 4), round(1 / 3, 4), 3)


def test_exclusion_with_two_greater_than_bounds_binds_at_the_lower_one():
    # Trial A excludes potassium > 5.5 and, in another clause, > 6.0: its binding bound is > 5.5 (it excludes more).
    rows = [row("potassium|exclusion|>|5.5|mmol/L", ["A", "B"]), row("potassium|exclusion|>|6|mmol/L", ["A", "C"])]
    p = position(5.8, "lower", rows, "exclusion")
    assert p.comparable == 3
    # Draft "> 5.8" is looser than A and B (both > 5.5) and stricter than C (> 6).
    assert (p.stricter_than, p.looser_than) == (round(1 / 3, 4), round(2 / 3, 4))


def test_comparable_never_exceeds_the_trials_using_the_variable():
    agg = FakeAgg(uses={("age", "inclusion"): SCOPE[:3]},
                  thresholds={"age": [row("age|inclusion|>=|18|years", SCOPE[:3]),
                                      row("age|inclusion|>=|20|years", SCOPE[:2])]})
    c = check("Inclusion Criteria:\n* Age >= 19 years", agg).criteria[0]
    assert c.position.comparable == 3 <= c.share.value
    assert sum(int(r.value) for r in c.distribution) == 5  # threshold rows still count each statement


class FakeAmendAgg(FakeAgg):
    """FakeAgg plus W5.2 amendments: SCOPE[0] and SCOPE[1] amended eGFR (inclusion); 3 trials have full eligibility history."""

    async def history_covered(self, graph, *, before):
        return AggRow(key="full eligibility history", value=3, members=SCOPE[:3])

    async def amended_variables(self, graph, keys, *, before, total):
        out = {}
        for v, k in keys:
            members = SCOPE[:2] if (v, k) == ("egfr", "inclusion") else []
            out[(v, k)] = AggResult(query_id="amended", params={"variable": v, "kind": k}, before=before,
                                    total_trials=total, rows=[AggRow(key="amended", value=len(members),
                                                                     members=members, evidence=["rel:h"] * bool(members))])
        return out

    async def amendment_events(self, graph, keys, *, before, members=None):
        assert members == {k: (SCOPE[:2] if k == ("egfr", "inclusion") else []) for k in keys}
        from trialgraph.contracts import Amendment

        ev = Amendment(nct_id=SCOPE[0], date=date(2021, 6, 30), before_text=None, after_text=None,
                       coverage="full eligibility history", variable="egfr", kind="inclusion", change="threshold_changed",
                       before_value=">= 30 mL/min/1.73m2", after_value=">= 25 mL/min/1.73m2", version_from=0,
                       version_to=3, evidence=["rel:event"])
        return {k: [ev] if k == ("egfr", "inclusion") else [] for k in keys}


def test_amended_variable_share_and_cited_examples():
    agg = FakeAmendAgg({("egfr", "inclusion"): SCOPE[:4], ("age", "inclusion"): SCOPE}, {})
    res = check("Inclusion Criteria:\n* eGFR ≥ 30 mL/min/1.73m2\n* Age ≥ 18 years", agg)
    egfr = next(c for c in res.criteria if c.draft.variable == "egfr")
    age = next(c for c in res.criteria if c.draft.variable == "age")
    assert (egfr.amended.value, egfr.amended.members, egfr.amended_of) == (2, SCOPE[:2], 3)
    assert [(a.nct_id, a.before_value, a.after_value, a.evidence) for a in egfr.amendments] == [
        (SCOPE[0], ">= 30 mL/min/1.73m2", ">= 25 mL/min/1.73m2", ["rel:event"])]
    assert "amended" in egfr.query_ids
    assert (age.amended.value, age.amendments) == (0, [])


def test_without_amendment_aggregates_the_check_still_runs():
    res = check("Inclusion Criteria:\n* eGFR ≥ 30 mL/min/1.73m2", FakeAgg({("egfr", "inclusion"): SCOPE[:4]}, {}))
    assert res.criteria[0].amended is None and res.criteria[0].amended_of is None
