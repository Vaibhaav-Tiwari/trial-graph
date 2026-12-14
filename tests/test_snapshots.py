"""Snapshot job against a fake CT.gov API (httpx.MockTransport); no network."""

from __future__ import annotations

import json

import httpx
import pytest

from trialgraph.snapshots import Client, Watch, content_hash, run_snapshot


def study(nct: str, title: str = "T", version: str = "2026-12-13", updated: str = "2026-01-01") -> dict:
    return {"protocolSection": {"identificationModule": {"nctId": nct, "officialTitle": title},
                                "statusModule": {"lastUpdatePostDateStruct": {"date": updated},
                                                 "studyFirstPostDateStruct": {"date": "2020-01-01"}}},
            "derivedSection": {"miscInfoModule": {"versionHolder": version}}}


class FakeAPI:
    """Serves pages of studies per condition, with optional failures before success."""

    def __init__(self, by_cond: dict[str, list[dict]], page_size: int = 2, fail_first: int = 0) -> None:
        self.by_cond, self.page_size, self.fail_first = by_cond, page_size, fail_first
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.fail_first:
            self.fail_first -= 1
            return httpx.Response(429, headers={"Retry-After": "1"})
        if request.url.path.endswith("/version"):
            return httpx.Response(200, json={"dataTimestamp": "2026-12-13T09:00:00"})
        q = request.url.params
        assert request.url.path.endswith("/api/v2/studies"), request.url.path
        assert "INTERVENTIONAL" in q["filter.advanced"] and "StudyFirstPostDate" in q["filter.advanced"]
        studies = self.by_cond[q["query.cond"]]
        start = int(q.get("pageToken") or 0)
        page = studies[start: start + self.page_size]
        body = {"studies": page}
        if start + self.page_size < len(studies):
            body["nextPageToken"] = str(start + self.page_size)
        return httpx.Response(200, json=body)


def client(api: FakeAPI, sleeps: list[float] | None = None) -> Client:
    log = sleeps if sleeps is not None else []
    return Client(httpx.Client(transport=httpx.MockTransport(api)), min_interval=0.0, sleep=log.append)


WATCHES = [Watch("a", "Cond A"), Watch("b", "Cond B")]


def test_first_run_pages_through_and_stores_every_record(tmp_path):
    api = FakeAPI({"Cond A": [study("NCT1"), study("NCT2"), study("NCT3")], "Cond B": [study("NCT3"), study("NCT4")]})
    r = run_snapshot(tmp_path, WATCHES, client(api), date="2026-12-14")
    assert (r.records, r.written, r.unchanged) == (4, 4, 0)
    assert r.per_watch == {"a": 3, "b": 2} and r.data_timestamp == "2026-12-13T09:00:00"
    manifest = json.loads((tmp_path / "2026-12-14" / "manifest.json").read_text())
    assert manifest["studies"]["NCT3"]["indications"] == ["a", "b"]  # stored once, tagged with both
    assert manifest["studies"]["NCT1"]["lastUpdatePostDate"] == "2026-01-01"
    assert json.loads((tmp_path / "2026-12-14" / "NCT1.json").read_text())["protocolSection"]
    assert sorted(json.loads((tmp_path / "latest.json").read_text())) == ["NCT1", "NCT2", "NCT3", "NCT4"]
    assert len([c for c in api.calls if "pageToken" in c.url.params]) == 1  # Cond A needed a second page


def test_second_run_stores_only_changed_records(tmp_path):
    first = FakeAPI({"Cond A": [study("NCT1"), study("NCT2")], "Cond B": []})
    run_snapshot(tmp_path, WATCHES, client(first), date="2026-12-14")
    # NCT1 unchanged except versionHolder (changes every refresh); NCT2 amended.
    second = FakeAPI({"Cond A": [study("NCT1", version="2026-12-15"), study("NCT2", title="Amended")], "Cond B": []})
    r = run_snapshot(tmp_path, WATCHES, client(second), date="2026-12-15")
    assert (r.written, r.unchanged) == (1, 1)
    assert not (tmp_path / "2026-12-15" / "NCT1.json").exists()
    assert (tmp_path / "2026-12-15" / "NCT2.json").exists()
    manifest = json.loads((tmp_path / "2026-12-15" / "manifest.json").read_text())
    assert manifest["studies"]["NCT1"]["path"] == "2026-12-14/NCT1.json"  # points at the stored copy
    assert json.loads((tmp_path / "latest.json").read_text())["NCT2"]["path"] == "2026-12-15/NCT2.json"


def test_hash_ignores_version_holder_only():
    assert content_hash(study("NCT1", version="x")) == content_hash(study("NCT1", version="y"))
    assert content_hash(study("NCT1")) != content_hash(study("NCT1", updated="2026-02-02"))


def test_backs_off_on_429_and_identifies_itself(tmp_path):
    api = FakeAPI({"Cond A": [study("NCT1")], "Cond B": []}, fail_first=2)
    sleeps: list[float] = []
    c = Client(httpx.Client(transport=httpx.MockTransport(api), headers={"User-Agent": "TrialGraph-snapshots/test"}),
               min_interval=0.0, sleep=sleeps.append)
    r = run_snapshot(tmp_path, WATCHES, c, date="2026-12-14")
    assert r.records == 1 and r.retries == 2
    assert 1.0 in sleeps and 2.0 in sleeps  # Retry-After honoured, then exponential backoff
    assert api.calls[0].headers["User-Agent"].startswith("TrialGraph-snapshots")


def test_keeps_a_minimum_interval_between_requests():
    now = [0.0]
    sleeps: list[float] = []

    def sleep(s: float) -> None:
        sleeps.append(s)
        now[0] += s

    api = FakeAPI({"Cond A": [study("NCT1")], "Cond B": []})
    c = Client(httpx.Client(transport=httpx.MockTransport(api)), min_interval=1.0, sleep=sleep, clock=lambda: now[0])
    c.get("https://clinicaltrials.gov/api/v2/version")
    c.get("https://clinicaltrials.gov/api/v2/version")
    assert sleeps == [pytest.approx(1.0)]


def test_gives_up_on_a_client_error(tmp_path):
    def forbidden(request):
        return httpx.Response(403)

    c = Client(httpx.Client(transport=httpx.MockTransport(forbidden)), min_interval=0.0, sleep=lambda s: None)
    with pytest.raises(httpx.HTTPStatusError):
        c.get("https://clinicaltrials.gov/api/v2/studies")


def test_default_watch_includes_every_status_and_first_post_cutoff():
    from trialgraph.snapshots import WATCH_SET

    t2d = WATCH_SET["t2d"]
    assert t2d.statuses == () and "RANGE[2015-01-01,MAX]" in t2d.advanced
    assert "RANGE[2010-01-01,MAX]" in WATCH_SET["ckd"].advanced and "PHASE3" in t2d.advanced
    # Phase 1/2 records list PHASE1 and PHASE2; the definition is Phase 2, 2/3 or 3 only.
    assert t2d.advanced == ("AREA[StudyType]INTERVENTIONAL AND (AREA[Phase]PHASE2 OR AREA[Phase]PHASE3) "
                            "AND NOT AREA[Phase]PHASE1 AND AREA[StudyFirstPostDate]RANGE[2015-01-01,MAX]")
    api = FakeAPI({"Cond A": [study("NCT1")], "Cond B": []})
    list(client(api).studies(Watch("a", "Cond A")))
    assert "filter.overallStatus" not in api.calls[0].url.params
