"""Helpers for tests that write to the shared HydraDB node.

Every worktree's `make test` talks to the same node, so a write test must never reuse a namespace:
- two concurrent runs clearing and writing one namespace collide;
- even serially, a reused namespace keeps its source records (SelfGraph 0.3.0 cannot delete them), so a
  re-run writes texts whose source versions already exist and replace_source retires nothing.

`scratch_namespace` gives each run its own namespace; `drop_entities` clears it in a finally block.
Each run still leaves its source records in the store, and HydraDB's full-edge-scan lookups make write tests
slower as the store grows (the amendment test went from about 40 s to about 95 s).
"""

from __future__ import annotations

import os
import socket
import uuid


def hydradb_up() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 7687), timeout=1):
            return True
    except OSError:
        return False


def scratch_namespace(prefix: str) -> str:
    """A namespace no other run uses: prefix, process id, and a random suffix."""
    return f"{prefix}_{os.getpid()}_{uuid.uuid4().hex[:8]}"


async def drop_entities(graph) -> int:
    """Delete every entity in the graph's namespace (relations and evidence cascade)."""
    ids: list[str] = []
    cursor = None
    while True:
        page = await graph.entities.list(limit=1000, cursor=cursor)
        ids.extend(e.id for e in page.items)
        cursor = page.next_cursor
        if not cursor:
            break
    if ids:
        await graph.entities.delete_many(ids)
    return len(ids)


# Apps built in tests do not build the real Baseline B index at startup; /compare tests inject their own.
os.environ.setdefault("TRIALGRAPH_COMPARE_WARMUP", "0")
