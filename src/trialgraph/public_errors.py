"""What a user sees when an answer fails, and the per-server limits that keep one busy page from failing others.

Errors shown in the web app must name the cause in plain words and never leak internals: no Bolt URIs, file paths,
make targets, namespace or system codenames. The full exception is logged on the server.

``QuerySlots`` bounds how many answers run at once against the graph. A request that cannot get a slot within
``wait_s`` gets 503 with ``X-Busy: 1``; the UI says the server is busy and retries by itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os

from fastapi import HTTPException

log = logging.getLogger(__name__)

GRAPH_DOWN = "The graph database is not responding right now, so no answer was produced. Try again in a minute."
NO_KEY = "This server has no language model key configured, so it cannot write answers."
LLM_FAILED = "The language model service returned an error, so no answer was produced. Try again in a minute."
TIMED_OUT = "The answer took too long and was stopped. The graph may be busy; try again in a minute."
BUSY = "The server is busy answering other questions. Retrying in a few seconds."
INTERNAL = "The answer failed because of an internal error. It has been logged."


def _is_graph_error(exc: BaseException) -> bool:
    from selfgraph.errors import SelfGraphError

    if isinstance(exc, (SelfGraphError, OSError, ConnectionError)):
        return True
    mod = type(exc).__module__ or ""
    return mod.startswith("neo4j")


def public_error(exc: BaseException) -> tuple[int, str, str]:
    """(HTTP status, user-facing message, kind) for an exception raised while answering."""
    if isinstance(exc, HTTPException):
        return exc.status_code, str(exc.detail), "http"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return 504, TIMED_OUT, "timeout"
    if isinstance(exc, RuntimeError) and "LLM_API_KEY" in str(exc):
        return 503, NO_KEY, "no_key"
    if (type(exc).__module__ or "").startswith(("litellm", "anthropic", "openai", "httpx")):
        return 502, LLM_FAILED, "llm"
    if _is_graph_error(exc):
        return 503, GRAPH_DOWN, "graph"
    return 500, INTERNAL, "internal"


def raise_public(exc: BaseException) -> None:
    status, detail, kind = public_error(exc)
    if kind != "http":
        log.warning("answer failed (%s): %r", kind, exc)
    raise HTTPException(status, detail, headers={"X-Error-Kind": kind}) from exc


class QuerySlots:
    """At most ``size`` answers at once; waiters give up after ``wait_s`` with a 503 the UI retries."""

    def __init__(self, size: int, wait_s: float) -> None:
        self.size, self.wait_s = size, wait_s
        self._sem = asyncio.Semaphore(size)

    @classmethod
    def from_env(cls) -> QuerySlots:
        return cls(int(os.environ.get("TRIALGRAPH_MAX_CONCURRENT_ANSWERS", "2")),
                   float(os.environ.get("TRIALGRAPH_SLOT_WAIT_S", "20")))

    @property
    def in_use(self) -> int:
        return self.size - self._sem._value

    @contextlib.asynccontextmanager
    async def slot(self):
        try:
            await asyncio.wait_for(self._sem.acquire(), self.wait_s)
        except TimeoutError as exc:
            raise HTTPException(503, BUSY, headers={"X-Busy": "1", "Retry-After": "3"}) from exc
        try:
            yield
        finally:
            self._sem.release()


def answer_timeout_s() -> float:
    return float(os.environ.get("TRIALGRAPH_ANSWER_TIMEOUT_S", "150"))


MAX_QUESTION_CHARS = 2000


def check_question_length(question: str) -> None:
    if len(question) > MAX_QUESTION_CHARS:
        raise HTTPException(422, f"The question is {len(question):,} characters long; the limit is "
                                 f"{MAX_QUESTION_CHARS:,}. Ask about one thing at a time.")
