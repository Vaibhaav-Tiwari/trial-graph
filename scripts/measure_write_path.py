"""Measure the HydraDB write path at indication scale before ingesting it (plan W1.3).

Writes the first N trials of a frozen corpus into one scratch namespace in cumulative stages (25, then up to
100, then up to 250 by default). For each stage it records the seconds, seconds per trial, relations written,
the node's memory before and at its peak (sampled with `docker stats` while writing), and container restarts.
The node is never restarted, because other worktrees read from it. The scratch namespace's entities are deleted
at the end.

    .venv/bin/python scripts/measure_write_path.py --indication ckd --sizes 25,100,250

Writes reports/write_path.json and prints the gate verdict.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

CONTAINER = "trialgraph-hydradb-ind"  # the indication node (docker-compose.ind.yml)
MEM_CAP_GIB = 5.0
GROWTH_CAP = 2.0


async def measure(sizes: list[int], ingest: Callable[[int, int], Awaitable[int]],
                  sample_memory: Callable[[], float], restarts: Callable[[], int], *,
                  interval: float = 0.5) -> list[dict]:
    """Run cumulative ingest stages; ``ingest(start, stop)`` writes trials [start, stop) and returns relations."""
    records, done, relations = [], 0, 0
    for size in sizes:
        start_mem, before = sample_memory(), restarts()
        peak = start_mem
        stop_sampling = asyncio.Event()

        async def sampler(stop: asyncio.Event) -> None:
            nonlocal peak
            while not stop.is_set():
                peak = max(peak, await asyncio.to_thread(sample_memory))
                await asyncio.sleep(interval)

        task = asyncio.create_task(sampler(stop_sampling))
        t0 = time.perf_counter()
        relations += await ingest(done, size)
        seconds = time.perf_counter() - t0
        stop_sampling.set()
        await task
        records.append({"trials": size, "relations": relations, "seconds": round(seconds, 2),
                        "seconds_per_trial": round(seconds / max(size - done, 1), 4),
                        "start_mem_gib": round(start_mem, 3), "peak_mem_gib": round(peak, 3),
                        "restarts": restarts() - before})
        done = size
    return records


def gate(records: list[dict]) -> tuple[bool, list[str]]:
    """Plan W1.3 decision gate: peak <= 5 GiB, per-trial time at most 2x the first stage's, no restarts."""
    first, last = records[0], records[-1]
    reasons = []
    if last["peak_mem_gib"] > MEM_CAP_GIB:
        reasons.append(f"peak memory {last['peak_mem_gib']} GiB > {MEM_CAP_GIB} GiB at {last['trials']} trials")
    if last["seconds_per_trial"] > GROWTH_CAP * first["seconds_per_trial"]:
        reasons.append(f"seconds per trial grew {last['seconds_per_trial'] / first['seconds_per_trial']:.2f}x "
                       f"from {first['trials']} to {last['trials']} trials (cap {GROWTH_CAP}x)")
    if any(r["restarts"] for r in records):
        reasons.append(f"the node restarted {sum(r['restarts'] for r in records)} time(s)")
    return not reasons, reasons


def docker_mem_gib() -> float:
    out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", CONTAINER],
                         capture_output=True, text=True, check=True).stdout.split("/")[0].strip()
    num, unit = float(out.rstrip("KMGTiB")), out.lstrip("0123456789.")
    return num * {"KiB": 1 / 2**20, "MiB": 1 / 1024, "GiB": 1.0, "B": 1 / 2**30}.get(unit, 1.0)


def docker_restarts() -> int:
    return int(subprocess.run(["docker", "inspect", "-f", "{{.RestartCount}}", CONTAINER],
                              capture_output=True, text=True, check=True).stdout.strip())


PPR_QUESTIONS = ["Which trials exclude patients with eGFR below 30?", "Phase 3 trials in chronic kidney disease",
                 "trials requiring HbA1c above 7%"]


async def ppr_latency(graph, repeats: int = 3) -> dict:
    """Wall time of graph_rag's PPR retrieve on the measured namespace, after the last stage."""
    from trialgraph.graph_rag import PPR_BUDGET_TOKENS

    runs = []
    for q in PPR_QUESTIONS:
        for _ in range(repeats):
            t = time.perf_counter()
            await graph.retrieve(q, strategy="ppr", skip_hubs=True, numbered=True, budget_tokens=PPR_BUDGET_TOKENS)
            runs.append(round((time.perf_counter() - t) * 1000))
    return {"questions": PPR_QUESTIONS, "runs_ms": runs, "median_ms": sorted(runs)[len(runs) // 2]}


async def _run(args: argparse.Namespace) -> int:
    import dataclasses

    from trialgraph.config import Settings
    from trialgraph.corpus import corpus_root, load_corpus
    from trialgraph.ingest import clear_namespace, ingest_trial, open_graph, trial_documents

    sizes = [int(s) for s in args.sizes.split(",")]
    corpus = load_corpus(corpus_root(), args.indication)
    ncts = sorted(corpus)[: sizes[-1]]
    namespace = f"trialgraph_scratch_wp_{os.getpid()}_{uuid.uuid4().hex[:6]}"
    settings = dataclasses.replace(Settings.from_env().for_indication(), namespace=namespace)
    async with open_graph(settings) as graph:
        async def ingest(start: int, stop: int) -> int:
            total = 0
            for nct in ncts[start:stop]:
                total += (await ingest_trial(graph, trial_documents(corpus[nct], first_posted=True),
                                             batch=args.batch))["relations_written"]
            return total

        try:
            records = await measure(sizes, ingest, docker_mem_gib, docker_restarts)
            ppr = await ppr_latency(graph) if args.ppr else None
        finally:
            await clear_namespace(graph)
    ok, reasons = gate(records)
    report = {"indication": args.indication, "namespace": namespace, "write_batch": args.batch,
              "generated_at": datetime.now(UTC).isoformat(timespec="seconds"), "records": records, "ppr": ppr,
              "gate": {"passed": ok, "reasons": reasons, "mem_cap_gib": MEM_CAP_GIB, "growth_cap": GROWTH_CAP}}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    for r in records:
        print(f"{r['trials']:>4} trials  {r['relations']:>6} relations  {r['seconds']:>8.1f} s  "
              f"{r['seconds_per_trial']:.3f} s/trial  mem {r['start_mem_gib']:.2f} -> {r['peak_mem_gib']:.2f} GiB  "
              f"restarts {r['restarts']}")
    if ppr:
        print(f"ppr retrieve: median {ppr['median_ms']} ms over {len(ppr['runs_ms'])} runs")
    print("gate:", "PASS" if ok else "FAIL: " + "; ".join(reasons))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--indication", required=True)
    p.add_argument("--sizes", default="25,100,250")
    p.add_argument("--batch", type=int, default=25, help="relations per insert call (ingest.WRITE_BATCH is 25)")
    p.add_argument("--ppr", action="store_true", help="also time PPR retrieval after the last stage")
    p.add_argument("--out", default="reports/write_path.json")
    return asyncio.run(_run(p.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
