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
