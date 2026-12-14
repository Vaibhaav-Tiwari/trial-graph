"""Write-path measurement record shape and gate (plan W1.3)."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "measure_write_path", Path(__file__).resolve().parents[1] / "scripts" / "measure_write_path.py")
mwp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mwp)


def test_measure_records_peak_memory_per_size():
    written: list[int] = []
    samples = iter([0.5, 1.0, 2.5, 1.2, 3.1, 0.9, 4.0, 4.4, 2.0, 1.0, 1.0, 1.0])

    async def ingest(start: int, stop: int) -> int:
        written.append(stop - start)
        await asyncio.sleep(0.05)
        return 40 * (stop - start)

    records = asyncio.run(mwp.measure([25, 100, 250], ingest, lambda: next(samples, 1.0), lambda: 0,
                                      interval=0.01))
    assert [r["trials"] for r in records] == [25, 100, 250]
    assert written == [25, 75, 150]
    assert [r["relations"] for r in records] == [1000, 4000, 10000]  # cumulative: relations stored so far
    for r in records:
        assert r["peak_mem_gib"] >= r["start_mem_gib"]
        assert r["seconds"] > 0 and r["seconds_per_trial"] > 0 and r["restarts"] == 0


def test_gate_passes_flat_growth_under_the_memory_cap():
    rec = [{"trials": 25, "seconds_per_trial": 1.0, "peak_mem_gib": 2.0, "restarts": 0},
           {"trials": 250, "seconds_per_trial": 1.9, "peak_mem_gib": 4.9, "restarts": 0}]
    assert mwp.gate(rec) == (True, [])


def test_gate_names_each_failure():
    rec = [{"trials": 25, "seconds_per_trial": 1.0, "peak_mem_gib": 2.0, "restarts": 0},
           {"trials": 250, "seconds_per_trial": 2.5, "peak_mem_gib": 5.5, "restarts": 1}]
    ok, reasons = mwp.gate(rec)
    assert not ok and len(reasons) == 3
