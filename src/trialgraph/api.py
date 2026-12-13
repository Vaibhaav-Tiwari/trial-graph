"""FastAPI backend for the TrialGraph web app.

Reads go to the benchmark namespace (`trialgraph_eval`), which this module never writes. Certification
writes go to a separate review namespace: the certified relation is copied there under the same relation id,
with its endpoints and evidence quotes, and `relations.certify` runs on the copy. The benchmark graph stays
byte-for-byte what `make ingest` wrote, and the review namespace holds only what a Medical Monitor signed.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import time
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
from trialgraph.models import Citation, GraphAnswer, PathEdge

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


def make_stub_answer(graphs: Graphs) -> AnswerFn:
    """Stand-in for graph_rag.answer until it lands: no LLM, only graph reads.

    It finds the trials whose title or NCT ID appears in the question and returns their eligibility age
    bounds and intervention types, each with its verbatim evidence quote as a citation. Questions that name
    no trial abstain.
    """

    async def answer(question: str, *, as_of: datetime | None = None) -> GraphAnswer:
        start = time.perf_counter()
        graph = graphs.eval
        trials = (await graph.entities.list(type="Trial", limit=100)).items
        q = question.lower()
        named = [
            t for t in trials
            if t.name.lower() in q or any(a.lower() in q for a in t.aliases if len(a) > 12)
        ]
        if not named:
            return GraphAnswer(
                answer="",
                abstained=True,
                abstain_reason="Stub answerer (graph_rag.py not merged): the question names no tier_a trial.",
                latency_ms=(time.perf_counter() - start) * 1000,
            )
        citations: list[Citation] = []
        path: list[PathEdge] = []
        lines = []
        wanted = {"HAS_MIN_AGE", "HAS_MAX_AGE", "USES_INTERVENTION", "HAS_INTERVENTION_TYPE"}
        for trial in named:
            res = await graph.neighbors(trial.id, depth=2, direction="out", limit=1000, as_of=as_of)
            ents = {n.entity.id: n.entity for n in res.neighbors}
            ents[trial.id] = trial
            facts = []
            for rel in res.relations:
                if rel.type not in wanted:
                    continue
                edge = _edge(rel, ents)
                path.append(PathEdge(**{k: edge[k] for k in PathEdge.model_fields}))
                ev = (await graph.relations.evidence(rel.id, limit=1)).items
                quote = ev[0].quote if ev and ev[0].quote else f"{edge['rel_type']} {edge['dst_label']}"
                n = len(citations) + 1
                citations.append(Citation(n=n, nct_id=trial.name, section=SECTION_BY_REL[rel.type], text=quote))
                facts.append(f"{edge['rel_type'].replace('_', ' ').lower()} {edge['dst_label']} [{n}]")
            lines.append(f"{trial.name}: " + ("; ".join(facts) if facts else "no age or intervention facts"))
        return GraphAnswer(
            answer="Graph facts only, no LLM synthesis (graph_rag.py not merged).\n" + "\n".join(lines),
            abstained=False,
            citations=citations,
            path=path,
            latency_ms=(time.perf_counter() - start) * 1000,
        )

    return answer


def _default_answer_fn(graphs: Graphs) -> tuple[AnswerFn, str]:
    try:
        from trialgraph.graph_rag import answer  # type: ignore[attr-defined]
    except ImportError:
        return make_stub_answer(graphs), "stub"
    return answer, "graph_rag"


class QueryIn(BaseModel):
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
) -> FastAPI:
    settings = settings or Settings.from_env()
    review_ns = review_namespace or os.environ.get("TRIALGRAPH_REVIEW_NAMESPACE", REVIEW_NAMESPACE_DEFAULT)
    graphs = graphs or Graphs(settings, review_ns)
    if answer_fn is None:
        answer_fn, backend = _default_answer_fn(graphs)
    else:
        backend = getattr(answer_fn, "backend", "injected")
    history = _history_index(settings.data_dir)
    charts_dir = settings.reports_dir / "charts"

    app = FastAPI(title="TrialGraph", version="0.1.0")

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
        result = await answer_fn(body.question, as_of=_parse_as_of(body.as_of))
        return {**result.model_dump(), "backend": backend}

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
