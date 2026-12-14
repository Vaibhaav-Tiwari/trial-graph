"""Pieces every answering system shares: the answer prompt, the LLM client, token counting, citation parsing.

TrialGraph and both vector baselines call ``answer_from_context`` with the same prompt, model and
temperature (0.0). Only the numbered context differs, so accuracy differences come from retrieval.
"""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from trialgraph.config import Settings

ABSTAIN_MARKER = "INSUFFICIENT EVIDENCE"

SYSTEM_PROMPT = f"""You answer questions about ClinicalTrials.gov protocols.
Use only the numbered context below. Do not use outside knowledge.
Cite the context items that support each factual claim with their numbers, like [1] or [2][5].
When the question covers a set of trials, check every trial in the context before answering.
When the question compares two trials, give each trial's value.
An "outcome designation" means the designation of an outcome measure with posted results (the
"Outcome Measures (posted results)" section), not the outcomes registered in the protocol.
If the context does not contain enough information, reply with exactly: {ABSTAIN_MARKER}

End your reply with one line in this form:
ANSWER: <short answer>
Put the short answer on the same line as ANSWER:.
For a list, separate values with commas. For a count, give the number. For a percentage, give the number
followed by %. For a "how common" question, give the percentage of matching trials and a label. For a yes/no question, give Yes or No. For a trial, give its official title."""


def build_user_prompt(question: str, context: str, options: list[str] | None = None) -> str:
    opts = f"\nAnswer options: {', '.join(options)}" if options else ""
    return f"Context:\n{context}\n\nQuestion: {question}{opts}"


@lru_cache(maxsize=1)
def _encoding():
    import tiktoken

    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    """Tokens under cl100k_base. One counter for every system, so token budgets compare directly."""
    return len(_encoding().encode(text))


def truncate_tokens(text: str, limit: int) -> str:
    enc = _encoding()
    ids = enc.encode(text)
    return text if len(ids) <= limit else enc.decode(ids[:limit])


_CITE_RE = re.compile(r"\[(\d+(?:\s*[,;]\s*\d+)*)\]")


def cited_numbers(text: str) -> list[int]:
    """Citation numbers in order of first use. Handles [1], [1][2] and [1, 2]."""
    seen: dict[int, None] = {}
    for group in _CITE_RE.findall(text):
        for part in re.split(r"[,;]", group):
            seen.setdefault(int(part), None)
    return list(seen)


def final_answer(text: str) -> str:
    """The value on the last ``ANSWER:`` line (or the next line when it is empty); "" when there is none."""
    lines = text.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        m = re.match(r"^\s*\**ANSWER\**\s*:\**\s*(.*)$", lines[i], flags=re.IGNORECASE)
        if m:
            value = m.group(1).strip()
            if not value:
                value = next((x.strip() for x in lines[i + 1:] if x.strip()), "")
            return value
    return ""


def is_abstention(text: str) -> bool:
    """True when the final answer is the abstain marker; with no ANSWER: line, when the reply contains it.

    A reply may mention the marker while reasoning about one trial and still end with a real answer.
    """
    return ABSTAIN_MARKER in (final_answer(text) or text).upper()


@dataclass
class LLMReply:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: float
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class LLM(Protocol):
    model: str

    async def complete(self, system: str, user: str, *, cache_prefix: int = 0) -> LLMReply: ...


def supports_temperature_zero(model: str) -> bool:
    """False for models that reject any temperature but 1 (litellm's check; e.g. claude-sonnet-5-5)."""
    if not model.startswith("anthropic/"):
        return True
    from litellm.llms.anthropic.common_utils import AnthropicModelInfo

    return bool(AnthropicModelInfo._supports_sampling_params(model.split("/", 1)[1]))


class LiteLLM:
    """litellm chat completion at temperature 0, or the model's fixed sampling when it rejects 0.

    Cost comes from litellm's price table for the model.
    """

    def __init__(self, settings: Settings | None = None, *, max_tokens: int = 2000) -> None:
        self.settings = settings or Settings.from_env()
        self.api_key = self.settings.require_llm_key()
        provider = self.settings.llm_provider
        model = self.settings.llm_model
        self.model = model if "/" in model else f"{provider}/{model}"
        self.max_tokens = max_tokens
        self.temperature = 0.0 if supports_temperature_zero(self.model) else None

    async def complete(self, system: str, user: str, *, cache_prefix: int = 0) -> LLMReply:
        """``cache_prefix``: length of a leading part of ``user`` to mark for Anthropic prompt caching.

        The text the model sees is the same with or without caching; only billing and latency change.
        """
        import litellm

        if cache_prefix:
            content = [{"type": "text", "text": user[:cache_prefix], "cache_control": {"type": "ephemeral"}},
                       {"type": "text", "text": user[cache_prefix:]}]
        else:
            content = user
        start = time.perf_counter()
        resp = await litellm.acompletion(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
            **({"temperature": self.temperature} if self.temperature is not None else {}),
            max_tokens=self.max_tokens,
            api_key=self.api_key,
            num_retries=3,
        )
        latency = (time.perf_counter() - start) * 1000
        usage = resp.usage
        try:
            cost = float(litellm.completion_cost(completion_response=resp))
        except Exception:  # noqa: BLE001 - model missing from litellm's price table
            cost = float("nan")
        return LLMReply(
            text=resp.choices[0].message.content or "",
            input_tokens=int(usage.prompt_tokens),
            output_tokens=int(usage.completion_tokens),
            cost_usd=cost,
            latency_ms=latency,
            cache_read_tokens=int(getattr(usage, "cache_read_input_tokens", 0) or 0),
            cache_write_tokens=int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
        )

    async def stream(self, system: str, user: str) -> AsyncIterator[str | LLMReply]:
        """The same call as ``complete`` (model, messages, temperature, max_tokens), streamed.

        Yields text deltas as the model writes them, then one ``LLMReply`` with the full text, usage and cost.
        """
        import litellm

        start = time.perf_counter()
        resp = await litellm.acompletion(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            **({"temperature": self.temperature} if self.temperature is not None else {}),
            max_tokens=self.max_tokens,
            api_key=self.api_key,
            num_retries=3,
            stream=True,
            stream_options={"include_usage": True},
        )
        chunks, parts = [], []
        async for chunk in resp:
            chunks.append(chunk)
            delta = chunk.choices[0].delta.content if chunk.choices and chunk.choices[0].delta else None
            if delta:
                parts.append(delta)
                yield delta
        latency = (time.perf_counter() - start) * 1000
        built = litellm.stream_chunk_builder(chunks)
        usage = getattr(built, "usage", None)
        try:
            cost = float(litellm.completion_cost(completion_response=built))
        except Exception:  # noqa: BLE001 - model missing from litellm's price table
            cost = float("nan")
        yield LLMReply(
            text="".join(parts),
            input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
            cost_usd=cost,
            latency_ms=latency,
        )


async def answer_from_context(
    llm: LLM, question: str, context: str, options: list[str] | None = None, *, cache_context: bool = False
) -> LLMReply:
    """Shared answer call. With ``cache_context``, the ``Context:`` block (identical across questions) is cached."""
    user = build_user_prompt(question, context, options)
    if cache_context:
        return await llm.complete(SYSTEM_PROMPT, user, cache_prefix=len(f"Context:\n{context}\n\n"))
    return await llm.complete(SYSTEM_PROMPT, user)


async def stream_from_context(
    llm: LLM, question: str, context: str, options: list[str] | None = None
) -> AsyncIterator[str | LLMReply]:
    """``answer_from_context`` as a stream: the same prompt, yielding text deltas and then the ``LLMReply``.

    An LLM without ``stream`` (a test double) yields its whole reply as one delta.
    """
    user = build_user_prompt(question, context, options)
    if hasattr(llm, "stream"):
        async for part in llm.stream(SYSTEM_PROMPT, user):
            yield part
        return
    reply = await llm.complete(SYSTEM_PROMPT, user)
    yield reply.text
    yield reply
