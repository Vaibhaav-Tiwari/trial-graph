"""LightRAG baseline (Baseline D) with a fake LLM and embedder: no network, no API key, no HydraDB."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re

import numpy as np
import pytest

from trialgraph.config import Settings
from trialgraph.lightrag_baseline import (
    CHUNK_TOKENS,
    EMBED_DIM,
    LightRAGBaseline,
    LightRAGLLM,
    chunk_text,
    pack_lines,
    render_context,
)
from trialgraph.llm import LLMReply, count_tokens
from trialgraph.models import Citation
from trialgraph.vector_rag import Chunk, corpus_documents

NCT = "NCT01279954"
D = "<|#|>"


def test_pack_lines_keeps_every_line_verbatim_and_in_order():
    md = corpus_documents(nct_ids=[NCT])[NCT]
    chunks = pack_lines(NCT, md)
    assert len(chunks) > 1
    assert all(c.tokens <= CHUNK_TOKENS for c in chunks)
    packed = [line for c in chunks for line in c.text.splitlines()]
    assert packed == [line for line in md.splitlines() if line.strip()]
    assert chunks[0].section == "Identification"
    assert all(c.nct_id == NCT for c in chunks)


def test_render_context_numbers_graph_items_then_chunks():
    c1 = Chunk(NCT, "Interventions", "- Intervention: Abatacept (type: Drug)")
    c2 = Chunk("NCT06127823", "Eligibility", "- Sex: Female")
    info = {chunk_text(c1): c1, chunk_text(c2): c2}
    ids = {"chunk-a": chunk_text(c1), "chunk-b": chunk_text(c2)}
    data = {
        "entities": [{"entity_name": "Abatacept", "entity_type": "Drug", "description": "A drug.",
                      "source_id": "chunk-b<SEP>chunk-a"}],
        "relationships": [{"src_id": NCT, "tgt_id": "Abatacept", "keywords": "uses",
                           "description": "The trial uses abatacept.", "source_id": "chunk-a"}],
        "chunks": [{"content": chunk_text(c1)}, {"content": "some other text"}],
    }
    context, items = render_context(data, info, ids)
    assert [i.section for i in items.values()] == ["LightRAG entity", "LightRAG relation", "Interventions",
                                                   "LightRAG chunk"]
    assert items[1].nct_id == NCT  # first trial by NCT id among the entity's source chunks
    assert items[3] == Citation(n=3, nct_id=NCT, section="Interventions", text=c1.text)
    assert items[4].nct_id == ""
    assert context.splitlines()[0] == "[1] entity Abatacept (Drug): A drug."
    assert f"[3] {NCT} > Interventions" in context


def test_budget_guard_stops_index_calls():
    async def complete(messages, role):
        return ""

    llm = LightRAGLLM(Settings(), complete, index_budget_usd=0.0)
    llm.calls.append(type("C", (), {"role": "index", "cost_usd": 0.5})())
    with pytest.raises(RuntimeError, match="budget"):
        asyncio.run(llm("extract this"))


def _fake_extraction(text: str) -> str:
    """LightRAG-format extraction for one chunk: the trial entity plus each intervention it names."""
    nct = re.search(r"NCT\d{8}", text).group(0)
    out = [f"entity{D}{nct}{D}Trial{D}Clinical trial {nct}."]
    for drug in re.findall(r"Intervention: ([^(]+?) \(type", text):
        out.append(f"entity{D}{drug}{D}Intervention{D}{drug} is tested in {nct}.")
        out.append(f"relation{D}{nct}{D}{drug}{D}uses{D}{nct} uses {drug}.")
    return "\n".join(out) + "\n<|COMPLETE|>"


class FakeAnswerLLM:
    model = "fake/answer"

    def __init__(self) -> None:
        self.users: list[str] = []

    async def complete(self, system, user, *, cache_prefix=0):
        self.users.append(user)
        n = next(int(m) for m in re.findall(r"^\[(\d+)\] " + NCT + " >", user, flags=re.MULTILINE))
        return LLMReply(text=f"Abatacept [{n}].\nANSWER: Drug", input_tokens=10, output_tokens=5,
                        cost_usd=0.01, latency_ms=1.0)


# Random fake embeddings never reach LightRAG's default 0.2 cosine threshold; real bge vectors do.
LOOSE = {"vector_db_storage_cls_kwargs": {"cosine_better_than_threshold": -1.0}}


def test_end_to_end_with_fakes(tmp_path):
    from lightrag.utils import wrap_embedding_func_with_attrs

    @wrap_embedding_func_with_attrs(embedding_dim=EMBED_DIM, max_token_size=512, model_name="fake")
    async def embed(texts):
        rows = []
        for t in texts:
            seed = int(hashlib.sha256(t.encode()).hexdigest()[:8], 16)
            rows.append(np.random.default_rng(seed).standard_normal(EMBED_DIM))
        return np.array(rows, dtype=np.float32)

    roles: list[str] = []

    async def complete(messages, role):
        roles.append(role)
        prompt = messages[-1]["content"]
        if role == "keywords":
            assert "high_level_keywords" in prompt
            return json.dumps({"high_level_keywords": ["intervention"], "low_level_keywords": ["Abatacept", NCT]})
        if "---Input Text---" in prompt or "Input Text" in prompt:
            return _fake_extraction(prompt)
        return ""

    async def run():
        settings = Settings()
        base = await LightRAGBaseline.open(settings, complete=complete, embedding_func=embed,
                                           working_dir=tmp_path / "idx", nct_ids=[NCT], lightrag_kwargs=LOOSE)
        try:
            assert base.stats.built_now and base.stats.documents == 1
            assert base.stats.entities >= 2 and base.stats.relations >= 1
            assert base.stats.extract_calls == sum(r == "index" for r in roles)
            llm = FakeAnswerLLM()
            run = await base.answer(llm, "Which intervention does NCT01279954 use?", ["DRUG", "OTHER"])
            assert run.answer.endswith("ANSWER: Drug")
            assert run.citations and run.citations[0].nct_id == NCT
            assert run.retrieved_tokens == count_tokens(run.context)
            assert "Answer options: DRUG, OTHER" in llm.users[0]  # the shared prompt carries the options
            assert "keywords" in roles  # query-time keyword extraction went through our LLM wrapper
            assert any(i.section == "LightRAG entity" for i in run.items.values())
        finally:
            await base.close()
        # A second open reuses the stored index without extraction calls.
        before = sum(r == "index" for r in roles)
        again = await LightRAGBaseline.open(settings, complete=complete, embedding_func=embed,
                                            working_dir=tmp_path / "idx", nct_ids=[NCT], lightrag_kwargs=LOOSE)
        try:
            assert not again.stats.built_now
            assert sum(r == "index" for r in roles) == before
        finally:
            await again.close()

    asyncio.run(run())


def test_module_interface_uses_one_instance(monkeypatch):
    import trialgraph.lightrag_baseline as lb

    opened = []

    class Fake:
        stats = "stats"

        async def answer(self, llm, question, options):
            return (llm, question, options)

        async def close(self):
            opened.append("closed")

    async def fake_open(settings=None):
        opened.append("open")
        return Fake()

    monkeypatch.setattr(lb.LightRAGBaseline, "open", staticmethod(fake_open))

    async def run():
        assert await lb.build_index() == "stats"
        assert await lb.answer("q?", ["A"], llm="L") == ("L", "q?", ["A"])
        await lb.close()

    asyncio.run(run())
    assert opened == ["open", "closed"]
