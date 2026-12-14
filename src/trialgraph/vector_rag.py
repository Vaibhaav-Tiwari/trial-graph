"""Vector RAG baselines on the same protocol text, LLM and answer prompt as TrialGraph (plan section 6.4).

Both baselines index the markdown ``ingest.build_document`` renders from each frozen CT.gov record, the
same text the graph stores as its sources.

* Baseline A (``dense``): section-aware chunks, dense embeddings, top-10 cosine.
* Baseline B (``hybrid``): BM25 and dense rankings fused with Reciprocal Rank Fusion (k=60). Chunks are
  taken in fused order until the context reaches a token target, the last one trimmed at a line boundary,
  so its average retrieved tokens match TrialGraph's within 5% (tests/test_vector_fairness.py).
* Baseline C (``longctx``): a reference ceiling, not a competitor. Every chunk of every document, in
  corpus order, so the LLM sees the whole corpus. The context is identical for every question, so it is
  sent with Anthropic prompt caching. Its token count grows with the corpus.

Embeddings run locally (fastembed, ``BAAI/bge-small-en-v1.5``), so indexing and query embedding cost $0.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from trialgraph.config import Settings
from trialgraph.llm import LLM, answer_from_context, cited_numbers, count_tokens, is_abstention
from trialgraph.models import Citation

EMBED_MODEL = "BAAI/bge-small-en-v1.5"
CHUNK_TOKENS = 200
DENSE_K = 10
RRF_K = 60

Embed = Callable[[Sequence[str]], list[list[float]]]


@dataclass
class Chunk:
    nct_id: str
    section: str
    text: str  # body lines, verbatim from the document
    tokens: int = 0

    def render(self, n: int, body: str | None = None) -> str:
        return f"[{n}] {self.nct_id} > {self.section}\n{body if body is not None else self.text}"


def chunk_document(nct_id: str, markdown: str, max_tokens: int = CHUNK_TOKENS) -> list[Chunk]:
    """Split at ``##``/``###`` headings, then pack whole lines up to ``max_tokens`` per chunk.

    The document title line (``# NCT...: title``) is kept with the Identification section.
    """
    chunks: list[Chunk] = []
    section, lines = "Identification", []

    def flush() -> None:
        buf, used = [], 0
        for line in lines:
            cost = count_tokens(line)
            if buf and used + cost > max_tokens:
                chunks.append(Chunk(nct_id, section, "\n".join(buf), used))
                buf, used = [], 0
            buf.append(line)
            used += cost
        if buf:
            chunks.append(Chunk(nct_id, section, "\n".join(buf), used))

    for line in markdown.splitlines():
        if not line.strip():
            continue
        m = re.match(r"^#{2,3}\s+(.*)$", line)
        if m:
            flush()
            section, lines = m.group(1).strip(), []
        else:
            lines.append(line)
    flush()
    for c in chunks:
        c.tokens = count_tokens(c.text)
    return chunks


def corpus_documents(settings: Settings | None = None, nct_ids: list[str] | None = None) -> dict[str, str]:
    """NCT id -> current markdown document, from the committed snapshots."""
    from trialgraph.ingest import build_document

    settings = settings or Settings.from_env()
    snap_dir = settings.data_dir / "ctgov" / "snapshots"
    paths = sorted(snap_dir.glob("NCT*.json"))
    if nct_ids is not None:
        paths = [p for p in paths if p.stem in set(nct_ids)]
    return {p.stem: build_document(json.loads(p.read_text())).markdown for p in paths}


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _terms(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class BM25:
    def __init__(self, docs: Sequence[str], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.tfs = [Counter(_terms(d)) for d in docs]
        self.lens = [sum(tf.values()) for tf in self.tfs]
        self.avg = sum(self.lens) / max(len(self.lens), 1)
        df = Counter(t for tf in self.tfs for t in tf)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        q = _terms(query)
        out = []
        for tf, length in zip(self.tfs, self.lens, strict=True):
            s = 0.0
            for t in q:
                f = tf.get(t, 0)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * length / self.avg))
            out.append(s)
        return out


def fastembed_embedder(model: str = EMBED_MODEL) -> tuple[Embed, Embed]:
    """(document embedder, query embedder) backed by a local ONNX model."""
    from fastembed import TextEmbedding

    m = TextEmbedding(model)
    return (lambda texts: [list(map(float, v)) for v in m.embed(list(texts))],
            lambda texts: [list(map(float, v)) for v in m.query_embed(list(texts))])


def _normalize(v: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def rrf(rankings: Sequence[Sequence[int]], k: int = RRF_K) -> list[int]:
    """Reciprocal Rank Fusion of several rankings (lists of item indices, best first)."""
    score: dict[int, float] = {}
    for ranking in rankings:
        for rank, idx in enumerate(ranking):
            score[idx] = score.get(idx, 0.0) + 1.0 / (k + rank + 1)
    return sorted(score, key=lambda i: (-score[i], i))


@dataclass
class Retrieval:
    context: str
    items: dict[int, Citation]
    tokens: int  # count_tokens(context): the same measure TrialGraph reports for its context
    retrieval_ms: float
    chunk_ids: list[int] = field(default_factory=list)


@dataclass
class VectorRun:
    answer: str
    abstained: bool
    citations: list[Citation]
    items: dict[int, Citation]
    context: str
    retrieved_tokens: int
    latency_ms: float
    cost_usd: float
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


class VectorIndex:
    def __init__(self, chunks: list[Chunk], embed_docs: Embed, embed_query: Embed) -> None:
        self.chunks = chunks
        self.embed_query = embed_query
        start = time.perf_counter()
        texts = [f"{c.nct_id} {c.section}\n{c.text}" for c in chunks]
        self.vectors = [_normalize(v) for v in embed_docs(texts)]
        self.bm25 = BM25(texts)
        self.index_seconds = time.perf_counter() - start

    @classmethod
    def from_vectors(cls, chunks: list[Chunk], vectors: list[list[float]], embed_query: Embed) -> VectorIndex:
        """An index from already-embedded (normalized) chunk vectors, e.g. read from the disk cache."""
        self = cls.__new__(cls)
        self.chunks, self.embed_query = chunks, embed_query
        start = time.perf_counter()
        self.vectors = vectors
        self.bm25 = BM25([f"{c.nct_id} {c.section}\n{c.text}" for c in chunks])
        self.index_seconds = time.perf_counter() - start
        return self

    @classmethod
    def cached(cls, docs: dict[str, str], cache_dir: Path, embedder=None, model: str = EMBED_MODEL,
               chunk_tokens: int = CHUNK_TOKENS) -> VectorIndex:
        """``from_documents`` with the chunk vectors cached on disk, keyed by the chunk texts, the embedding model,
        the fastembed version and the chunk size: a restart with an unchanged corpus embeds nothing. The query
        embedder loads on the first query. ``embedder``: () -> (embed_docs, embed_query), for tests."""
        import hashlib
        import json
        from importlib.metadata import PackageNotFoundError, version

        chunks = [c for nct, md in sorted(docs.items()) for c in chunk_document(nct, md, chunk_tokens)]
        texts = [f"{c.nct_id} {c.section}\n{c.text}" for c in chunks]
        try:
            fe_version = version("fastembed")
        except PackageNotFoundError:
            fe_version = "none"
        key = hashlib.sha256(json.dumps({"model": model, "fastembed": fe_version, "chunk_tokens": chunk_tokens,
                                         "texts": texts}).encode()).hexdigest()[:20]
        path = Path(cache_dir) / f"{key}.json"
        loaded: list = []
        lock = threading.Lock()  # concurrent first queries load the model once

        def load():
            with lock:
                if not loaded:
                    loaded.append((embedder or (lambda: fastembed_embedder(model)))())
            return loaded[0]

        if path.is_file():
            try:
                vectors = json.loads(path.read_text())
                if len(vectors) == len(chunks):
                    return cls.from_vectors(chunks, vectors, lambda q: load()[1](q))
            except ValueError:
                pass
        embed_docs, embed_query = load()
        index = cls(chunks, embed_docs, embed_query)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(index.vectors))
        tmp.replace(path)
        return index

    @classmethod
    def from_documents(cls, docs: dict[str, str], embed_docs: Embed, embed_query: Embed,
                       chunk_tokens: int = CHUNK_TOKENS) -> VectorIndex:
        chunks = [c for nct, md in sorted(docs.items()) for c in chunk_document(nct, md, chunk_tokens)]
        return cls(chunks, embed_docs, embed_query)

    def dense_ranking(self, query: str) -> list[int]:
        q = _normalize(self.embed_query([query])[0])
        sims = [sum(a * b for a, b in zip(q, v, strict=True)) for v in self.vectors]
        return sorted(range(len(sims)), key=lambda i: (-sims[i], i))

    def bm25_ranking(self, query: str) -> list[int]:
        s = self.bm25.scores(query)
        return sorted(range(len(s)), key=lambda i: (-s[i], i))

    def _build(self, picks: list[tuple[int, str]], start: float) -> Retrieval:
        items, blocks = {}, []
        for n, (idx, body) in enumerate(picks, 1):
            c = self.chunks[idx]
            items[n] = Citation(n=n, nct_id=c.nct_id, section=c.section, text=body)
            blocks.append(c.render(n, body))
        context = "\n".join(blocks)
        return Retrieval(context, items, count_tokens(context), (time.perf_counter() - start) * 1000,
                         [i for i, _ in picks])

    def retrieve_dense(self, query: str, k: int = DENSE_K) -> Retrieval:
        """Baseline A: top-k by cosine similarity."""
        start = time.perf_counter()
        return self._build([(i, self.chunks[i].text) for i in self.dense_ranking(query)[:k]], start)

    def retrieve_all(self) -> Retrieval:
        """Baseline C: the whole corpus, every chunk in document order. Same for every question."""
        start = time.perf_counter()
        return self._build([(i, c.text) for i, c in enumerate(self.chunks)], start)

    def retrieve_hybrid(self, query: str, target_tokens: int) -> Retrieval:
        """Baseline B: RRF(BM25, dense), filled to ``target_tokens``; the last chunk is trimmed by lines."""
        start = time.perf_counter()
        picks, used = [], 0
        for idx in rrf([self.bm25_ranking(query), self.dense_ranking(query)]):
            if used >= target_tokens:
                break
            c, n = self.chunks[idx], len(picks) + 1
            cost = count_tokens(c.render(n, c.text)) + 1  # +1 for the joining newline
            if used + cost <= target_tokens:
                picks.append((idx, c.text))
                used += cost
                continue
            # Trim this chunk to the line count that lands closest to the target.
            best, best_gap, acc = None, target_tokens - used, []
            for line in c.text.splitlines():
                acc.append(line)
                gap = abs(target_tokens - used - count_tokens(c.render(n, "\n".join(acc))) - 1)
                if gap < best_gap:
                    best, best_gap = "\n".join(acc), gap
            if best is not None:
                picks.append((idx, best))
            break
        return self._build(picks, start)


async def answer_with(llm: LLM, retrieval: Retrieval, question: str,
                      options: list[str] | None = None, *, cache_context: bool = False) -> VectorRun:
    reply = await answer_from_context(llm, question, retrieval.context, options, cache_context=cache_context)
    cited = [k for k in cited_numbers(reply.text) if k in retrieval.items]
    return VectorRun(
        answer=reply.text.strip(),
        abstained=is_abstention(reply.text),
        citations=[retrieval.items[k] for k in cited],
        items=retrieval.items,
        context=retrieval.context,
        retrieved_tokens=retrieval.tokens,
        latency_ms=retrieval.retrieval_ms + reply.latency_ms,
        cost_usd=reply.cost_usd,
        input_tokens=reply.input_tokens,
        output_tokens=reply.output_tokens,
        cache_read_tokens=reply.cache_read_tokens,
        cache_write_tokens=reply.cache_write_tokens,
    )
