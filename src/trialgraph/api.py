"""FastAPI backend for the TrialGraph web app.

Reads go to the benchmark namespace (`trialgraph_eval`), which this module never writes. Certification
writes go to a separate review namespace: the certified relation is copied there under the same relation id,
with its endpoints and evidence quotes, and `relations.certify` runs on the copy. The benchmark graph stays
byte-for-byte what `make ingest` wrote, and the review namespace holds only what a Medical Monitor signed.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import logging
import math
import os
import re
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from datetime import time as dtime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from selfgraph.errors import NotFoundError, SelfGraphError, ValidationError

from trialgraph.config import REPO_ROOT, Settings, make_store
from trialgraph.llm import final_answer
from trialgraph.models import GraphAnswer

log = logging.getLogger(__name__)

REVIEW_NAMESPACE_DEFAULT = "trialgraph_review"
WEB_DIR = REPO_ROOT / "web"

AnswerFn = Callable[..., Awaitable[GraphAnswer]]

# Which markdown section of the ingested document states each relation type.
SECTION_BY_REL = {
    "REQUIRES_CRITERION": "Eligibility",
    "HAS_MIN_AGE": "Eligibility",
    "HAS_MAX_AGE": "Eligibility",
    "HAS_OUTCOME": "Outcome Measures",
    "HAS_DESIGNATION": "Outcome Measures",
    "USES_INTERVENTION": "Interventions",
    "HAS_INTERVENTION_TYPE": "Interventions",
    "TARGETS_CONDITION": "Conditions",
    "HAS_PHASE": "Design",
    "HAS_STUDY_DESIGN": "Design",
    "SPONSORED_BY": "Sponsor",
}


def _parse_as_of(value: str | None) -> datetime | None:
    """A bare date means the end of that day in UTC, so amendments dated that day are included."""
    if not value:
        return None
    try:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), dtime(23, 59, 59), tzinfo=UTC)
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(422, f"as_of must be an ISO date or datetime, got {value!r}") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _nct_of(entity_id: str) -> str:
    match = re.search(r"nct\d{8}", entity_id)
    return match.group(0).upper() if match else ""


KIND_LABELS = {"inc": "inclusion", "exc": "exclusion", "reg": "registered", "res": "results"}


def _id_kind(dst_id: str) -> str:
    """The kind segment of a trial-scoped clause id (`...:nct01601847-exc-<sha1>` -> `exc`)."""
    match = re.search(r":nct\d{8}-([a-z]+)-", dst_id)
    return match.group(1) if match else ""


def _clause_kind(rel_type: str, dst_id: str) -> str:
    """Key used to pair a retired clause with its replacement: relation type plus the id's kind segment."""
    return f"{rel_type}/{_id_kind(dst_id)}"


def redline(before: list[dict[str, Any]], after: list[dict[str, Any]], *, min_ratio: float = 0.5):
    """Compare two point-in-time relation sets of one trial.

    Rows carry `relation_id`, `rel_type`, `dst_id`, `text`. Clause entity ids hash the clause text, so an
    edited clause shows up as one retired relation plus one added relation. A retired and an added row with
    the same relation type and clause kind whose texts are at least `min_ratio` similar are reported as one
    revision; the rest stay added or retired.
    """
    before_ids = {r["relation_id"] for r in before}
    after_ids = {r["relation_id"] for r in after}
    added = [r for r in after if r["relation_id"] not in before_ids]
    retired = [r for r in before if r["relation_id"] not in after_ids]

    revised: list[dict[str, Any]] = []
    used: set[str] = set()
    still_retired = []
    for old in retired:
        key = _clause_kind(old["rel_type"], old["dst_id"])
        best, best_ratio = None, min_ratio
        for new in added:
            if new["relation_id"] in used or _clause_kind(new["rel_type"], new["dst_id"]) != key:
                continue
            ratio = difflib.SequenceMatcher(None, old["text"], new["text"]).ratio()
            if ratio >= best_ratio:
                best, best_ratio = new, ratio
        if best is None:
            still_retired.append(old)
        else:
            used.add(best["relation_id"])
            revised.append({"before": old, "after": best, "similarity": round(best_ratio, 3)})
    still_added = [r for r in added if r["relation_id"] not in used]
    return {"added": still_added, "revised": revised, "retired": still_retired}


async def _get_or_none(resource, ident: str):
    """SelfGraph `get` returns None for a missing id, raises NotFoundError on some paths, and raises
    ValidationError for a malformed id; all three mean "no such record" to the API."""
    try:
        return await resource.get(ident)
    except (NotFoundError, ValidationError):
        return None


def _history_index(data_dir: Path) -> dict[str, list[str]]:
    """Amendment dates per trial, from the committed ClinicalTrials.gov version histories."""
    out: dict[str, list[str]] = {}
    root = data_dir / "ctgov" / "history"
    if not root.is_dir():
        return out
    for trial_dir in sorted(root.iterdir()):
        changes = trial_dir / "changes.json"
        if changes.is_file():
            out[trial_dir.name] = [c["date"] for c in json.loads(changes.read_text()).get("changes", [])]
    return out


class Graphs:
    """Lazily opened SelfGraph handles: the read-only benchmark graph and the review overlay."""

    def __init__(self, settings: Settings, review_namespace: str) -> None:
        self.settings = settings
        self.review_namespace = review_namespace
        self._eval = None
        self._review = None

    def _open(self, namespace: str):
        from selfgraph import SelfGraph

        from trialgraph.schema import build_schema

        return SelfGraph(
            make_store(self.settings),
            namespace=namespace,
            schema=build_schema(),
            schema_mode="strict",
            resolver="exact",
        )

    @property
    def eval(self):
        if self._eval is None:
            self._eval = self._open(self.settings.namespace)
        return self._eval

    @property
    def review(self):
        if self._review is None:
            if self.review_namespace == self.settings.namespace:
                raise RuntimeError("review namespace must differ from the benchmark namespace")
            self._review = self._open(self.review_namespace)
        return self._review


def _edge(rel, entities: dict[str, Any]) -> dict[str, Any]:
    src, dst = entities.get(rel.from_entity), entities.get(rel.to_entity)
    return {
        "relation_id": rel.id,
        "src_id": rel.from_entity,
        "src_type": getattr(src, "type", ""),
        "src_label": getattr(src, "name", rel.from_entity),
        "rel_type": rel.type,
        "dst_id": rel.to_entity,
        "dst_type": getattr(dst, "type", ""),
        "dst_label": getattr(dst, "name", rel.to_entity),
        "event_time": rel.event_time.isoformat() if rel.event_time else None,
        "is_current": rel.is_current,
    }


_ANSWER_LINE = re.compile(r"^\s*\**ANSWER\**\s*:", re.IGNORECASE)
_CITE = re.compile(r"\[(\d+)\]")


def split_answer(text: str) -> tuple[str, str]:
    """(final answer, reasoning): the value of the last ANSWER: line, and the reply without that line.

    With no ANSWER: line the final answer is "" and the reasoning is the whole reply.
    """
    final = final_answer(text) if text else ""
    lines = text.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        if _ANSWER_LINE.match(lines[i]):
            same_line = lines[i].split(":", 1)[1].strip().strip("*").strip()
            rest = lines[:i] + lines[i + 1:] if same_line else lines[:i] + lines[i + 2:]
            return final, "\n".join(rest).strip()
    return final, text.strip()


def annotate_path(path: list[dict[str, Any]], citations: list[dict[str, Any]], answer: str) -> list[dict[str, Any]]:
    """Per path edge: its trial, the section that states it, and the cited [n] that quote that trial section.

    An edge from a Trial belongs to that trial; an edge from another node (OutcomeMeasure -> designation,
    Intervention -> type) belongs to the trial whose edge reached that node earlier in the path. An edge is
    cited when the answer text cites [n] for the same trial and a section that starts with the edge's section
    ("Outcome Measures (posted results)" matches "Outcome Measures").
    """
    cited = {int(n) for n in _CITE.findall(answer)}
    reached: dict[str, str] = {}
    meta = []
    for e in path:
        if e["src_type"] == "Trial":
            trial = e["src_label"]
            reached.setdefault(e["dst_id"], trial)
        else:
            trial = reached.get(e["src_id"]) or _nct_of(e["src_id"]) or ""
            if trial:
                reached.setdefault(e["dst_id"], trial)
        section = SECTION_BY_REL.get(e["rel_type"], "")
        by = sorted(
            c["n"] for c in citations
            if c["n"] in cited and c["nct_id"] == trial and section and c["section"].startswith(section)
        )
        meta.append({"trial": trial, "section": section, "cited_by": by})
    return meta


async def _graph_rag_answer(
    question: str, *, as_of: datetime | None = None, options: list[str] | None = None
) -> GraphAnswer:
    from trialgraph.graph_rag import answer

    return await answer(question, as_of=as_of, options=options)


OptionsLookup = Callable[[str], "list[str] | None"]


def _normalize_question(text: str) -> str:
    return " ".join(text.split()).lower()


class BenchmarkOptions:
    """Answer options for questions that are tier_a benchmark questions, keyed by normalized text.

    `make eval` passes each question's `possible_answers` (the closed answer vocabulary) to every system; the
    API does the same for a question it recognizes. Reading the dataset can mean a download, so it runs once in
    a background thread started with the app. `get` never waits for it: until the table is ready it reports
    `loading` and the question is answered without options. If the dataset cannot be read, it reports
    `unavailable`.
    """

    def __init__(self, load: Callable[[], dict[str, dict[str, Any]]]) -> None:
        self._load = load
        # normalized question -> {"id", "gold", "options"}
        self._table: dict[str, dict[str, Any]] | None = None
        self._lookup: OptionsLookup | None = None
        self._failed = False
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.ready = threading.Event()

    @classmethod
    def from_settings(cls, settings: Settings) -> BenchmarkOptions:
        def load() -> dict[str, dict[str, Any]]:
            from trialgraph.data_loader import load_qa

            return {_normalize_question(i.question): {"id": getattr(i, "id", None), "gold": getattr(i, "answer", None),
                                                      "options": i.possible_answers}
                    for i in load_qa("tier_a", settings)}

        return cls(load)

    @classmethod
    def from_items(cls, items: list[dict[str, Any]]) -> BenchmarkOptions:
        """A ready table from {"question", "id", "gold", "options"} dicts (tests)."""
        inst = cls(dict)
        inst._table = {_normalize_question(i["question"]): {k: i.get(k) for k in ("id", "gold", "options")}
                       for i in items}
        inst.ready.set()
        return inst

    @classmethod
    def from_lookup(cls, lookup: OptionsLookup) -> BenchmarkOptions:
        """Wrap a plain lookup function (tests); it is ready at once."""
        inst = cls(dict)
        inst._table, inst._lookup = {}, lookup
        inst.ready.set()
        return inst

    def start(self) -> None:
        with self._lock:
            if self._thread is None and not self.ready.is_set():
                self._thread = threading.Thread(target=self._run, name="tier_a-options", daemon=True)
                self._thread.start()

    def _run(self) -> None:
        try:
            table = self._load()
        except Exception as exc:  # noqa: BLE001 - any failure means "answer without options"
            log.warning("tier_a answer options unavailable: %s", exc)
            self._failed, table = True, {}
        # A loader may return bare options per question (older callers); wrap them.
        self._table = {q: v if isinstance(v, dict) else {"id": None, "gold": None, "options": v}
                       for q, v in table.items()}
        self.ready.set()

    def get(self, question: str) -> tuple[list[str] | None, str]:
        """(options, status); status is `ready`, `loading` or `unavailable`. Never blocks."""
        if not self.ready.is_set():
            self.start()
            return None, "loading"
        if self._failed:
            return None, "unavailable"
        if self._lookup is not None:
            return self._lookup(question), "ready"
        entry = (self._table or {}).get(_normalize_question(question))
        return (entry["options"] if entry else None), "ready"

    def item(self, question: str) -> tuple[dict[str, Any] | None, str]:
        """({"id", "gold", "options"} or None, status) for a tier_a question matched by normalized text."""
        options, status = self.get(question)
        if status != "ready":
            return None, status
        if self._lookup is not None:
            return ({"id": None, "gold": None, "options": options} if options else None), status
        return (self._table or {}).get(_normalize_question(question)), status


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
            from trialgraph.vector_rag import VectorIndex, corpus_documents, fastembed_embedder

            results = settings.reports_dir / "eval_results.json"
            if not results.is_file():
                raise RuntimeError(f"{results} is missing; run make eval to fix the Baseline B token target")
            target = json.loads(results.read_text())["meta"]["hybrid_target_tokens"]
            embed_docs, embed_query = fastembed_embedder()
            return VectorIndex.from_documents(corpus_documents(settings), embed_docs, embed_query), int(target)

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
        final, _ = split_answer(run.answer)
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
        if self.max_spend_usd > 0 and self.spent_usd >= self.max_spend_usd:
            raise HTTPException(429, f"spend cap reached: ${self.spent_usd:.4f} of ${self.max_spend_usd:.2f} "
                                     "(TRIALGRAPH_MAX_SPEND_USD); restart the server to reset")
        if self.rate_per_min > 0:
            now = self._clock()
            while self._hits and now - self._hits[0] >= 60:
                self._hits.popleft()
            if len(self._hits) >= self.rate_per_min:
                raise HTTPException(429, f"rate limit: {self.rate_per_min} requests per minute "
                                         "(TRIALGRAPH_RATE_LIMIT_PER_MIN)")
            self._hits.append(now)

    def add(self, *costs: float | None) -> None:
        self.spent_usd += sum(c for c in costs if c is not None and not math.isnan(c))


class QueryIn(BaseModel):
    question: str
    as_of: str | None = None
    options: list[str] | None = None


class CompareIn(BaseModel):
    question: str
    as_of: str | None = None


class CertifyIn(BaseModel):
    relation_id: str | None = None
    src_id: str | None = None
    rel_type: str | None = None
    dst_id: str | None = None
    by: str = "medical.monitor"


def create_app(
    *,
    settings: Settings | None = None,
    graphs: Any | None = None,
    answer_fn: AnswerFn | None = None,
    review_namespace: str | None = None,
    options_lookup: OptionsLookup | BenchmarkOptions | None = None,
    hybrid: HybridBaseline | None = None,
    guard: RequestGuard | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    review_ns = review_namespace or os.environ.get("TRIALGRAPH_REVIEW_NAMESPACE", REVIEW_NAMESPACE_DEFAULT)
    graphs = graphs or Graphs(settings, review_ns)
    if answer_fn is None:
        answer_fn, backend = _graph_rag_answer, "graph_rag"
    else:
        backend = getattr(answer_fn, "backend", "injected")
    if isinstance(options_lookup, BenchmarkOptions):
        bench_options = options_lookup
    elif options_lookup is not None:
        bench_options = BenchmarkOptions.from_lookup(options_lookup)
    else:
        bench_options = BenchmarkOptions.from_settings(settings)
    hybrid = hybrid or HybridBaseline.from_settings(settings)
    guard = guard or RequestGuard.from_env()
    history = _history_index(settings.data_dir)
    charts_dir = settings.reports_dir / "charts"

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        bench_options.start()  # read the tier_a answer options in the background
        if os.environ.get("TRIALGRAPH_COMPARE_WARMUP", "1") != "0":
            hybrid.start()  # build the Baseline B index in the background; with 0, the first /compare starts it
        yield

    app = FastAPI(title="TrialGraph", version="0.1.0", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        graph_ok, detail = True, None
        try:
            await graphs.eval.entities.list(type="Trial", limit=1)
        except (SelfGraphError, OSError) as exc:  # report, do not crash the health check
            graph_ok, detail = False, str(exc)
        return {
            "status": "ok" if graph_ok else "degraded",
            "hydradb": graph_ok,
            "hydradb_error": detail,
            "namespace": settings.namespace,
            "review_namespace": review_ns,
            "answer_backend": backend,
            "llm_key_present": bool(settings.llm_api_key),
            "compare_index": hybrid.status,
            "compare_index_error": hybrid.error,
            "spend_usd": round(guard.spent_usd, 6),
            "spend_cap_usd": guard.max_spend_usd,
            "rate_limit_per_min": guard.rate_per_min,
        }

    @app.get("/trials")
    async def trials() -> list[dict[str, Any]]:
        items = (await graphs.eval.entities.list(type="Trial", limit=100)).items
        out = []
        for t in sorted(items, key=lambda e: e.name):
            props = t.properties or {}
            dates = history.get(t.name, [])
            out.append({
                "id": t.id,
                "nct_id": t.name,
                "title": props.get("brief_title") or (t.aliases[0] if t.aliases else t.name),
                "status": props.get("overall_status"),
                "has_history": bool(dates),
                "versions": len(dates),
                "version_dates": dates,
            })
        return out

    @app.post("/query")
    async def query(body: QueryIn) -> dict[str, Any]:
        if not body.question.strip():
            raise HTTPException(422, "question is empty")
        if body.options:
            options, options_source, options_status = body.options, "request", "request"
        else:
            options, options_status = bench_options.get(body.question)
            options_source = "benchmark:tier_a" if options else None
        as_of = _parse_as_of(body.as_of)
        guard.check()
        result = await answer_fn(body.question, as_of=as_of, options=options)
        guard.add(result.cost_usd)
        return _graph_payload(result, options, options_source, options_status)

    def _graph_payload(result: GraphAnswer, options, options_source, options_status) -> dict[str, Any]:
        body_out = result.model_dump()
        final, reasoning = split_answer(result.answer)
        return {
            **body_out,
            "final_answer": final,
            "reasoning": reasoning,
            "path_meta": annotate_path(body_out["path"], body_out["citations"], result.answer),
            "options": options,
            "options_source": options_source,
            "options_status": options_status,
            "backend": backend,
        }

    @app.post("/compare")
    async def compare(body: CompareIn) -> dict[str, Any]:
        """TrialGraph and Baseline B on one question, run concurrently with the benchmark's options rule.

        A tier_a question (matched by normalized text) gets its id, gold answer and answer options; any other
        question gets nulls and no options. `as_of` applies to TrialGraph only: Baseline B indexes the current
        documents, as in `make eval`.
        """
        if not body.question.strip():
            raise HTTPException(422, "question is empty")
        if hybrid.status != "ready":
            hybrid.start()
            detail = (f"Baseline B index failed: {hybrid.error}" if hybrid.status == "failed"
                      else "Baseline B index is still building (about 15 s after startup); retry shortly")
            raise HTTPException(503, detail)
        as_of = _parse_as_of(body.as_of)
        item, options_status = bench_options.item(body.question)
        options = item["options"] if item else None
        options_source = "benchmark:tier_a" if options else None
        guard.check()
        graph_res, hyb = await asyncio.gather(
            answer_fn(body.question, as_of=as_of, options=options),
            hybrid.answer(body.question, options),
            return_exceptions=True,
        )
        guard.add(*(r.cost_usd if isinstance(r, GraphAnswer) else r.get("cost_usd") if isinstance(r, dict)
                    else None for r in (graph_res, hyb)))
        for r in (graph_res, hyb):
            if isinstance(r, BaseException):
                raise r
        return {
            "question_id": item["id"] if item else None,
            "gold": item["gold"] if item else None,
            "options": options,
            "options_source": options_source,
            "options_status": options_status,
            "graph": _graph_payload(graph_res, options, options_source, options_status),
            "hybrid": hyb,
            "graph_trials_covered": graph_res.trials_in_context,
            "corpus_trials": len({c.nct_id for c in hybrid.index.chunks}),
        }

    @app.get("/path")
    async def path(
        src: str,
        dst: str,
        max_depth: int = Query(4, ge=1, le=6),
        as_of: str | None = None,
    ) -> dict[str, Any]:
        res = await graphs.eval.find_path(src, dst, max_depth=max_depth, as_of=_parse_as_of(as_of))
        if not res.found:
            return {"found": False, "edges": []}
        edges = []
        prev = res.start
        for step in res.steps:
            ents = {prev.id: prev, step.entity.id: step.entity}
            edges.append(_edge(step.relation, ents))
            prev = step.entity
        return {"found": True, "edges": edges}

    async def _snapshot(trial_id: str, at: datetime) -> list[dict[str, Any]]:
        res = await graphs.eval.neighbors(trial_id, depth=1, direction="out", limit=1000, as_of=at)
        names = {n.entity.id: n.entity for n in res.neighbors}
        rows = []
        for rel in res.relations:
            if rel.from_entity != trial_id:
                continue
            dst = names.get(rel.to_entity)
            rows.append({
                "relation_id": rel.id,
                "rel_type": rel.type,
                "section": SECTION_BY_REL.get(rel.type, ""),
                "dst_id": rel.to_entity,
                "dst_type": getattr(dst, "type", ""),
                "kind": KIND_LABELS.get(_id_kind(rel.to_entity), ""),
                "text": getattr(dst, "name", rel.to_entity),
                "event_time": rel.event_time.isoformat() if rel.event_time else None,
            })
        return rows

    @app.get("/trials/{nct_id}/snapshot")
    async def snapshot(nct_id: str, as_of: str | None = None) -> dict[str, Any]:
        """The trial's own relations (clauses, outcomes, design) as they stood on `as_of`."""
        at = _parse_as_of(as_of) or datetime.now(UTC)
        rows = await _snapshot(f"trial:{nct_id.lower()}", at)
        return {"nct_id": nct_id.upper(), "as_of": at.isoformat(), "relations": rows}

    @app.get("/diff")
    async def diff(nct_id: str, since: str, until: str) -> dict[str, Any]:
        """Dated redline from two `as_of` reads (graph.diff reads by write time, not effective date)."""
        a, b = _parse_as_of(since), _parse_as_of(until)
        if a is None or b is None:
            raise HTTPException(422, "since and until are required")
        if a >= b:
            raise HTTPException(422, "since must be before until")
        trial_id = f"trial:{nct_id.lower()}"
        before, after = await _snapshot(trial_id, a), await _snapshot(trial_id, b)
        return {
            "nct_id": nct_id.upper(),
            "since": a.isoformat(),
            "until": b.isoformat(),
            "counts": {"before": len(before), "after": len(after)},
            **redline(before, after),
        }

    async def _resolve_relation_id(body: CertifyIn) -> str:
        if body.relation_id:
            return body.relation_id
        if not (body.src_id and body.rel_type and body.dst_id):
            raise HTTPException(422, "give relation_id, or src_id + rel_type + dst_id")
        page = await graphs.eval.relations.list(
            from_entity=body.src_id, type=body.rel_type, to_entity=body.dst_id, limit=5
        )
        if not page.items:
            raise HTTPException(404, "no current relation matches that edge")
        return page.items[0].id

    async def _ensure_entity(entity) -> None:
        if await _get_or_none(graphs.review.entities, entity.id) is not None:
            return
        await graphs.review.entities.create(
            entity.name,
            entity.type,
            id=entity.id,
            aliases=list(entity.aliases or []),
            properties=dict(entity.properties or {}),
        )

    @app.post("/certify")
    async def certify(body: CertifyIn) -> dict[str, Any]:
        rid = await _resolve_relation_id(body)
        rel = await _get_or_none(graphs.eval.relations, rid)
        if rel is None:
            raise HTTPException(404, f"relation {rid} not found in {settings.namespace}")
        if await _get_or_none(graphs.review.relations, rid) is None:
            for eid in (rel.from_entity, rel.to_entity):
                await _ensure_entity(await graphs.eval.entities.get(eid))
            evidence = (await graphs.eval.relations.evidence(rid, limit=50)).items
            seen: set[str] = set()
            ev_in = []
            for e in evidence:
                if e.quote and e.quote not in seen:
                    seen.add(e.quote)
                    ev_in.append({"source_id": e.source_id, "quote": e.quote})
            await graphs.review.relations.create(
                rel.from_entity,
                rel.type,
                rel.to_entity,
                id=rid,
                properties={"copied_from_namespace": settings.namespace},
                event_time=rel.event_time,
                evidence=ev_in,
            )
        signed = await graphs.review.relations.certify(rid, by=body.by)
        return {
            "relation_id": rid,
            "certified": True,
            "certified_by": signed.certified_by,
            "certified_at": signed.certified_at.isoformat() if signed.certified_at else None,
            "namespace": review_ns,
        }

    @app.get("/certifications")
    async def certifications(ids: str = "", edges: str = "") -> dict[str, Any]:
        """Sign-off status by relation id (`ids=a,b`) or by edge (`edges=src|REL|dst,...`).

        Edge keys map to the current relation id in the benchmark namespace; results are keyed by what was asked.
        """
        wanted: dict[str, str] = {rid: rid for rid in ids.split(",") if rid}
        for key in [k for k in edges.split(",") if k]:
            parts = key.split("|")
            if len(parts) != 3:
                raise HTTPException(422, f"edge key must be src|REL|dst, got {key!r}")
            page = await graphs.eval.relations.list(
                from_entity=parts[0], type=parts[1], to_entity=parts[2], limit=1
            )
            if page.items:
                wanted[key] = page.items[0].id
        out: dict[str, Any] = {}
        for key, rid in wanted.items():
            rel = await _get_or_none(graphs.review.relations, rid)
            if rel is not None and rel.certified_at:
                out[key] = {
                    "relation_id": rid,
                    "certified_by": rel.certified_by,
                    "certified_at": rel.certified_at.isoformat(),
                }
        return {"namespace": review_ns, "certified": out}

    @app.get("/reports/eval_summary.md", response_class=PlainTextResponse)
    async def eval_summary() -> str:
        path = settings.reports_dir / "eval_summary.md"
        if not path.is_file():
            raise HTTPException(404, "reports/eval_summary.md does not exist yet; run make eval")
        return path.read_text()

    @app.get("/reports/charts")
    async def list_charts() -> list[str]:
        if not charts_dir.is_dir():
            return []
        return sorted(p.name for p in charts_dir.iterdir() if p.suffix.lower() in {".png", ".svg"})

    @app.get("/reports/charts/{name}")
    async def chart(name: str) -> FileResponse:
        path = (charts_dir / name).resolve()
        if path.parent != charts_dir.resolve() or not path.is_file():
            raise HTTPException(404, "chart not found")
        return FileResponse(path)

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")

    return app


def app_factory() -> FastAPI:
    return create_app()
