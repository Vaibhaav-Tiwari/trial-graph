"""Daily snapshots of ClinicalTrials.gov records for a watch set of indications.

The documented v2 API (`/api/v2/studies`) serves only the current version of each record, so history has to
be collected by keeping our own copies over time. One run:

1. For each watched indication, page through `/api/v2/studies` (query.cond plus filter.advanced and
   filter.overallStatus, pageSize 1000, nextPageToken). Each page returns full records, so a run makes a few
   requests per indication instead of one per trial.
2. Hash each record's content, ignoring `derivedSection.miscInfoModule.versionHolder`, which changes on every
   refresh. A record is written only if its hash differs from the last stored copy; the first run writes all.
3. Write `<root>/<date>/<NCT>.json` for new or changed records, `<root>/<date>/manifest.json` (every watched
   record with its hash, lastUpdatePostDate, versionHolder, indications, and the path of its stored copy), and
   `<root>/latest.json` (NCT -> latest hash and path). Writes go through a temp file and rename.

Politeness: one request at a time, at least `MIN_INTERVAL_S` between requests (robots.txt asks for
`Crawl-delay: 1`), a descriptive User-Agent, and retries with exponential backoff on 429 and 5xx. Only the
documented API is called.

Storage: bulk data stays out of git. The root is `$TRIALGRAPH_SNAPSHOT_ROOT`, default
`data/ctgov/snapshots` (dated subdirectories and latest.json are gitignored). Point it outside any worktree so
snapshots outlive worktrees.

    python -m trialgraph.snapshots                 # snapshot the default watch set
    python -m trialgraph.snapshots --watch t2d     # one indication
    python -m trialgraph.snapshots --dry-run       # counts only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from trialgraph.config import CTGOV_API, Settings

USER_AGENT = ("TrialGraph-snapshots/0.1 (research; daily snapshot of a fixed watch set via the documented v2 API; "
              "github.com/Vaibhaav-Tiwari/trial-graph)")
PAGE_SIZE = 1000
MIN_INTERVAL_S = 1.0
MAX_RETRIES = 5
VERSION_URL = CTGOV_API.rsplit("/studies", 1)[0] + "/version"

def precedent_filter(first_posted_from: int) -> str:
    """Shape A precedent set: interventional, Phase 2, 2/3 or 3, first posted on or after Jan 1 of the year.

    Phase 2/3 records list both PHASE2 and PHASE3, so the OR includes them. Phase 1/2 records list PHASE1 and
    PHASE2, so the OR would include them too; `NOT AREA[Phase]PHASE1` excludes them. No status filter:
    terminated, withdrawn and suspended trials are precedents too.
    """
    return ("AREA[StudyType]INTERVENTIONAL AND (AREA[Phase]PHASE2 OR AREA[Phase]PHASE3) AND NOT AREA[Phase]PHASE1 "
            f"AND AREA[StudyFirstPostDate]RANGE[{first_posted_from}-01-01,MAX]")


@dataclass(frozen=True)
class Watch:
    key: str
    condition: str
    first_posted_from: int = 2010
    statuses: tuple[str, ...] = ()  # empty: every status

    @property
    def advanced(self) -> str:
        return precedent_filter(self.first_posted_from)


# First posted 2010+, or 2015+ where 2010+ exceeds ~1,500 trials (counts in amendment-history-plan.md).
WATCH_SET: dict[str, Watch] = {w.key: w for w in (
    Watch("t2d", "Type 2 Diabetes", 2015),  # 1,750 from 2010; 1,077 from 2015
    Watch("ckd", "Chronic Kidney Disease"),  # 876 from 2010
    Watch("nsclc", "Non-small cell lung cancer", 2015),  # 2,902 from 2010; 2,348 from 2015, still over the guide
    Watch("alzheimer", "Alzheimer Disease"),
    Watch("myeloma", "Multiple Myeloma"),
    Watch("heart_failure", "Heart Failure"),
)}


def content_hash(study: dict[str, Any]) -> str:
    """sha256 of the record with versionHolder removed (it changes on every CT.gov refresh)."""
    clean = json.loads(json.dumps(study))
    misc = (clean.get("derivedSection") or {}).get("miscInfoModule")
    if isinstance(misc, dict):
        misc.pop("versionHolder", None)
    return hashlib.sha256(json.dumps(clean, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(path)


class Client:
    """The documented v2 API, one request at a time, with a minimum interval and backoff."""

    def __init__(self, http: httpx.Client | None = None, *, min_interval: float = MIN_INTERVAL_S,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        self.http = http or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60)
        self.min_interval = min_interval
        self.sleep, self.clock = sleep, clock
        self._last = float("-inf")
        self.requests = 0
        self.retries = 0

    def get(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        for attempt in range(MAX_RETRIES + 1):
            wait = self._last + self.min_interval - self.clock()
            if wait > 0:
                self.sleep(wait)
            self._last = self.clock()
            self.requests += 1
            try:
                resp = self.http.get(url, params=params)
            except httpx.TransportError:
                if attempt == MAX_RETRIES:
                    raise
            else:
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code not in (429, 500, 502, 503, 504) or attempt == MAX_RETRIES:
                    resp.raise_for_status()
                retry_after = resp.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    self.sleep(float(retry_after))
            self.retries += 1
            self.sleep(min(60.0, 2.0 ** attempt))
        raise RuntimeError("unreachable")

    def studies(self, watch: Watch) -> Iterator[dict[str, Any]]:
        params: dict[str, Any] = {"query.cond": watch.condition, "filter.advanced": watch.advanced,
                                  "pageSize": PAGE_SIZE, "countTotal": "true", "format": "json"}
        if watch.statuses:
            params["filter.overallStatus"] = ",".join(watch.statuses)
        while True:
            page = self.get(CTGOV_API, params)
            yield from page.get("studies", [])
            token = page.get("nextPageToken")
            if not token:
                return
            params = {**params, "pageToken": token}
            params.pop("countTotal", None)

    def count(self, watch: Watch) -> int:
        params: dict[str, Any] = {"query.cond": watch.condition, "filter.advanced": watch.advanced, "pageSize": 1,
                                  "countTotal": "true", "fields": "NCTId"}
        if watch.statuses:
            params["filter.overallStatus"] = ",".join(watch.statuses)
        return int(self.get(CTGOV_API, params).get("totalCount", 0))


@dataclass
class RunResult:
    date: str
    root: Path
    records: int = 0
    written: int = 0
    unchanged: int = 0
    bytes_written: int = 0
    per_watch: dict[str, int] = field(default_factory=dict)
    requests: int = 0
    retries: int = 0
    seconds: float = 0.0
    data_timestamp: str | None = None


def _status(study: dict[str, Any]) -> dict[str, Any]:
    st = study.get("protocolSection", {}).get("statusModule", {})
    misc = (study.get("derivedSection") or {}).get("miscInfoModule") or {}
    return {"lastUpdatePostDate": (st.get("lastUpdatePostDateStruct") or {}).get("date"),
            "studyFirstPostDate": (st.get("studyFirstPostDateStruct") or {}).get("date"),
            "versionHolder": misc.get("versionHolder")}


def run_snapshot(root: Path, watches: list[Watch], client: Client, *, date: str | None = None) -> RunResult:
    """Fetch every watched record and store the ones whose content changed since the last stored copy."""
    start = time.perf_counter()
    date = date or datetime.now(UTC).strftime("%Y-%m-%d")
    result = RunResult(date=date, root=root)
    try:
        result.data_timestamp = client.get(VERSION_URL).get("dataTimestamp")
    except httpx.HTTPError:
        result.data_timestamp = None
    latest_path = root / "latest.json"
    latest: dict[str, dict[str, str]] = json.loads(latest_path.read_text()) if latest_path.is_file() else {}
    entries: dict[str, dict[str, Any]] = {}
    for watch in watches:
        n = 0
        for study in client.studies(watch):
            n += 1
            nct = study["protocolSection"]["identificationModule"]["nctId"]
            if nct in entries:  # already stored this run under another indication
                entries[nct]["indications"].append(watch.key)
                continue
            digest = content_hash(study)
            prev = latest.get(nct)
            if prev and prev["sha256"] == digest:
                path = prev["path"]
                result.unchanged += 1
            else:
                path = f"{date}/{nct}.json"
                body = json.dumps(study, sort_keys=True)
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".json.tmp")
                tmp.write_text(body)
                tmp.replace(target)
                result.written += 1
                result.bytes_written += len(body.encode())
                latest[nct] = {"sha256": digest, "path": path}
            entries[nct] = {"sha256": digest, "path": path, "indications": [watch.key], **_status(study)}
        result.per_watch[watch.key] = n
    result.records = len(entries)
    result.requests, result.retries = client.requests, client.retries
    result.seconds = round(time.perf_counter() - start, 1)
    manifest = {
        "date": date,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "ctgov_data_timestamp": result.data_timestamp,
        "api": CTGOV_API,
        "watch_set": {w.key: {"condition": w.condition, "advanced": w.advanced, "statuses": list(w.statuses),
                              "records": result.per_watch.get(w.key, 0)} for w in watches},
        "counts": {"records": result.records, "written": result.written, "unchanged": result.unchanged,
                   "bytes_written": result.bytes_written, "requests": result.requests, "retries": result.retries,
                   "seconds": result.seconds},
        "studies": dict(sorted(entries.items())),
    }
    _write_json(root / date / "manifest.json", manifest)
    _write_json(latest_path, dict(sorted(latest.items())))
    return result


def snapshot_root(settings: Settings) -> Path:
    return Path(os.environ.get("TRIALGRAPH_SNAPSHOT_ROOT") or settings.data_dir / "ctgov" / "snapshots")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--watch", default=",".join(WATCH_SET), help=f"comma-separated keys from {list(WATCH_SET)}")
    p.add_argument("--root", type=Path, help="storage root (default $TRIALGRAPH_SNAPSHOT_ROOT or data/ctgov/snapshots)")
    p.add_argument("--dry-run", action="store_true", help="print the count per indication and exit")
    args = p.parse_args(argv)
    watches = [WATCH_SET[k] for k in args.watch.split(",") if k]
    client = Client()
    if args.dry_run:
        for w in watches:
            print(f"{w.key:14} {w.condition:22} {client.count(w)}")
        return 0
    root = args.root or snapshot_root(Settings.from_env())
    r = run_snapshot(root, watches, client)
    print(f"{r.date}: {r.records} records ({r.per_watch}); {r.written} written ({r.bytes_written / 1e6:.1f} MB), "
          f"{r.unchanged} unchanged; {r.requests} requests, {r.retries} retries, {r.seconds} s; "
          f"CT.gov data {r.data_timestamp}; root {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
