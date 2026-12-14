"""Shared answer models. graph_rag.answer() returns GraphAnswer; the API and UI render it."""

from __future__ import annotations

from pydantic import BaseModel, Field


class Citation(BaseModel):
    """One numbered evidence span. ``n`` matches the ``[n]`` marker in the answer text."""

    n: int
    nct_id: str
    section: str
    text: str


class PathEdge(BaseModel):
    """One typed graph edge the answer relied on."""

    src_id: str
    src_type: str
    src_label: str
    rel_type: str
    dst_id: str
    dst_type: str
    dst_label: str


class GraphAnswer(BaseModel):
    answer: str
    abstained: bool = False
    abstain_reason: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    path: list[PathEdge] = Field(default_factory=list)
    retrieved_tokens: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    # Trials with at least one numbered item in the context the LLM saw (not only the cited ones).
    trials_in_context: list[str] = Field(default_factory=list)
    # Set when a W3.4 aggregate template answered: what was computed from the graph (intent, template ids, the
    # computed answer and the result rows with their member trials). These are counts, not protocol citations.
    computed: dict | None = None
    # Set when routing is on but its counting tables could not be loaded: the answer took the normal path.
    routing_note: str | None = None
