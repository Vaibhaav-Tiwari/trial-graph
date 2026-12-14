"""Amendment-history coverage per trial (Shape A W5.1), computed from what is on disk.

Labels:
- "full history": every eligibility state of the trial is on disk. ``changes.json`` lists the versions; the
  eligibility states are version 0 and every version whose ``moduleLabels`` include "Eligibility" (or that has no
  ``moduleLabels``, so might have changed it). A trial whose
  eligibility never changed is covered when its text is on disk (``v0.json`` or a snapshot). Versions that only
  touch other modules aren't needed: they can't change eligibility.
- "snapshots since <YYYY-MM-DD>": otherwise, when the snapshot store has the trial; the date is its first snapshot.
- "current only": otherwise.

The UI shows these labels and never implies more history than they state.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

from trialgraph.contracts import Coverage


def default_history_dir() -> Path:
    return Path(os.environ.get("TRIALGRAPH_HISTORY_DIR", "/Users/vaibhaav/trialgraph-data/ctgov-history"))


def default_snapshot_root() -> Path:
    return Path(os.environ.get("TRIALGRAPH_SNAPSHOT_ROOT", "/Users/vaibhaav/trialgraph-data/ctgov-snapshots"))
FULL = "full history"
CURRENT = "current only"


def eligibility_versions(trial_dir: Path) -> list[int] | None:
    """Version 0 and every version that changed eligibility, from changes.json; None without changes.json."""
    changes = trial_dir / "changes.json"
    if not changes.is_file():
        return None
    out = []
    for c in sorted(json.loads(changes.read_text())["changes"], key=lambda c: c["version"]):
        # A version without moduleLabels may have changed anything, eligibility included: it's needed.
        if c["version"] == 0 or "moduleLabels" not in c or "Eligibility" in (c.get("moduleLabels") or []):
            out.append(c["version"])
    return out


def first_snapshot(nct_id: str, snapshot_root: Path) -> date | None:
    days = sorted(p.parent.name for p in snapshot_root.glob(f"20*/{nct_id}.json"))
    return date.fromisoformat(days[0]) if days else None


def coverage_of(nct_id: str, *, history_dir: Path | None = None,
                snapshot_root: Path | None = None) -> tuple[str, date | None]:
    history_dir = history_dir or default_history_dir()
    snapshot_root = snapshot_root or default_snapshot_root()
    first = first_snapshot(nct_id, snapshot_root)
    versions = eligibility_versions(history_dir / nct_id)
    if versions is not None:
        on_disk = [v for v in versions if (history_dir / nct_id / f"v{v}.json").is_file()]
        changed = [v for v in versions if v != 0]
        if changed and on_disk == versions:
            return FULL, None
        if not changed and (on_disk or first is not None):
            return FULL, None
    if first is not None:
        return f"snapshots since {first.isoformat()}", first
    return CURRENT, None


def summarize(labels: list[str]) -> Coverage:
    return Coverage(full_history=sum(lbl == FULL for lbl in labels),
                    snapshots_since=sum(lbl.startswith("snapshots since") for lbl in labels),
                    current_only=sum(lbl == CURRENT for lbl in labels), total=len(labels))
