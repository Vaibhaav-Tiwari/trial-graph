"""Indication ingest into its own namespace (plan W1.4)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path

import pytest
from conftest import drop_entities, integration_node_up, scratch_namespace, write_settings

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


def test_ingest_indication_writes_to_the_indication_node(monkeypatch):
    import contextlib

    import trialgraph.ingest as ing

    seen = []

    @contextlib.asynccontextmanager
    async def fake_open(settings):
        seen.append(settings)

        class G:
            pass

        yield G()

    batches = []

    async def fake_trial(graph, docs, *, batch=None):
        batches.append(batch)
        return {"skipped": False, "entities_written": 1, "relations_written": 1}

    monkeypatch.setattr(ing, "open_graph", fake_open)
    monkeypatch.setattr(ing, "ingest_trial", fake_trial)
    ind = Indication(key="ckd", label="CKD", conditions=["Chronic Kidney Disease"])
    base = Settings()
    asyncio.run(ingest_indication(base, ind, _corpus()))
    assert [(s.hydradb_uri, s.namespace) for s in seen] == [(base.indication_hydradb_uri, "trialgraph_ckd")]
    assert set(batches) == {None}  # ingest_trial falls back to WRITE_BATCH
    asyncio.run(ingest_indication(base, ind, _corpus(), batch=100))
    assert batches[-2:] == [100, 100]


@pytest.mark.integration
@pytest.mark.skipif(not integration_node_up(), reason="the integration-test HydraDB node (make up-test) is not on 7689")
def test_ingest_indication_is_idempotent():
    key = scratch_namespace("ind")
    ind = Indication.model_construct(key=key, label="Test", conditions=["x"])
    settings = write_settings()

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
