"""TrialGraph retrieval and answering over HydraDB through SelfGraph (plan section 6.3).

Four stages:

1. ``check_answerable(question, depth=3)``: no LLM call. ``not_answerable``, or hub-only matches with
   no connected terms, returns an abstention without calling the LLM.
2. ``retrieve(question, strategy="ppr", skip_hubs=True, numbered=True)``: numbered protocol passages.
3. Typed-edge traversal: ``neighbors(trial, depth=2, direction="out")`` for every trial gives a fact table
   (intervention types, outcome designations, age groups, start date, ...) for the attributes the question
   names. Each row cites the verbatim evidence quote stored on its relation. Outcome designations come only
   from ``OutcomeMeasure`` entities with ``properties.source == "results"``, the posted-results measures the
   benchmark's SQL reads (docs/dataset_audit.md: 11/11 vs 0/11).
4. Generation at temperature 0 with the shared prompt in ``trialgraph.llm``; the LLM cites ``[n]``.

The PPR passages alone do not cover set questions: on "intervention types in both Other Pre Specified
and Primary trials" PPR seeds on NCT06127823's registered outcomes, which the benchmark does not count.
The fact table is what lets the LLM compare all trials at once.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from trialgraph.config import Settings
from trialgraph.ingest import _date
from trialgraph.llm import (
    LLM,
    answer_from_context,
    cited_numbers,
    count_tokens,
    final_answer,
    is_abstention,
    stream_from_context,
)
from trialgraph.models import Citation, GraphAnswer, PathEdge

# Passage budget for stage 2. The fact table is added on top of this.
PPR_BUDGET_TOKENS = 800
PPR_MAX_ITEMS = 8

_SECTION_RE = re.compile(r"^\[section: (?P<doc>[^\]>]*?)(?: > (?P<sec>[^\]]*))?\]\s*\n?", re.MULTILINE)
_NCT_RE = re.compile(r"NCT\d{8}")

# Document section that holds each relation type's evidence line (see ingest.build_document).
REL_SECTION = {
    "SPONSORED_BY": "Sponsor", "TARGETS_CONDITION": "Conditions", "USES_INTERVENTION": "Interventions",
    "HAS_INTERVENTION_TYPE": "Interventions", "HAS_OUTCOME": "Outcomes", "HAS_DESIGNATION": "Outcomes",
    "REQUIRES_CRITERION": "Eligibility", "HAS_MIN_AGE": "Eligibility", "HAS_MAX_AGE": "Eligibility",
    "HAS_PHASE": "Design", "HAS_STUDY_DESIGN": "Design",
}

# Attribute -> words in a question that ask for it, plus SelfGraph types whose match also selects it.
ATTRIBUTES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "interventions": (("intervention", "drug", "biologic", "device", "behavioral", "supplement", "treatment"),
                      ("Intervention", "InterventionType")),
    "designations": (("outcome", "designation", "priority", "endpoint", "primary", "secondary", "pre specified"),
                     ("OutcomeMeasure", "OutcomeDesignation")),
    "ages": (("eligib", "adult", "child", "older", "age", "pediatric", "elderly"), ()),
    "start": (("start", "date", "earliest", "latest", "since", "before", "after", "between", "year"), ()),
    "phase": (("phase",), ("Phase",)),
    "sponsor": (("sponsor",), ("Sponsor",)),
    "conditions": (("condition", "disease", "indication"), ("Condition",)),
}


def select_attributes(question: str, matched_types: set[str] | None = None) -> list[str]:
    """Attributes the fact table should hold for this question. Keyword and type matches, no LLM."""
    q = question.lower()
    matched_types = matched_types or set()
    out = [a for a, (words, types) in ATTRIBUTES.items()
           if any(w in q for w in words) or matched_types.intersection(types)]
    return out or ["interventions", "designations"]


@dataclass
class _Item:
    """One numbered context item: a citation plus the graph edges behind it."""

    citation: Citation
    edges: list[PathEdge] = field(default_factory=list)


@dataclass
class GraphRun:
    """GraphAnswer plus the internals the eval harness grades (full context, raw reply)."""

    answer: GraphAnswer
    context: str = ""
    items: dict[int, Citation] = field(default_factory=dict)
    raw_reply: str = ""
    verdict: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    fact_table_tokens: int = 0  # tokens of the per-trial fact table alone (stage 3)
    fact_table_trials: int = 0


def _edge(rel, ents: dict[str, Any]) -> PathEdge:
    src, dst = ents.get(rel.from_entity), ents.get(rel.to_entity)
    return PathEdge(
        src_id=rel.from_entity, src_type=src.type if src else "", src_label=src.name if src else rel.from_entity,
        rel_type=rel.type,
        dst_id=rel.to_entity, dst_type=dst.type if dst else "", dst_label=dst.name if dst else rel.to_entity,
    )


def split_passage(text: str) -> tuple[str, str, str]:
    """(nct_id, section, body) from a SelfGraph passage that starts with ``[section: doc > section]``."""
    m = _SECTION_RE.match(text)
    if not m:
        nct = _NCT_RE.search(text)
        return (nct.group(0) if nct else "", "", text.strip())
    doc, sec = m.group("doc"), m.group("sec") or ""
    nct = _NCT_RE.search(doc)
    return (nct.group(0) if nct else "", sec.strip(), text[m.end():].strip())


def real_nct(trial_id: str) -> str:
    """The trial's NCT id for display and counting. The v2 graph also holds per-trial source entities such as
    ``criteria:NCT02683993``; they count as their trial and their internal id is never shown."""
    m = _NCT_RE.search(trial_id or "")
    return m.group(0) if m else (trial_id or "")


log = logging.getLogger(__name__)
FACTS_ATTEMPTS = 3
FACTS_RETRY_AFTER_S = 60.0
ROUTING_UNAVAILABLE = ("Counting from the graph is unavailable right now, so this answer comes from the normal "
                       "retrieval path, which can miscount questions about how often something occurs.")


class RoutingUnavailable(Exception):
    """The aggregate template facts could not be loaded."""


def facts_to_json(facts) -> dict:
    return {"interventions": {t: sorted(v) for t, v in facts.interventions.items()},
            "designations": {t: dict(c) for t, c in facts.designations.items()},
            "started": facts.started, "titles": facts.titles}


def _write_facts(path: Path, facts) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(facts_to_json(facts)))
    tmp.replace(path)


def facts_from_json(data: dict):
    from collections import Counter

    from trialgraph.benchmark_aggregate import Facts

    f = Facts()
    f.interventions = {t: set(v) for t, v in data["interventions"].items()}
    f.designations = {t: Counter(c) for t, c in data["designations"].items()}
    f.started, f.titles = dict(data["started"]), {t: list(v) for t, v in data["titles"].items()}
    return f


class TrialGraphQA:
    def __init__(self, graph, llm: LLM | None, *, ppr_budget: int = PPR_BUDGET_TOKENS,
                 aggregate_routing: bool = False) -> None:
        self.graph = graph
        self.llm = llm
        self.ppr_budget = ppr_budget
        # W3.4: aggregate-intent questions answered from fixed Cypher templates (benchmark_aggregate). Off by
        # default; it needs the trialgraph_eval_v2 structure.
        self.aggregate_routing = aggregate_routing
        self._aggregate_facts = None
        self._facts_lock = asyncio.Lock()
        self._facts_failed_at = float("-inf")
        self._refresh_task: asyncio.Future | None = None
        self.facts_cache_dir: Path | None = None  # set by the served instance: <data>/cache/aggregate_facts
        self._trial_ids: list[str] | None = None
        self._start_lines: dict[str, asyncio.Future] = {}
        self.cache = None  # graph_cache.VersionedCache when the read cache is installed

    def forget_corpus(self) -> None:
        """Drop per-corpus values cached on this object (the graph changed)."""
        self._trial_ids = None
        self._start_lines.clear()
        self._aggregate_facts = None

    async def trial_ids(self) -> list[str]:
        if self._trial_ids is None:
            ids, cursor = [], None
            while True:
                page = await self.graph.entities.list(type="Trial", limit=1000, cursor=cursor)
                ids.extend(e.id for e in page.items)
                cursor = page.next_cursor
                if not cursor:
                    break
            self._trial_ids = sorted(ids)
        return self._trial_ids

    # Stage 1
    async def gate(self, question: str, as_of: datetime | None) -> tuple[str | None, Any]:
        """Return (abstain_reason or None, report).

        Only ``not_answerable`` abstains. ``hub_only`` lists term pairs that connect only through hub nodes;
        a two-trial comparison is such a pair (both trials link to ``InterventionType: Drug``), so treating it
        as unanswerable would drop valid questions.
        """
        rep = await self.graph.check_answerable(question, depth=3, as_of=as_of)
        if rep.verdict == "not_answerable":
            missing = ", ".join(rep.missing) or "the question's terms"
            return f"No graph entity or type matches: {missing}.", rep
        return None, rep

    # Stage 2
    async def passages(self, question: str, as_of: datetime | None) -> list[tuple[str, str, str]]:
        """(nct_id, section, verbatim text) for PPR evidence, within ``ppr_budget`` tokens.

        SelfGraph numbers two kinds of evidence: ``passage`` (a markdown chunk) and ``relation`` (an edge).
        A relation item is cited by the protocol line stored as its evidence quote.
        """
        res = await self.graph.retrieve(
            question, strategy="ppr", skip_hubs=True, numbered=True, as_of=as_of, budget_tokens=self.ppr_budget
        )
        out, used = [], 0
        for ev in res.evidence:
            if len(out) >= PPR_MAX_ITEMS:
                break
            if ev.kind == "passage":
                nct, sec, body = split_passage(ev.text)
            elif ev.kind == "relation":
                rel_type = re.search(r"-\[(\w+)\]->", ev.text)
                body, nct = await self._evidence(ev.id)
                sec = REL_SECTION.get(rel_type.group(1), rel_type.group(1)) if rel_type else ""
            else:
                continue
            cost = count_tokens(body)
            if not body or used + cost > self.ppr_budget:
                continue
            used += cost
            out.append((nct, sec, body))
        return out

    async def start_date_lines(self, as_of: datetime | None) -> dict[str, set[str]]:
        """NCT id -> the verbatim ``Start date:`` lines of its stored Status passages (one search, cached).

        The Trial entity stores the date padded to YYYY-MM-DD; the protocol line keeps CT.gov's form
        (``2013-01``), so a citation must quote the passage, not the property.
        """
        key = as_of.isoformat() if as_of else ""
        # Single flight: the 13 trial_facts calls of one question ask at once, and one search serves them all.
        if key not in self._start_lines:
            self._start_lines[key] = asyncio.ensure_future(self._search_start_lines(as_of))
        fut = self._start_lines[key]
        try:
            return await asyncio.shield(fut)
        except Exception:
            if self._start_lines.get(key) is fut:
                del self._start_lines[key]  # let the next caller retry
            raise

    async def _search_start_lines(self, as_of: datetime | None) -> dict[str, set[str]]:
        res = await self.graph.search("Start date", kinds=["passage"], k=1000, as_of=as_of)
        lines: dict[str, set[str]] = {}
        for hit in res.hits:
            if hit.passage is None:
                continue
            nct = hit.passage.source_id.removeprefix("ctgov:")
            for m in re.finditer(r"^- (Start date: .+)$", hit.passage.text, flags=re.MULTILINE):
                lines.setdefault(nct, set()).add(m.group(1).strip())
        return lines

    async def _evidence(self, rel_id: str) -> tuple[str, str]:
        """(quote, nct_id) of a relation's first stored evidence; the NCT id comes from ``ctgov:<NCT>``."""
        page = await self.graph.relations.evidence(rel_id, limit=1)
        if not page.items:
            return "", ""
        ev = page.items[0]
        return ev.quote, (ev.source_id or "").removeprefix("ctgov:")

    async def _quote_from(self, rel_id: str, nct: str) -> str:
        """The relation's evidence quote from this trial's source, or "" when no evidence comes from it.

        Intervention entities are shared by name (``intervention:placebo``), so an Intervention ->
        InterventionType edge can exist because of another trial. Only edges this trial states count.
        """
        page = await self.graph.relations.evidence(rel_id, limit=200)
        return next((e.quote for e in page.items if (e.source_id or "") == f"ctgov:{nct}"), "")

    async def _quote(self, rel_id: str) -> str:
        return (await self._evidence(rel_id))[0]

    # Stage 3
    async def trial_facts(self, trial_id: str, attrs: list[str], as_of: datetime | None) -> tuple[str, list]:
        """Fact-table lines for one trial and the items they cite. Empty when the trial has no edges at as_of."""
        nb = await self.graph.neighbors(trial_id, depth=2, direction="out", limit=1000, as_of=as_of)
        if not nb.relations:
            return "", []
        ents = {n.entity.id: n.entity for n in nb.neighbors}
        if nb.start is not None:
            ents[nb.start.id] = nb.start
        trial = ents.get(trial_id)
        props = trial.properties if trial else {}
        nct = props.get("nct_id") or trial_id.split(":", 1)[1].upper()
        by_src: dict[str, list] = {}
        for r in nb.relations:
            by_src.setdefault(r.from_entity, []).append(r)
        out_rels = by_src.get(trial_id, [])

        rows: list[tuple[str, str, list[str], list[PathEdge]]] = []  # (label, section, quotes, edges)
        title = props.get("official_title") or (trial.name if trial else nct)
        rows.append(("official title: " + title, "Identification", [f"Official title: {title}"], []))

        if "start" in attrs:
            start = props.get("start_date")
            stored = sorted((await self.start_date_lines(as_of)).get(nct, set()))
            quote = [x for x in stored if _date(x.removeprefix("Start date: ")) == start][:1]
            rows.append((f"start date: {start or 'not stated'}", "Status", quote, []))
        if "interventions" in attrs:
            types, quotes, edges = [], [], []
            for r in (r for r in out_rels if r.type == "USES_INTERVENTION"):
                for t in (t for t in by_src.get(r.to_entity, []) if t.type == "HAS_INTERVENTION_TYPE"):
                    quote = await self._quote_from(t.id, nct)
                    if not quote:
                        continue
                    tname = ents[t.to_entity].name if t.to_entity in ents else t.to_entity
                    types.append(f"{tname} ({ents[r.to_entity].name if r.to_entity in ents else r.to_entity})")
                    quotes.append(quote)
                    edges += [_edge(r, ents), _edge(t, ents)]
            rows.append(("intervention types: " + ("; ".join(types) or "none listed"), "Interventions", quotes, edges))
        if "designations" in attrs:
            seen: dict[str, tuple[str, list[PathEdge]]] = {}
            for r in (r for r in out_rels if r.type == "HAS_OUTCOME"):
                om = ents.get(r.to_entity)
                if om is None or om.properties.get("source") != "results":
                    continue
                for d in (d for d in by_src.get(r.to_entity, []) if d.type == "HAS_DESIGNATION"):
                    dname = ents[d.to_entity].name if d.to_entity in ents else d.to_entity
                    if dname not in seen:
                        seen[dname] = (await self._quote(d.id), [_edge(r, ents), _edge(d, ents)])
            label = ", ".join(sorted(seen)) if seen else "none (no posted results)"
            rows.append(("outcome designations (posted results): " + label, "Outcome Measures (posted results)",
                         [q for q, _ in seen.values()], [e for _, es in seen.values() for e in es]))
        if "ages" in attrs:
            groups, quotes, edges = [], [], []
            for r in out_rels:
                tgt = ents.get(r.to_entity)
                if tgt is None:
                    continue
                if (r.type == "REQUIRES_CRITERION" and tgt.properties.get("kind") == "age_group") or \
                        r.type in ("HAS_MIN_AGE", "HAS_MAX_AGE"):
                    groups.append(tgt.name)
                    quotes.append(await self._quote(r.id))
                    edges.append(_edge(r, ents))
            rows.append(("eligible age groups: " + (", ".join(sorted(groups)) or "not stated"),
                         "Eligibility", quotes, edges))
        for attr, rel_type, section in (("phase", "HAS_PHASE", "Design"), ("sponsor", "SPONSORED_BY", "Sponsor"),
                                        ("conditions", "TARGETS_CONDITION", "Conditions")):
            if attr in attrs:
                rels = [r for r in out_rels if r.type == rel_type]
                names = [ents[r.to_entity].name for r in rels if r.to_entity in ents]
                rows.append((f"{attr}: " + (", ".join(names) or "not stated"), section,
                             [await self._quote(r.id) for r in rels], [_edge(r, ents) for r in rels]))

        items = []
        lines = [f"Trial {nct}:"]
        for label, section, quotes, edges in rows:
            quotes = [q for q in dict.fromkeys(quotes) if q]
            if quotes:
                items.append(_Item(Citation(n=0, nct_id=nct, section=section, text="\n".join(quotes)), edges))
                lines.append(f"  - {label} {{cite}}")
            else:
                lines.append(f"  - {label}")
        return "\n".join(lines), items

    async def build_context(self, question: str, as_of: datetime | None, matched_types: set[str],
                            passages_task: asyncio.Future | None = None):
        """Fact table plus PPR passages. ``passages_task``: PPR already started by ``run`` (it does not depend
        on the gate), otherwise it starts here."""
        attrs = select_attributes(question, matched_types)
        trial_ids = await self.trial_ids()
        facts, passages = await asyncio.gather(
            asyncio.gather(*(self.trial_facts(t, attrs, as_of) for t in trial_ids)),
            passages_task if passages_task is not None else self.passages(question, as_of),
        )
        numbered: dict[int, _Item] = {}
        blocks = ["Graph facts (one block per trial, from typed HydraDB edges):"]
        n = 0
        for text, items in facts:
            if not text:
                continue
            for item in items:
                n += 1
                item.citation.n = n
                numbered[n] = item
                text = text.replace("{cite}", f"[{n}]", 1)
            blocks.append(text)
        if passages:
            blocks.append("\nRetrieved protocol evidence (personalized PageRank):")
            for nct, sec, body in passages:
                n += 1
                numbered[n] = _Item(Citation(n=n, nct_id=nct, section=sec, text=body))
                blocks.append(f"[{n}] {nct} > {sec}\n{body}")
        return "\n".join(blocks), numbered, attrs

    async def _prepare(self, question: str, as_of: datetime | None, on_stage=None):
        """Gate, PPR and fact table. Returns (early GraphRun when the gate abstains, else None, context bits).

        ``on_stage(name, status)`` hears each stage start and finish: ``gate`` and ``passages`` start together
        (PPR does not depend on the gate); ``facts`` starts once the gate has matched the question's types.
        """
        emit = on_stage or (lambda name, status: None)
        start = time.perf_counter()
        if self.cache is not None:
            self.cache.schedule_check()
        emit("gate", "start")
        emit("passages", "start")
        passages_task = asyncio.ensure_future(self.passages(question, as_of))
        passages_task.add_done_callback(lambda t: None if t.cancelled() else emit("passages", "done"))
        try:
            reason, rep = await self.gate(question, as_of)
        except BaseException:
            passages_task.cancel()
            raise
        emit("gate", "done")
        verdict = rep.verdict
        if reason:
            passages_task.cancel()
            early = GraphRun(GraphAnswer(answer="", abstained=True, abstain_reason=reason,
                                         latency_ms=(time.perf_counter() - start) * 1000), verdict=verdict)
            return early, start, verdict, "", {}
        matched = {m for t in rep.terms if t.status == "type" for m in t.matches}
        emit("facts", "start")
        context, numbered, _ = await self.build_context(question, as_of, matched, passages_task)
        emit("facts", "done")
        return None, start, verdict, context, numbered

    def _finish(self, start: float, reply, verdict, context: str, numbered: dict) -> GraphRun:
        cited = [k for k in cited_numbers(reply.text) if k in numbered]
        abstained = is_abstention(reply.text)
        path: list[PathEdge] = []
        for k in cited:
            for e in numbered[k].edges:
                if e not in path:
                    path.append(e)
        ans = GraphAnswer(
            answer=reply.text.strip(),
            abstained=abstained,
            abstain_reason="The retrieved graph facts and passages do not contain the answer." if abstained else None,
            citations=[numbered[k].citation.model_copy(update={"nct_id": real_nct(numbered[k].citation.nct_id)})
                       for k in cited],
            path=path,
            retrieved_tokens=count_tokens(context),
            latency_ms=(time.perf_counter() - start) * 1000,
            cost_usd=reply.cost_usd,
            trials_in_context=sorted({real_nct(it.citation.nct_id) for it in numbered.values()} - {""}),
        )
        facts = context.split("\nRetrieved protocol evidence")[0]
        return GraphRun(ans, context=context, items={k: v.citation for k, v in numbered.items()},
                        fact_table_tokens=count_tokens(facts), fact_table_trials=facts.count("\nTrial NCT"),
                        raw_reply=reply.text, verdict=verdict,
                        input_tokens=reply.input_tokens, output_tokens=reply.output_tokens)

    async def _route(self, question: str):
        """The aggregate template result for the question, or None when no template fits. Raises
        RoutingUnavailable when the template facts cannot be loaded (the caller answers on the normal path and
        says so)."""
        from trialgraph.benchmark_aggregate import answer_aggregate

        return answer_aggregate(question, await self.aggregate_facts())

    async def aggregate_facts(self):
        """The W3.4 template facts: from memory, else from the disk cache keyed by namespace + graph fingerprint,
        else from the graph (retried with backoff). One template runs close to HydraDB's 30 s limit on a busy
        node, so a cold start must not depend on it succeeding live."""
        if self._aggregate_facts is not None:
            return self._aggregate_facts
        async with self._facts_lock:
            if self._aggregate_facts is not None:
                return self._aggregate_facts
            if time.monotonic() - self._facts_failed_at < FACTS_RETRY_AFTER_S:
                raise RoutingUnavailable("the counting tables failed to load recently")
            try:
                self._aggregate_facts = await self._load_facts_cached()
            except Exception as exc:  # any failure means "answer without routing, and say so"
                self._facts_failed_at = time.monotonic()
                log.warning("aggregate facts unavailable: %s", exc)
                raise RoutingUnavailable(str(exc)) from exc
            return self._aggregate_facts

    async def _load_facts_cached(self):
        """Disk first (keyed by namespace + the graph's content fingerprint), refreshed live in the background;
        live (with retries) only when there is no usable cache."""
        path = None
        if self.facts_cache_dir is not None:
            folder = Path(self.facts_cache_dir)
            try:
                fingerprint = await self.cache.graph_version() if self.cache is not None else "unversioned"
                path = folder / f"{self.graph.namespace}-{fingerprint}.json"
                candidates = [path] if path.is_file() else []
            except Exception as exc:  # noqa: BLE001 - the graph is slow: use the newest cache for this namespace
                log.warning("graph fingerprint unavailable (%r); using the newest facts cache", exc)
                candidates = sorted(folder.glob(f"{self.graph.namespace}-*.json"),
                                    key=lambda p: p.stat().st_mtime, reverse=True)[:1]
            for cached in candidates:
                try:
                    facts = facts_from_json(json.loads(cached.read_text()))
                except (ValueError, KeyError, TypeError) as exc:
                    log.warning("ignoring unreadable facts cache %s: %s", cached, exc)
                    continue
                self._refresh_task = asyncio.ensure_future(self._refresh_facts(path or cached))
                return facts
        facts = await self._load_facts_live()
        if path is not None:
            _write_facts(path, facts)
        return facts

    async def _load_facts_live(self):
        from trialgraph.benchmark_aggregate import load_facts

        delay = 2.0
        for attempt in range(FACTS_ATTEMPTS):
            try:
                return await load_facts(self.graph)
            except Exception:
                if attempt == FACTS_ATTEMPTS - 1:
                    raise
                await asyncio.sleep(delay)
                delay *= 3
        raise AssertionError("unreachable")

    async def _refresh_facts(self, path: Path) -> None:
        """Recompute the facts live after a disk load; swap them in (and rewrite the cache) if they changed."""
        try:
            live = await self._load_facts_live()
        except Exception as exc:  # noqa: BLE001 - the cached facts stay in use
            log.warning("background facts refresh failed; keeping the cached facts: %r", exc)
            return
        if self._aggregate_facts is None or facts_to_json(live) != facts_to_json(self._aggregate_facts):
            log.info("aggregate facts changed on refresh; updating %s", path)
            self._aggregate_facts = live
            _write_facts(path, live)

    def _finish_aggregate(self, start: float, result, reply) -> GraphRun:
        context = result.context()
        members = sorted({real_nct(m) for row in result.rows for m in row["members"]} - {""})
        computed = {"intent": result.intent, "template_ids": list(result.template_ids), "answer": result.answer,
                    "rows": [{"label": r["label"], "value": r["value"],
                              "members": sorted({real_nct(m) for m in r["members"]} - {""})}
                             for r in result.rows]}
        ans = GraphAnswer(answer=reply.text.strip(), abstained=is_abstention(reply.text),
                          retrieved_tokens=count_tokens(context), latency_ms=(time.perf_counter() - start) * 1000,
                          cost_usd=reply.cost_usd, trials_in_context=members, computed=computed)
        return GraphRun(ans, context=context, raw_reply=reply.text, verdict=f"aggregate:{result.intent}",
                        input_tokens=reply.input_tokens, output_tokens=reply.output_tokens)

    async def run_aggregate(self, question: str, options: list[str] | None = None) -> GraphRun | None:
        """The template answer for an aggregate-intent question, or None when no template fits. The rows and the
        computed result come from benchmark_aggregate; the LLM only phrases them, with the shared answer prompt."""
        start = time.perf_counter()
        result = await self._route(question)
        if result is None:
            return None
        if self.llm is None:
            raise RuntimeError("TrialGraphQA needs an LLM to generate an answer")
        reply = await answer_from_context(self.llm, question, result.context(), options)
        return self._finish_aggregate(start, result, reply)

    async def run(self, question: str, *, as_of: datetime | None = None, options: list[str] | None = None) -> GraphRun:
        note = None
        if self.aggregate_routing and as_of is None:
            try:
                routed = await self.run_aggregate(question, options)
            except RoutingUnavailable:
                routed, note = None, ROUTING_UNAVAILABLE
            if routed is not None:
                return routed
        early, start, verdict, context, numbered = await self._prepare(question, as_of)
        if early is not None:
            early.answer.routing_note = note
            return early
        if self.llm is None:
            raise RuntimeError("TrialGraphQA needs an LLM to generate an answer")
        reply = await answer_from_context(self.llm, question, context, options)
        run = self._finish(start, reply, verdict, context, numbered)
        run.answer.routing_note = note
        return run

    async def run_stream(self, question: str, *, as_of: datetime | None = None, options: list[str] | None = None):
        """``run`` as a stream of events, in order: ``("stage", name, status)`` as each stage starts and ends,
        ``("text", delta)`` as the model writes, then ``("result", GraphRun)``. The same prompt and context as
        ``run``; only delivery differs."""
        note = None
        if self.aggregate_routing and as_of is None:
            start = time.perf_counter()
            yield ("stage", "aggregate", "start")
            try:
                result = await self._route(question)
            except RoutingUnavailable:
                result, note = None, ROUTING_UNAVAILABLE
            yield ("stage", "aggregate", "done")
            if result is not None:
                if self.llm is None:
                    raise RuntimeError("TrialGraphQA needs an LLM to generate an answer")
                yield ("stage", "answer", "start")
                reply = None
                async for part in stream_from_context(self.llm, question, result.context(), options):
                    if isinstance(part, str):
                        yield ("text", part)
                    else:
                        reply = part
                yield ("stage", "answer", "done")
                yield ("result", self._finish_aggregate(start, result, reply))
                return
        events: asyncio.Queue = asyncio.Queue()
        prep = asyncio.ensure_future(self._prepare(question, as_of,
                                                   lambda name, status: events.put_nowait(("stage", name, status))))
        try:
            while not prep.done() or not events.empty():
                getter = asyncio.ensure_future(events.get())
                await asyncio.wait({getter, prep}, return_when=asyncio.FIRST_COMPLETED)
                if getter.done():
                    yield getter.result()
                else:
                    getter.cancel()
            early, start, verdict, context, numbered = prep.result()
            if early is not None:
                early.answer.routing_note = note
                yield ("result", early)
                return
            if self.llm is None:
                raise RuntimeError("TrialGraphQA needs an LLM to generate an answer")
            yield ("stage", "answer", "start")
            reply = None
            async for part in stream_from_context(self.llm, question, context, options):
                if isinstance(part, str):
                    yield ("text", part)
                else:
                    reply = part
            yield ("stage", "answer", "done")
            run = self._finish(start, reply, verdict, context, numbered)
            run.answer.routing_note = note
            yield ("result", run)
        finally:
            if not prep.done():
                prep.cancel()

    async def warm(self) -> None:
        """Fill the read cache with the per-corpus reads every question makes: the gate's edge scans, the
        trial list, every trial's fact rows for every attribute, and the start-date lines."""
        if self.cache is not None:
            await self.cache.ensure_fresh()
        if self.aggregate_routing:
            try:  # loads the aggregate facts first, before the reads below compete with it
                await self.aggregate_facts()
            except RoutingUnavailable:
                pass  # logged; questions answer on the normal path, labelled, and the load is retried later
        # Each read is warmed on its own: one slow or failed query leaves the rest warm (it is read on demand).
        steps = {"gate": self.gate("Which intervention types appear in trials?", None)}
        try:
            for t in await self.trial_ids():
                steps[t] = self.trial_facts(t, list(ATTRIBUTES), None)
        except Exception as exc:  # noqa: BLE001
            log.warning("warm-up could not list trials: %r", exc)
        results = await asyncio.gather(*steps.values(), return_exceptions=True)
        failed = [k for k, r in zip(steps, results, strict=True) if isinstance(r, BaseException)]
        if failed:
            log.warning("warm-up: %d of %d reads failed (%s); they are read on demand", len(failed), len(steps),
                        ", ".join(failed[:5]))


SERVE_NAMESPACE = "trialgraph_eval_v2"


def serve_settings() -> Settings:
    """Settings for the served app: TrialGraph v2 (the trialgraph_eval_v2 graph) unless
    TRIALGRAPH_SERVE_NAMESPACE names another namespace."""
    return dataclasses.replace(Settings.from_env(),
                               namespace=os.environ.get("TRIALGRAPH_SERVE_NAMESPACE") or SERVE_NAMESPACE)


def serve_aggregate_routing() -> bool:
    """W3.4 aggregate routing for the served app: on unless TRIALGRAPH_AGGREGATE_ROUTING=0."""
    return os.environ.get("TRIALGRAPH_AGGREGATE_ROUTING", "1") != "0"


_default: TrialGraphQA | None = None
_default_graph = None
_default_lock = asyncio.Lock()


async def _qa() -> TrialGraphQA:
    """Shared instance. The lock stops concurrent first calls from each opening a SelfGraph connection."""
    global _default, _default_graph
    async with _default_lock:
        if _default is not None:
            return _default
        from trialgraph.config import serve_driver_options
        from trialgraph.graph_cache import VersionedCache
        from trialgraph.ingest import open_graph
        from trialgraph.llm import LiteLLM

        settings = serve_settings()
        graph = open_graph(settings, **serve_driver_options())
        await graph.__aenter__()
        qa = TrialGraphQA(graph, LiteLLM(settings), aggregate_routing=serve_aggregate_routing())
        qa.facts_cache_dir = settings.cache_dir / "aggregate_facts"
        if hasattr(getattr(graph, "store", None), "_exec"):  # HydraDBStore; test doubles have no store
            qa.cache = VersionedCache(graph)
            qa.cache.listeners.append(qa.forget_corpus)
        _default_graph, _default = graph, qa
        return _default


async def warm() -> None:
    """Warm the shared instance's caches (the API calls this in the background at startup)."""
    await (await _qa()).warm()


async def answer(
    question: str, *, as_of: datetime | None = None, options: list[str] | None = None
) -> GraphAnswer:
    """Answer one question from the served graph (``serve_settings``). Shared interface for the API and UI.

    `options` are the question's answer options, passed through to the prompt as the eval does.
    """
    return (await (await _qa()).run(question, as_of=as_of, options=options)).answer


async def answer_stream(question: str, *, as_of: datetime | None = None, options: list[str] | None = None):
    """Streaming ``answer``: stage and text events, ending with ``("answer", GraphAnswer)``."""
    async for event in (await _qa()).run_stream(question, as_of=as_of, options=options):
        if event[0] == "result":
            yield ("answer", event[1].answer)
        else:
            yield event


def short_answer(run: GraphRun) -> str:
    return final_answer(run.raw_reply) if run.raw_reply else ""
