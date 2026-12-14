"""Indication ingest into its own namespace (plan W1.4)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path

import pytest
from conftest import drop_entities, hydradb_up, scratch_namespace

from trialgraph.config import Settings
from trialgraph.contracts import Indication
from trialgraph.ingest import ingest_indication, open_graph

FIXTURES = Path(__file__).parent / "fixtures"


def _corpus() -> dict[str, dict]:
    return {n: json.loads((FIXTURES / f"{n}.json").read_text()) for n in ("NCT01279954", "NCT06127823")}


def test_ingest_indication_refuses_the_benchmark_namespace():
    sneaky = Indication.model_construct(key="eval", label="x", conditions=["x"])
    with pytest.raises(ValueError, match="trialgraph_eval"):
        asyncio.run(ingest_indication(Settings(), sneaky, _corpus()))


@pytest.mark.integration
@pytest.mark.skipif(not hydradb_up(), reason="HydraDB is not listening on 127.0.0.1:7687")
def test_ingest_indication_is_idempotent():
    key = scratch_namespace("ind")
    ind = Indication.model_construct(key=key, label="Test", conditions=["x"])
    settings = Settings()

    async def run():
        try:
            first = await ingest_indication(settings, ind, _corpus())
            assert first["trials_written"] == 2 and first["unchanged"] == 0 and first["relations"] > 0
            again = await ingest_indication(settings, ind, _corpus())
            assert again["trials_written"] == 0 and again["unchanged"] == 2
        finally:
            async with open_graph(dataclasses.replace(settings, namespace=ind.namespace)) as graph:
                await drop_entities(graph)

    asyncio.run(run())
