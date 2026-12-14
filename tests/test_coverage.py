import json
from datetime import date

from trialgraph.coverage import coverage_of, eligibility_versions, summarize


def _history(root, nct, changes, on_disk):
    d = root / nct
    d.mkdir(parents=True)
    (d / "changes.json").write_text(json.dumps({"changes": changes}))
    for v in on_disk:
        (d / f"v{v}.json").write_text(json.dumps({"studyVersion": v, "study": {}}))


def _change(v, labels, day="2020-01-01"):
    return {"version": v, "date": day, "moduleLabels": labels}


def _snapshot(root, day, nct):
    (root / day).mkdir(parents=True, exist_ok=True)
    (root / day / f"{nct}.json").write_text("{}")


def test_three_labels(tmp_path):
    hist, snaps = tmp_path / "history", tmp_path / "snapshots"
    _history(hist, "NCT00000001", [_change(0, []), _change(1, ["Eligibility"]), _change(2, ["Contacts"])], [0, 1])
    _snapshot(snaps, "2026-12-14", "NCT00000002")
    _snapshot(snaps, "2026-12-15", "NCT00000002")
    assert coverage_of("NCT00000001", history_dir=hist, snapshot_root=snaps) == ("full eligibility history", None)
    assert coverage_of("NCT00000002", history_dir=hist, snapshot_root=snaps) == (
        "snapshots since 2026-12-14", date(2026, 12, 14))
    assert coverage_of("NCT00000003", history_dir=hist, snapshot_root=snaps) == ("current only", None)


def test_partial_history_is_not_full(tmp_path):
    # five eligibility states (v0..v4); four are on disk: partial, never full
    hist, snaps = tmp_path / "history", tmp_path / "snapshots"
    changes = [_change(0, [])] + [_change(v, ["Eligibility"]) for v in range(1, 5)]
    _history(hist, "NCT00000001", changes, [0, 1, 2, 3])
    _snapshot(snaps, "2026-12-14", "NCT00000001")
    assert coverage_of("NCT00000001", history_dir=hist, snapshot_root=snaps)[0] == (
        "eligibility history partial (4 of 5 eligibility versions)")


def test_versions_without_eligibility_changes_are_not_needed(tmp_path):
    hist, snaps = tmp_path / "history", tmp_path / "snapshots"
    _history(hist, "NCT00000001", [_change(0, []), _change(7, ["Study Status"]), _change(9, ["Eligibility"])], [0, 9])
    assert eligibility_versions(hist / "NCT00000001") == [0, 9]
    assert coverage_of("NCT00000001", history_dir=hist, snapshot_root=snaps)[0] == "full eligibility history"


def test_never_changed_eligibility_is_full_when_its_text_is_on_disk(tmp_path):
    hist, snaps = tmp_path / "history", tmp_path / "snapshots"
    _history(hist, "NCT00000001", [_change(0, []), _change(1, ["Study Status"])], [])
    assert coverage_of("NCT00000001", history_dir=hist, snapshot_root=snaps)[0] == "current only"  # no text at all
    _snapshot(snaps, "2026-12-14", "NCT00000001")
    assert coverage_of("NCT00000001", history_dir=hist, snapshot_root=snaps)[0] == "full eligibility history"


def test_summarize():
    c = summarize(["full eligibility history", "snapshots since 2026-12-14", "current only", "full eligibility history",
                   "eligibility history partial (2 of 3 eligibility versions)"])
    assert (c.full_history, c.partial_history, c.snapshots_since, c.current_only, c.total) == (2, 1, 1, 1, 5)


def test_labels_never_say_bare_full_history(tmp_path):
    hist, snaps = tmp_path / "history", tmp_path / "snapshots"
    _history(hist, "NCT00000001", [_change(0, []), _change(1, ["Eligibility"])], [0, 1])
    label = coverage_of("NCT00000001", history_dir=hist, snapshot_root=snaps)[0]
    assert label == "full eligibility history" and label != "full history"


def test_versions_without_module_labels_are_needed(tmp_path):
    hist, snaps = tmp_path / "history", tmp_path / "snapshots"
    _history(hist, "NCT00000001", [{"version": 0, "date": "2020-01-01"}, {"version": 1, "date": "2021-01-01"}], [0])
    assert eligibility_versions(hist / "NCT00000001") == [0, 1]
    assert coverage_of("NCT00000001", history_dir=hist, snapshot_root=snaps)[0] == (
        "eligibility history partial (1 of 2 eligibility versions)")
