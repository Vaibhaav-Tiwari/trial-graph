# `make eval-replay` result

The full pipeline was rerun against HydraDB, with every LLM call served from `data/llm_cache/tier_a.json.gz` and
no API calls.

| Item | Value |
|---|---|
| Replay code | the replay pipeline at commit `dad8191` (tag `eval-replay-dad8191`), PR #24 before its rebase onto PR #28; it landed on main as `4572111` |
| Published results | `reports/eval_results.json`, produced by the 2026-12-13 run (`meta.generated_at` 2026-12-13T13:17:47Z) and committed in `e36bfad`; `dad8191` replayed them, it did not produce them |
| Run | 2026-12-14, 17:16 to 17:45 IST, `make eval-replay` |
| Graph | the reset benchmark node, namespace `trialgraph_eval`: 819 entities, 1076 relations, 13 sources (checked before the run) |
| Run fingerprint | `7e79a90342f1c41b749a5881ad1273cd887b25f731bdaf04e9c2a158614785c5` |
| LLM source | cache file `data/llm_cache/tier_a.json.gz`; 0 question results reused from a checkpoint |
| Model and temperature recorded | `anthropic/claude-sonnet-4-6`, 0.0 |

Output of `scripts/replay_compare.py reports/replay/eval_results.json`, verbatim:

```text
run fingerprint 7e79a90342f1 matches this checkout; 0 question results came from a checkpoint
records compared: 1388
prompts rebuilt with the published context (equal retrieved tokens): 1388/1388
records that errored (for example a cache miss): 0
dense      accuracy 8.1% (published 8.1%), correct 28 (28), tokens 981 (981)
hybrid     accuracy 16.4% (published 16.4%), correct 57 (57), tokens 1637 (1637)
trialgraph accuracy 89.6% (published 89.6%), correct 311 (311), tokens 1649 (1649)
longctx    accuracy 82.1% (published 82.1%), correct 285 (285), tokens 25987 (25987)
latency is wall-clock time and is not compared
MATCH: every record and every non-latency summary number equals the published run
```

Latency is wall-clock time, so it is reported but not compared.

PR #28 (graph read cache, merged after `dad8191`) was checked separately in its own PR:
- On a stratified 100 tier_a questions, cached and uncached reads gave 0 of 100 differences in gate verdict or full
  context text.
- A 347-question rerun gave 311/347 correct, as published, with identical retrieved tokens on 347/347.
