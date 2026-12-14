"""Record the live app's API answers for the hosted demo (deploy/recorded/), which serves them without a server.

    .venv/bin/python scripts/record_demo.py --url http://127.0.0.1:8000 --commit <sha> [--with-check] [--limit N]

Captures, from a running TrialGraph server: /query for every tier_a question and the Ask examples, /compare (and the
grade the UI asks for) for every example link, the Benchmark losses and the showcase question, the Amendments data
(/trials, each trial's redlines and snapshots at its amendment dates), the Protocol check preset (only with
--with-check: it reads the indication node), and the public part of /health. Every saved response is checked for
internal names (namespaces, paths, keys); one that has any is not saved and the run fails.

Resumable: a response already on disk is not asked for again, so a second run only fills the gaps and costs only
for those. At most two requests run at once.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "deploy" / "recorded"
SHOWCASE = "Which outcome designation (priority level) is most frequently used in trials using Drug interventions?"
PUBLIC_HEALTH = ("status", "hydradb", "hydradb_error", "llm_key_present", "compare_index")
# Strings no recorded response may contain: graph namespaces, connection strings, local paths, secrets.
LEAK = re.compile(r"trialgraph_(eval|review|ckd|ind)\w*|neo4j://|bolt://|127\.0\.0\.1|localhost|/Users/|/home/|"
                  r"sk-ant-|api[_-]?key|auth-token|\.hydradb|:7687|:7688|:9090", re.IGNORECASE)


def norm(text: str) -> str:
    """The key a question is stored under: the server's own normalisation (benchmark_api.normalize_question)."""
    return " ".join(text.split()).lower()


DROP_KEYS = {"backend"}  # internal names the UI never shows (read-only /health hides them too)


def scrub(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: scrub(v) for k, v in data.items() if k not in DROP_KEYS}
    if isinstance(data, list):
        return [scrub(v) for v in data]
    return data


def digest(*parts: Any) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


class LeakError(RuntimeError):
    pass


class StopRecording(RuntimeError):
    """The server refuses for a reason waiting does not fix (its spending limit): stop, keep what is recorded."""


class Recorder:
    def __init__(self, url: str, out: Path, commit: str) -> None:
        self.http = httpx.Client(base_url=url.rstrip("/"), timeout=300)
        self.out = out
        self.commit = commit
        self.lock = threading.Lock()  # two workers write the index
        self.index: dict[str, dict[str, str]] = json.loads((out / "index.json").read_text()) \
            if (out / "index.json").exists() else {}
        self.failures: list[str] = []
        self.stopped: str | None = None

    def save(self, rel: str, data: Any) -> None:
        text = json.dumps(scrub(data), ensure_ascii=False, separators=(",", ":"))
        if m := LEAK.search(text):
            Path("/tmp/record_demo_rejected").mkdir(exist_ok=True)
            Path("/tmp/record_demo_rejected", rel.replace("/", "_")).write_text(text)
            raise LeakError(f"{rel}: response contains an internal name ({m.group(0)!r}); not saved")
        path = self.out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def have(self, kind: str, key: str) -> bool:
        rel = self.index.get(kind, {}).get(key)
        return bool(rel) and (self.out / rel).exists()

    def put(self, kind: str, key: str, data: Any) -> None:
        """Save one response with its own provenance (commit, time); one with an internal name is a failure."""
        rel = f"{kind}/{digest(kind, key)}.json"
        try:
            self.save(rel, data)
        except LeakError as exc:
            self.failures.append(str(exc))
            return
        with self.lock:
            self.index.setdefault(kind, {})[key] = rel
            self.index.setdefault("stamps", {})[rel] = {
                "commit": self.commit, "recorded_at": datetime.now(UTC).isoformat(timespec="seconds")}
            # Indexed at once: a crash or Ctrl-C after this never loses (or pays again for) a saved answer.
            self._write_index()

    def dump(self) -> None:
        with self.lock:
            self._write_index()

    def _write_index(self) -> None:
        """Caller holds the lock. Written to a temporary file and renamed, so a crash never leaves half an index."""
        tmp = self.out / "index.json.tmp"
        tmp.write_text(json.dumps(self.index, ensure_ascii=False, indent=0))
        tmp.replace(self.out / "index.json")

    def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        """One request; waits out a busy server, a rate limit and the comparison index warm-up. Any other 429 (the
        server's spending limit, which lasts until it restarts) stops the recording."""
        for attempt in range(60):
            if self.stopped:
                raise StopRecording(self.stopped)
            r = self.http.request(method, path, json=body)
            if r.status_code == 429 and r.headers.get("X-Error-Kind") != "rate_limit":
                try:
                    detail = r.json().get("detail") or r.text
                except ValueError:
                    detail = r.text
                self.stopped = f"{detail} (HTTP 429, {r.headers.get('X-Error-Kind') or 'no kind'})"
                raise StopRecording(self.stopped)
            if r.status_code == 429:
                time.sleep(min(int(r.headers.get("Retry-After") or 5), 60))
                continue
            if r.headers.get("X-Busy") == "1" or r.headers.get("X-Compare-Index") == "warming":
                time.sleep(min(5 + attempt * 2, 30))
                continue
            return r
        return r

    # ---- simple GETs ----

    def record_gets(self, with_check: bool) -> list[dict[str, Any]]:
        h = self.call("GET", "/health").json()
        if not (h.get("hydradb") and h.get("llm_key_present")):
            sys.exit(f"the server is not ready to record from: {({k: h.get(k) for k in PUBLIC_HEALTH})}")
        # The hosted demo is read-only whatever the recorded server was: the UI hides sign-off.
        self.save("get/health.json", {**{k: h.get(k) for k in PUBLIC_HEALTH}, "read_only": True})
        trials = self.call("GET", "/trials").json()
        for path, rel in (("/trials", "get/trials.json"), ("/benchmark/summary", "get/benchmark_summary.json"),
                          ("/reports/charts", "get/reports_charts.json")):
            r = self.call("GET", path)
            r.raise_for_status()
            self.save(rel, r.json())
        if with_check:
            r = self.call("GET", "/draft-check/preset")
            r.raise_for_status()
            self.save("get/draft_check_preset.json", r.json())
        return trials

    # ---- answers ----

    def query(self, question: str, as_of: str | None = None) -> None:
        key = f"{norm(question)}|{as_of or ''}"
        if self.have("query", key):
            return
        r = self.call("POST", "/query", {"question": question, "as_of": as_of})
        if r.status_code != 200:
            self.failures.append(f"/query {r.status_code} {question[:80]!r}: {r.text[:200]}")
            return
        self.put("query", key, r.json())

    def compare(self, question: str) -> None:
        key = norm(question)
        if self.have("compare", key):
            return
        for busy in range(10):
            r = self.call("POST", "/compare", {"question": question, "as_of": None})
            if r.status_code != 200:
                self.failures.append(f"/compare {r.status_code} {question[:80]!r}: {r.text[:200]}")
                return
            c = r.json()
            if (c.get("graph_error") or {}).get("kind") != "busy":
                break
            time.sleep(5)
        else:
            self.failures.append(f"/compare stayed busy: {question[:80]!r}")
            return
        if c.get("graph_error") or c.get("hybrid_error"):  # a failure is not a recording of the system's answer
            self.failures.append(f"/compare error {question[:80]!r}: {c.get('graph_error') or c.get('hybrid_error')}")
            return
        grade = None
        if c.get("gold") is not None:  # the grade the UI asks for, with the same replies
            g = self.call("POST", "/benchmark/grade", {"question": question, "replies": {
                "graph": (c.get("graph") or {}).get("answer") or "", "hybrid": (c.get("hybrid") or {}).get("answer") or ""}})
            grade = g.json() if g.status_code == 200 else None
        self.put("compare", key, {"compare": c, "grade": grade})

    def draft_check(self, preset: dict[str, Any]) -> None:
        body = {"indication": preset["indication"], "text": preset["text"], "before": None}
        key = f"{body['indication']}|{norm(body['text'])}|"
        if self.have("check", key):
            return
        r = self.call("POST", "/draft-check", body)
        if r.status_code != 200:
            self.failures.append(f"/draft-check {r.status_code}: {r.text[:200]}")
            return
        self.put("check", key, r.json())

    def amendments(self, trials: list[dict[str, Any]]) -> None:
        for t in trials:
            nct, dates = t["nct_id"], t["version_dates"]
            if not self.have("snapshot", f"{nct}|current"):
                r = self.call("GET", f"/trials/{nct}/snapshot")
                r.raise_for_status()
                self.put("snapshot", f"{nct}|current", r.json())
            for d in dates:
                if not self.have("snapshot", f"{nct}|{d}"):
                    r = self.http.get(f"/trials/{nct}/snapshot", params={"as_of": d})
                    r.raise_for_status()
                    self.put("snapshot", f"{nct}|{d}", r.json())
            # The page diffs the first amendment date against each later one (a date button moves "as of").
            for d in dates[1:]:
                key = f"{nct}|{dates[0]}|{d}"
                if not self.have("diff", key):
                    r = self.http.get("/diff", params={"nct_id": nct, "since": dates[0], "until": d})
                    r.raise_for_status()
                    self.put("diff", key, r.json())


def ask_examples() -> list[str]:
    html = (ROOT / "web" / "index.html").read_text()
    unq = lambda s: s.replace("&quot;", '"').replace("&amp;", "&")
    found = re.findall(r"class=\"link-button preset\" data-q=(?:\"([^\"]*)\"|'([^']*)')", html)
    return [unq(a or b) for a, b in found]


def compare_examples(rec: Recorder) -> list[str]:
    """Questions behind every Compare link the UI shows: the Compare and Overview examples, the Benchmark losses,
    and the showcase question."""
    html = (ROOT / "web" / "index.html").read_text()
    ids = set(re.findall(r"data-compare-id=\"([^\"]+)\"", html)) | set(re.findall(r"#/compare\?id=([0-9a-f]+)", html))
    summary = json.loads((rec.out / "get" / "benchmark_summary.json").read_text())
    ids |= {loss["id"] for loss in summary.get("losses", [])}
    qs = [q.replace("&quot;", '"') for q in re.findall(r"data-compare-q='([^']*)'", html)] + [SHOWCASE]
    for qid in sorted(ids):
        r = rec.call("GET", f"/benchmark/questions/{qid}")
        r.raise_for_status()
        with rec.lock:
            rec.index.setdefault("question_ids", {})[qid] = r.json()["question"]
        qs.append(r.json()["question"])
    return list(dict.fromkeys(qs))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="running TrialGraph server, e.g. http://127.0.0.1:8000")
    ap.add_argument("--commit", default=None, help="git commit the server runs (default: this checkout's HEAD)")
    ap.add_argument("--with-check", action="store_true", help="also record the Protocol check preset (indication node)")
    ap.add_argument("--only", choices=("all", "answers", "amendments"), default="all",
                    help="answers: /query and /compare only; amendments: /trials data (and --with-check) only")
    ap.add_argument("--workers", type=int, choices=(1, 2), default=2, help="requests at once (at most 2)")
    ap.add_argument("--fresh", action="store_true", help="discard an existing recording in --out first")
    ap.add_argument("--limit", type=int, default=None, help="record only the first N tier_a questions (a dry run)")
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args()
    commit = a.commit or subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                        text=True, check=True).stdout.strip()
    if a.fresh and a.out.exists():
        shutil.rmtree(a.out)
    a.out.mkdir(parents=True, exist_ok=True)
    rec = Recorder(a.url, a.out, commit)
    # Resuming only fills gaps, so every answer must come from the same commit: the label names one commit.
    # The commit is written before the first request, so an interrupted run (no meta yet) is guarded too.
    seen = {m["commit"] for m in (rec.index.get("recording"), rec.index.get("meta")) if m} | \
        {st["commit"] for st in rec.index.get("stamps", {}).values()}
    if seen - {commit}:
        sys.exit(f"{a.out} holds answers recorded at {', '.join(sorted(c[:7] for c in seen - {commit}))}, "
                 f"not {commit[:7]}; rerun with --fresh to record everything again at this commit")
    started = (rec.index.get("recording") or rec.index.get("meta") or {}).get("started_at") or \
        (rec.index.get("meta") or {}).get("recorded_at") or datetime.now(UTC).isoformat(timespec="seconds")
    rec.index["recording"] = {"commit": commit, "started_at": started}
    rec.dump()
    trials = rec.record_gets(a.with_check)
    items = json.loads((ROOT / "data" / "qa" / "tier_a.json").read_text())["items"]
    tier_a = [i["question"] for i in items][: a.limit]
    asks = list(dict.fromkeys(ask_examples() + tier_a))
    compares = compare_examples(rec)
    print(f"recording {len(asks)} questions, {len(compares)} comparisons, {len(trials)} trials' amendments", flush=True)

    done = 0

    def one(fn, *args):
        nonlocal done
        if rec.stopped:  # queued items send nothing once the server has refused for good
            return
        fn(*args)
        with rec.lock:
            done += 1
            n = done
        if n % 10 == 0:
            print(f"  {n} done, {len(rec.failures)} failed", flush=True)

    try:
        if a.only in ("all", "amendments"):
            rec.amendments(trials)
            if a.with_check:
                rec.draft_check(json.loads((a.out / "get" / "draft_check_preset.json").read_text()))
        if a.only in ("all", "answers"):
            with ThreadPoolExecutor(max_workers=a.workers) as pool:  # never more than two requests at once
                list(pool.map(lambda q: one(rec.compare, q), compares))
                list(pool.map(lambda q: one(rec.query, q), asks))
    except StopRecording as exc:
        rec.dump()  # every saved answer is already indexed; this only makes it explicit
        sys.exit(f"stopped: {exc}\n{len(rec.index.get('query', {}))} questions and "
                 f"{len(rec.index.get('compare', {}))} comparisons are recorded; raise the limit and run again "
                 "(same --commit) to record the rest.")

    now = datetime.now(UTC).isoformat(timespec="seconds")
    rec.index["meta"] = {
        "recorded_at": started,  # when the recording started; the banner shows it
        "updated_at": now,
        "commit": commit,
        "questions": len(rec.index.get("query", {})),
        "comparisons": len(rec.index.get("compare", {})),
        "protocol_check": bool(rec.index.get("check")),
    }
    rec.dump()
    print(json.dumps(rec.index["meta"]))
    for f in rec.failures:
        print("FAILED", f, file=sys.stderr)
    sys.exit(1 if rec.failures else 0)


if __name__ == "__main__":
    main()
