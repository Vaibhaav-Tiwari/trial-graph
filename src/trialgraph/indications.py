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
    """Query parameters for /api/v2/studies. No status filter: terminated and withdrawn trials count."""
    since = (first_posted_from or ind.first_posted_from).isoformat()
    phases = " OR ".join(f"AREA[Phase]{p}" for p in ind.phases)
    return {
        "query.cond": " OR ".join(ind.conditions),
        # Phase 1/2 records list PHASE1 and PHASE2; excluding PHASE1 keeps Phase 2, 2/3 and 3 only.
        "filter.advanced": (f"AREA[StudyType]INTERVENTIONAL AND ({phases}) AND NOT AREA[Phase]PHASE1 "
                            f"AND AREA[StudyFirstPostDate]RANGE[{since},MAX]"),
        "pageSize": "1000",
    }
