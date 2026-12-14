"""Read-through Cypher cache, its version-based invalidation, and the latency changes in TrialGraphQA."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace as NS

import pytest
from selfgraph.models import CypherResult

from trialgraph.graph_cache import ReadCache, VersionedCache, is_read
from trialgraph.graph_rag import TrialGraphQA

SCAN = "MATCH (a:Entity {ns: $ns})-[r:RELATES]->(b:Entity) WHERE NOT r.is_current <> true RETURN r.doc AS doc"


def run(coro):
    return asyncio.run(coro)


class FakeStore:
    """Counts statements; returns a fresh result per call so mutations are visible."""

    def __init__(self, delay: float = 0.0, fail: int = 0):
        self.calls: list[str] = []
        self.delay = delay
        self.fail = fail

    async def _exec(self, query, params=None):
        self.calls.append(query)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            self.fail -= 1
            raise RuntimeError("store down")
        return CypherResult(columns=["doc"], rows=[{"doc": {"q": query, "p": dict(params or {})}}])


def test_is_read_accepts_reads_and_rejects_writes():
    assert is_read(SCAN)
    assert is_read("OPTIONAL MATCH (n) RETURN n")
    for q in ("MATCH (n {id: $i}) SET n.doc = $d RETURN n", "MATCH (n) DETACH DELETE n",
              "CREATE (n:Entity) RETURN n", "MERGE (n:K {k: $k}) RETURN n", "MATCH (n) REMOVE n:X RETURN n",
              "MATCH (n) RETURN n.doc", "UNWIND $rows AS r CREATE (n) RETURN n"):
        assert is_read(q) is (q == "MATCH (n) RETURN n.doc"), q


def test_reads_are_cached_and_writes_are_not():
    store = FakeStore()
    cache = ReadCache(store).install()

    async def go():
        a = await store._exec(SCAN, {"ns": "x"})
        b = await store._exec(SCAN, {"ns": "x"})
        await store._exec(SCAN, {"ns": "other"})
        await store._exec("MATCH (n {id: $i}) SET n.doc = $d RETURN n", {"i": 1})
        await store._exec("MATCH (n {id: $i}) SET n.doc = $d RETURN n", {"i": 1})
        return a, b

    a, b = run(go())
    assert a.rows == b.rows
    assert store.calls.count(SCAN) == 2  # one per distinct params
    assert sum("SET" in c for c in store.calls) == 2  # writes always run
    assert (cache.hits, cache.misses) == (1, 2)


def test_cached_results_are_isolated_from_callers():
    store = FakeStore()
    ReadCache(store).install()

    async def go():
        first = await store._exec(SCAN, {"ns": "x"})
        first.rows[0]["doc"]["q"] = "mutated by a caller"
        return await store._exec(SCAN, {"ns": "x"})

    assert run(go()).rows[0]["doc"]["q"] == SCAN


def test_identical_reads_in_flight_share_one_query():
    store = FakeStore(delay=0.05)
    cache = ReadCache(store).install()

    async def go():
        return await asyncio.gather(*(store._exec(SCAN, {"ns": "x"}) for _ in range(5)))

    results = run(go())
    assert store.calls.count(SCAN) == 1 and len(results) == 5
    assert cache.misses == 1 and cache.hits == 4


def test_failures_are_not_cached_and_reach_every_waiter():
    store = FakeStore(delay=0.02, fail=1)
    ReadCache(store).install()

    async def go():
        out = await asyncio.gather(*(store._exec(SCAN, {}) for _ in range(3)), return_exceptions=True)
        again = await store._exec(SCAN, {})
        return out, again

    out, again = run(go())
    assert all(isinstance(x, RuntimeError) for x in out)
    assert again.rows and store.calls.count(SCAN) == 2  # retried after the failure


def test_cache_is_bounded_least_recently_used_first():
    store = FakeStore()
    cache = ReadCache(store, max_entries=2).install()

    async def go():
        await store._exec(SCAN, {"n": 1})
        await store._exec(SCAN, {"n": 2})
        await store._exec(SCAN, {"n": 1})  # 1 becomes most recent
        await store._exec(SCAN, {"n": 3})  # evicts 2
        await store._exec(SCAN, {"n": 1})
        await store._exec(SCAN, {"n": 2})

    run(go())
    assert len(cache) == 2
    assert len(store.calls) == 4  # n=1, n=2, n=3, then n=2 again


def test_install_is_idempotent():
    store = FakeStore()
    first = ReadCache(store).install()
    assert ReadCache(store).install() is first


class VersionGraph:
    """A graph whose Trial ingest keys can change, with a caching FakeStore underneath."""

    def __init__(self):
        self.store = FakeStore()
        self.keys = {"trial:a": "k1", "trial:b": "k2"}
        self.version_reads = 0
        self.entities = NS(list=self._list)

    async def _list(self, type=None, limit=1000, cursor=None):
        self.version_reads += 1
        items = [NS(id=i, properties={"ingest_key": k}) for i, k in self.keys.items()]
        return NS(items=items, next_cursor=None)


def test_version_change_clears_cache_and_runs_listeners():
    graph = VersionGraph()
    cache = VersionedCache(graph, check_seconds=30)
    cleared = []
    cache.listeners.append(lambda: cleared.append(1))

    async def go():
        assert await cache.ensure_fresh(now=0) is False  # first check records the version
        await graph.store._exec(SCAN, {})
        assert len(cache.reads) == 1
        assert await cache.ensure_fresh(now=10) is False  # within the window: no version read
        assert graph.version_reads == 1
        graph.keys["trial:b"] = "k2-reingested"
        assert await cache.ensure_fresh(now=10) is False  # still within the window
        assert await cache.ensure_fresh(now=31) is True  # due: version changed, cache cleared
        assert len(cache.reads) == 0 and cleared == [1]
        assert await cache.ensure_fresh(now=62) is False  # unchanged since

    run(go())
    assert graph.version_reads == 3


def test_version_read_bypasses_the_cache():
    graph = VersionGraph()
    cache = VersionedCache(graph)

    async def go():
        await cache.graph_version()
        await cache.graph_version()

    run(go())
    assert len(cache.reads) == 0  # entities.list on the fake never reaches the store, and nothing was cached


def test_schedule_check_does_not_block():
    graph = VersionGraph()
    cache = VersionedCache(graph, check_seconds=0)

    async def go():
        t = time.perf_counter()
        cache.schedule_check()
        elapsed = time.perf_counter() - t
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return elapsed

    assert run(go()) < 0.01
    assert graph.version_reads == 1


# TrialGraphQA latency changes


class SlowGraph:
    """Gate and PPR each take 0.2 s; search counts calls."""

    def __init__(self, verdict="partial"):
        self.verdict = verdict
        self.searches = 0
        self.ppr_cancelled = False
        self.entities = NS(list=self._list)
        self.relations = NS(evidence=self._evidence)

    async def _list(self, type=None, limit=1000, cursor=None):
        return NS(items=[NS(id=f"trial:nct{i}") for i in range(13)], next_cursor=None)

    async def _evidence(self, rid, limit=1):
        return NS(items=[])

    async def check_answerable(self, question, depth=3, as_of=None):
        await asyncio.sleep(0.2)
        return NS(verdict=self.verdict, missing=["x"], terms=[])

    async def retrieve(self, question, **kw):
        try:
            await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            self.ppr_cancelled = True
            raise
        return NS(evidence=[])

    async def neighbors(self, trial_id, **kw):
        return NS(relations=[], neighbors=[], start=None)

    async def search(self, query, kinds=None, k=20, as_of=None):
        self.searches += 1
        await asyncio.sleep(0.05)
        return NS(hits=[])


class OneLineLLM:
    model = "fake"

    async def complete(self, system, user, *, cache_prefix=0):
        from trialgraph.llm import LLMReply

        return LLMReply(text="ANSWER: x", input_tokens=1, output_tokens=1, cost_usd=0.0, latency_ms=0.0)


def test_gate_and_ppr_run_concurrently():
    from trialgraph.llm import count_tokens

    count_tokens("load the tokenizer outside the timed span")
    qa = TrialGraphQA(SlowGraph(), OneLineLLM())

    async def go():
        t = time.perf_counter()
        await qa.run("Which intervention types appear?")
        return time.perf_counter() - t

    assert run(go()) < 0.35  # serial would be at least 0.4 s


def test_abstaining_gate_cancels_ppr():
    graph = SlowGraph(verdict="not_answerable")
    qa = TrialGraphQA(graph, OneLineLLM())

    async def go():
        r = await qa.run("What is the capital of France?")
        await asyncio.sleep(0.01)
        return r

    r = run(go())
    assert r.answer.abstained and graph.ppr_cancelled


def test_start_date_lines_single_flight():
    graph = SlowGraph()
    qa = TrialGraphQA(graph, OneLineLLM())

    async def go():
        return await asyncio.gather(*(qa.start_date_lines(None) for _ in range(13)))

    assert len(run(go())) == 13
    assert graph.searches == 1


def test_start_date_failure_is_retried():
    graph = SlowGraph()
    qa = TrialGraphQA(graph, OneLineLLM())
    real = graph.search

    async def flaky(*a, **k):
        if graph.searches == 0:
            graph.searches += 1
            raise RuntimeError("timeout")
        return await real(*a, **k)

    graph.search = flaky

    async def go():
        with pytest.raises(RuntimeError):
            await qa.start_date_lines(None)
        return await qa.start_date_lines(None)

    assert run(go()) == {}
    assert graph.searches == 2
