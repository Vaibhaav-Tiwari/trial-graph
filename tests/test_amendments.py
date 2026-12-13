"""Real protocol amendments survive ingestion: as_of reads them by effective date, diff by write window.

Two amendments from the committed ClinicalTrials.gov version histories:

- NCT02059408, phase: Phase 3 through version 4; version 5 (effective 2017-04-18, "Study Design")
  changed it to N/A, so HAS_PHASE -> Phase 3 is retired.
- NCT01601847, inclusion criterion: "baseline 25(OH) D level < 15 ng/ml." until version 4; version 5
  (effective 2016-01-08) changed the cutoff to "< 10 ng/ml.".

`as_of` reads valid time (each version's effective date). `graph.diff(since, until)` reads write time, so
the test records the wall-clock window in which the amending version was written and diffs that window.
"""

from __future__ import annotations

import asyncio
import dataclasses
import socket
from datetime import UTC, datetime

import pytest

from trialgraph.config import Settings
from trialgraph.data_loader import fetch_study, load_history
from trialgraph.ingest import clear_namespace, ingest_documents, open_graph, trial_documents

NAMESPACE = "trialgraph_test_amendments"


def _hydradb_up() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 7687), timeout=1):
            return True
    except OSError:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _hydradb_up(), reason="HydraDB is not listening on 127.0.0.1:7687"),
]


async def _write_versions(graph, nct_id: str, amended_on: str) -> tuple[datetime, datetime]:
    """Write a trial's versions in order; return the write-time window of the version effective on amended_on."""
    window = None
    for doc in trial_documents(fetch_study(nct_id), load_history(nct_id)):
        before = datetime.now(UTC)
        totals = await ingest_documents(graph, [doc])
        after = datetime.now(UTC)
        assert not [w for w in totals["warnings"] if "fact_retired_by_source" not in w and "superseded" not in w]
        if doc.event_time == amended_on:
            window = (before, after)
    assert window is not None, f"{nct_id} has no version effective on {amended_on}"
    return window


async def _targets(graph, trial_id: str, rel_type: str, as_of: str) -> dict[str, str]:
    """Current targets of one relation type as of a date, as {relation id: target name}."""
    result = await graph.neighbors(trial_id, as_of=as_of, direction="out", types=[rel_type], limit=500)
    names = {n.entity.id: n.entity.name for n in result.neighbors}
    return {r.id: names[r.to_entity] for r in result.relations}


async def _retired_ids(graph, since: datetime, until: datetime) -> set[str]:
    ids: set[str] = set()
    cursor = None
    while True:
        page = await graph.diff(since, until, cursor=cursor)
        ids.update(r.id for r in page.relations_retired)
        cursor = page.next_cursor
        if not cursor:
            return ids


def test_real_amendments_via_as_of_and_diff():
    settings = dataclasses.replace(Settings.from_env(), namespace=NAMESPACE)

    async def run():
        async with open_graph(settings) as graph:
            await clear_namespace(graph)

            # NCT02059408: Phase 3 -> N/A, effective 2017-04-18.
            phase_window = await _write_versions(graph, "NCT02059408", "2017-04-18")
            phase_before = await _targets(graph, "trial:nct02059408", "HAS_PHASE", "2017-04-17")
            phase_after = await _targets(graph, "trial:nct02059408", "HAS_PHASE", "2017-04-18")
            assert list(phase_before.values()) == ["Phase 3"]
            assert phase_after == {}

            # NCT01601847: vitamin D cutoff < 15 ng/ml -> < 10 ng/ml, effective 2016-01-08.
            crit_window = await _write_versions(graph, "NCT01601847", "2016-01-08")
            crit_before = await _targets(graph, "trial:nct01601847", "REQUIRES_CRITERION", "2016-01-07")
            crit_after = await _targets(graph, "trial:nct01601847", "REQUIRES_CRITERION", "2016-01-08")
            old = [rid for rid, name in crit_before.items() if name == "baseline 25(OH) D level < 15 ng/ml."]
            assert len(old) == 1
            assert "baseline 25(OH) D level < 15 ng/ml." not in crit_after.values()
            assert "baseline 25(OH) D level < 10 ng/ml." in crit_after.values()

            # diff over the write window of each amending version lists the retired relation.
            assert set(phase_before) <= await _retired_ids(graph, *phase_window)
            crit_retired = await _retired_ids(graph, *crit_window)
            assert set(old) <= crit_retired
            assert not set(phase_before) & crit_retired  # a different write window does not list it

    asyncio.run(run())
