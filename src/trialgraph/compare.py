"""POST /compare: TrialGraph and Baseline B on one question, for the web app's side-by-side view.

Baseline B here is the `make eval` code path, not a copy of it. `api.create_app` builds the shared pieces
(answer function, tier_a options lookup, request guard) and calls `register`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from trialgraph.config import Settings
from trialgraph.llm import final_answer
from trialgraph.models import GraphAnswer
from trialgraph.public_errors import (
    BUSY,
    answer_timeout_s,
    check_question_length,
    public_error,
    scrub_payload,
)

log = logging.getLogger(__name__)


INDEX_FAILED = ("The hybrid RAG index could not be built on this server, so the comparison cannot run. "
                "The error has been logged.")
INDEX_WARMING = ("The comparison index is still being prepared; this happens once after the server starts. "
                 "Try again shortly.")


class CompareIn(BaseModel):
    question: str
    as_of: str | None = None


class HybridBaseline:
    """Baseline B for the live comparison: the exact `make eval` code path.

    Same chunks and index (`VectorIndex.from_documents` over `corpus_documents`), same RRF retrieval
    (`retrieve_hybrid`), same token target (`meta.hybrid_target_tokens` of `reports/eval_results.json`, the
    value the committed benchmark used), same shared prompt (`answer_with`). Building the index embeds every
    chunk on the CPU, so it runs once in a background thread; until it finishes `status` is `warming`.
    Baseline B reads the current documents, so it has no `as_of`.
    """

    def __init__(self, build: Callable[[], tuple[Any, int]], llm_factory: Callable[[], Any]) -> None:
        self._build = build
        self._llm_factory = llm_factory
        self._llm = None
        self.index = None
        self.target_tokens: int | None = None
        self.status = "idle"
        self.error: str | None = None
        self._lock = threading.Lock()
        self.ready = threading.Event()

    @classmethod
    def from_settings(cls, settings: Settings) -> HybridBaseline:
        def build() -> tuple[Any, int]:
            from trialgraph.vector_rag import VectorIndex, corpus_documents

            results = settings.reports_dir / "eval_results.json"
            if not results.is_file():
                raise RuntimeError(f"{results} is missing; run make eval to fix the hybrid RAG token target")
            target = json.loads(results.read_text())["meta"]["hybrid_target_tokens"]
            # Chunk vectors are cached on disk (keyed by corpus + embedding model), so a restart is ready in seconds.
            index = VectorIndex.cached(corpus_documents(settings), settings.cache_dir / "hybrid_index")
            return index, int(target)

        def llm():
            from trialgraph.llm import LiteLLM

            return LiteLLM(settings)

        return cls(build, llm)

    def start(self) -> None:
        with self._lock:
            if self.status == "idle":
                self.status = "warming"
                threading.Thread(target=self._run, name="baseline-b-index", daemon=True).start()

    def _run(self) -> None:
        try:
            self.index, self.target_tokens = self._build()
            self.status = "ready"
        except Exception as exc:  # noqa: BLE001 - reported through status and /health
            log.warning("Baseline B index failed: %s", exc)
            self.status, self.error = "failed", str(exc)
        self.ready.set()

    async def answer(self, question: str, options: list[str] | None) -> dict[str, Any]:
        from trialgraph.vector_rag import answer_with

        if self._llm is None:
            self._llm = self._llm_factory()
        start = time.perf_counter()
        retrieval = await asyncio.to_thread(self.index.retrieve_hybrid, question, self.target_tokens)
        run = await answer_with(self._llm, retrieval, question, options)
        final = final_answer(run.answer) if run.answer else ""
        return {
            "answer": run.answer,
            "final_answer": final,
            "abstained": run.abstained,
            "citations": [c.model_dump() for c in run.citations],
            "trials_covered": sorted({c.nct_id for c in run.items.values() if c.nct_id}),
            "retrieved_tokens": run.retrieved_tokens,
            "latency_ms": (time.perf_counter() - start) * 1000,
            "cost_usd": run.cost_usd,
        }


class RequestGuard:
    """Per-process limits for the LLM-backed endpoints: requests per minute and total spend.

    `rate_per_min` <= 0 or `max_spend_usd` <= 0 turns that limit off. Spend counts the cost each answer
    reports; a cost litellm cannot price (NaN) adds nothing.
    """

    def __init__(self, rate_per_min: int, max_spend_usd: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.rate_per_min = rate_per_min
        self.max_spend_usd = max_spend_usd
        self.spent_usd = 0.0
        self._clock = clock
        self._hits: deque[float] = deque()

    @classmethod
    def from_env(cls) -> RequestGuard:
        return cls(int(os.environ.get("TRIALGRAPH_RATE_LIMIT_PER_MIN", "30")),
                   float(os.environ.get("TRIALGRAPH_MAX_SPEND_USD", "10")))

    def check(self) -> None:
        """Both limits, for endpoints that call the model."""
        self.check_spend()
        self.check_rate()

    def check_spend(self) -> None:
        if self.max_spend_usd > 0 and self.spent_usd >= self.max_spend_usd:
            cap = f" (${self.max_spend_usd:.2f})" if self.max_spend_usd >= 0.01 else ""
            raise HTTPException(429, f"This server has reached its spending limit for model calls{cap}, so new "
                                     "answers are paused.",
                                headers={"X-Error-Kind": "spend_cap"})

    def check_rate(self) -> None:
        if self.rate_per_min > 0:
            now = self._clock()
            while self._hits and now - self._hits[0] >= 60:
                self._hits.popleft()
            if len(self._hits) >= self.rate_per_min:
                wait = max(1, math.ceil(60 - (now - self._hits[0])))
                raise HTTPException(429, f"This server's rate limit of {self.rate_per_min} question{'s' if self.rate_per_min != 1 else ''} per minute "
                                         f"was reached. Try again in {wait} s.",
                                    headers={"X-Error-Kind": "rate_limit", "Retry-After": str(wait)})
            self._hits.append(now)

    def add(self, *costs: float | None) -> None:
        self.spent_usd += sum(c for c in costs if c is not None and not math.isnan(c))


def register(
    app: FastAPI,
    *,
    answer_fn: Callable[..., Any],
    bench_options: Any,
    hybrid: HybridBaseline,
    guard: RequestGuard,
    graph_payload: Callable[..., dict[str, Any]],
    parse_as_of: Callable[[str | None], Any],
    slots: Any = None,
) -> None:
    """Add POST /compare to `app`. `graph_payload` renders a GraphAnswer exactly as /query does."""

    @app.post("/compare")
    async def compare(body: CompareIn) -> dict[str, Any]:
        """TrialGraph and Baseline B on one question, run concurrently with the benchmark's options rule.

        A tier_a question (matched by normalized text) gets its id, gold answer and answer options; any other
        question gets nulls and no options. `as_of` applies to TrialGraph only: Baseline B indexes the current
        documents, as in `make eval`.
        """
        if not body.question.strip():
            raise HTTPException(422, "Type a question first.")
        check_question_length(body.question)
        if hybrid.status != "ready":
            hybrid.start()
            if hybrid.status == "failed":
                log.warning("compare refused, hybrid index failed: %s", hybrid.error)
                raise HTTPException(503, INDEX_FAILED, headers={"X-Compare-Index": "failed"})
            # Machine-readable for the UI, which waits on /health and resubmits; no internal names in the text.
            raise HTTPException(503, INDEX_WARMING, headers={"Retry-After": "5", "X-Compare-Index": "warming"})
        as_of = parse_as_of(body.as_of)
        item, options_status = bench_options.item(body.question)
        options = item["options"] if item else None
        options_source = "benchmark:tier_a" if options else None
        guard.check()

        # The answer slot is taken before either side starts: a busy server answers 503 (X-Busy) before any model
        # call, so the UI's retry never re-runs or re-bills the hybrid side.
        async with (slots.slot() if slots is not None else contextlib.nullcontext()):
            graph_res, hyb = await asyncio.gather(
                asyncio.wait_for(answer_fn(body.question, as_of=as_of, options=options), answer_timeout_s()),
                asyncio.wait_for(hybrid.answer(body.question, options), answer_timeout_s()),
                return_exceptions=True,
            )
        guard.add(*(r.cost_usd if isinstance(r, GraphAnswer) else r.get("cost_usd") if isinstance(r, dict)
                    else None for r in (graph_res, hyb)))

        def side_error(r):
            """Each side renders its own result or its own error; one side failing never hides the other."""
            if not isinstance(r, BaseException):
                return None
            if isinstance(r, asyncio.CancelledError):
                raise r
            status, detail, kind = public_error(r)
            if kind != "http":
                log.warning("compare side failed (%s): %r", kind, r)
            return {"status": status, "detail": detail, "kind": "busy" if status == 503 and detail == BUSY else kind}

        graph_err, hyb_err = side_error(graph_res), side_error(hyb)
        return scrub_payload({
            "question_id": item["id"] if item else None,
            "gold": item["gold"] if item else None,
            "options": options,
            "options_source": options_source,
            "options_status": options_status,
            "graph": None if graph_err else graph_payload(graph_res, options, options_source, options_status),
            "graph_error": graph_err,
            "hybrid": None if hyb_err else hyb,
            "hybrid_error": hyb_err,
            "graph_trials_covered": [] if graph_err else graph_res.trials_in_context,
            "corpus_trials": len({c.nct_id for c in hybrid.index.chunks}),
        })
