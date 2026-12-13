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
        self.entities: dict[str, dict[str, Any]] = {}
        self.relations: dict[tuple[str, str, str], dict[str, Any]] = {}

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


def build_document(study: dict[str, Any]) -> TrialDocument:
    """Render one CT.gov v2 study as markdown and build its facts. Pure and deterministic."""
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
    b.line(f"Official title: {official}")
    b.line(f"Brief title: {brief}")

    b.heading("## Status")
    if status.get("overallStatus"):
        b.line(f"Overall status: {_title_case_enum(status['overallStatus'])}")
    if start:
        b.line(f"Start date: {start}")
    first_post = (status.get("studyFirstPostDateStruct") or {}).get("date")
    if first_post:
        b.line(f"First posted: {first_post}")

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
            b.relate(iid, "HAS_INTERVENTION_TYPE", b.entity("InterventionType", type_name), q)

    def add_outcome(kind: str, i: int, designation: str, measure: str, time_frame: str | None, source: str):
        label = OUTCOME_DESIGNATIONS.get(designation, _title_case_enum(designation))
        tf = f" (time frame: {_one_line(time_frame)})" if time_frame else ""
        q = b.line(f"{label} outcome: {_one_line(measure)}{tf}")
        oid = b.entity(
            "OutcomeMeasure",
            _clip(measure),
            eid=f"outcomemeasure:{nct.lower()}-{kind}-{i:02d}",
            time_frame=_one_line(time_frame) if time_frame else None,
            source=source,
            trial=nct,
        )
        b.relate(trial, "HAS_OUTCOME", oid, q)
        b.relate(oid, "HAS_DESIGNATION", b.entity("OutcomeDesignation", label), q)

    outcomes = ps.get("outcomesModule") or {}
    registered = [(d, o) for key, d in _PROTOCOL_OUTCOME_KEYS for o in outcomes.get(key, [])]
    if registered:
        b.heading("## Registered Outcomes (protocol)")
        for i, (d, o) in enumerate(registered, 1):
            add_outcome("reg", i, d, o["measure"], o.get("timeFrame"), "registered")

    # AACT's `outcomes` table, which the Parexel SQL queries, holds the results-section measures.
    results = ((study.get("resultsSection") or {}).get("outcomeMeasuresModule") or {}).get("outcomeMeasures", [])
    if results:
        b.heading("## Outcome Measures (posted results)")
        for i, m in enumerate(results, 1):
            add_outcome("res", i, m.get("type", "OTHER_PRE_SPECIFIED"), m["title"], m.get("timeFrame"), "results")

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
            for i, text in enumerate(rows, 1):
                q = b.line(text)
                cid = b.entity(
                    "EligibilityCriterion",
                    _clip(text),
                    eid=f"eligibilitycriterion:{nct.lower()}-{kind[:3]}-{i:02d}",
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
    return TrialDocument(nct, markdown, facts, _date(first_post), version, b.lines)


async def ingest_documents(graph, docs: list[TrialDocument], *, contradiction: str = "supersede") -> dict[str, Any]:
    """Insert documents in order and return per-run totals. Re-running unchanged documents adds no revisions."""
    totals = {"documents": 0, "entities_written": 0, "relations_written": 0, "warnings": []}
    for doc in docs:
        res = await graph.insert.text(
            doc.markdown,
            source_id=doc.source_id,
            event_time=doc.event_time,
            metadata={"nct_id": doc.nct_id, "ctgov_version_holder": doc.version_holder},
            chunking="markdown",
            facts=doc.facts,
            replace_source=True,
            contradiction=contradiction,
        )
        totals["documents"] += 1
        totals["entities_written"] += len(res.entities)
        totals["relations_written"] += len(res.relations)
        totals["warnings"].extend(f"{doc.nct_id}: {w.code}: {w.message}" for w in res.warnings)
    return totals


def open_graph(settings: Settings):
    from selfgraph import SelfGraph

    return SelfGraph(
        make_store(settings),
        namespace=settings.namespace,
        schema=build_schema(),
        schema_mode="strict",
        resolver="exact",
    )


async def run_lint(graph, settings: Settings) -> dict[str, Any]:
    """Run SelfGraph's readiness lint on the namespace and write reports/lint_report.json."""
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
    (settings.reports_dir / "lint_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


async def _main(args: argparse.Namespace) -> int:
    from trialgraph.data_loader import fetch_studies, split_nct_ids

    settings = Settings.from_env()
    async with open_graph(settings) as graph:
        if args.status:
            ready = await graph.readiness()
            print(json.dumps({"namespace": settings.namespace, "counts": ready.counts}, indent=2))
            return 0
        if not args.lint_only:
            for split in args.split.split(","):
                ids = split_nct_ids(split, settings, strict=split == "tier_a")
                studies = fetch_studies(ids, settings)
                docs = [build_document(studies[n]) for n in ids]
                totals = await ingest_documents(graph, docs)
                print(f"{split}: ingested {totals['documents']} trials "
                      f"({totals['entities_written']} entity writes, {totals['relations_written']} relation writes)")
                for w in totals["warnings"]:
                    print(f"  warning {w}")
        report = await run_lint(graph, settings)
        counts = report["counts"]
        print(f"namespace {settings.namespace}: {counts['entities']} entities, {counts['relations']} relations, "
              f"{counts['sources']} sources")
        print(f"lint: {[(i['code'], i['count']) for i in report['lint']] or 'no issues'}; "
              f"critical issues: {report['critical_issue_count']}")
        return 1 if report["critical_issue_count"] else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", default="tier_a", help="comma-separated splits, e.g. tier_a,tier_b")
    parser.add_argument("--lint-only", action="store_true", help="skip ingestion; lint and write the report")
    parser.add_argument("--status", action="store_true", help="print namespace counts and exit")
    return asyncio.run(_main(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
