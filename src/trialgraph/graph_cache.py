"""Read-through cache for the Cypher reads TrialGraph's answering path sends to HydraDB.

Profiling (30 tier_a questions) showed most of the time before the LLM call is spent re-reading a graph that
does not change between ingests: ``check_answerable`` scans every current edge of the namespace three times
per question (about 2.5 s), and PPR retrieval sends some 35 reads. The same statement with the same
parameters against the same graph returns the same rows, so caching them cannot change an answer.

Scope and safety:
- Only read statements are cached (``MATCH``/``RETURN`` with no write clause); every write runs uncached.
- Results are deep-copied on the way in and out, so a caller that mutates rows cannot change the cache.
- Identical reads already in flight share one query.
- Entries are bounded (least recently used out).
- The cache belongs to one store object: the graph handle TrialGraph answers from, which never writes.
- ``graph_version`` is the sorted (trial id, ``ingest_key``) list. ``make ingest`` changes a trial's key
  whenever it rewrites the trial, so a changed version clears the cache. The version is checked at most every
  ``check_seconds``, so answers can lag an ingest by that long.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from typing import Any

log = logging.getLogger(__name__)

_WRITE = re.compile(r"\b(CREATE|MERGE|SET|DELETE|DETACH|REMOVE|DROP|LOAD\s+CSV|FOREACH|CALL)\b", re.IGNORECASE)
_bypass: contextvars.ContextVar[bool] = contextvars.ContextVar("graph_cache_bypass", default=False)


def is_read(query: str) -> bool:
    q = query.lstrip()
    return q[:5].upper() in ("MATCH", "OPTIO", "WITH ", "UNWIN") and "RETURN" in q.upper() and not _WRITE.search(q)


def _key(query: str, params: Any) -> str:
    blob = json.dumps(params or {}, sort_keys=True, default=str)
    return hashlib.sha1(f"{query}\x00{blob}".encode()).hexdigest()


class ReadCache:
    """Wraps one store's ``_exec`` with a bounded read-through cache. Install with :meth:`install`."""

    def __init__(self, store: Any, *, max_entries: int = 4096) -> None:
        self.store = store
        self.max_entries = max_entries
        self._entries: OrderedDict[str, Any] = OrderedDict()
        self._inflight: dict[str, asyncio.Future] = {}
        self._exec = store._exec
        self.hits = 0
        self.misses = 0
        self.clears = 0

    def install(self) -> ReadCache:
        if getattr(self.store, "_graph_read_cache", None) is not None:
            return self.store._graph_read_cache
        self.store._exec = self._cached_exec
        self.store._graph_read_cache = self
        return self

    def clear(self) -> None:
        self._entries.clear()
        self.clears += 1

    def __len__(self) -> int:
        return len(self._entries)

    async def _cached_exec(self, query: str, params: Any = None):
        if _bypass.get() or not is_read(query):
            return await self._exec(query, params)
        key = _key(query, params)
        if key in self._entries:
            self.hits += 1
            self._entries.move_to_end(key)
            return self._entries[key].model_copy(deep=True)
        if key in self._inflight:
            self.hits += 1
            return (await asyncio.shield(self._inflight[key])).model_copy(deep=True)
        self.misses += 1
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            result = await self._exec(query, params)
        except BaseException as exc:
            fut.set_exception(exc)
            fut.exception()  # mark retrieved; waiting callers re-raise it themselves
            raise
        finally:
            self._inflight.pop(key, None)
        stored = result.model_copy(deep=True)
        self._entries[key] = stored
        if len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        if not fut.done():
            fut.set_result(stored)
        return result


class VersionedCache:
    """A ReadCache that clears itself when the graph's version changes, checked at most every N seconds."""

    def __init__(self, graph: Any, *, check_seconds: float = 30.0, max_entries: int = 4096) -> None:
        self.graph = graph
        self.reads = ReadCache(graph.store, max_entries=max_entries).install()
        self.check_seconds = check_seconds
        self.version: str | None = None
        self._checked = float("-inf")
        self._lock = asyncio.Lock()
        self.listeners: list = []  # callables run after a clear (for caches built on top of this one)

    def schedule_check(self) -> None:
        """Start a version check in the background when one is due; never delays the caller."""
        if time.monotonic() - self._checked >= self.check_seconds and not self._lock.locked():
            task = asyncio.ensure_future(self.ensure_fresh())
            task.add_done_callback(lambda t: t.exception() and log.warning("graph version check failed: %s",
                                                                           t.exception()))

    async def graph_version(self) -> str:
        token = _bypass.set(True)
        try:
            rows, cursor = [], None
            while True:
                page = await self.graph.entities.list(type="Trial", limit=1000, cursor=cursor)
                rows += [(e.id, (e.properties or {}).get("ingest_key", "")) for e in page.items]
                cursor = page.next_cursor
                if not cursor:
                    break
        finally:
            _bypass.reset(token)
        return hashlib.sha1(json.dumps(sorted(rows)).encode()).hexdigest()[:16]

    async def ensure_fresh(self, *, now: float | None = None) -> bool:
        """Check the graph version if the last check is older than ``check_seconds``; True when it cleared."""
        now = time.monotonic() if now is None else now
        if now - self._checked < self.check_seconds:
            return False
        async with self._lock:
            if now - self._checked < self.check_seconds:
                return False
            version = await self.graph_version()
            self._checked = now
            if self.version is not None and version != self.version:
                log.info("graph version changed (%s -> %s); clearing the read cache", self.version, version)
                self.reads.clear()
                for fn in self.listeners:
                    fn()
                self.version = version
                return True
            self.version = version
            return False
