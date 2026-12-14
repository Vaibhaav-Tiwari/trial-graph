"""Collect ClinicalTrials.gov record history through the Orchestrator browser panel, slowly.

The history endpoints (`/api/int/studies/<NCT>/history` and `/history/<n>`) return 403 to scripts but load in a
browser session, and robots.txt allows `/api/int/`. For each trial this opens the study's Record History page
(so the session has its cookies), then the history JSON, then each version's JSON, one page at a time with a
random 5-10 s pause between page loads. Output matches `data/ctgov/history/<NCT>/` (changes.json, v<N>.json);
each version is checked (studyVersion == N, nctId == NCT) before it is written. A trial whose files are all
present is skipped, so an interrupted run resumes. Anything that is not the expected JSON (a 403/429 page, an
error) stops the run.

    python scripts/history_pilot.py --out DIR NCT... [--only-eligibility] [--log pilot.jsonl]

`--only-eligibility` fetches only versions whose change lists "Eligibility", plus the version before each, which
is enough to redline eligibility amendments.
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import time
from pathlib import Path

BASE = "https://clinicaltrials.gov"
BEGIN, END = "<<<BEGIN UNTRUSTED EXTERNAL CONTENT>>>", "<<<END UNTRUSTED EXTERNAL CONTENT>>>"


class Blocked(RuntimeError):
    pass


def browser_text(url: str) -> str:
    """Open `url` in the session's browser panel and return the page's body text."""
    steps = f"open {url}\nwait --dom-stable 800 --timeout 30000\nget text body\n"
    out = subprocess.run(["ao", "browser", "batch"], input=steps, capture_output=True, text=True, timeout=120,
                         check=False)
    if out.returncode != 0 or BEGIN not in out.stdout:
        raise Blocked(f"{url}: browser step failed: {(out.stdout + out.stderr)[-300:]}")
    return out.stdout.split(BEGIN, 1)[1].split(END, 1)[0].strip()


def browser_json(url: str) -> dict:
    text = browser_text(url)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise Blocked(f"{url}: not JSON (blocked or error page?): {text[:200]!r}") from exc


def pause(lo: float, hi: float) -> float:
    s = random.uniform(lo, hi)
    time.sleep(s)
    return s


def wanted_versions(changes: list[dict], only_eligibility: bool) -> list[int]:
    versions = sorted(c["version"] for c in changes)
    if not only_eligibility:
        return versions
    keep: set[int] = set()
    for c in changes:
        if "Eligibility" in (c.get("moduleLabels") or []):
            keep |= {c["version"], max(0, c["version"] - 1)}
    return sorted(keep)


def collect(nct: str, out: Path, lo: float, hi: float, only_eligibility: bool, log) -> dict:
    folder = out / nct
    folder.mkdir(parents=True, exist_ok=True)
    started, loads = time.time(), 0
    changes_path = folder / "changes.json"
    if changes_path.is_file():
        hist = json.loads(changes_path.read_text())
    else:
        browser_text(f"{BASE}/study/{nct}?tab=history")  # sets cookies the way a reader would
        loads += 1
        pause(lo, hi)
        hist = browser_json(f"{BASE}/api/int/studies/{nct}/history")
        loads += 1
        if not isinstance(hist.get("changes"), list):
            raise Blocked(f"{nct}: history JSON has no changes list")
        changes_path.write_text(json.dumps(hist, indent=1))
    versions = wanted_versions(hist["changes"], only_eligibility)
    fetched = 0
    for n in versions:
        path = folder / f"v{n}.json"
        if path.is_file():
            continue
        pause(lo, hi)
        doc = browser_json(f"{BASE}/api/int/studies/{nct}/history/{n}")
        loads += 1
        found = ((doc.get("study") or {}).get("protocolSection") or {}).get("identificationModule", {}).get("nctId")
        if doc.get("studyVersion") != n or found != nct:
            raise Blocked(f"{nct} v{n}: validation failed (studyVersion={doc.get('studyVersion')}, nctId={found})")
        path.write_text(json.dumps(doc, indent=1))
        fetched += 1
    elig = sum("Eligibility" in (c.get("moduleLabels") or []) for c in hist["changes"])
    rec = {"nct": nct, "versions": len(hist["changes"]), "eligibility_changes": elig, "fetched": fetched,
           "wanted": len(versions), "page_loads": loads, "seconds": round(time.time() - started, 1), "ok": True}
    log.write(json.dumps(rec) + "\n")
    log.flush()
    return rec


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("ncts", nargs="+")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--log", type=Path, default=None)
    p.add_argument("--min-pause", type=float, default=5.0)
    p.add_argument("--max-pause", type=float, default=10.0)
    p.add_argument("--only-eligibility", action="store_true")
    args = p.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    log_path = args.log or args.out / "pilot.jsonl"
    with log_path.open("a") as log:
        for i, nct in enumerate(args.ncts):
            try:
                rec = collect(nct, args.out, args.min_pause, args.max_pause, args.only_eligibility, log)
                print(f"[{i + 1}/{len(args.ncts)}] {nct}: {rec['versions']} versions, {rec['eligibility_changes']} "
                      f"eligibility changes, {rec['page_loads']} page loads, {rec['seconds']} s", flush=True)
            except Blocked as exc:
                log.write(json.dumps({"nct": nct, "ok": False, "error": str(exc)}) + "\n")
                print(f"STOPPED at {nct}: {exc}", flush=True)
                return 2
            if i + 1 < len(args.ncts):
                pause(args.min_pause, args.max_pause)
    return 0


if __name__ == "__main__":
    sys.exit(main())
