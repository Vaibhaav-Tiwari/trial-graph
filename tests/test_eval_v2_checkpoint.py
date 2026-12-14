"""scripts/eval_v2.py: a resume retries failed questions instead of counting them wrong for good."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location("eval_v2", Path(__file__).parents[1] / "scripts" / "eval_v2.py")
eval_v2 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eval_v2)


def test_failed_questions_are_not_resumed(tmp_path):
    ck = tmp_path / "ck.jsonl"
    ck.write_text("\n".join(json.dumps(r) for r in [
        {"id": "a", "correct": True}, {"id": "b", "correct": False},
        {"id": "c", "correct": False, "error": "RateLimitError: 429"}]) + "\n")
    assert sorted(eval_v2.load_checkpoint(ck)) == ["a", "b"]
    assert eval_v2.load_checkpoint(tmp_path / "missing.jsonl") == {}
