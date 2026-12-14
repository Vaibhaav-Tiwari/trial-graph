"""Load an indication criteria file (``ckd_criteria_v<N>.json``) for ingestion (W1.5).

Clauses are keyed by ``(nct_id, index)``, where ``index`` is the clause's position in ``split_clauses`` of the
trial's eligibility text. ``(nct_id, kind, text)`` is not unique: a clause can repeat verbatim within one trial.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from trialgraph.contracts import CriterionProps, Kind
from trialgraph.criteria.split import split_clauses


@dataclass(frozen=True)
class NormalizedClause:
    nct_id: str
    index: int
    kind: Kind
    text: str
    parse_status: str
    path: str | None
    reason: str | None
    criteria: list[CriterionProps]


@dataclass(frozen=True)
class CriteriaFile:
    version: str
    normalizer: dict
    clauses: dict[tuple[str, int], NormalizedClause]

    def for_trial(self, nct_id: str) -> list[NormalizedClause]:
        return sorted((c for (n, _i), c in self.clauses.items() if n == nct_id), key=lambda c: c.index)


def load_criteria_file(path: str | Path) -> CriteriaFile:
    """Parse the file; every criterion is validated as ``CriterionProps``."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    clauses: dict[tuple[str, int], NormalizedClause] = {}
    for c in doc["clauses"]:
        key = (c["nct_id"], int(c["index"]))
        if key in clauses:
            raise ValueError(f"duplicate clause key {key} in {path}")
        clauses[key] = NormalizedClause(
            nct_id=c["nct_id"], index=key[1], kind=c["kind"], text=c["text"], parse_status=c["parse_status"],
            path=c.get("path"), reason=c.get("reason"),
            criteria=[CriterionProps.model_validate(p) for p in c["criteria"]],
        )
    return CriteriaFile(version=doc["version"], normalizer=doc.get("normalizer", {}), clauses=clauses)


def match_trial(criteria: CriteriaFile, nct_id: str, eligibility_text: str) -> tuple[list[NormalizedClause], int]:
    """The file's clauses for a trial whose text at each index equals ``split_clauses`` of the current
    eligibility text, and the number skipped because the text or kind differs (or the clause is missing)."""
    matched: list[NormalizedClause] = []
    skipped = 0
    for i, (kind, text) in enumerate(split_clauses(eligibility_text)):
        c = criteria.clauses.get((nct_id, i))
        if c is None or c.text != text or c.kind != kind:
            skipped += 1
            continue
        matched.append(c)
    return matched, skipped
