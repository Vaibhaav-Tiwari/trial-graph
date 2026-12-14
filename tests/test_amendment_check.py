import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("amendment_check", ROOT / "scripts/amendment_check.py")
ac = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ac)


def test_score_hits_against_the_base_rate():
    trials = [
        # flagged {egfr, hba1c}; later amended {egfr}: one hit
        {"nct_id": "A", "draft_variables": ["egfr", "hba1c", "age"], "flagged": ["egfr", "hba1c"], "amended_later": ["egfr"]},
        # flagged {age}; amended {bmi} (bmi not in the draft): no hit, and bmi does not count toward the base rate
        {"nct_id": "B", "draft_variables": ["age", "egfr"], "flagged": ["age"], "amended_later": ["bmi"]},
        # nothing flagged, egfr amended
        {"nct_id": "C", "draft_variables": ["egfr"], "flagged": [], "amended_later": ["egfr"]},
    ]
    s = ac.score(trials)
    assert s["label"] == "exploratory"
    assert s["n_trials"] == 3
    assert (s["flagged"], s["flagged_and_amended"]) == (3, 1)                  # A:2 + B:1 flags; one hit (A egfr)
    assert (s["draft_variables"], s["draft_variables_amended"]) == (6, 2)      # A egfr, C egfr
    assert s["hit_rate"] == 1 / 3 and s["base_rate"] == 2 / 6
    assert s["hit_rate_ci"][0] < s["hit_rate"] < s["hit_rate_ci"][1]
    assert s["trials"][0]["hits"] == ["egfr"]


def test_flags_from_a_draft_check_result():
    from trialgraph.contracts import AggRow, CriterionProps, CriterionResult, DraftPosition, Evidence

    def crit(var, stricter, amended):
        p = CriterionProps(kind="inclusion", category="lab", parse_status="parsed", confidence=1.0, variable=var,
                           operator=">=", value=1.0, unit="u", parser="rules",
                           evidence=Evidence(nct_id="draft", quote="q", section="Draft"))
        return CriterionResult(draft=p, share=None, of_trials=10, distribution=[], amendments=[], query_ids=[],
                               position=DraftPosition(stricter_than=stricter, looser_than=0.0, comparable=10)
                               if stricter is not None else None,
                               amended=AggRow(key="amended", value=amended, members=[]))
    flags = ac.flagged_variables([crit("egfr", 0.85, 0), crit("age", 0.5, 2), crit("bmi", None, 0), crit("hba1c", 0.2, 0)])
    assert flags == {"egfr", "age"}
