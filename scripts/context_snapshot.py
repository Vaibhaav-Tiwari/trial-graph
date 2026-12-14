"""Snapshot what TrialGraph would send the LLM for each benchmark question, and compare two snapshots.

For every tier_a question (or a seeded stratified sample) this runs the gate and builds the full context with
no LLM call, then stores the gate verdict and a SHA-1 of the context. Two snapshots of the same questions
are equal exactly when TrialGraph's inputs to the model are equal, so this checks that a re-ingest, a store
change or a caching layer did not change any answer's evidence.

    python scripts/context_snapshot.py --out before.json [--sample 100 --seed 20261214] [--cache]
    python scripts/context_snapshot.py --compare before.json after.json   # exit 1 on any difference

It is a heavy job on the shared node (each uncached question repeats check_answerable's full edge scans):
about 9 s per question at concurrency 4 on a loaded node.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import sys
import time
from pathlib import Path

QUOTA_TOTAL = {"Cross-Comparison": 181, "Evidence Synthesis": 96, "Multi-Hop Reasoning": 16, "Subset Reasoning": 54}


def stratified(items, n: int, seed: int):
    """Seeded sample of n items, proportional to question type (largest remainder rounding)."""
    by: dict[str, list] = {}
    for it in items:
        by.setdefault(it.question_type, []).append(it)
    total = len(items)
    raw = {t: n * len(v) / total for t, v in by.items()}
    quota = {t: int(x) for t, x in raw.items()}
    for t in sorted(raw, key=lambda t: raw[t] - quota[t], reverse=True)[: n - sum(quota.values())]:
        quota[t] += 1
    rnd = random.Random(seed)
    out = []
    for t in sorted(by):
        out += rnd.sample(sorted(by[t], key=lambda i: i.id), quota[t])
    return out, quota


async def snapshot(args) -> int:
    from trialgraph.config import Settings
    from trialgraph.data_loader import load_qa
    from trialgraph.graph_rag import TrialGraphQA
    from trialgraph.ingest import open_graph

    items = load_qa("tier_a")
    quota = None
    if args.sample:
        items, quota = stratified(items, args.sample, args.seed)
    graph = open_graph(Settings.from_env())
    await graph.__aenter__()
    qa = TrialGraphQA(graph, None)
    if args.cache:
        from trialgraph.graph_cache import VersionedCache

        qa.cache = VersionedCache(graph)
        qa.cache.listeners.append(qa.forget_corpus)
        await qa.warm()
    sem = asyncio.Semaphore(args.concurrency)
    rows: dict[str, dict] = {}
    progress = Path(args.out).with_suffix(".jsonl")
    progress.write_text("")
    start = time.perf_counter()

    async def one(item):
        async with sem:
            reason, rep = await qa.gate(item.question, None)
            if reason:
                ctx = f"ABSTAIN: {reason}"
            else:
                ctx, _, _ = await qa.build_context(
                    item.question, None, {m for t in rep.terms if t.status == "type" for m in t.matches})
            row = {"verdict": rep.verdict, "context_sha1": hashlib.sha1(ctx.encode()).hexdigest(),
                   "context_chars": len(ctx)}
            rows[item.id] = row
            with progress.open("a") as f:
                f.write(json.dumps({"id": item.id, **row}) + "\n")
            if len(rows) % 25 == 0:
                print(f"{len(rows)}/{len(items)} in {time.perf_counter() - start:.0f} s", flush=True)

    await asyncio.gather(*(one(i) for i in items))
    Path(args.out).write_text(json.dumps({
        "questions": len(items), "sample": args.sample or None, "seed": args.seed if args.sample else None,
        "quota": quota, "cache": args.cache, "namespace": Settings.from_env().namespace,
        "rows": dict(sorted(rows.items())),
    }, indent=1) + "\n")
    print(f"wrote {args.out}: {len(rows)} questions in {time.perf_counter() - start:.0f} s")
    return 0


def compare(a_path: str, b_path: str) -> int:
    a, b = (json.loads(Path(p).read_text())["rows"] for p in (a_path, b_path))
    common = sorted(set(a) & set(b))
    diff = [i for i in common if a[i] != b[i]]
    only = sorted(set(a) ^ set(b))
    print(f"{len(common)} questions in both; {len(diff)} differ; {len(only)} in only one snapshot")
    for i in diff:
        print(f"  {i}: verdict {a[i]['verdict']} -> {b[i]['verdict']}, "
              f"context {a[i]['context_chars']} -> {b[i]['context_chars']} chars")
    return 1 if diff or only else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", help="write a snapshot here")
    p.add_argument("--compare", nargs=2, metavar=("A", "B"), help="compare two snapshots; exit 1 on any difference")
    p.add_argument("--sample", type=int, default=0, help="seeded stratified sample size (0 = all questions)")
    p.add_argument("--seed", type=int, default=20261214)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--cache", action="store_true", help="answer through the warmed read cache")
    args = p.parse_args(argv)
    if args.compare:
        return compare(*args.compare)
    if not args.out:
        p.error("give --out or --compare")
    return asyncio.run(snapshot(args))


if __name__ == "__main__":
    sys.exit(main())
