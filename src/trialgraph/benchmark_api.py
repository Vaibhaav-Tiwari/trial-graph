"""Read-only views of reports/eval_results.json for the web app: summary tiles and per-question results.

Every number the landing page and the Benchmark tab show comes from here at request time, so the UI never
hardcodes a result. The file is re-read when its modification time changes.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

log = logging.getLogger(__name__)

# Display names for the systems in eval_results.json, in the order the UI lists them.
SYSTEMS = {
    "sql": "Text-to-SQL agent",
    "trialgraph": "TrialGraph",
    "longctx": "Full corpus in context",
    "lightrag": "LightRAG",
    "hybrid": "Hybrid RAG, token-matched",
    "dense": "Dense vector RAG",
}
SYSTEM_NOTES = {
    "sql": "Writes SQL over tables built from the same records; this benchmark's answers came from SQL",
    "trialgraph": "Graph answer over SelfGraph on HydraDB",
    "longctx": "All 13 protocols in every prompt; a ceiling, not a retrieval system",
    "hybrid": "BM25 + dense, reciprocal rank fusion, matched to TrialGraph's token count",
    "dense": "Top-10 chunks by embedding similarity",
    "lightrag": "LLM-extracted entity graph plus chunks (mix mode); not token-matched",
}


def normalize_question(text: str) -> str:
    return " ".join(text.split()).lower()


class EvalResults:
    """Lazily loaded eval_results.json, reloaded when the file changes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._data: dict[str, Any] | None = None
        self._by_id: dict[str, dict[str, dict[str, Any]]] = {}
        self._by_question: dict[str, str] = {}

    def data(self) -> dict[str, Any] | None:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except FileNotFoundError:
                self._data, self._mtime = None, None
                return None
            if mtime != self._mtime:
                data = json.loads(self.path.read_text())
                by_id: dict[str, dict[str, dict[str, Any]]] = {}
                by_q: dict[str, str] = {}
                for r in data.get("records", []):
                    by_id.setdefault(r["id"], {})[r["system"]] = r
                    by_q.setdefault(normalize_question(r["question"]), r["id"])
                self._data, self._by_id, self._by_question, self._mtime = data, by_id, by_q, mtime
            return self._data

    def question(self, qid: str) -> dict[str, dict[str, Any]] | None:
        return self._by_id.get(qid) if self.data() else None

    def find(self, question: str) -> str | None:
        return self._by_question.get(normalize_question(question)) if self.data() else None


def _losses(by_id: dict[str, dict[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Questions a vector baseline got right and TrialGraph got wrong."""
    out = []
    for qid, rs in by_id.items():
        tg = rs.get("trialgraph")
        winners = [s for s in ("dense", "hybrid") if rs.get(s, {}).get("correct")]
        if tg and not tg.get("correct") and winners:
            out.append({"id": qid, "question": tg["question"], "gold": tg["gold"], "trialgraph": tg["predicted"],
                        "right": [SYSTEMS[s] for s in winners], "template": tg["qa_template"]})
    return sorted(out, key=lambda x: x["id"])


def live_view(reports_dir: Path) -> dict[str, Any] | None:
    """The live app's system, TrialGraph v2: the later disclosed rerun in eval_v2_results.json and
    eval_v2_compare.json (dev/test split; the test half is the headline). None when those files are absent."""
    try:
        cmp = json.loads((reports_dir / "eval_v2_compare.json").read_text())
        v2 = json.loads((reports_dir / "eval_v2_results.json").read_text())
    except (FileNotFoundError, ValueError):
        return None
    acc = cmp["accuracy"]
    s = v2["summary"]["trialgraph_v2"]
    return {
        "test": acc["trialgraph_v2"]["test"], "full": acc["trialgraph_v2"]["full"],
        "published_test": acc["trialgraph"]["test"], "sql_test": acc["sql"]["test"],
        "routed": v2["meta"].get("routed_to_templates"), "generated_at": v2["meta"].get("generated_at"),
        "total_cost_usd": s.get("total_cost_usd"),
        "citation_grounding_rate": s.get("citation_grounding_rate"),
        # Same subset as the rate (answered, checkable): how many quote protocol text, and how many verbatim.
        "grounded_checked": sum(1 for r in v2["records"] if r.get("grounded") is not None and not r.get("abstained")),
        "grounded_ok": sum(1 for r in v2["records"] if r.get("grounded") and not r.get("abstained")),
        "correct_by_id": {r["id"]: r["correct"] for r in v2["records"]},
    }


def summary_view(results: EvalResults) -> dict[str, Any]:
    data = results.data()
    if data is None:
        raise HTTPException(404, "Benchmark results have not been produced on this server yet.")
    meta, summary = data["meta"], data["summary"]
    systems = []
    for key, label in SYSTEMS.items():
        s = summary.get(key)
        if not s:
            continue
        systems.append({
            "key": key,
            "label": label,
            "note": SYSTEM_NOTES[key],
            "n": s["n"],
            "correct": s["correct"],
            "accuracy": s["accuracy"],
            "abstained": s.get("abstained", 0),
            "mean_trials_in_context": s.get("mean_trials_in_context"),
            "avg_retrieved_tokens": s.get("avg_retrieved_tokens"),
            "cost_per_question_usd": s.get("cost_per_question_usd"),
            "latency_p50_ms": s.get("latency_p50_ms"),
            "latency_p95_ms": s.get("latency_p95_ms"),
            "citation_grounding_rate": s.get("citation_grounding_rate"),
            "by_question_type": s.get("by_question_type", {}),
        })
    losses = _losses(results._by_id)
    live = live_view(results.path.parent)
    if live:
        for loss in losses:
            loss["live_correct"] = live["correct_by_id"].get(loss["id"])
    tg, hy = summary.get("trialgraph", {}), summary.get("hybrid", {})
    return {
        "generated_at": meta.get("generated_at"),
        "questions": meta.get("questions"),
        "corpus_trials": meta.get("corpus_trials"),
        "llm_model": meta.get("llm_model", "").split("/")[-1],
        "llm_temperature": meta.get("llm_temperature"),
        "hybrid_target_tokens": meta.get("hybrid_target_tokens"),
        "corpus_context_tokens": meta.get("corpus_context_tokens"),
        "systems": systems,
        "losses": losses,
        "live": {k: v for k, v in live.items() if k != "correct_by_id"} if live else None,
        "latency_ratio_vs_hybrid": (tg["latency_p50_ms"] / hy["latency_p50_ms"])
        if tg.get("latency_p50_ms") and hy.get("latency_p50_ms") else None,
    }


def questions_view(results: EvalResults) -> list[dict[str, Any]]:
    if results.data() is None:
        raise HTTPException(404, "Benchmark results have not been produced on this server yet.")
    out = []
    for qid, rs in results._by_id.items():
        first = next(iter(rs.values()))
        out.append({"id": qid, "question": first["question"], "question_type": first.get("question_type")})
    return sorted(out, key=lambda q: (q["question_type"] or "", q["question"]))


def question_view(results: EvalResults, qid: str) -> dict[str, Any]:
    rs = results.question(qid)
    if not rs:
        raise HTTPException(404, f"No benchmark question with id {qid!r}.")
    first = next(iter(rs.values()))
    return {
        "id": qid,
        "question": first["question"],
        "question_type": first["question_type"],
        "gold": first["gold"],
        "systems": {
            s: {k: r.get(k) for k in ("predicted", "correct", "abstained", "trials_in_context", "retrieved_tokens",
                                      "latency_ms", "cost_usd", "reply")}
            for s, r in rs.items()
        },
    }


class GradeIn(BaseModel):
    question: str
    replies: dict[str, str]


@functools.lru_cache(maxsize=1)
def _qa_items() -> tuple[dict[str, Any], str]:
    """(benchmark items by normalized question text, status), read once.

    Reading the dataset can need a download. A failure is cached like a success, as status `unavailable`,
    so later requests answer at once instead of retrying the download.
    """
    try:
        from trialgraph.data_loader import load_qa

        return {normalize_question(i.question): i for i in load_qa("tier_a")}, "ready"
    except Exception as exc:  # noqa: BLE001 - any failure means "grade nothing"
        log.warning("benchmark questions unavailable for grading: %s", exc)
        return {}, "unavailable"


def grade_view(body: GradeIn, items: dict[str, Any], status: str = "ready") -> dict[str, Any]:
    """Grade each reply with make eval's deterministic rules.

    Every reply is graded null for a question outside the benchmark, or when the benchmark questions could
    not be read (`status: unavailable`).
    """
    from trialgraph.grader import grade_deterministic

    item = items.get(normalize_question(body.question))
    if item is None:
        return {"question_id": None, "gold": None, "correct": {k: None for k in body.replies}, "status": status}
    return {
        "status": status,
        "question_id": item.id,
        "gold": item.answer,
        "correct": {k: (grade_deterministic(item, v).correct if v else False) for k, v in body.replies.items()},
    }


def make_router(results: EvalResults) -> APIRouter:
    router = APIRouter()

    @router.get("/benchmark/summary")
    async def benchmark_summary() -> dict[str, Any]:
        return summary_view(results)

    @router.get("/benchmark/questions")
    async def benchmark_questions() -> list[dict[str, Any]]:
        """Every benchmark question, for the UI's question picker: id, text and question type, in a stable order."""
        return questions_view(results)

    @router.get("/benchmark/questions/{qid}")
    async def benchmark_question(qid: str) -> dict[str, Any]:
        return question_view(results, qid)

    @router.post("/benchmark/grade")
    async def benchmark_grade(body: GradeIn) -> dict[str, Any]:
        """Correct or incorrect for each reply to a benchmark question, as make eval grades it."""
        items, status = await asyncio.to_thread(_qa_items)
        return grade_view(body, items, status)

    return router
