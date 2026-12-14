"""Replay LLM calls from a cache built from the published replies, so the full pipeline reruns for $0.

The cache key is a SHA-256 of (model, temperature, system prompt, user prompt). The answer options are part
of the user prompt (``llm.build_user_prompt``), so they are covered by the key.

- ``RecordingLLM`` builds the cache. The pipeline runs as usual and builds each prompt itself; the recorder
  answers with the stored reply for that (system, question) from ``reports/eval_results.json`` and stores
  it under the prompt's hash. It never calls an API.
- ``CachedLLM`` replays. A prompt whose hash is not in the cache raises ``CacheMiss``; it never calls an API.

Whether a rebuilt prompt is the one the published run sent is checked by the caller: the rebuilt context's
token count must equal the stored ``retrieved_tokens`` for that record (see ``eval_runner``).
"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

from trialgraph.llm import LLMReply

QUESTION_MARK = "\n\nQuestion: "
OPTIONS_MARK = "\nAnswer options: "


class CacheMiss(RuntimeError):
    """A prompt the cache does not hold. Replay stops here instead of calling the API."""


def prompt_key(model: str, temperature: float | None, system: str, user: str) -> str:
    payload = json.dumps([model, temperature, system, user], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def question_of(user: str) -> str:
    """The question text inside a prompt built by ``llm.build_user_prompt``."""
    q = user.rsplit(QUESTION_MARK, 1)[-1]
    return q.split(OPTIONS_MARK, 1)[0]


def load_cache(path: Path) -> dict[str, Any]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def save_cache(path: Path, cache: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump(cache, f, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class _Base:
    def __init__(self, model: str, temperature: float | None) -> None:
        self.model = model
        self.temperature = temperature
        self.system_name = ""  # set by the runner before each system's questions


class RecordingLLM(_Base):
    """Answers with the published reply for (system, question) and records it under the prompt's hash."""

    def __init__(self, results: dict[str, Any]) -> None:
        meta = results["meta"]
        super().__init__(meta["llm_model"], meta["llm_temperature"])
        self.replies = {(r["system"], r["question"]): r for r in results["records"] if r.get("reply")}
        self.entries: dict[str, Any] = {}
        self.unmatched: list[tuple[str, str]] = []
        self.partial: Path | None = None

    def bind_partial(self, partial: Path, fingerprint: str) -> None:
        """Append each entry to ``partial`` as it is recorded, and reload it on resume.

        The first line holds the run fingerprint; a partial file from another fingerprint is refused.
        """
        self.partial = partial
        if partial.exists() and partial.stat().st_size:
            lines = partial.read_text().splitlines()
            if json.loads(lines[0]).get("fingerprint") != fingerprint:
                raise SystemExit(f"{partial} was written by a different run (code, prompt, data or settings "
                                 "changed). Delete it to start fresh.")
            for line in lines[1:]:
                row = json.loads(line)
                self.entries[row["key"]] = row["entry"]
        else:
            partial.parent.mkdir(parents=True, exist_ok=True)
            partial.write_text(json.dumps({"fingerprint": fingerprint}) + "\n")

    def finish(self) -> None:
        if self.partial is not None:
            self.partial.unlink(missing_ok=True)

    async def complete(self, system: str, user: str, *, cache_prefix: int = 0) -> LLMReply:
        question = question_of(user)
        rec = self.replies.get((self.system_name, question))
        if rec is None:
            self.unmatched.append((self.system_name, question))
            raise CacheMiss(f"no published reply for {self.system_name}: {question[:80]!r}")
        key = prompt_key(self.model, self.temperature, system, user)
        self.entries[key] = {"system": self.system_name, "id": rec["id"], "text": rec["reply"],
                             "input_tokens": rec.get("input_tokens", 0), "output_tokens": rec.get("output_tokens", 0),
                             "cost_usd": rec.get("cost_usd"), "cache_read_tokens": rec.get("cache_read_tokens", 0),
                             "cache_write_tokens": rec.get("cache_write_tokens", 0)}
        if self.partial is not None:
            with self.partial.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, "entry": self.entries[key]}, ensure_ascii=False) + "\n")
        return _reply(self.entries[key])


class CachedLLM(_Base):
    """Serves replies from the cache by prompt hash; a miss raises ``CacheMiss``."""

    def __init__(self, cache: dict[str, Any]) -> None:
        super().__init__(cache["model"], cache["temperature"])
        self.entries = cache["entries"]
        self.hits = 0

    async def complete(self, system: str, user: str, *, cache_prefix: int = 0) -> LLMReply:
        key = prompt_key(self.model, self.temperature, system, user)
        entry = self.entries.get(key)
        if entry is None:
            raise CacheMiss(f"prompt {key[:12]} for {self.system_name}: {question_of(user)[:80]!r} is not cached; "
                            "replay does not call the API")
        self.hits += 1
        return _reply(entry)


def _reply(entry: dict[str, Any]) -> LLMReply:
    cost = entry.get("cost_usd")
    return LLMReply(text=entry["text"], input_tokens=int(entry.get("input_tokens") or 0),
                    output_tokens=int(entry.get("output_tokens") or 0),
                    cost_usd=float("nan") if cost is None else float(cost), latency_ms=0.0,
                    cache_read_tokens=int(entry.get("cache_read_tokens") or 0),
                    cache_write_tokens=int(entry.get("cache_write_tokens") or 0))
