"""Compare a replayed (or cache-building) eval run with the published reports/eval_results.json.

Per record it checks the reply, verdict, abstention, grounding, citations and retrieved tokens. Equal
retrieved tokens mean the pipeline rebuilt the same context, so the prompt matches the published run.
For the summary it checks every number except latency (wall-clock time cannot be replayed).

Usage: python scripts/replay_compare.py NEW_RESULTS_JSON [--published reports/eval_results.json] [--subset]
With --subset (a --limit run) only the records in the new run are compared, and the summary is not.
Exit 0 when everything matches.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIELDS = ["reply", "correct", "kind", "abstained", "grounded", "cited", "retrieved_tokens", "trials_in_context"]
SKIP = ("latency_p50_ms", "latency_p95_ms")


def same(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        if a is None or b is None:
            return a is b
        return (math.isnan(a) and math.isnan(b)) or math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, dict) and isinstance(b, dict):
        keys = (a.keys() | b.keys()) - set(SKIP)
        return all(same(a.get(k), b.get(k)) for k in keys)
    return a == b


def fresh_run(new: dict) -> bool:
    """True when the results were produced by the code, prompts, settings and LLM source in this checkout."""
    sys.path.insert(0, str(ROOT / "src"))
    from trialgraph.eval_runner import file_digest, run_fingerprint

    meta = new["meta"]
    src_file = meta.get("llm_source_file")
    if not meta.get("run_fingerprint") or not src_file:
        print("STALE: the results carry no run fingerprint, so they cannot be tied to this code")
        return False
    source = f"{meta['llm_source']}:{file_digest(ROOT / src_file)}"
    expected = run_fingerprint(meta["split"], list(new["summary"]), meta["llm_model"], meta["llm_temperature"], source)
    if meta["run_fingerprint"] != expected:
        print(f"STALE: results fingerprint {meta['run_fingerprint'][:12]} does not match this checkout "
              f"({expected[:12]}); the code, prompt, settings or {src_file} changed since they were produced")
        return False
    print(f"run fingerprint {expected[:12]} matches this checkout; "
          f"{meta.get('resumed_from_checkpoint', 0)} question results came from a checkpoint")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("new", type=Path)
    ap.add_argument("--published", type=Path, default=ROOT / "reports/eval_results.json")
    ap.add_argument("--subset", action="store_true", help="compare only the records the new run holds")
    args = ap.parse_args(argv)
    pub, new = json.loads(args.published.read_text()), json.loads(args.new.read_text())
    if not fresh_run(new):
        return 1
    # Systems the published file holds but the replay did not run (the SQL agent and LightRAG were merged in with
    # --merge and have no cached replies) are named, not compared.
    replayed = set(new["summary"])
    skipped = sorted(set(pub["summary"]) - replayed)
    old = {(r["system"], r["id"]): r for r in pub["records"] if r["system"] in replayed}
    fresh = {(r["system"], r["id"]): r for r in new["records"]}
    if args.subset:
        old = {k: v for k, v in old.items() if k in fresh}
    problems: list[str] = []
    rebuilt_differs, errors = [], []
    for key, r in old.items():
        n = fresh.get(key)
        if n is None:
            problems.append(f"{key}: missing from the new run")
            continue
        if n.get("error"):
            errors.append(f"{key}: {n['error'][:120]}")
            continue
        if n["retrieved_tokens"] != r["retrieved_tokens"]:
            rebuilt_differs.append(f"{key}: context {n['retrieved_tokens']} tokens, published {r['retrieved_tokens']}")
        for f in FIELDS:
            if not same(n.get(f), r.get(f)):
                problems.append(f"{key}: {f} differs")
    for system, s in ({} if args.subset else {k: v for k, v in pub["summary"].items() if k in replayed}).items():
        if not same(new["summary"].get(system, {}), s):
            diffs = [k for k in s if k not in SKIP and not same(new["summary"].get(system, {}).get(k), s[k])]
            problems.append(f"summary {system}: {', '.join(diffs)} differ")
    for k in ("hybrid_target_tokens", "corpus_context_tokens") + (() if args.subset else ("questions",)):
        if new["meta"].get(k) != pub["meta"].get(k):
            problems.append(f"meta {k}: {new['meta'].get(k)} vs published {pub['meta'].get(k)}")
    n = len(old)
    print(f"records compared: {n}")
    if skipped:
        print(f"published systems not replayed (not in this run, so not compared): {', '.join(skipped)}")
    print(f"prompts rebuilt with the published context (equal retrieved tokens): {n - len(rebuilt_differs) - len(errors)}/{n}")
    print(f"records that errored (for example a cache miss): {len(errors)}")
    for line in (rebuilt_differs + errors)[:10]:
        print("  " + line)
    for system, s in ({} if args.subset else new["summary"]).items():
        p = pub["summary"].get(system, {})
        print(f"{system:10s} accuracy {s['accuracy'] * 100:.1f}% (published {p.get('accuracy', 0) * 100:.1f}%), "
              f"correct {s['correct']} ({p.get('correct')}), tokens {s['avg_retrieved_tokens']:.0f} "
              f"({p.get('avg_retrieved_tokens', 0):.0f})")
    print("latency is wall-clock time and is not compared")
    if problems or rebuilt_differs or errors:
        print(f"MISMATCH: {len(problems)} field differences")
        for line in problems[:20]:
            print("  " + line)
        return 1
    print("MATCH: every compared record equals the published run" if args.subset else
          "MATCH: every record and every non-latency summary number equals the published run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
