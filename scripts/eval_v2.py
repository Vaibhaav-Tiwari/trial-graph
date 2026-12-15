"""W3.4 disclosed rerun: TrialGraph on trialgraph_eval_v2 with aggregate routing, recorded as system 'trialgraph_v2'.

It doesn't touch the published run: it reads trialgraph_eval_v2 (never trialgraph_eval) and writes
reports/eval_v2_results.json, leaving reports/eval_results.json and its 'trialgraph' row as they are. Grading,
the answer prompt, the model and the record fields are the same as eval_runner's. Aggregate-intent questions
(router.classify) that a fixed Cypher template covers are answered from benchmark_aggregate's rows; every other
question takes the normal TrialGraph path on the v2 graph.

    python scripts/eval_v2.py run [--limit N] [--max-cost 6]
    python scripts/eval_v2.py compare --sql-results <eval_results.json with the 'sql' rows>
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trialgraph.config import Settings
from trialgraph.contracts import BENCHMARK_NAMESPACE
from trialgraph.data_loader import load_qa
from trialgraph.eval_runner import grounded, llm_prices, protocol_lines, summarize
from trialgraph.grader import grade
from trialgraph.llm import cited_numbers, final_answer

SYSTEM = "trialgraph_v2"


GROUNDING_NOTE = ("Routed answers (route 'aggregate:*') cite template rows, not protocol passages, so they carry no "
                  "items or citations and are recorded grounded=null (not applicable); citation grounding covers "
                  "only the questions that took the normal TrialGraph path.")


def _routed(route: Any) -> bool:
    return str(route or "").startswith("aggregate:")


def write_results(path: Path, meta: dict[str, Any], records: list[dict[str, Any]],
                  split_dir: Path | None = None) -> None:
    """Results with summaries over all records and over the held-out test half."""
    # The committed split lives in the reports directory, wherever --out points.
    test = set(json.loads(((split_dir or path.parent / "split") / "test.json").read_text())["ids"])
    records = [{**r, "grounded": None} if _routed(r.get("route")) else r for r in records]
    meta = {**meta, "errors": sum(1 for r in records if r.get("error")),
            "routed_to_templates": sum(1 for r in records if _routed(r.get("route"))),
            "grounding_note": GROUNDING_NOTE}
    summary = {SYSTEM: summarize(records, (SYSTEM,)).get(SYSTEM, {}),
               f"{SYSTEM}_test": summarize([r for r in records if r["id"] in test], (SYSTEM,)).get(SYSTEM, {})}
    path.write_text(json.dumps({"meta": meta, "summary": summary, "records": records}, indent=2, default=str) + "\n")


def load_checkpoint(path: Path) -> dict[str, dict[str, Any]]:
    """Answered questions by id. Failed questions are skipped, so a resume retries them (as in eval_runner.Checkpoint)."""
    done: dict[str, dict[str, Any]] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            rec = json.loads(line)
            if not rec.get("error"):
                done[rec["id"]] = rec
    return done


async def run(args: argparse.Namespace) -> int:
    from trialgraph.graph_cache import VersionedCache
    from trialgraph.graph_rag import TrialGraphQA
    from trialgraph.ingest import open_graph
    from trialgraph.llm import LiteLLM

    if args.namespace == BENCHMARK_NAMESPACE:
        raise SystemExit(f"the rerun reads the v2 namespace, not {BENCHMARK_NAMESPACE}")
    settings = dataclasses.replace(Settings.from_env(), namespace=args.namespace)
    llm = LiteLLM(settings)
    if llm.temperature != 0.0:
        raise SystemExit(f"{llm.model} does not accept temperature 0; the published run used 0")
    items = load_qa("tier_a", settings)
    if args.limit:
        items = items[: args.limit]
    nct_ids = sorted(p.stem for p in (settings.data_dir / "ctgov" / "snapshots").glob("NCT*.json"))
    lines = protocol_lines(settings, nct_ids)
    ck_path = Path(args.checkpoint)
    done = load_checkpoint(ck_path)
    if done:
        print(f"Resuming: {len(done)} records in {ck_path}")
    spent = sum(r.get("cost_usd") or 0 for r in done.values())
    lock = asyncio.Lock()
    sem = asyncio.Semaphore(args.concurrency)
    stopped = False

    async with open_graph(settings) as graph:
        qa = TrialGraphQA(graph, llm, aggregate_routing=True)
        qa.cache = VersionedCache(graph)
        qa.cache.listeners.append(qa.forget_corpus)
        await qa.warm()

        async def one(item):
            nonlocal spent, stopped
            async with sem:
                if stopped or spent >= args.max_cost:
                    stopped = True
                    return
                try:
                    r = await qa.run(item.question, options=item.possible_answers)
                    g = await grade(item, r.raw_reply, judge=llm)
                    cited = cited_numbers(r.raw_reply) if r.raw_reply else []
                    rec = {"id": item.id, "question": item.question, "question_type": item.question_type,
                           "qa_template": item.qa_template, "gold": item.answer, "system": SYSTEM,
                           "reply": r.raw_reply, "predicted": final_answer(r.raw_reply) if r.raw_reply else "",
                           "correct": g.correct, "kind": g.kind, "grade_detail": g.detail,
                           "judged_by_llm": g.judged_by_llm, "abstained": r.answer.abstained,
                           "abstain_reason": r.answer.abstain_reason, "cited": cited,
                           "grounded": None if _routed(r.verdict) else grounded(cited, r.items, lines), "retrieved_tokens": r.answer.retrieved_tokens,
                           "latency_ms": r.answer.latency_ms,
                           "cost_usd": r.answer.cost_usd if r.raw_reply else 0.0,
                           "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                           "trials_in_context": len(r.answer.trials_in_context), "route": r.verdict}
                except Exception as exc:  # noqa: BLE001  (recorded as wrong, like eval_runner)
                    rec = {"id": item.id, "question": item.question, "question_type": item.question_type,
                           "qa_template": item.qa_template, "gold": item.answer, "system": SYSTEM, "reply": "",
                           "predicted": "", "correct": False, "kind": "", "abstained": False, "grounded": False,
                           "retrieved_tokens": 0, "latency_ms": 0.0, "cost_usd": None, "judged_by_llm": False,
                           "error": f"{type(exc).__name__}: {exc}"}
                async with lock:
                    spent += rec.get("cost_usd") or 0
                    done[item.id] = rec
                    if rec.get("error"):  # kept for this run's output, never checkpointed, so a resume retries it
                        return
                    with ck_path.open("a") as fh:  # noqa: ASYNC230  (one short line per question)
                        fh.write(json.dumps(rec, default=str) + "\n")
                    if len(done) % 25 == 0:
                        print(f"  {len(done)}/{len(items)} questions, ${spent:.2f}", flush=True)

        start = time.perf_counter()
        await asyncio.gather(*(one(it) for it in items if it.id not in done))
    records = [done[it.id] for it in items if it.id in done]
    meta = {"split": "tier_a", "system": SYSTEM, "namespace": args.namespace, "questions": len(items),
            "answered": len(records), "stopped_at_cost_cap": stopped, "max_cost_usd": args.max_cost,
            "llm_model": llm.model, "llm_temperature": llm.temperature,
            "llm_price_per_mtok_usd": llm_prices(llm.model), "aggregate_routing": True,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "seconds": round(time.perf_counter() - start)}
    out = Path(args.out)
    write_results(Path(args.out), meta, records, settings.reports_dir / "split")
    print(f"{len(records)}/{len(items)} answered, ${spent:.2f}; wrote {out}")
    return 1 if stopped else 0


def _acc(recs: dict[str, dict[str, Any]], ids: list[str]) -> tuple[int, int]:
    got = [recs[i]["correct"] for i in ids if i in recs]
    return sum(got), len(got)


def compare(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    rows = {SYSTEM: json.loads(Path(args.out).read_text())["records"]}
    published = json.loads((settings.reports_dir / "eval_results.json").read_text())["records"]
    rows["trialgraph"] = [r for r in published if r["system"] == "trialgraph"]
    if args.sql_results:
        rows["sql"] = [r for r in json.loads(Path(args.sql_results).read_text())["records"] if r["system"] == "sql"]
    by = {s: {r["id"]: r for r in rs} for s, rs in rows.items()}
    split = {name: json.loads((settings.reports_dir / "split" / f"{name}.json").read_text())["ids"]
             for name in ("dev", "test")}
    split["full"] = split["dev"] + split["test"]
    out: dict[str, Any] = {}
    for system, recs in by.items():
        out[system] = {}
        for name, ids in split.items():
            ok, n = _acc(recs, ids)
            out[system][name] = {"correct": ok, "n": n, "accuracy": round(100 * ok / n, 1) if n else None}
    v1, v2 = by["trialgraph"], by[SYSTEM]
    flips = {name: {"wrong_to_right": sorted(i for i in ids if i in v2 and not v1[i]["correct"] and v2[i]["correct"]),
                    "right_to_wrong": sorted(i for i in ids if i in v2 and v1[i]["correct"] and not v2[i]["correct"])}
             for name, ids in split.items()}
    routed = {name: sum(1 for i in ids if str(v2.get(i, {}).get("route") or "").startswith("aggregate:"))
              for name, ids in split.items()}
    report = {"accuracy": out, "flips_vs_published_trialgraph": flips, "routed_to_templates": routed}
    for name in ("test", "dev", "full"):
        cells = "  ".join(f"{s} {v[name]['accuracy']}% ({v[name]['correct']}/{v[name]['n']})" for s, v in out.items())
        f = flips[name]
        print(f"{name:5s} {cells}  flips +{len(f['wrong_to_right'])} -{len(f['right_to_wrong'])}  "
              f"routed {routed[name]}")
    Path(args.compare_out).write_text(json.dumps(report, indent=2) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("command", choices=["run", "compare"])
    p.add_argument("--namespace", default="trialgraph_eval_v2")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--max-cost", type=float, default=6.0, help="stop starting questions past this spend (USD)")
    p.add_argument("--checkpoint", default="reports/eval_v2_checkpoint.jsonl")
    p.add_argument("--out", default="reports/eval_v2_results.json")
    p.add_argument("--sql-results", help="an eval_results.json holding the 'sql' rows (PR #16)")
    p.add_argument("--compare-out", default="reports/eval_v2_compare.json")
    args = p.parse_args(argv)
    return asyncio.run(run(args)) if args.command == "run" else compare(args)


if __name__ == "__main__":
    sys.exit(main())
