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
import re

from fastapi import HTTPException

log = logging.getLogger(__name__)

GRAPH_DOWN = "The graph database is not responding right now. Try again in a minute."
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


# Internal locations that must never reach a user, even inside an otherwise successful answer (an error text can
# be echoed by the model or land in a reason field): Bolt/S3 URIs, host:port pairs, server file paths. Ordinary
# http(s) links stay, because protocol text quotes them.
_URI = re.compile(r"\b(?:neo4j|bolt|neo4j\+s|bolt\+s|s3)://[^\s'\")\]]+", re.IGNORECASE)
_HOST_PORT = re.compile(r"(?<![\w/.-])(?:localhost|\d{1,3}(?:\.\d{1,3}){3}|[a-z][\w-]*(?:\.[\w-]+)*)"
                        r":(?:7[0-9]{3}|8[0-9]{3}|9[0-9]{3}|6379|5432)\b(?!\s*[/\d])", re.IGNORECASE)
_PATH = re.compile(r"(?<![\w.])/(?:Users|home|tmp|private|srv|var|opt|app)/[^\s'\")\]]*")
_STORE_ERROR = re.compile(r"HydraDB query failed|defunct connection|connection pool|ConnectionAcquisition|"
                          r"ServiceUnavailable|Unable to retrieve routing|Couldn't connect to", re.IGNORECASE)


def scrub(text: str) -> str:
    """A user-visible string with internal locations removed; a store error text becomes the plain message."""
    if not text:
        return text
    if _STORE_ERROR.search(text):
        return GRAPH_DOWN
    text = _URI.sub("[server address]", text)
    text = _PATH.sub("[server path]", text)
    return _HOST_PORT.sub("[server address]", text)


def scrub_payload(value):
    """``scrub`` applied to every string in a response body (dicts and lists walked recursively)."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {k: scrub_payload(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_payload(v) for v in value]
    return value


class StreamScrubber:
    """``scrub`` for text that arrives in chunks. Model chunks are a few tokens each, so an address can arrive as
    ``trialgraph``, ``-hydr``, ``adb``, ``:76``, ``87`` and no single chunk matches. The whole accumulated text is
    scrubbed on every chunk, and only the scrubbed text up to its last whitespace is released: a word still being
    written is held back until it is complete. Once the text reads as a store error nothing more is released;
    the final payload carries the plain message."""

    def __init__(self) -> None:
        self.raw = ""
        self.sent = ""
        self.blocked = False

    def _release(self, final: bool) -> str:
        if self.blocked:
            return ""
        clean = scrub(self.raw)
        if _STORE_ERROR.search(self.raw):
            self.blocked = True
            return ""
        cut = len(clean) if final else max(clean.rfind(" "), clean.rfind("\n")) + 1
        safe = clean[:cut]
        if not safe.startswith(self.sent):  # scrubbing changed text already sent: hold the rest for the payload
            self.blocked = True
            return ""
        delta, self.sent = safe[len(self.sent):], safe
        return delta

    def feed(self, chunk: str) -> str:
        self.raw += chunk
        return self._release(final=False)

    def flush(self) -> str:
        return self._release(final=True)
