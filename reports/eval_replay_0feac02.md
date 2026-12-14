# `make eval-replay` result with the locked environment

A judge's path after PR #48: a fresh clone, `make setup` (installs `requirements.lock`, fastembed 0.9.1),
then `make eval-replay-smoke` and `make eval-replay`. Every LLM call was served from
`data/llm_cache/tier_a.json.gz`, with no API calls. The cache covers the four original systems; the SQL agent
and LightRAG rows are not replayed.

| Item | Value |
|---|---|
| Code | main `a27a841` (PR #45) plus the fastembed pin and `requirements.lock`, code commit `0feac02` (the PR head now adds only this report). Its parent is main `a27a841` (the PR #45 merge: `selfgraph[llm,kuzu]==0.3.0` and the ingest chunk-write guard); `0feac02` adds the fastembed pin and `requirements.lock`, which therefore also pins `selfgraph==0.3.0` and `kuzu==0.11.3` |
| Checkout | fresh `git clone -b orchestrator/trial-graph-5/lock-env`, clean tree, venv from `make setup` |
| Published results | `reports/eval_results.json`; the four replayed systems come from the 2026-12-13 run committed in `e36bfad` |
| Run | 2026-12-14: smoke 22:01 to 22:06 IST, full 22:06 to 22:29 IST |
| Graph | the shared benchmark node, namespace `trialgraph_eval` (not re-counted before this run) |
| Platform tested | macOS 26.4 (Darwin 25.4.0), Apple Silicon arm64, Python 3.11.16. The lock is universal, but it has not been installed or replayed on other platforms (Intel macOS, Linux, Windows), whose wheels may differ |
| Run fingerprint | `4e45a028f68e` (both runs); 0 results from a checkpoint |

Why the lock: on main `3cda659` (the PR #46 merge, before PR #45) without it, a fresh `make setup` installed fastembed 0.10.0. The changed
embeddings moved dense and hybrid retrieval on 24 questions. The full replay got 24 cache misses (dense 14,
hybrid 10) and the smoke replay 2, while TrialGraph and Reference C matched.

`make eval-replay-smoke` (`scripts/replay_compare.py --subset`), verbatim:

```
run fingerprint 4e45a028f68e matches this checkout; 0 question results came from a checkpoint
records compared: 80
published systems not replayed (not in this run, so not compared): lightrag, sql
prompts rebuilt with the published context (equal retrieved tokens): 80/80
records that errored (for example a cache miss): 0
latency is wall-clock time and is not compared
MATCH: every compared record equals the published run
```

`make eval-replay`, verbatim:

```
run fingerprint 4e45a028f68e matches this checkout; 0 question results came from a checkpoint
records compared: 1388
published systems not replayed (not in this run, so not compared): lightrag, sql
prompts rebuilt with the published context (equal retrieved tokens): 1388/1388
records that errored (for example a cache miss): 0
dense      accuracy 8.1% (published 8.1%), correct 28 (28), tokens 981 (981)
hybrid     accuracy 16.4% (published 16.4%), correct 57 (57), tokens 1637 (1637)
trialgraph accuracy 89.6% (published 89.6%), correct 311 (311), tokens 1649 (1649)
longctx    accuracy 82.1% (published 82.1%), correct 285 (285), tokens 25987 (25987)
latency is wall-clock time and is not compared
MATCH: every record and every non-latency summary number equals the published run
```
