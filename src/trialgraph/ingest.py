"""Schema-guided ingestion of ClinicalTrials.gov records into HydraDB through SelfGraph (plan section 6.2).

Each study becomes one markdown document with ``##`` sections. The facts for that document are
built from the same structured fields, and every relation's evidence quote is a line of that
markdown, so SelfGraph stores the text as the source and cites it. No LLM call is made: the
fields are already structured, and the same document text is what the vector baselines index.

Usage::

    python -m trialgraph.ingest --split tier_a      # fetch, ingest, lint
    python -m trialgraph.ingest --lint-only         # rewrite reports/lint_report.json
    python -m trialgraph.ingest --status            # counts for the namespace
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from trialgraph.config import Settings, make_store
from trialgraph.schema import (
    AGE_GROUPS,
    INTERVENTION_TYPES,
    OUTCOME_DESIGNATIONS,
    VALUE_ALIASES,
    build_schema,
)

# Lint codes that mean the graph breaks its own contract. orphan_entity and stale_decision_step are
# reported but do not fail the run.
CRITICAL_LINT_CODES = ("type_off_schema", "unsupported_fact", "unresolved_placeholder")

_PROTOCOL_OUTCOME_KEYS = (
    ("primaryOutcomes", "PRIMARY"),
    ("secondaryOutcomes", "SECONDARY"),
    ("otherOutcomes", "OTHER_PRE_SPECIFIED"),
)
_MAX_NAME = 300


def _title_case_enum(value: str) -> str:
    """PHASE2 -> Phase 2, NON_RANDOMIZED -> Non Randomized."""
    text = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", value.replace("_", " "))
    return " ".join(w.capitalize() for w in text.split())


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _clip(text: str) -> str:
    text = _one_line(text)
    return text if len(text) <= _MAX_NAME else text[: _MAX_NAME - 3].rstrip() + "..."


def _date(value: str | None) -> str | None:
    """Normalize a CT.gov date (YYYY, YYYY-MM, or YYYY-MM-DD) to an ISO date, padding missing parts with 01."""
    if not value:
        return None
    parts = value.split("-")
    while len(parts) < 3:
        parts.append("01")
    return "-".join(parts[:3])


def _parse_criteria(text: str) -> list[tuple[str, str]]:
    """Split CT.gov eligibility text into (kind, criterion) pairs, kind being inclusion or exclusion."""
    kind = "inclusion"
    out: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        lower = line.lower().rstrip(":")
        if lower.startswith("inclusion criteria") or lower == "inclusion":
            kind = "inclusion"
            continue
        if lower.startswith("exclusion criteria") or lower == "exclusion":
            kind = "exclusion"
            continue
        item = re.sub(r"^(?:[*\-•]|\d+[.)])\s*", "", line).strip()
        if item:
            out.append((kind, _one_line(item)))
    return out


@dataclass
class TrialDocument:
    """One study rendered as markdown plus the SelfGraph facts quoted from it."""

    nct_id: str
    markdown: str
    facts: dict[str, list[dict[str, Any]]]
    event_time: str | None
    version_holder: str | None
    lines: list[str] = field(default_factory=list)

    @property
    def source_id(self) -> str:
        return f"ctgov:{self.nct_id}"


class _Builder:
    def __init__(self, nct_id: str) -> None:
        self.nct = nct_id
        self.lines: list[str] = []
        self._content_ids: dict[str, int] = {}
        self.entities: dict[str, dict[str, Any]] = {}
        self.relations: dict[tuple[str, str, str], dict[str, Any]] = {}

    def content_id(self, etype: str, kind: str, text: str) -> str:
        """Id from the trial, kind, and text, so an amended clause becomes a new entity, not a rename.

        A repeat of the same text within one document gets an occurrence suffix.
        """
        digest = hashlib.sha1(_one_line(text).lower().encode()).hexdigest()[:12]
        base = f"{etype.lower()}:{self.nct.lower()}-{kind}-{digest}"
        seen = self._content_ids.get(base, 0)
        self._content_ids[base] = seen + 1
        return base if seen == 0 else f"{base}-{seen + 1}"

    def heading(self, text: str) -> None:
        if self.lines:
            self.lines.append("")
        self.lines.append(text)

    def line(self, text: str) -> str:
        """Append a bullet line and return the quote text (the bullet without its marker)."""
        quote = _one_line(text)
        self.lines.append(f"- {quote}")
        return quote

    def entity(self, etype: str, name: str, *, eid: str | None = None, **props: Any) -> str:
        from selfgraph import entity_id

        ident = eid or entity_id(etype, name)
        record = self.entities.setdefault(ident, {"id": ident, "type": etype, "name": name})
        aliases = VALUE_ALIASES.get(name)
        if aliases:
            record["aliases"] = aliases
        clean = {k: v for k, v in props.items() if v is not None}
        if clean:
            record.setdefault("properties", {}).update(clean)
        return ident

    def relate(self, src: str, rel: str, dst: str, quote: str) -> None:
        key = (src, rel, dst)
        rec = self.relations.setdefault(
            key, {"from_entity": src, "type": rel, "to_entity": dst, "evidence": []}
        )
        if all(e["quote"] != quote for e in rec["evidence"]):
            rec["evidence"].append({"quote": quote})


def build_document(study: dict[str, Any], *, event_time: str | None = None, first_posted: bool = False,
                   structural: bool = False) -> TrialDocument:
    """Render one CT.gov v2 study as markdown and build its facts. Pure and deterministic.

    ``event_time`` defaults to the first-posted date; protocol versions pass their effective date.
    ``first_posted`` adds Trial -[FIRST_POSTED]-> FirstPosted (contracts.first_posted_id), the anchor of the
    aggregation ``before`` filter. Indication ingest sets it; the benchmark documents stay as they were.
    ``structural`` adds the W3.4 benchmark carry-over edges (contracts.py): Trial -[HAS_TITLE]-> TrialTitle,
    Trial -[STARTED]-> StartDate,
    Trial -[USES_INTERVENTION_TYPE]-> InterventionType and OutcomeMeasure -[HAS_SOURCE]-> OutcomeSource. With it
    off the output is byte-identical to before.
    """
    ps = study["protocolSection"]
    ident = ps["identificationModule"]
    nct = ident["nctId"]
    status = ps.get("statusModule", {})
    design = ps.get("designModule", {})
    b = _Builder(nct)

    official = _one_line(ident.get("officialTitle") or ident.get("briefTitle") or nct)
    brief = _one_line(ident.get("briefTitle") or official)
    start = (status.get("startDateStruct") or {}).get("date")
    trial = b.entity(
        "Trial",
        nct,
        eid=f"trial:{nct.lower()}",
        nct_id=nct,
        official_title=official,
        brief_title=brief,
        start_date=_date(start),
        overall_status=_title_case_enum(status.get("overallStatus", "")) or None,
        study_type=_title_case_enum(design.get("studyType", "")) or None,
    )
    aliases = [t for t in dict.fromkeys([official, brief]) if t.lower() != nct.lower()]
    b.entities[trial]["aliases"] = aliases

    b.lines.append(f"# {nct}: {official}")
    b.heading("## Identification")
    b.line(f"NCT ID: {nct}")
    titles = [(b.line(f"Official title: {official}"), official), (b.line(f"Brief title: {brief}"), brief)]
    if structural:
        from trialgraph.contracts import title_id

        for q, title in titles:
            b.relate(trial, "HAS_TITLE", b.entity("TrialTitle", _clip(title), eid=title_id(title)), q)

    b.heading("## Status")
    if status.get("overallStatus"):
        b.line(f"Overall status: {_title_case_enum(status['overallStatus'])}")
    if start:
        q = b.line(f"Start date: {start}")
        if structural:
            from trialgraph.contracts import start_date_id

            day = _date(start)
            b.relate(trial, "STARTED", b.entity("StartDate", day, eid=start_date_id(day)), q)
    first_post = (status.get("studyFirstPostDateStruct") or {}).get("date")
    if first_post:
        q = b.line(f"First posted: {first_post}")
        if first_posted:
            from trialgraph.contracts import first_posted_id

            day = _date(first_post)
            b.relate(trial, "FIRST_POSTED", b.entity("FirstPosted", day, eid=first_posted_id(day)), q)

    sponsor = (ps.get("sponsorCollaboratorsModule") or {}).get("leadSponsor", {}).get("name")
    if sponsor:
        b.heading("## Sponsor")
        q = b.line(f"Lead sponsor: {sponsor}")
        b.relate(trial, "SPONSORED_BY", b.entity("Sponsor", _one_line(sponsor)), q)

    conditions = (ps.get("conditionsModule") or {}).get("conditions", [])
    if conditions:
        b.heading("## Conditions")
        for cond in conditions:
            q = b.line(f"Condition: {cond}")
            b.relate(trial, "TARGETS_CONDITION", b.entity("Condition", _one_line(cond)), q)

    b.heading("## Design")
    if design.get("studyType"):
        b.line(f"Study type: {_title_case_enum(design['studyType'])}")
    phases = [p for p in design.get("phases", []) if p != "NA"]
    if phases:
        phase_name = "/".join(_title_case_enum(p) for p in phases)
        q = b.line(f"Phase: {phase_name}")
        b.relate(trial, "HAS_PHASE", b.entity("Phase", phase_name), q)
    info = design.get("designInfo") or {}
    parts = []
    for label, key in (("Allocation", "allocation"), ("Intervention model", "interventionModel"),
                       ("Primary purpose", "primaryPurpose")):
        if info.get(key):
            parts.append(f"{label}: {_title_case_enum(info[key])}")
    masking = (info.get("maskingInfo") or {}).get("masking")
    if masking:
        parts.append(f"Masking: {_title_case_enum(masking)}")
    if parts:
        design_name = "; ".join(parts)
        q = b.line(f"Design: {design_name}")
        b.relate(trial, "HAS_STUDY_DESIGN", b.entity("StudyDesign", design_name), q)
    enrollment = (design.get("enrollmentInfo") or {}).get("count")
    if enrollment is not None:
        b.line(f"Enrollment: {enrollment}")

    interventions = (ps.get("armsInterventionsModule") or {}).get("interventions", [])
    if interventions:
        b.heading("## Interventions")
        for iv in interventions:
            type_name = INTERVENTION_TYPES.get(iv.get("type", "OTHER"), _title_case_enum(iv.get("type", "Other")))
            name = _one_line(iv["name"])
            q = b.line(f"Intervention: {name} (type: {type_name})")
            iid = b.entity("Intervention", name)
            b.relate(trial, "USES_INTERVENTION", iid, q)
            tid = b.entity("InterventionType", type_name)
            b.relate(iid, "HAS_INTERVENTION_TYPE", tid, q)
            if structural:
                b.relate(trial, "USES_INTERVENTION_TYPE", tid, q)

    def add_outcome(kind: str, designation: str, measure: str, time_frame: str | None, source: str):
        label = OUTCOME_DESIGNATIONS.get(designation, _title_case_enum(designation))
        tf = f" (time frame: {_one_line(time_frame)})" if time_frame else ""
        q = b.line(f"{label} outcome: {_one_line(measure)}{tf}")
        oid = b.entity(
            "OutcomeMeasure",
            _clip(measure),
            eid=b.content_id("OutcomeMeasure", kind, measure),
            time_frame=_one_line(time_frame) if time_frame else None,
            source=source,
            trial=nct,
        )
        b.relate(trial, "HAS_OUTCOME", oid, q)
        b.relate(oid, "HAS_DESIGNATION", b.entity("OutcomeDesignation", label), q)
        if structural:
            from trialgraph.contracts import outcome_source_id

            b.relate(oid, "HAS_SOURCE", b.entity("OutcomeSource", source, eid=outcome_source_id(source)), q)

    outcomes = ps.get("outcomesModule") or {}
    registered = [(d, o) for key, d in _PROTOCOL_OUTCOME_KEYS for o in outcomes.get(key, [])]
    if registered:
        b.heading("## Registered Outcomes (protocol)")
        for d, o in registered:
            add_outcome("reg", d, o["measure"], o.get("timeFrame"), "registered")

    # AACT's `outcomes` table, which the Parexel SQL queries, holds the results-section measures.
    results = ((study.get("resultsSection") or {}).get("outcomeMeasuresModule") or {}).get("outcomeMeasures", [])
    if results:
        b.heading("## Outcome Measures (posted results)")
        for m in results:
            add_outcome("res", m.get("type", "OTHER_PRE_SPECIFIED"), m["title"], m.get("timeFrame"), "results")

    elig = ps.get("eligibilityModule") or {}
    if elig:
        b.heading("## Eligibility")
        for group in elig.get("stdAges", []):
            name = AGE_GROUPS.get(group, _title_case_enum(group))
            q = b.line(f"Eligible age group: {name}")
            b.relate(trial, "REQUIRES_CRITERION", b.entity("EligibilityCriterion", name, kind="age_group"), q)
        if elig.get("sex"):
            sex = _title_case_enum(elig["sex"])
            q = b.line(f"Sex: {sex}")
            b.relate(trial, "REQUIRES_CRITERION", b.entity("EligibilityCriterion", f"Sex: {sex}", kind="sex"), q)
        for rel, key, label in (("HAS_MIN_AGE", "minimumAge", "Minimum age"),
                                ("HAS_MAX_AGE", "maximumAge", "Maximum age")):
            if elig.get(key):
                q = b.line(f"{label}: {elig[key]}")
                b.relate(trial, rel, b.entity("EligibilityCriterion", f"{label}: {elig[key]}", kind=key), q)
        if "healthyVolunteers" in elig:
            b.line(f"Accepts healthy volunteers: {'Yes' if elig['healthyVolunteers'] else 'No'}")
        criteria = _parse_criteria(elig.get("eligibilityCriteria", ""))
        for kind in ("inclusion", "exclusion"):
            rows = [c for k, c in criteria if k == kind]
            if not rows:
                continue
            b.heading(f"### {kind.capitalize()} Criteria")
            for text in rows:
                q = b.line(text)
                cid = b.entity(
                    "EligibilityCriterion",
                    _clip(text),
                    eid=b.content_id("EligibilityCriterion", kind[:3], text),
                    kind=kind,
                    trial=nct,
                )
                b.relate(trial, "REQUIRES_CRITERION", cid, q)

    markdown = "\n".join(b.lines) + "\n"
    facts = {
        "entities": sorted(b.entities.values(), key=lambda e: e["id"]),
        "relations": sorted(b.relations.values(), key=lambda r: (r["from_entity"], r["type"], r["to_entity"])),
    }
    version = ((study.get("derivedSection") or {}).get("miscInfoModule") or {}).get("versionHolder")
    return TrialDocument(nct, markdown, facts, event_time or _date(first_post), version, b.lines)


def trial_documents(study: dict[str, Any], versions: list | None = None, *, first_posted: bool = False,
                    structural: bool = False) -> list[TrialDocument]:
    """Documents to write for one trial, oldest first.

    Without history this is the current record dated at first posting. With history, each protocol
    version comes first, dated at its effective date. The last document adds the current record's
    posted results to the newest version's protocol, dated at the record's last update. The v2 API
    formats free text (eligibility criteria) differently from the history pages, so taking its
    protocolSection would re-split unchanged criteria and look like an amendment.
    """
    if not versions:
        return [build_document(study, first_posted=first_posted, structural=structural)]
    docs = [build_document(v.study, event_time=v.effective_at, first_posted=first_posted, structural=structural)
            for v in versions]
    status = study["protocolSection"].get("statusModule", {})
    last_update = _date((status.get("lastUpdatePostDateStruct") or {}).get("date")) or versions[-1].effective_at
    final = {**study, "protocolSection": versions[-1].study["protocolSection"]}
    docs.append(build_document(final, event_time=max(last_update, versions[-1].effective_at),
                               first_posted=first_posted, structural=structural))
    return docs


def ingest_key(docs: list[TrialDocument]) -> str:
    """Hash of everything a trial's write sequence depends on; equal keys mean the stored trial is current."""
    payload = json.dumps(
        [WRITE_BATCH, [[d.event_time, d.markdown, d.facts] for d in docs]], sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


async def _clear_trial(graph, nct_id: str) -> int:
    """Delete one trial and the entities scoped to it (its outcomes and criteria); shared entities stay."""
    prefix = nct_id.lower()
    doomed = [f"trial:{prefix}"]
    for etype in ("OutcomeMeasure", "EligibilityCriterion"):
        cursor = None
        while True:
            page = await graph.entities.list(type=etype, limit=1000, cursor=cursor)
            doomed.extend(e.id for e in page.items if e.id.split(":", 1)[1].startswith(f"{prefix}-"))
            cursor = page.next_cursor
            if not cursor:
                break
    await graph.entities.delete_many(doomed)
    return len(doomed)


_CURRENT = "MATCH ()-[r:RELATES {sid: $sid}]->() WHERE NOT r.ns <> $ns AND r.is_current = true RETURN count(*) AS c"


async def stale_relations(graph, doc: TrialDocument) -> list[str]:
    """Ids of the relations a document states that are not current in the graph (retired or never written)."""
    from selfgraph.ids import relation_id

    ids = sorted({relation_id(r["from_entity"], r["type"], r["to_entity"]) for r in doc.facts["relations"]})
    sem = asyncio.Semaphore(8)

    async def current(rid: str) -> bool:
        async with sem:
            return (await graph.run_cypher(_CURRENT, {"sid": rid, "ns": graph.namespace})).rows[0]["c"] > 0

    found = await asyncio.gather(*(current(rid) for rid in ids))
    return [rid for rid, ok in zip(ids, found) if not ok]


# Upstream SelfGraph after 0.3.0 derives entity ids differently (it keeps "~" and ">" and maps the micro sign to Greek
# mu), so two builds writing one namespace create duplicate entities. Each ingested trial records this fingerprint of
# the installed build's ids, and a write with a different fingerprint is refused.
_ID_PROBES = ("Curcumin (NFE2L2 A>G)", "Fimsartan 60mg ~ 120mg", "Capsules 60\u00b5g", "Stage 3\u20134 CKD",
              "\u00bd-dose \u00c5ngstr\u00f6m")


def selfgraph_id_fingerprint() -> str:
    """A short hash of the ids the installed SelfGraph derives for names whose spelling builds disagree on."""
    from selfgraph.ids import canonical_entity_id, entity_id

    ids = [[entity_id("Intervention", n), canonical_entity_id(f"intervention:{n}")] for n in _ID_PROBES]
    return hashlib.sha1(json.dumps(ids, ensure_ascii=False).encode()).hexdigest()[:12]


def check_id_fingerprint(recorded: str | None, current: str) -> None:
    """Refuse a write whose id fingerprint differs from the one the namespace recorded (none recorded: allowed)."""
    import os

    if recorded and recorded != current and os.environ.get("TRIALGRAPH_ALLOW_ID_CHANGE") != "1":
        raise RuntimeError(
            f"this SelfGraph derives entity ids differently from the build that wrote the namespace (fingerprint "
            f"{current}, namespace {recorded}), so writing would create duplicate entities. Use the recorded build, "
            "or set TRIALGRAPH_ALLOW_ID_CHANGE=1 for a deliberate migration. See AGENTS.md, Known issues."
        )


_recorded_ids: dict[str, str | None] = {}


async def recorded_id_fingerprints(graph) -> set[str]:
    """Every id fingerprint the namespace's Trial entities record, paging through all of them."""
    found: set[str] = set()
    cursor = None
    while True:
        page = await graph.entities.list(type="Trial", limit=1000, cursor=cursor)
        found.update(e.properties["selfgraph_ids"] for e in page.items if e.properties.get("selfgraph_ids"))
        cursor = page.next_cursor
        if not cursor:
            return found


async def require_namespace_ids(graph) -> str:
    """Check the installed build against the namespace's recorded id fingerprint, once per namespace per process.

    Reads every Trial, not a first page: only trials ingest_trial rewrote carry the fingerprint, and they need not
    sort first. A namespace that already records two fingerprints was written by mixed builds, so it is refused.
    """
    import os

    current = selfgraph_id_fingerprint()
    if graph.namespace not in _recorded_ids:
        found = await recorded_id_fingerprints(graph)
        if len(found) > 1 and os.environ.get("TRIALGRAPH_ALLOW_ID_CHANGE") != "1":
            raise RuntimeError(
                f"namespace {graph.namespace} records more than one SelfGraph id fingerprint ({sorted(found)}): it "
                "was written by builds that spell entity ids differently. See AGENTS.md, Known issues."
            )
        _recorded_ids[graph.namespace] = next(iter(found)) if len(found) == 1 else None
    check_id_fingerprint(_recorded_ids[graph.namespace], current)
    return current


def _own_sources(docs: list[TrialDocument]) -> set[str]:
    """The sources a trial writes: its documents and its criteria (criteria:<NCT>)."""
    return {d.source_id for d in docs} | {f"criteria:{docs[0].nct_id}"}


async def _split_by_evidence(graph, ids, own: set[str]) -> tuple[list[str], dict[str, list[str]], set[str]]:
    """Split relation ids into those only the trial's own sources evidence (safe to delete) and those another source
    also evidences (id -> the other sources), plus the own sources whose evidence the deletable ones carry. SelfGraph's
    relations.delete removes every evidence row on a relation, whichever source wrote it, so deleting a shared edge
    would silently drop the other trials' evidence, and deleting an own one drops all of the trial's sources' rows."""
    from selfgraph.errors import NotFoundError

    mine, shared, touched = [], {}, set()
    for rid in sorted(set(ids)):
        try:
            sources = {e.source_id for e in (await graph.relations.evidence(rid, limit=1000)).items}
        except NotFoundError:  # never written: nothing to delete
            continue
        others = sorted(sources - own)
        if others:
            shared[rid] = others
        elif sources:
            mine.append(rid)
            touched |= sources
    return mine, shared, touched


async def _own_source_relations(graph, docs: list[TrialDocument]) -> list[str]:
    """Ids of the relations a trial's documents state whose every evidence record is from the trial's own sources."""
    from selfgraph.ids import relation_id

    ids = {relation_id(r["from_entity"], r["type"], r["to_entity"]) for d in docs for r in d.facts["relations"]}
    return (await _split_by_evidence(graph, ids, _own_sources(docs)))[0]


async def ingest_trial(graph, docs: list[TrialDocument], *, batch: int | None = None,
                      rebuild_criteria: Any = None) -> dict[str, Any]:
    """Write one trial's document sequence unless the stored copy already matches it and is complete.

    Replaying versions over a newer stored state would retire and reassert relations, so a trial whose
    key changed is cleared and written again from its first version. A matching key is not enough: a write by an
    incompatible SelfGraph build can leave relations of the current document retired, and rewriting the same text
    does not bring them back. So those relations are deleted and written again:

    - A single-document trial (indication data): the stale relations are deleted and the document is rewritten; the
      trial's entities and the criteria layer on its clause entities stay. If a deleted relation also carried the
      criteria source's evidence, ``rebuild_criteria`` (if given) rewrites the criteria, else the result says
      criteria_cleared so the caller reruns ingest_criteria for the trial.
    - A trial with protocol history is rebuilt like a fresh ingest: every relation its documents state that only its
      own source evidences is deleted (with all versions), the trial is cleared, and v1..final are written again in
      order, so each relation's versions and as_of answers match a clean write. ``rebuild_criteria(nct_id)``, if
      given, then rewrites the criteria layer the clear removed; without it the result says criteria_cleared.

    Nothing another trial evidences is ever deleted: SelfGraph deletes every evidence row on a relation, whichever
    source wrote it. A stale relation another trial also evidences is left as it is and returned in
    ``unrepaired_shared`` (id -> the other sources) for an operator. An edge another trial evidences that the history
    rebuild keeps (a shared Intervention -> InterventionType, say) gets revisions from the replay; its as_of answers
    stay the same.
    """
    ids = await require_namespace_ids(graph)
    trial_id = f"trial:{docs[0].nct_id.lower()}"
    key = ingest_key(docs)
    stored = await graph.entities.get(trial_id)
    stale: list[str] = []
    unrepaired_shared: dict[str, list[str]] = {}
    criteria_cleared = False
    if stored is not None and stored.properties.get("ingest_key") == key:
        stale = await stale_relations(graph, docs[-1])
        # A stale edge another trial also evidences is left alone (deleting it would drop that trial's evidence) and
        # reported; a rewrite would not bring it back, so it alone is no reason to rewrite the trial.
        doomed, unrepaired_shared, touched = (
            await _split_by_evidence(graph, stale, _own_sources(docs))) if stale else ([], {}, set())
        stale = [rid for rid in stale if rid not in unrepaired_shared]  # the rewrite brings these back
        if not stale:
            return {"skipped": True, "documents": 0, "entities_written": 0, "relations_written": 0,
                    "relations_retired": 0, "warnings": [], "unrepaired_shared": unrepaired_shared}
        # Same key: delete the stale relations only this trial evidences and write again.
        if doomed:
            await graph.relations.delete_many(doomed)
        if len(docs) == 1:
            # One document (indication data): rewrite it. Clearing the trial would also delete its clause entities
            # and with them the criteria layer ingest_criteria wrote. A deleted relation the criteria source also
            # evidenced (a clause's REQUIRES_CRITERION) lost that row too, and only the criteria write restores it.
            criteria_cleared = f"criteria:{docs[0].nct_id}" in touched
            docs_to_write = docs
        else:
            # A protocol history: deleting a stale relation drops its earlier valid periods too, so rebuild the whole
            # sequence from v1, as for a changed key. Writing only the last document would date it from there, and
            # writing v1 over the stored state would give later relations spurious retire/reassert pairs.
            criteria_cleared = True
            await graph.relations.delete_many(await _own_source_relations(graph, docs))
            await _clear_trial(graph, docs[0].nct_id)
            docs_to_write = docs
    else:
        if stored is not None:
            await _clear_trial(graph, docs[0].nct_id)
        docs_to_write = docs
    totals = await ingest_documents(graph, docs_to_write, batch=batch or WRITE_BATCH)
    await graph.entities.update(trial_id, properties={"ingest_key": key, "selfgraph_ids": ids})
    _recorded_ids[graph.namespace] = ids
    criteria_rebuilt = False
    if criteria_cleared and rebuild_criteria is not None:
        await rebuild_criteria(docs[0].nct_id)
        criteria_rebuilt = True
    # criteria_cleared without criteria_rebuilt: the clause entities and their criteria layer are gone; rerun criteria
    return {"skipped": False, "repaired_relations": len(stale), "unrepaired_shared": unrepaired_shared,
            "criteria_cleared": criteria_cleared, "criteria_rebuilt": criteria_rebuilt, **totals}


def report_unrepaired_shared(by_trial: dict[str, dict[str, list[str]]]) -> None:
    """Print the stale relations ingest_trial left alone because other trials evidence them (an operator's call)."""
    if not by_trial:
        return
    n = sum(len(v) for v in by_trial.values())
    print(f"WARNING: {n} stale relation(s) in {len(by_trial)} trial(s) are also evidenced by other trials, so they "
          "were not deleted or repaired; see AGENTS.md, Known issues:")
    for nct, rels in sorted(by_trial.items()):
        for rid, others in sorted(rels.items()):
            print(f"  {nct}: {rid} (also evidenced by {', '.join(others)})")


async def ingest_indication(settings: Settings, ind: Any, corpus: dict[str, dict[str, Any]], *,
                            normalize: Any = None, progress_every: int = 0, batch: int | None = None) -> dict[str, int]:
    """Write an indication corpus into its own namespace, trial by trial; unchanged trials are skipped.

    ``ind`` is a contracts.Indication. ``normalize`` is reserved for W1.5 (criterion properties).
    """
    import dataclasses
    import time

    from trialgraph.contracts import BENCHMARK_NAMESPACE

    if ind.namespace == BENCHMARK_NAMESPACE:
        raise ValueError(f"indication ingest never writes to {BENCHMARK_NAMESPACE}")
    require_seek_patched_selfgraph()
    out = {"trials_written": 0, "unchanged": 0, "entities": 0, "relations": 0, "unrepaired_shared": {},
           "criteria_to_rerun": []}
    start = time.perf_counter()
    # Indication data lives on its own node (docker-compose.ind.yml), never the benchmark node.
    async with open_graph(dataclasses.replace(settings.for_indication(), namespace=ind.namespace)) as graph:
        for i, nct in enumerate(sorted(corpus), 1):
            result = await ingest_trial(graph, trial_documents(corpus[nct], first_posted=True), batch=batch)
            out["unchanged" if result["skipped"] else "trials_written"] += 1
            if result.get("unrepaired_shared"):
                out["unrepaired_shared"][nct] = result["unrepaired_shared"]
            if result.get("criteria_cleared") and not result.get("criteria_rebuilt"):
                out["criteria_to_rerun"].append(nct)
            out["entities"] += result["entities_written"]
            out["relations"] += result["relations_written"]
            if progress_every and i % progress_every == 0:
                print(f"  {i}/{len(corpus)} trials, {out['relations']} relations, "
                      f"{time.perf_counter() - start:.0f} s", flush=True)
    return out


# Namespaces holding real data. A namespace-wide delete refuses them, and any other namespace that does not look
# like scratch or test data (trialgraph_<indication> included), unless the caller passes allow_protected=True.
PROTECTED_NAMESPACES = frozenset({"trialgraph_eval", "trialgraph_eval_v2", "trialgraph_review", "trialgraph_review_fuzz"})
_SCRATCH_NAME = re.compile(r"scratch|test|smoke")
_SCRATCH_SUFFIX = re.compile(r"_\d+_[0-9a-f]{8}$")  # tests/conftest.scratch_namespace: <prefix>_<pid>_<8 hex>


def require_clearable(namespace: str, *, allow_protected: bool = False) -> None:
    """Raise PermissionError unless a namespace-wide delete may run on ``namespace``."""
    if allow_protected:
        return
    if namespace in PROTECTED_NAMESPACES:
        raise PermissionError(f"refusing to clear protected namespace {namespace!r}; pass allow_protected=True")
    if not (_SCRATCH_NAME.search(namespace) or _SCRATCH_SUFFIX.search(namespace)):
        raise PermissionError(f"refusing to clear namespace {namespace!r}: only scratch or test namespaces are "
                              "cleared by default; pass allow_protected=True to clear real data")


async def clear_namespace(graph, *, allow_protected: bool = False) -> int:
    """Delete every entity (cascading to relations and evidence) in the graph's namespace.

    Refuses real data namespaces (see require_clearable) unless ``allow_protected`` is set.
    """
    require_clearable(graph.namespace, allow_protected=allow_protected)
    ids: list[str] = []
    cursor = None
    while True:
        page = await graph.entities.list(limit=500, cursor=cursor)
        ids.extend(e.id for e in page.items)
        cursor = page.next_cursor
        if not cursor:
            break
    if ids:
        await graph.entities.delete_many(ids)
    return len(ids)


# Relations per insert call. SelfGraph 0.3.0 looks up existing edges with
# `MATCH (a)-[r]->() WHERE r.sid IN $sids`, which HydraDB 0.5.0 runs as a full edge scan; its memory
# grows with ids x stored edges (one 101-relation write took HydraDB from 0.4 to 3.4 GiB).
WRITE_BATCH = 25

# Upstream SelfGraph commit 493d7d7a (after 0.3.0) makes a call that repeats a stored text restate the whole source,
# so when a version goes in over several calls, the last call retires what the earlier calls wrote. A version string
# can't tell builds apart (a git install of main can report 0.3.0, and so does our local keyed-seek build), so before
# the first write split over several calls the process runs the write pattern itself on a throwaway embedded store.
_chunk_probe: bool | None = None


async def _chunked_write_keeps_every_chunk() -> bool:
    """Write one source version in two calls, as ingest does, on a temporary Kuzu store; True if both chunks stay
    current."""
    import tempfile

    from selfgraph import KuzuStore, SelfGraph

    text = "a relates to b. a relates to c."
    ents = [{"id": f"thing:{x}", "type": "Thing", "name": x} for x in "abc"]
    chunks = [[("thing:b", "a relates to b.")], [("thing:c", "a relates to c.")]]
    with tempfile.TemporaryDirectory() as tmp:
        graph = SelfGraph(KuzuStore(f"{tmp}/probe"), namespace="chunk_probe")
        try:
            for i, chunk in enumerate(chunks):
                rels = [{"from_entity": "thing:a", "type": "RELATED_TO", "to_entity": to, "evidence": [{"quote": q}]}
                        for to, q in chunk]
                await graph.insert.text(text, source_id="probe:1", facts={"entities": ents if i == 0 else [],
                                        "relations": rels}, replace_source=i == len(chunks) - 1)
            current = await graph.neighbors("thing:a", direction="out", limit=10)
            return {r.to_entity for r in current.relations} == {"thing:b", "thing:c"}
        finally:
            await graph.close()


async def require_chunk_safe_selfgraph(chunks: int) -> None:
    """Refuse a write split into several calls unless this SelfGraph keeps every chunk of a version current."""
    global _chunk_probe
    if chunks <= 1:
        return
    if _chunk_probe is None:
        _chunk_probe = await _chunked_write_keeps_every_chunk()
    if not _chunk_probe:
        import selfgraph

        raise RuntimeError(
            f"selfgraph {selfgraph.__version__} retires relations written by earlier calls of the same source "
            "version (upstream 493d7d7a), so chunked ingest would lose data. Install selfgraph==0.3.0; see AGENTS.md, "
            "Known issues."
        )


def selfgraph_patch_state() -> tuple[str | None, str | None]:
    """(patched build, note): the build only when the installed hydradb.py has the marker's patched SHA-256.

    The marker (selfgraph/_trialgraph_build.json, from scripts/patch_selfgraph.py) is not in selfgraph's RECORD,
    so a reinstall can bring the stock file back and leave the marker behind. The file's hash decides.
    """
    import hashlib
    import json
    from importlib import metadata
    from pathlib import Path

    dist = metadata.distribution("selfgraph")
    marker = Path(dist.locate_file("selfgraph/_trialgraph_build.json"))
    if not marker.exists():
        return None, None
    info = json.loads(marker.read_text())
    target = Path(dist.locate_file(f"selfgraph/{info['file']}"))
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == info["sha256_after"]:
        return info["build"], None
    return None, f"stale patch marker: {info['file']} is not the patched file; run make setup"


def require_seek_patched_selfgraph() -> None:
    """Refuse an indication write without the keyed-seek build that wrote the indication graph.

    Stock 0.3.0 timed out at the CKD namespace's size, and every source records the build that wrote it, so a
    mixed graph would carry wrong provenance. TRIALGRAPH_ALLOW_STOCK_SELFGRAPH=1 overrides on purpose.
    """
    import os

    if os.environ.get("TRIALGRAPH_ALLOW_STOCK_SELFGRAPH") == "1":
        return
    build, note = selfgraph_patch_state()
    if build is None:
        raise RuntimeError("indication ingest needs the patched SelfGraph build (0.3.0+seek-11a2417122); "
                           f"{note or 'it is not installed'}. Run make setup, or set "
                           "TRIALGRAPH_ALLOW_STOCK_SELFGRAPH=1 to write with stock SelfGraph on purpose.")


def selfgraph_install() -> str:
    """How selfgraph was installed, for source metadata: 'index <version>' or the direct URL (and commit) it came from."""
    import json
    from importlib import metadata

    dist = metadata.distribution("selfgraph")
    raw = dist.read_text("direct_url.json")
    if not raw:
        build, note = selfgraph_patch_state()
        if build:
            return f"index {dist.version} patched: {build}"
        return f"index {dist.version}" + (f" ({note})" if note else "")
    info = json.loads(raw)
    commit = (info.get("vcs_info") or {}).get("commit_id")
    return f"{dist.version} from {info.get('url')}" + (f" @ {commit}" if commit else "")


async def ingest_documents(
    graph, docs: list[TrialDocument], *, contradiction: str = "supersede", batch: int = WRITE_BATCH
) -> dict[str, Any]:
    """Insert documents in order and return per-run totals. Re-running unchanged documents adds no revisions.

    A document's relations go in over several calls with the same text and source_id. Only the last call
    passes replace_source, after every relation of the new version is attached to it, so it retires exactly
    the relations the new version no longer states.
    """
    totals = {"documents": 0, "entities_written": 0, "relations_written": 0, "relations_retired": 0, "warnings": []}
    for doc in docs:
        rels = doc.facts["relations"]
        chunks = [rels[i : i + batch] for i in range(0, len(rels), batch)] or [[]]
        await require_chunk_safe_selfgraph(len(chunks))
        for i, chunk in enumerate(chunks):
            res = await graph.insert.text(
                doc.markdown,
                source_id=doc.source_id,
                event_time=doc.event_time,
                metadata={"nct_id": doc.nct_id, "ctgov_version_holder": doc.version_holder,
                          "selfgraph_install": selfgraph_install()},
                chunking="markdown",
                facts={"entities": doc.facts["entities"] if i == 0 else [], "relations": chunk},
                replace_source=i == len(chunks) - 1,
                contradiction=contradiction,
            )
            totals["entities_written"] += len(res.entities)
            totals["relations_written"] += len(res.relations)
            if res.source_diff is not None:
                totals["relations_retired"] += len(res.source_diff.retired)
            totals["warnings"].extend(f"{doc.nct_id}: {w.code}: {w.message}" for w in res.warnings)
        totals["documents"] += 1
    return totals


def open_graph(settings: Settings, **driver_options):
    from selfgraph import SelfGraph

    return SelfGraph(
        make_store(settings, **driver_options),
        namespace=settings.namespace,
        schema=build_schema(),
        schema_mode="strict",
        resolver="exact",
    )


async def run_lint(graph, settings: Settings, filename: str = "lint_report.json") -> dict[str, Any]:
    """Run SelfGraph's readiness lint on the namespace and write reports/<filename>."""
    ready = await graph.readiness()
    issues = [i.model_dump() for i in ready.lint]
    critical = [i for i in issues if i["code"] in CRITICAL_LINT_CODES]
    report = {
        "namespace": settings.namespace,
        "store": ready.store,
        "reachable": ready.reachable,
        "has_schema": ready.has_schema,
        "counts": ready.counts,
        "lint": issues,
        "critical_codes": list(CRITICAL_LINT_CODES),
        "critical_issue_count": sum(i["count"] for i in critical),
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    (settings.reports_dir / filename).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


async def _main(args: argparse.Namespace) -> int:
    from trialgraph.data_loader import fetch_studies, history_trials, load_history, split_nct_ids

    settings = Settings.from_env()
    if args.indication:
        return await _main_indication(settings, args.indication)
    async with open_graph(settings) as graph:
        if args.status:
            ready = await graph.readiness()
            print(json.dumps({"namespace": settings.namespace, "counts": ready.counts}, indent=2))
            return 0
        if args.rebuild and not args.lint_only:
            deleted = await clear_namespace(graph, allow_protected=True)  # --rebuild is the explicit override
            print(f"rebuild: deleted {deleted} entities from {settings.namespace}")
        if not args.lint_only:
            with_history = set(history_trials(settings))
            for split in args.split.split(","):
                ids = split_nct_ids(split, settings, strict=split == "tier_a")
                studies = fetch_studies(ids, settings)
                totals = {"documents": 0, "entities_written": 0, "relations_written": 0, "relations_retired": 0,
                          "warnings": [], "skipped": 0}
                unrepaired: dict[str, dict[str, list[str]]] = {}
                for n in ids:
                    versions = load_history(n, settings) if n in with_history else None
                    result = await ingest_trial(graph, trial_documents(studies[n], versions))
                    for k in ("documents", "entities_written", "relations_written", "relations_retired", "warnings"):
                        totals[k] += result[k]
                    totals["skipped"] += result["skipped"]
                    if result.get("unrepaired_shared"):
                        unrepaired[n] = result["unrepaired_shared"]
                    if versions:
                        print(f"  {n}: {len(versions)} protocol versions, {versions[0].effective_at} .. "
                              f"{versions[-1].effective_at}{' (unchanged, skipped)' if result['skipped'] else ''}")
                print(f"{split}: {len(ids) - totals['skipped']} trials written, {totals['skipped']} unchanged; "
                      f"{totals['documents']} documents "
                      f"({totals['entities_written']} entity writes, {totals['relations_written']} relation writes, "
                      f"{totals['relations_retired']} relations retired by amendments)")
                report_unrepaired_shared(unrepaired)
                for w in totals["warnings"]:
                    if args.verbose or "fact_retired_by_source" not in w and "relation_superseded" not in w:
                        print(f"  warning {w}")
        report = await run_lint(graph, settings)
        counts = report["counts"]
        print(f"namespace {settings.namespace}: {counts['entities']} entities, {counts['relations']} relations, "
              f"{counts['sources']} sources")
        print(f"lint: {[(i['code'], i['count']) for i in report['lint']] or 'no issues'}; "
              f"critical issues: {report['critical_issue_count']}")
        return 1 if report["critical_issue_count"] else 0


async def _main_indication(settings: Settings, key: str) -> int:
    import dataclasses

    from trialgraph.corpus import corpus_root, load_corpus
    from trialgraph.indications import load_indication

    ind = load_indication(key)
    corpus = load_corpus(corpus_root(settings), key)
    print(f"{key}: ingesting {len(corpus)} trials into {ind.namespace}")
    out = await ingest_indication(settings, ind, corpus, progress_every=50)
    print(f"{key}: {out['trials_written']} trials written, {out['unchanged']} unchanged; "
          f"{out['entities']} entity writes, {out['relations']} relation writes")
    report_unrepaired_shared(out["unrepaired_shared"])
    if out["criteria_to_rerun"]:
        print(f"WARNING: the repair removed criteria evidence in {len(out['criteria_to_rerun'])} trial(s); rerun "
              f"ingest_criteria for: {' '.join(out['criteria_to_rerun'])}")
    scoped = dataclasses.replace(settings.for_indication(), namespace=ind.namespace)
    async with open_graph(scoped) as graph:
        report = await run_lint(graph, scoped, filename=f"lint_{key}.json")
    counts = report["counts"]
    print(f"namespace {ind.namespace}: {counts['entities']} entities, {counts['relations']} relations, "
          f"{counts['sources']} sources")
    print(f"lint: {[(i['code'], i['count']) for i in report['lint']] or 'no issues'}; "
          f"critical issues: {report['critical_issue_count']}")
    return 1 if report["critical_issue_count"] else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", default="tier_a", help="comma-separated splits, e.g. tier_a,tier_b")
    parser.add_argument("--lint-only", action="store_true", help="skip ingestion; lint and write the report")
    parser.add_argument("--rebuild", action="store_true",
                        help="delete every entity in the namespace first (needed when event times change)")
    parser.add_argument("--verbose", action="store_true", help="also print amendment retire/supersede warnings")
    parser.add_argument("--status", action="store_true", help="print namespace counts and exit")
    parser.add_argument("--indication", help="ingest a frozen indication corpus into trialgraph_<key> instead")
    return asyncio.run(_main(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
