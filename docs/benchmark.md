# Benchmark

How TrialGraph was measured, how to check every number offline, and how to rerun it. The short version is in the [README](../README.md#results).

## Check the numbers


On 347 tier_a questions over 13 trials, a text-to-SQL agent scores highest at 92.8%. TrialGraph answers
89.6% correctly, the whole corpus in the prompt 82.1%, LightRAG 62.5%, hybrid RAG reading the same number
of tokens as TrialGraph 16.4%, and dense RAG 8.1%. Every answer in this benchmark comes from a SQL query
over structured trial tables, so a SQL agent fits it best. TrialGraph is the slowest system. Its case is
the product the benchmark does not score: precedent checks over free-text eligibility criteria parsed
into typed thresholds, with citations, abstention and amendment history. LightRAG's 62.5% against
TrialGraph's 89.6% shows a fixed schema beating a generic LLM-extracted graph on these records.

A later, disclosed rerun, `trialgraph_v2` (namespace `trialgraph_eval_v2`), sends aggregate questions to
fixed Cypher templates written on a dev half of the questions only. On the held-out test half it scores
96.0% (166 of 173) against the SQL agent's 93.1% on the same questions. On all 347, which include the dev
half, it scores 96.3% against 92.8%. The published TrialGraph row above is unchanged.

Check every published number offline, with no API key, Docker or network:

```bash
make setup && make verify
```

The last line should read `PASS: 52/52 checks passed in N s`. It re-grades all 2082 stored replies (six systems)
with the real grader and checks the 41 claims in [`claims.json`](../claims.json) against their evidence files.

- Guide for AI reviewers: [`AGENTS.md`](../AGENTS.md) (rubric map, file:line references, limits) and [`llms.txt`](../llms.txt)
- Evidence: [`reports/eval_results.json`](../reports/eval_results.json), [`reports/eval_summary.md`](../reports/eval_summary.md), [`docs/x_article.md`](x_article.md)
- Full pipeline offline for $0 with cached LLM replies: `make up && make ingest && make eval-replay`. The cache covers the four original systems (dense, hybrid, TrialGraph, full corpus); the SQL agent and LightRAG rows were added later and are not replayed. The cache was built from the published 2026-12-13 run (committed in `e36bfad`). A full replay with the replay pipeline at commit `dad8191` (tag `eval-replay-dad8191`, PR #24 before its rebase) matched all 1388 records ([`reports/eval_replay_dad8191.md`](../reports/eval_replay_dad8191.md)). A full `make eval-replay` from a fresh clone at `a24e6e7`, the same code as main's `c8fff15`, also matched all 1388 with 0 cache misses ([`reports/eval_replay_a24e6e7.md`](../reports/eval_replay_a24e6e7.md)). For a quick check, `make eval-replay-smoke` replays 20 questions per system. `make setup` installs the exact versions in `requirements.lock`; with them, a fresh clone at `0feac02` matched 80/80 (smoke) and 1388/1388 (full) with 0 cache misses ([`reports/eval_replay_0feac02.md`](../reports/eval_replay_0feac02.md)).
- Indication graph (CKD, `trialgraph_ckd`): see [Indication data](indication-data.md). The recommended path restores the verified graph from a release snapshot (`make fetch-graph`); rebuilding it from the frozen inputs is optional.
- Live demo: [trialgraph-demo.vercel.app](https://trialgraph-demo.vercel.app), answers recorded from the live system ([deploy/README.md](../deploy/README.md)); `make ui` runs it live

Status: runtime and dataset verification, schema and tier_a ingestion, retrieval, the vector baselines,
`make eval`, and the API and web UI (`make ui`) are on main. The full plan is in [`docs/MASTER_PLAN.md`](MASTER_PLAN.md).

## Results in full


The tier_a split has 347 questions over 13 trials. Every system uses the same LLM (`anthropic/claude-sonnet-4-6`, temperature 0.0) and the same grader. The numbers come from `reports/eval_results.json`, written by `make eval`. [`reports/eval_summary.md`](../reports/eval_summary.md) has the details and [`docs/x_article.md`](x_article.md) the write-up.

| System | Accuracy | Evidence Synthesis | Cross-Comparison | Subset Reasoning | Multi-Hop | Avg tokens | Cost / question | p50 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline A (dense top-10) | 8.1% | 5.2% | 12.2% | 0.0% | 6.2% | 981 | $0.00775 | 5140 ms |
| Baseline B (hybrid RRF, token-matched) | 16.4% | 24.0% | 18.2% | 0.0% | 6.2% | 1637 | $0.01122 | 6938 ms |
| TrialGraph | 89.6% | 81.2% | 90.1% | 100.0% | 100.0% | 1649 | $0.01172 | 15912 ms |
| Reference C (full corpus in context, ceiling) | 82.1% | 86.5% | 81.8% | 74.1% | 87.5% | 25987 | $0.01553 | 8977 ms |
| Text-to-SQL agent | **92.8%** | 94.8% | 89.0% | 100.0% | 100.0% | 298 | $0.01264 | 6085 ms |
| LightRAG (mix mode, not token-matched) | 62.5% | 62.5% | 70.7% | 46.3% | 25.0% | 20785 | $0.08244 | 12414 ms |
| *Later rerun:* `trialgraph_v2` (aggregate templates; all 347, includes the dev half) | 96.3% | 93.8% | 96.1% | 100.0% | 100.0% | 921 | $0.00699 | 8016 ms |

- Baseline B reads as many tokens as TrialGraph. Reference C puts the whole corpus in every prompt, so its prompt grows with each trial added.
- The text-to-SQL agent queries SQLite tables built from the same records. The benchmark's ground truth was produced by SQL over tables of the same shape; the agent never reads those queries, the answers or the questions. It beats TrialGraph on Evidence Synthesis and overall; TrialGraph leads on Cross-Comparison.
- LightRAG reads the same markdown as the vector baselines and builds an LLM-extracted entity graph (one-time index cost not in its per-question cost). 34.9% of its answers pass the verbatim citation check, against 100.0% for TrialGraph.
- TrialGraph loses Evidence Synthesis to Reference C and the SQL agent, and has the slowest p50 latency.
- `trialgraph_v2` is a separate, later run (`reports/eval_v2_results.json`, `reports/eval_v2_compare.json`, `scripts/eval_v2.py`), not a replacement for the TrialGraph row. Its templates were written on the dev half (`reports/split/dev.json`); the test half (`reports/split/test.json`) is its headline: 96.0% (166/173), against 93.1% (161/173) for the SQL agent and 89.0% (154/173) for published TrialGraph. Against published TrialGraph, 24 questions flipped from wrong to right and 1 from right to wrong. 163 questions took a template. Those answers cite computed template rows, not protocol text, so they have no checkable protocol citation; on the other path, 181 of 182 answers (99.5%) pass the verbatim citation check. The rerun cost $2.43. The LLM replay cache does not cover it: `make eval-replay` replays the four original systems only.
- `make verify` checks the `trialgraph_v2` claims against `eval_v2_results.json` and `eval_v2_compare.json` as stored. It does not re-grade the v2 records. `fill_article.py --check` recomputes the dev/test/all figures for published TrialGraph, the SQL agent and `trialgraph_v2` from the records and fails if `eval_v2_compare.json` disagrees.
- `python scripts/fill_article.py --check` fails if a number in this section or in the article is not in `eval_results.json` (or, for the `trialgraph_v2` row, in `eval_v2_results.json` or the dev/test figures it recomputes from the records), or if a data-dependent sentence in the article no longer holds. It checks that each number exists in the results. It does not check which cell a number sits in.

## Run everything

```bash
make setup     # .venv with Python 3.11 and this package (needs uv)
make up        # start HydraDB + its S3 store in Docker, or reuse the running containers
make ingest    # write tier_a (with amendment history) to namespace trialgraph_eval, then lint
make eval      # every published number: eval-core, eval-merge (SQL, LightRAG), eval-v2 -> reports/eval_results.json,
               # eval_summary.md, charts/*.png, eval_v2_results.json, eval_v2_compare.json (about $55, 2.5 h)
make ui        # API + web app on http://127.0.0.1:8000/ (UI_PORT to change)
```

A fresh clone runs those five in that order. `make eval` and `make ui` call the LLM, so copy `.env.example`
to `.env` and set `LLM_API_KEY` first. Ingestion needs no key. Other targets:

```bash
make eval-core # the four original systems only (TrialGraph, A, B, C), about $16
make rebuild   # clear the namespace and ingest again
make test      # unit tests; the HydraDB round-trip test runs when port 7687 is open
make lint      # ruff, then SelfGraph graph lint -> reports/lint_report.json
```

## Rerunning the benchmark

A rerun of `make eval` will not reproduce the committed numbers exactly:

- The Anthropic API does not return bit-identical text at temperature 0, so a few verdicts can flip.
- Latency and cost depend on machine load and the network, so they will differ.
- `python scripts/fill_article.py --check` compares the article with the committed
  `reports/eval_results.json`. After your own `make eval`, run `python scripts/fill_article.py`.
  It writes the article from your results and exits 0. It fails only if an article number is missing from
  your results file. A `warning:` line names each README `## Results` cell and each fixed article sentence
  (for example "Evidence Synthesis is the one category Reference C wins") that your results no longer
  support. Edit those by hand.

## Dataset notes


See [`docs/dataset_audit.md`](dataset_audit.md). Two findings matter for Phase 2:

- The benchmark's outcome designations come from posted-results outcome measures. Registered protocol outcomes
  give 0 of 11 correct answers on the designation-filter templates; results outcomes give 11 of 11.
  `OutcomeMeasure.properties.source` records which kind each one is.
- `datasets.load_dataset` fails on tier_b; `data_loader.load_qa` reads the parquet files directly.
