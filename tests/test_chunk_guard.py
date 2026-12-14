"""Chunked replace_source writes are refused when SelfGraph retires earlier chunks of a version (upstream 493d7d7a).

The guard runs the write pattern itself on a temporary embedded Kuzu store, so these tests need no server.
"""

from __future__ import annotations

import asyncio

import pytest
from selfgraph.insert import Insert

from trialgraph import ingest


@pytest.fixture(autouse=True)
def fresh_probe(monkeypatch):
    monkeypatch.setattr(ingest, "_chunk_probe", None)


def test_probe_passes_on_the_pinned_selfgraph():
    assert asyncio.run(ingest._chunked_write_keeps_every_chunk())
    asyncio.run(ingest.require_chunk_safe_selfgraph(3))


def test_a_build_that_retires_the_first_chunk_is_refused(monkeypatch):
    real = Insert.text

    async def restating(self, text, *, replace_source=False, **kw):
        # Mimic 493d7d7a: the replacing call restates the stored text, so its facts become the whole source.
        res = await real(self, text, replace_source=replace_source, **kw)
        if replace_source:
            keep = {r.id for r in res.relations}
            old = await self._c.neighbors("thing:a", direction="out", limit=10)
            for r in old.relations:
                if r.id not in keep:
                    await self._c.relations.delete(r.id)
        return res

    monkeypatch.setattr(Insert, "text", restating)
    assert not asyncio.run(ingest._chunked_write_keeps_every_chunk())
    asyncio.run(ingest.require_chunk_safe_selfgraph(1))  # a single call can't lose an earlier chunk
    with pytest.raises(RuntimeError, match="493d7d7a"):
        asyncio.run(ingest.require_chunk_safe_selfgraph(2))


def test_single_call_writes_skip_the_probe(monkeypatch):
    async def boom():
        raise AssertionError("probe should not run")

    monkeypatch.setattr(ingest, "_chunked_write_keeps_every_chunk", boom)
    asyncio.run(ingest.require_chunk_safe_selfgraph(1))


def test_install_is_recorded():
    assert ingest.selfgraph_install().startswith(("index ", "0.3.0 from "))
