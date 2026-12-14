"""Amendment-history coverage per trial (Shape A W5.1), computed from what is on disk.

The labels are shown verbatim in the API and UI:

- "full eligibility history": every eligibility state of the trial is on disk. ``changes.json`` lists the versions;
  the eligibility states are version 0 and every version whose ``moduleLabels`` include "Eligibility" (a version
  with no ``moduleLabels`` counts too, as it might have changed eligibility). A trial whose eligibility never
  changed is covered when its text is on disk (``v0.json`` or a snapshot). Versions that only touch other modules
  aren't needed: they can't change eligibility. This is not every version of the record.
- "eligibility history partial (N of M eligibility versions)": some, not all, eligibility states are on disk.
- "snapshots since <YYYY-MM-DD>": no eligibility versions on disk, but the snapshot store has the trial; the date is
  its first snapshot.
- "current only": otherwise.

Amendment counts use only "full eligibility history" trials, and the UI never implies more history than the label.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

from trialgraph.config import REPO_ROOT
from trialgraph.contracts import (
    CURRENT_ONLY,
    FULL_ELIGIBILITY_HISTORY,
    Coverage,
    partial_history_label,
    snapshots_label,
)


def _data_dir() -> Path:
    return Path(os.environ.get("TRIALGRAPH_DATA_DIR") or REPO_ROOT / "data")


def default_history_dir() -> Path:
    """CT.gov version histories: TRIALGRAPH_HISTORY_DIR, else ``data/ctgov/history`` (where ``make fetch-data``
    unpacks them), so a fresh clone labels coverage from its own data."""
    return Path(os.environ.get("TRIALGRAPH_HISTORY_DIR") or _data_dir() / "ctgov" / "history")


def default_snapshot_root() -> Path:
    """Daily CT.gov snapshots (``<day>/<NCT>.json``, written by ``make snapshot``, not part of the release):
    the same root ``snapshots.snapshot_root`` writes to, TRIALGRAPH_SNAPSHOT_ROOT else ``data/ctgov/snapshots``.
    Only dated ``20*/`` subdirectories count, so the committed top-level files there are not snapshots."""
    return Path(os.environ.get("TRIALGRAPH_SNAPSHOT_ROOT") or _data_dir() / "ctgov" / "snapshots")
FULL = FULL_ELIGIBILITY_HISTORY
CURRENT = CURRENT_ONLY
PARTIAL_PREFIX = "eligibility history partial"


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
        if changed and on_disk:
            return partial_history_label(len(on_disk), len(versions)), None
    if first is not None:
        return snapshots_label(first), first
    return CURRENT, None


def summarize(labels: list[str]) -> Coverage:
    return Coverage(full_history=sum(lbl == FULL for lbl in labels),
                    partial_history=sum(lbl.startswith(PARTIAL_PREFIX) for lbl in labels),
                    snapshots_since=sum(lbl.startswith("snapshots since") for lbl in labels),
                    current_only=sum(lbl == CURRENT for lbl in labels), total=len(labels))
