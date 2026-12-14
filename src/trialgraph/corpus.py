"""Freeze an indication corpus on disk and read it back (plan W1.2).

``<root>/<key>/<YYYY-MM-DD>/NCT*.json`` holds the CT.gov v2 records and ``manifest.json`` the query, floor and
ids. Two ways to freeze:

* ``freeze_corpus`` pages through the v2 API with the indication's query (``fetch_page`` is the seam: the
  snapshot client or ``data_loader._get_json``). Over ``max_trials`` it re-queries with the 2015 floor and says so.
* ``freeze_from_snapshot`` copies the records the snapshot store tagged with the indication, after checking
  that the snapshot's watch query is the indication's query. That makes no CT.gov request.

The root defaults to ``data/cache/indications`` (gitignored); ``TRIALGRAPH_CORPUS_ROOT`` shares one copy
across worktrees.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from trialgraph.config import Settings
from trialgraph.contracts import Indication
from trialgraph.indications import ctgov_params

FetchPage = Callable[[dict[str, str]], dict[str, Any]]


class CorpusManifest(BaseModel):
    key: str
    date: str
    source: str
    query: dict[str, str]
    first_posted_from: date
    applied_2015_floor: bool
    count: int
    nct_ids: list[str]
    fetched_at: str


def corpus_root(settings: Settings | None = None) -> Path:
    settings = settings or Settings.from_env()
    return Path(os.environ.get("TRIALGRAPH_CORPUS_ROOT") or settings.cache_dir / "indications")


def _nct(study: dict[str, Any]) -> str:
    return study["protocolSection"]["identificationModule"]["nctId"]


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True))
    tmp.replace(path)


def _fetch_all(params: dict[str, str], fetch_page: FetchPage) -> list[dict[str, Any]]:
    studies, token = [], None
    while True:
        page = fetch_page({**params, **({"pageToken": token} if token else {})})
        studies.extend(page.get("studies", []))
        token = page.get("nextPageToken")
        if not token:
            return studies


def _write_corpus(root: Path, ind: Indication, day: str, studies: dict[str, dict[str, Any]], *, source: str,
                  query: dict[str, str], since: date, floor: bool) -> CorpusManifest:
    out = root / ind.key / day
    out.mkdir(parents=True, exist_ok=True)
    for nct, study in studies.items():
        _write_json(out / f"{nct}.json", study)
    manifest = CorpusManifest(
        key=ind.key, date=day, source=source, query=query, first_posted_from=since, applied_2015_floor=floor,
        count=len(studies), nct_ids=sorted(studies), fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    _write_json(out / "manifest.json", manifest.model_dump(mode="json"))
    return manifest


def api_fetch_page(params: dict[str, str]) -> dict[str, Any]:
    """One /api/v2/studies page, at most one request per second (CT.gov's robots.txt crawl delay)."""
    import time

    import httpx

    from trialgraph.config import CTGOV_API

    resp = httpx.get(CTGOV_API, params={**params, "format": "json"}, timeout=60.0)
    resp.raise_for_status()
    time.sleep(1.0)
    return resp.json()


def freeze_corpus(ind: Indication, root: Path, fetch_page: FetchPage, *, today: date) -> CorpusManifest:
    """Fetch the indication's trials from the v2 API and freeze them under ``root``."""
    since, floor = ind.first_posted_from, False
    params = ctgov_params(ind)
    studies = _fetch_all(params, fetch_page)
    if len(studies) > ind.max_trials:
        since, floor = ind.fallback_first_posted_from, True
        params = ctgov_params(ind, first_posted_from=since)
        studies = _fetch_all(params, fetch_page)
    return _write_corpus(root, ind, today.isoformat(), {_nct(s): s for s in studies}, source="ctgov v2 api",
                         query=params, since=since, floor=floor)


def freeze_from_snapshot(ind: Indication, snapshot_root: Path, root: Path, *, snapshot_date: str) -> CorpusManifest:
    """Copy the records a snapshot run tagged with ``ind.key``; refuse when its watch query differs."""
    manifest = json.loads((snapshot_root / snapshot_date / "manifest.json").read_text())
    watch = manifest.get("watch_set", {}).get(ind.key)
    params = ctgov_params(ind)
    if watch is None or watch.get("advanced") != params["filter.advanced"] or watch.get("condition") != params["query.cond"]:
        raise ValueError(f"the snapshot's {ind.key!r} watch query differs from the indication's query: {watch}")
    if watch.get("statuses"):
        raise ValueError(f"the snapshot's {ind.key!r} watch filters statuses {watch['statuses']}; precedents need all")
    studies = {
        nct: json.loads((snapshot_root / entry["path"]).read_text())
        for nct, entry in sorted(manifest["studies"].items())
        if ind.key in entry.get("indications", [])
    }
    return _write_corpus(root, ind, snapshot_date, studies, source=f"snapshot {snapshot_date}", query=params,
                         since=ind.first_posted_from, floor=False)


def load_corpus(root: Path, key: str, day: str | None = None) -> dict[str, dict[str, Any]]:
    """The frozen records of an indication (the newest frozen date unless ``day`` is given), by NCT id."""
    base = root / key
    if day is None:
        days = sorted(p.name for p in base.iterdir() if p.is_dir() and (p / "manifest.json").is_file())
        if not days:
            raise FileNotFoundError(f"no frozen corpus for {key!r} under {base}")
        day = days[-1]
    manifest = json.loads((base / day / "manifest.json").read_text())
    return {nct: json.loads((base / day / f"{nct}.json").read_text()) for nct in manifest["nct_ids"]}


def main(argv: list[str] | None = None) -> int:
    import argparse

    from trialgraph.indications import load_indication

    p = argparse.ArgumentParser(description="Freeze an indication corpus.")
    p.add_argument("--indication", required=True)
    p.add_argument("--from-snapshot", type=Path, help="snapshot store root; copies its tagged records, no requests")
    p.add_argument("--snapshot-date", help="dated snapshot directory to read (YYYY-MM-DD)")
    args = p.parse_args(argv)
    ind, root = load_indication(args.indication), corpus_root()
    if args.from_snapshot:
        m = freeze_from_snapshot(ind, args.from_snapshot, root, snapshot_date=args.snapshot_date)
    else:
        m = freeze_corpus(ind, root, api_fetch_page, today=date.today())
    print(f"{ind.key}: {m.count} trials from {m.source} -> {root / ind.key / m.date} "
          f"(first posted from {m.first_posted_from}{', 2015 floor applied' if m.applied_2015_floor else ''})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
