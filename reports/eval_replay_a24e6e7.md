# `make eval-replay` result on main's code

A judge's path: a fresh clone of the repo, `make setup`, then `make eval-replay`. Every LLM call was served from
`data/llm_cache/tier_a.json.gz`, with no API calls.

| Item | Value |
|---|---|
| Code | commit `a24e6e7` (PR #35's head). `git diff a24e6e7 c8fff15` is empty, so this is the same code as main's merge `c8fff15` |
| Checkout | fresh `git clone`, detached at `a24e6e7`, clean tree, no `data/cache/`, venv from `make setup` |
| Published results | `reports/eval_results.json`, produced by the 2026-12-13 run (`meta.generated_at` 2026-12-13T13:17:47Z) and committed in `e36bfad` |
| Run | 2026-12-14, 18:05 to 18:17 IST, `make eval-replay` |
| Graph | the shared benchmark node, namespace `trialgraph_eval` (not re-counted before this run) |
| Run fingerprint | `3d3a73bd01ee43fbf198149f4c5f6d030403a8efde7e3b4d5fd9391d884213e4` |
| LLM source | `cache` (the committed cache file); 0 results from a checkpoint |

`scripts/replay_compare.py` output, verbatim:

```
run fingerprint 3d3a73bd01ee matches this checkout; 0 question results came from a checkpoint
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

Latency is wall-clock time and is not compared. The earlier replay on the pre-rebase commit `dad8191` is in
[`eval_replay_dad8191.md`](eval_replay_dad8191.md).
