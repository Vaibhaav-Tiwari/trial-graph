"""Freezing an indication corpus (plan W1.2)."""

from __future__ import annotations

import json
from datetime import date

import pytest

from trialgraph.contracts import Indication
from trialgraph.corpus import freeze_corpus, freeze_from_snapshot, load_corpus
from trialgraph.indications import ctgov_params

IND = Indication(key="demo", label="Demo", conditions=["Demo Disease"], max_trials=1500)


def _study(nct: str, posted: str = "2016-05-01") -> dict:
    return {"protocolSection": {"identificationModule": {"nctId": nct},
                                "statusModule": {"studyFirstPostDateStruct": {"date": posted}}}}


class Pager:
    """Fake /api/v2/studies: `total` studies in pages of 1000, fewer when the 2015 floor applies."""

    def __init__(self, total: int, total_since_2015: int) -> None:
        self.total, self.since_2015 = total, total_since_2015
        self.calls: list[dict] = []

    def __call__(self, params: dict) -> dict:
        self.calls.append(dict(params))
        n = self.since_2015 if "2015-01-01" in params["filter.advanced"] else self.total
        start = int(params.get("pageToken", "0"))
        page = [_study(f"NCT{i:08d}") for i in range(start, min(start + 1000, n))]
        nxt = start + 1000
        return {"studies": page, **({"nextPageToken": str(nxt)} if nxt < n else {})}


def test_freeze_follows_pages_and_writes_manifest(tmp_path):
    pager = Pager(total=2500, total_since_2015=1200)
    manifest = freeze_corpus(IND, tmp_path, pager, today=date(2026, 12, 14))
    assert manifest.count == 1200 and manifest.applied_2015_floor is True
    assert manifest.first_posted_from == date(2015, 1, 1)
    assert pager.calls[-1]["filter.advanced"] == ctgov_params(IND, first_posted_from=date(2015, 1, 1))["filter.advanced"]
    assert len(list((tmp_path / "demo" / "2026-12-14").glob("NCT*.json"))) == 1200
    on_disk = json.loads((tmp_path / "demo" / "2026-12-14" / "manifest.json").read_text())
    assert on_disk["count"] == 1200 and on_disk["applied_2015_floor"] is True


def test_freeze_under_the_cap_keeps_the_2010_floor(tmp_path):
    manifest = freeze_corpus(IND, tmp_path, Pager(total=978, total_since_2015=600), today=date(2026, 12, 14))
    assert manifest.count == 978 and manifest.applied_2015_floor is False


def test_freeze_is_reproducible_from_disk(tmp_path):
    pager = Pager(total=3, total_since_2015=3)
    freeze_corpus(IND, tmp_path, pager, today=date(2026, 12, 14))
    calls = len(pager.calls)
    corpus = load_corpus(tmp_path, "demo")
    assert sorted(corpus) == ["NCT00000000", "NCT00000001", "NCT00000002"]
    assert len(pager.calls) == calls


def _snapshot(tmp_path, *, advanced: str, condition: str = "Demo Disease"):
    root = tmp_path / "snap"
    day = root / "2026-12-14"
    day.mkdir(parents=True)
    studies = {}
    for nct, tags in (("NCT00000001", ["demo"]), ("NCT00000002", ["demo", "other"]), ("NCT00000003", ["other"])):
        (day / f"{nct}.json").write_text(json.dumps(_study(nct)))
        studies[nct] = {"indications": tags, "path": f"2026-12-14/{nct}.json", "studyFirstPostDate": "2016-05-01"}
    watch = {"demo": {"advanced": advanced, "condition": condition, "records": 2, "statuses": []}}
    (day / "manifest.json").write_text(json.dumps({"date": "2026-12-14", "studies": studies, "watch_set": watch}))
    return root


def test_freeze_from_snapshot_takes_the_tagged_records(tmp_path):
    snap = _snapshot(tmp_path, advanced=ctgov_params(IND)["filter.advanced"])
    manifest = freeze_from_snapshot(IND, snap, tmp_path / "corpus", snapshot_date="2026-12-14")
    assert manifest.count == 2 and manifest.source == "snapshot 2026-12-14"
    assert sorted(load_corpus(tmp_path / "corpus", "demo")) == ["NCT00000001", "NCT00000002"]


def test_freeze_from_snapshot_refuses_a_different_watch_query(tmp_path):
    snap = _snapshot(tmp_path, advanced=ctgov_params(IND, first_posted_from=date(2015, 1, 1))["filter.advanced"])
    with pytest.raises(ValueError, match="watch"):
        freeze_from_snapshot(IND, snap, tmp_path / "corpus", snapshot_date="2026-12-14")
