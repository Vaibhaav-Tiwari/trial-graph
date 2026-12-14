"""Indication configs (``data/indications/<key>.json``) and the CT.gov v2 query for each (plan W1.1).

The query matches the snapshot watch set: interventional, Phase 2, 2/3 or 3 (not Phase 1/2), every status, first
posted on or after the indication's floor.
"""

from __future__ import annotations

import json
from datetime import date

from trialgraph.config import REPO_ROOT
from trialgraph.contracts import Indication

INDICATIONS_DIR = REPO_ROOT / "data" / "indications"


def available() -> list[str]:
    return sorted(p.stem for p in INDICATIONS_DIR.glob("*.json"))


def load_indication(key: str) -> Indication:
    path = INDICATIONS_DIR / f"{key}.json"
    if not path.is_file():
        raise KeyError(f"no indication {key!r}; available: {', '.join(available())}")
    return Indication.model_validate(json.loads(path.read_text()))


def ctgov_params(ind: Indication, *, first_posted_from: date | None = None) -> dict[str, str]:
    """Query parameters for /api/v2/studies, with the snapshot watch set's filter (snapshots.precedent_filter),
    so the indication corpus and the watch set can't drift. No status filter: terminated and withdrawn trials
    count."""
    from trialgraph.snapshots import precedent_filter

    since = first_posted_from or ind.first_posted_from
    if (since.month, since.day) != (1, 1):
        raise ValueError(f"the watch filter takes a year; first-posted floor must be January 1, got {since}")
    if ind.phases != ["PHASE2", "PHASE3"]:
        raise ValueError(f"the watch filter is Phase 2, 2/3 or 3; indication {ind.key!r} asks for phases {ind.phases}")
    return {"query.cond": " OR ".join(ind.conditions), "filter.advanced": precedent_filter(since.year),
            "pageSize": "1000"}
