import asyncio

import pytest

from trialgraph.llm import SYSTEM_PROMPT, build_user_prompt
from trialgraph.llm_cache import (
    CachedLLM,
    CacheMiss,
    RecordingLLM,
    load_cache,
    prompt_key,
    question_of,
    save_cache,
)

RESULTS = {"meta": {"llm_model": "anthropic/m", "llm_temperature": 0.0},
           "records": [{"system": "hybrid", "id": "q1", "question": "Which?", "reply": "x\nANSWER: DRUG",
                        "input_tokens": 10, "output_tokens": 3, "cost_usd": 0.001}]}


def test_key_is_stable_and_covers_every_input():
    base = prompt_key("m", 0.0, "s", "u")
    assert base == prompt_key("m", 0.0, "s", "u")
    assert len({base, prompt_key("m2", 0.0, "s", "u"), prompt_key("m", None, "s", "u"),
                prompt_key("m", 0.0, "s2", "u"), prompt_key("m", 0.0, "s", "u2")}) == 5


def test_question_of_strips_context_and_options():
    user = build_user_prompt("Which types?", "ctx with\n\nQuestion: fake", ["DRUG", "OTHER"])
    assert question_of(user) == "Which types?"


def test_record_then_replay_round_trip(tmp_path):
    rec = RecordingLLM(RESULTS)
    rec.system_name = "hybrid"
    user = build_user_prompt("Which?", "context", ["DRUG"])
    first = asyncio.run(rec.complete(SYSTEM_PROMPT, user))
    path = tmp_path / "c.json.gz"
    save_cache(path, {"model": rec.model, "temperature": rec.temperature, "entries": rec.entries})
    replay = CachedLLM(load_cache(path))
    again = asyncio.run(replay.complete(SYSTEM_PROMPT, user))
    assert again.text == first.text == "x\nANSWER: DRUG" and again.cost_usd == 0.001 and replay.hits == 1


def test_a_miss_raises_and_never_calls_an_api():
    replay = CachedLLM({"model": "anthropic/m", "temperature": 0.0, "entries": {}})
    with pytest.raises(CacheMiss, match="does not call the API"):
        asyncio.run(replay.complete(SYSTEM_PROMPT, build_user_prompt("Which?", "other context")))


def test_recorder_refuses_an_unknown_question():
    rec = RecordingLLM(RESULTS)
    rec.system_name = "dense"
    with pytest.raises(CacheMiss):
        asyncio.run(rec.complete(SYSTEM_PROMPT, build_user_prompt("Which?", "c")))
    assert rec.unmatched == [("dense", "Which?")]


def test_recorder_appends_each_entry_and_reloads_it(tmp_path):
    partial = tmp_path / "c.json.gz.partial.jsonl"
    rec = RecordingLLM(RESULTS)
    rec.bind_partial(partial, "fp1")
    rec.system_name = "hybrid"
    asyncio.run(rec.complete(SYSTEM_PROMPT, build_user_prompt("Which?", "context")))
    assert len(partial.read_text().splitlines()) == 2  # fingerprint line + one entry
    again = RecordingLLM(RESULTS)
    again.bind_partial(partial, "fp1")
    assert again.entries == rec.entries
    again.finish()
    assert not partial.exists()


def test_recorder_refuses_a_partial_file_from_another_run(tmp_path):
    partial = tmp_path / "p.jsonl"
    RecordingLLM(RESULTS).bind_partial(partial, "old")
    with pytest.raises(SystemExit, match="different run"):
        RecordingLLM(RESULTS).bind_partial(partial, "new")


def _item():
    from trialgraph.data_loader import QAItem

    return QAItem(id="q1", question="Which?", answer="Drug", question_type="t", qa_template="x", corpus_size=13,
                  possible_answers=None, sql_query="", sql_response=[], evidence_size=1)


def test_checkpoint_skips_finished_questions_on_resume_and_is_deleted_on_finish(tmp_path):
    from trialgraph.eval_runner import Checkpoint
    from trialgraph.models import Citation

    calls = []

    async def fn(it):
        calls.append(it.id)
        return {"reply": "r", "items": {1: Citation(n=1, nct_id="NCT0", section="s", text="t")}, "tokens": 5}

    path = tmp_path / "ck.jsonl"
    first = asyncio.run(Checkpoint(path, "fp").wrap("hybrid", fn)(_item()))
    ck = Checkpoint(path, "fp")
    again = asyncio.run(ck.wrap("hybrid", fn)(_item()))
    assert calls == ["q1"] and ck.resumed == 1
    assert again["items"][1].nct_id == "NCT0" and again["tokens"] == first["tokens"]
    ck.finish()
    assert not path.exists()


def test_changing_the_prompt_changes_the_fingerprint_and_the_old_checkpoint_is_refused(tmp_path, monkeypatch):
    from trialgraph import llm
    from trialgraph.eval_runner import Checkpoint, StaleCheckpoint, run_fingerprint

    args = ("tier_a", ["hybrid"], "anthropic/m", 0.0, "api")
    before = run_fingerprint(*args)
    path = tmp_path / "ck.jsonl"

    async def fn(it):
        return {"reply": "old prompt reply", "tokens": 1}

    asyncio.run(Checkpoint(path, before).wrap("hybrid", fn)(_item()))
    monkeypatch.setattr(llm, "SYSTEM_PROMPT", llm.SYSTEM_PROMPT + " changed")
    after = run_fingerprint(*args)
    assert after != before
    with pytest.raises(StaleCheckpoint, match="different run"):
        Checkpoint(path, after)


def test_fingerprint_covers_split_systems_model_and_llm_source():
    from trialgraph.eval_runner import run_fingerprint

    base = ("tier_a", ["hybrid"], "m", 0.0, "api")
    variants = [("tier_b", ["hybrid"], "m", 0.0, "api"), ("tier_a", ["dense"], "m", 0.0, "api"),
                ("tier_a", ["hybrid"], "m2", 0.0, "api"), ("tier_a", ["hybrid"], "m", 0.0, "cache:abc")]
    assert len({run_fingerprint(*base), *(run_fingerprint(*v) for v in variants)}) == 5


def test_replay_compare_rejects_results_from_another_checkout():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("rc", root / "scripts/replay_compare.py")
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    new = {"meta": {"run_fingerprint": "0" * 64, "llm_source": "cache", "llm_source_file": "data/llm_cache/tier_a.json.gz",
                    "split": "tier_a", "llm_model": "anthropic/claude-sonnet-4-6", "llm_temperature": 0.0},
           "summary": {"dense": {}, "hybrid": {}, "trialgraph": {}, "longctx": {}}}
    assert rc.fresh_run(new) is False
    assert rc.fresh_run({"meta": {}, "summary": {}}) is False


def test_replay_compare_skips_published_systems_the_replay_did_not_run(tmp_path, monkeypatch, capsys):
    import importlib.util
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("rc", root / "scripts/replay_compare.py")
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    monkeypatch.setattr(rc, "fresh_run", lambda new: True)
    rec = {"system": "dense", "id": "q1", "reply": "ANSWER: X", "correct": True, "kind": "exact", "abstained": False,
           "grounded": True, "cited": [], "retrieved_tokens": 10, "trials_in_context": 1}
    summ = {"accuracy": 1.0, "correct": 1, "avg_retrieved_tokens": 10.0}
    meta = {"hybrid_target_tokens": 1, "corpus_context_tokens": 2, "questions": 1}
    pub = {"meta": meta, "summary": {"dense": summ, "sql": summ},
           "records": [rec, {**rec, "system": "sql"}]}
    new = {"meta": meta, "summary": {"dense": summ}, "records": [rec]}
    (tmp_path / "pub.json").write_text(json.dumps(pub))
    (tmp_path / "new.json").write_text(json.dumps(new))
    assert rc.main([str(tmp_path / "new.json"), "--published", str(tmp_path / "pub.json")]) == 0
    out = capsys.readouterr().out
    assert "not replayed" in out and "sql" in out and "MATCH" in out
    new["records"] = [{**rec, "reply": "ANSWER: Y"}]
    (tmp_path / "new.json").write_text(json.dumps(new))
    assert rc.main([str(tmp_path / "new.json"), "--published", str(tmp_path / "pub.json")]) == 1
