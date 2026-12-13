"""Baseline D: LightRAG (HKUDS/LightRAG, lightrag-hku) used for retrieval only.

An open-source GraphRAG system on the same corpus, embeddings, LLM and answer prompt as the other systems:

* Corpus: the 13 documents ``ingest.build_document`` renders. Each is packed into chunks of whole lines up
  to 450 tokens and inserted with ``LightRAG.ainsert_custom_chunks``, so every chunk LightRAG returns is
  verbatim protocol text. LightRAG's own chunker cuts at 1200 tokens mid-line, which would fail citation
  grounding regardless of retrieval, and the custom-chunk path refuses chunks over the embedding model's
  512-token limit. The 200-token chunks Baselines A and B use would cost about 4x more to index: each
  chunk costs two extraction calls with a ~1,900-token prompt.
* Indexing: LightRAG's entity/relation extraction prompts, run on the configured LLM through ``LightRAGLLM``,
  which applies the shared temperature rule and records every call's tokens and cost.
* Embeddings: local ``BAAI/bge-small-en-v1.5`` (fastembed), as in Baselines A and B.
* Retrieval: ``aquery_data`` in ``mix`` mode (knowledge-graph entities and relations plus vector chunks), the
  mode the LightRAG README recommends as the default and best in general. It also suits these questions,
  which mostly aggregate across trials and need both graph facts and the source text. ``aquery_data``
  returns what LightRAG would send its answer LLM, without generating an answer. Its one query-time LLM
  call (keyword extraction) is billed to the question.
* Answering: ``llm.answer_from_context`` with the shared prompt, options and model, so only retrieval differs.

The context is not token-matched to TrialGraph; LightRAG's default token limits apply. Entity and relation
descriptions are written by the extraction LLM, not quoted from the protocol, so answers citing them fail
the verbatim citation-grounding check.

Nothing here touches HydraDB. The index lives under ``data/cache/lightrag/<corpus fingerprint>/`` (gitignored),
or under ``$TRIALGRAPH_LIGHTRAG_DIR`` so several worktrees share one index.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from trialgraph.config import Settings
from trialgraph.llm import LLM, answer_from_context, count_tokens, is_abstention, supports_temperature_zero
from trialgraph.models import Citation
from trialgraph.vector_rag import (
    EMBED_MODEL,
    Chunk,
    Retrieval,
    VectorRun,
    corpus_documents,
    fastembed_embedder,
)

MODE = "mix"
EMBED_DIM = 384
EMBED_MAX_TOKENS = 512
EXTRACT_MAX_TOKENS = 4000
INDEX_BUDGET_USD = 10.0  # hard stop for the one-time extraction build
SEP = "<SEP>"
# bge-small-en-v1.5 takes 512 tokens and ainsert_custom_chunks refuses longer chunks; 450 cl100k tokens
# leaves room for the two tokenizers counting differently.
CHUNK_TOKENS = 450

Complete = Callable[..., Awaitable[str]]


def lightrag_version() -> str:
    from importlib.metadata import version

    return version("lightrag-hku")


@dataclass
class LLMCall:
    role: str  # "keywords" for query-time keyword extraction, otherwise "index"
    input_tokens: int
    output_tokens: int
    cost_usd: float
    kwargs: list[str]  # keyword arguments LightRAG passed, recorded for the report


@dataclass
class IndexStats:
    documents: int
    chunks: int
    entities: int
    relations: int
    extract_calls: int
    extract_input_tokens: int
    extract_output_tokens: int
    extract_cost_usd: float
    index_seconds: float
    lightrag_version: str
    llm_model: str
    llm_temperature: float | None
    lightrag_llm_kwargs: list[str]
    mode: str = MODE
    chunking: str = f"whole lines packed to {CHUNK_TOKENS} tokens (embedding limit 512), no overlap"
    embedding: str = EMBED_MODEL
    built_now: bool = False

    # Names eval_runner reads.
    @property
    def cost_usd(self) -> float:
        return self.extract_cost_usd

    @property
    def seconds(self) -> float:
        return self.index_seconds

    @property
    def model(self) -> str:
        return self.llm_model

    @property
    def embedding_model(self) -> str:
        return self.embedding

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class LightRAGLLM:
    """The ``llm_model_func`` LightRAG calls: litellm on the configured model, usage recorded per call.

    ``response_format`` is dropped: Anthropic models take no JSON mode, and LightRAG parses the JSON text.
    """

    def __init__(self, settings: Settings, complete: Complete | None = None,
                 index_budget_usd: float = INDEX_BUDGET_USD) -> None:
        provider, model = settings.llm_provider, settings.llm_model
        self.model = model if "/" in model else f"{provider}/{model}"
        self.temperature = 0.0 if supports_temperature_zero(self.model) else None
        self.api_key = settings.llm_api_key
        self._complete = complete
        self.calls: list[LLMCall] = []
        self.kwargs_seen: set[str] = set()
        self.index_budget_usd = index_budget_usd

    def index_cost(self) -> float:
        return sum(c.cost_usd for c in self.calls if c.role == "index")

    async def __call__(self, prompt: str, system_prompt: str | None = None, history_messages=None,
                       keyword_extraction: bool = False, **kwargs: Any) -> str:
        self.kwargs_seen.update(kwargs)
        # LightRAG 1.5.8 sends query keyword extraction without keyword_extraction=True; its prompt asks for
        # high_level_keywords, which no indexing prompt does.
        role = "keywords" if keyword_extraction or "high_level_keywords" in prompt else "index"
        if role == "index" and self.index_cost() > self.index_budget_usd:
            raise RuntimeError(f"LightRAG indexing passed its ${self.index_budget_usd:.2f} budget; stopping")
        messages = ([{"role": "system", "content": system_prompt}] if system_prompt else [])
        messages += list(history_messages or []) + [{"role": "user", "content": prompt}]
        if self._complete is not None:  # tests
            text = await self._complete(messages=messages, role=role)
            self.calls.append(LLMCall(role, count_tokens(prompt), count_tokens(text), 0.0, sorted(kwargs)))
            return text
        import litellm

        resp = await litellm.acompletion(
            model=self.model, messages=messages, max_tokens=int(kwargs.get("max_tokens") or EXTRACT_MAX_TOKENS),
            **({"temperature": self.temperature} if self.temperature is not None else {}),
            api_key=self.api_key, num_retries=3,
        )
        try:
            cost = float(litellm.completion_cost(completion_response=resp))
        except Exception:  # noqa: BLE001 - model missing from litellm's price table
            cost = float("nan")
        self.calls.append(LLMCall(role, int(resp.usage.prompt_tokens), int(resp.usage.completion_tokens), cost,
                                  sorted(kwargs)))
        return resp.choices[0].message.content or ""


def _embedder():
    """LightRAG embedding function over the same local fastembed model the vector baselines use."""
    import numpy as np
    from lightrag.utils import wrap_embedding_func_with_attrs

    embed_docs, _ = fastembed_embedder(EMBED_MODEL)

    @wrap_embedding_func_with_attrs(embedding_dim=EMBED_DIM, max_token_size=EMBED_MAX_TOKENS, model_name=EMBED_MODEL)
    async def embed(texts: list[str]) -> np.ndarray:
        return np.array(await asyncio.to_thread(embed_docs, texts), dtype=np.float32)

    return embed


def pack_lines(nct_id: str, markdown: str, max_tokens: int = CHUNK_TOKENS) -> list[Chunk]:
    """Pack a document's non-empty lines, headings included, into chunks of at most ``max_tokens``.

    A chunk's section is the last heading at or before its first line, so a cited chunk names where it starts.
    """
    chunks: list[Chunk] = []
    buf: list[str] = []
    used, section, start_section = 0, "Identification", "Identification"
    for line in markdown.splitlines():
        if not line.strip():
            continue
        cost = count_tokens(line) + 1
        if buf and used + cost > max_tokens:
            chunks.append(Chunk(nct_id, start_section, "\n".join(buf), count_tokens("\n".join(buf))))
            buf, used = [], 0
        if line.startswith(("## ", "### ")):
            section = line.lstrip("#").strip()
        if not buf:
            start_section = section
        buf.append(line)
        used += cost
    if buf:
        chunks.append(Chunk(nct_id, start_section, "\n".join(buf), count_tokens("\n".join(buf))))
    return chunks


def chunk_text(c: Chunk) -> str:
    """What LightRAG stores for a chunk: a ``NCT > section`` header line, then the verbatim body."""
    return f"{c.nct_id} > {c.section}\n{c.text}"


def corpus_chunks(docs: dict[str, str]) -> dict[str, list[Chunk]]:
    return {nct: pack_lines(nct, md) for nct, md in sorted(docs.items())}


def corpus_fingerprint(chunks: dict[str, list[Chunk]], model: str) -> str:
    payload = json.dumps([model, lightrag_version(), {n: [chunk_text(c) for c in cs] for n, cs in chunks.items()}],
                         sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def render_context(data: dict[str, Any], chunk_info: dict[str, Chunk],
                   chunk_ids: dict[str, str]) -> tuple[str, dict[int, Citation]]:
    """Number LightRAG's entities, relations, then chunks as ``[n]`` items.

    ``chunk_info`` maps stored chunk text to its Chunk, ``chunk_ids`` maps LightRAG chunk ids to that text.
    A graph item's nct_id is the first trial (by NCT id) among its source chunks.
    """
    items: dict[int, Citation] = {}
    blocks: list[str] = []

    def trial_of(source_id: str) -> str:
        ncts = sorted({chunk_info[chunk_ids[s]].nct_id for s in (source_id or "").split(SEP)
                       if s in chunk_ids and chunk_ids[s] in chunk_info})
        return ncts[0] if ncts else ""

    for e in data.get("entities", []):
        n = len(items) + 1
        text = f"{e['entity_name']} ({e.get('entity_type', '')}): {e.get('description', '')}"
        items[n] = Citation(n=n, nct_id=trial_of(e.get("source_id", "")), section="LightRAG entity", text=text)
        blocks.append(f"[{n}] entity {text}")
    for r in data.get("relationships", []):
        n = len(items) + 1
        text = f"{r['src_id']} -> {r['tgt_id']} ({r.get('keywords', '')}): {r.get('description', '')}"
        items[n] = Citation(n=n, nct_id=trial_of(r.get("source_id", "")), section="LightRAG relation", text=text)
        blocks.append(f"[{n}] relation {text}")
    for ch in data.get("chunks", []):
        c = chunk_info.get(ch.get("content", ""))
        if c is None:  # not one of ours; keep it visible but unattributed
            n = len(items) + 1
            items[n] = Citation(n=n, nct_id="", section="LightRAG chunk", text=ch.get("content", ""))
            blocks.append(f"[{n}] {ch.get('content', '')}")
            continue
        n = len(items) + 1
        items[n] = Citation(n=n, nct_id=c.nct_id, section=c.section, text=c.text)
        blocks.append(c.render(n))
    return "\n".join(blocks), items


class LightRAGBaseline:
    def __init__(self, rag: Any, llm: LightRAGLLM, stats: IndexStats, chunk_info: dict[str, Chunk],
                 chunk_ids: dict[str, str]) -> None:
        self.rag, self.llm, self.stats = rag, llm, stats
        self.chunk_info, self.chunk_ids = chunk_info, chunk_ids
        # Keyword-extraction cost is attributed by diffing the call log, so retrievals run one at a time.
        self._retrieve_lock = asyncio.Lock()

    @classmethod
    async def open(cls, settings: Settings | None = None, *, complete: Complete | None = None,
                   embedding_func: Any = None, working_dir: Path | None = None,
                   nct_ids: list[str] | None = None, lightrag_kwargs: dict[str, Any] | None = None,
                   ) -> LightRAGBaseline:
        """Load the index for the current corpus, building it first if needed. Never writes to HydraDB."""
        from lightrag import LightRAG
        from lightrag.utils import sanitize_text_for_encoding
        from lightrag.utils_pipeline import make_custom_chunk_id

        settings = settings or Settings.from_env()
        if complete is None:
            settings.require_llm_key()
        llm = LightRAGLLM(settings, complete)
        chunks = corpus_chunks(corpus_documents(settings, nct_ids))
        fp = corpus_fingerprint(chunks, llm.model)
        # TRIALGRAPH_LIGHTRAG_DIR lets every worktree share one paid-for index; the fingerprint keys the corpus.
        root = Path(os.environ.get("TRIALGRAPH_LIGHTRAG_DIR") or settings.cache_dir / "lightrag")
        wd = working_dir or root / fp
        wd.mkdir(parents=True, exist_ok=True)
        rag = LightRAG(
            working_dir=str(wd),
            llm_model_func=llm,
            llm_model_name=llm.model,
            embedding_func=embedding_func or _embedder(),
            enable_llm_cache=False,  # query-time calls are billed every time, as for the other systems
            enable_llm_cache_for_entity_extract=True,  # a re-run of the build does not re-bill extraction
            **(lightrag_kwargs or {}),
        )
        await rag.initialize_storages()

        chunk_info: dict[str, Chunk] = {}
        chunk_ids: dict[str, str] = {}
        for nct, cs in chunks.items():
            for c in cs:
                text = sanitize_text_for_encoding(chunk_text(c))
                chunk_info[text] = c
                chunk_ids[make_custom_chunk_id(nct, text)] = text

        stats_path = wd / "index_stats.json"
        if stats_path.is_file():
            stats = IndexStats(**json.loads(stats_path.read_text()))
        else:
            start = time.perf_counter()
            for nct, cs in chunks.items():
                await rag.ainsert_custom_chunks(
                    "\n".join(chunk_text(c) for c in cs), [chunk_text(c) for c in cs], doc_id=nct)
            seconds = time.perf_counter() - start
            entities, relations = await _graph_counts(rag)
            calls = [c for c in llm.calls if c.role == "index"]
            stats = IndexStats(
                documents=len(chunks), chunks=sum(len(cs) for cs in chunks.values()),
                entities=entities, relations=relations, extract_calls=len(calls),
                extract_input_tokens=sum(c.input_tokens for c in calls),
                extract_output_tokens=sum(c.output_tokens for c in calls),
                extract_cost_usd=sum(c.cost_usd for c in calls), index_seconds=round(seconds, 1),
                lightrag_version=lightrag_version(), llm_model=llm.model, llm_temperature=llm.temperature,
                lightrag_llm_kwargs=sorted(llm.kwargs_seen),
            )
            stats_path.write_text(json.dumps(stats.as_dict(), indent=2, sort_keys=True) + "\n")
            stats.built_now = True
        return cls(rag, llm, stats, chunk_info, chunk_ids)

    async def retrieve(self, question: str) -> tuple[Retrieval, float]:
        """Numbered LightRAG context for one question, and the cost of its keyword-extraction call."""
        from lightrag import QueryParam

        async with self._retrieve_lock:
            before = len(self.llm.calls)
            start = time.perf_counter()
            result = await self.rag.aquery_data(question, param=QueryParam(mode=MODE, enable_rerank=False))
            ms = (time.perf_counter() - start) * 1000
            cost = sum(c.cost_usd for c in self.llm.calls[before:])
        if result.get("status") != "success":
            raise RuntimeError(f"LightRAG retrieval failed: {result.get('message')}")
        context, items = render_context(result.get("data", {}), self.chunk_info, self.chunk_ids)
        return Retrieval(context, items, count_tokens(context), ms), cost

    async def answer(self, llm: LLM, question: str, options: list[str] | None = None) -> VectorRun:
        from trialgraph.llm import cited_numbers

        retrieval, keyword_cost = await self.retrieve(question)
        reply = await answer_from_context(llm, question, retrieval.context, options)
        cited = [k for k in cited_numbers(reply.text) if k in retrieval.items]
        return VectorRun(
            answer=reply.text.strip(), abstained=is_abstention(reply.text),
            citations=[retrieval.items[k] for k in cited], items=retrieval.items, context=retrieval.context,
            retrieved_tokens=retrieval.tokens, latency_ms=retrieval.retrieval_ms + reply.latency_ms,
            cost_usd=reply.cost_usd + keyword_cost, input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens, cache_read_tokens=reply.cache_read_tokens,
            cache_write_tokens=reply.cache_write_tokens,
        )

    async def close(self) -> None:
        await self.rag.finalize_storages()


async def _graph_counts(rag: Any) -> tuple[int, int]:
    graph = rag.chunk_entity_relation_graph
    labels = await graph.get_all_labels()
    edges = await graph.get_all_edges() if hasattr(graph, "get_all_edges") else []
    return len(labels), len(edges)



# Module-level interface used by eval_runner: one shared instance per process.
_BASE: LightRAGBaseline | None = None
_BASE_LOCK = asyncio.Lock()


async def _instance(settings: Settings | None = None) -> LightRAGBaseline:
    global _BASE
    async with _BASE_LOCK:
        if _BASE is None:
            _BASE = await LightRAGBaseline.open(settings)
        return _BASE


async def build_index(settings: Settings | None = None) -> IndexStats:
    """Load the index for the current corpus, building it first if needed. Async: LightRAG's API is async."""
    return (await _instance(settings)).stats


async def answer(question: str, options: list[str] | None = None, *, llm: LLM,
                 settings: Settings | None = None) -> VectorRun:
    """Retrieve with LightRAG, answer with the shared prompt on ``llm``; cost includes keyword extraction."""
    return await (await _instance(settings)).answer(llm, question, options)


async def close() -> None:
    global _BASE
    async with _BASE_LOCK:
        if _BASE is not None:
            await _BASE.close()
            _BASE = None
