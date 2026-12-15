# AGENTS.md: guide for AI agents reviewing TrialGraph

TrialGraph answers questions about ClinicalTrials.gov protocols from a knowledge graph built with SelfGraph and
stored in HydraDB. It is benchmarked on `Parexel/clinical-trials-qa` (tier_a: 347 questions, 13 trials)
against two vector RAG baselines and a full-corpus ceiling, all using the same corpus, LLM, prompt and grader.

## Verify in under a minute, offline, for $0

```bash
make setup     # .venv with Python 3.11 (needs uv)
make verify    # no API key, no Docker, no network
```

What `make verify` checks (`scripts/verify.py`):
- It re-grades all 2082 stored replies (six systems) in `reports/eval_results.json` with the real grader
  (`src/trialgraph/grader.py`) against the frozen benchmark answers in `data/qa/tier_a.json`. Every verdict
  must match.
- It recomputes each system's summary (accuracy, tokens, cost, grounding, the chart inputs) from the
  records. The result must equal the stored summary.
- It checks each of the 41 claims in `claims.json` against its evidence file and JSON path.
- It runs `scripts/fill_article.py --check`, which fails on any number in the article, README `## Results` or
  `docs/benchmark.md` `## Results in full` that is not in `eval_results.json`. Numbers for the `trialgraph_v2` rerun may come from
  `eval_v2_results.json`; its dev/test/all figures are recomputed from the records, and `--check` fails if
  `eval_v2_compare.json` disagrees with them.
- It runs the unit tests that need no HydraDB.

The last line reads `PASS: 52/52 checks passed in N s`.

## Full reproduction

| Path | Needs | Command |
|---|---|---|
| Replay: the full pipeline, LLM replies from cache | Docker (HydraDB), no API key, $0 | `make setup && make up && make ingest && make eval-replay` |
| Fresh run: new LLM calls, every published number | Docker, `LLM_API_KEY`, about $55, about 2.5 h | `make setup && make up && make ingest && make eval` |
| Fresh run: the four original systems only | Docker, `LLM_API_KEY`, about $16, about 55 min (estimate) | `make setup && make up && make ingest && make eval-core` |

`make eval` runs, in order, `eval-core` (TrialGraph, Baselines A and B, Reference C), `eval-merge` (the
text-to-SQL agent and LightRAG, `eval_runner --merge`) and `eval-v2` (the `trialgraph_eval_v2` ingest, then
`scripts/eval_v2.py`). Cost and time per part, from the published run's records:

| Part | Cost | Time |
|---|---:|---|
| `eval-core` | $16.04 ($2.69 A, $3.89 B, $4.07 TrialGraph, $5.39 C) | about 55 min (estimate: summed per-question latency at concurrency 4; this run recorded no total) |
| `eval-merge`, SQL agent | $4.39 | 612 s (recorded `run_seconds`) |
| `eval-merge`, LightRAG | $28.61 + $3.03 indexing | 1,175 s + 598 s indexing (recorded) |
| `eval-v2` | $2.43 | 796 s ingest into an empty namespace (recorded; longer when it replaces an existing one), 1,345 s run (recorded) |
| Total | about $54.50 | about 2.5 h |


`make eval-replay` reruns retrieval for the four systems in the cache (dense, hybrid, TrialGraph,
Reference C) against HydraDB. The text-to-SQL agent and LightRAG rows were added to the published file
later (PR #16, `eval_runner --merge`); the cache has no replies for them, so the replay does not run them and
`replay_compare.py` names them as not replayed. It serves each LLM
call from `data/llm_cache/tier_a.json.gz`, keyed by a SHA-256 of (model, temperature, system prompt, user
prompt), then compares the result with the published run (`scripts/replay_compare.py`). A cache miss fails
that question; replay never calls the API. Latency is wall-clock time and is not compared.

The cache was built from, and matches, the published run. `make llm-cache` reran the pipeline against
HydraDB and answered each prompt with the published reply for that question (the four cached systems). All 1388 prompts were rebuilt
with the published context, and every record and every non-latency summary number matched (1388/1388).
A full `make eval-replay` from the committed cache with the replay pipeline at commit `dad8191` (tag `eval-replay-dad8191`: PR #24 before its rebase onto PR #28) matched the results committed in `e36bfad` on all 1388 records, with 0
cache misses: [`reports/eval_replay_dad8191.md`](reports/eval_replay_dad8191.md). A full `make eval-replay` from a fresh clone at
`a24e6e7`, the same code as main's `c8fff15`, also matched all 1388 records with 0 cache misses:
[`reports/eval_replay_a24e6e7.md`](reports/eval_replay_a24e6e7.md). On main, `make eval-replay-smoke` replays the
first 20 questions per system with Baseline B held at the published token target; from a fresh clone it matched
80/80 records with 0 cache misses. Those replays ran before PR #16 merged. After it, a fresh `make setup` installed
fastembed 0.10.0 and the replay missed the cache on 24 dense and hybrid questions. `make setup` now installs the
exact versions in `requirements.lock` (fastembed 0.9.1). From a fresh clone at `0feac02`, the smoke replay matched
80/80 and the full replay 1388/1388, both with 0 cache misses:
[`reports/eval_replay_0feac02.md`](reports/eval_replay_0feac02.md).

A fresh run is not bit-exact: temperature 0 on the Anthropic API can still flip a few verdicts.

## Rubric map

| Criterion | Where to look |
|---|---|
| Accuracy against fair baselines (six systems) | `reports/eval_summary.md`, `reports/eval_results.json` (`summary.*`), `claims.json` |
| Fairness: token-matched baseline, same LLM, prompt and grader | `src/trialgraph/vector_rag.py:220` (`retrieve_hybrid`, filled to TrialGraph's token count), `src/trialgraph/llm.py` (`SYSTEM_PROMPT`, `build_user_prompt`), `src/trialgraph/grader.py:101` |
| Structural work a vector index cannot do | Set questions over every trial through the fact table: `src/trialgraph/graph_rag.py:244`; trace `653d8a1dc9af87b2` in `docs/x_article.md` |
| Reproducibility | `make verify`, `make eval-replay`, `make eval`; [`docs/benchmark.md`](docs/benchmark.md) "Rerunning the benchmark" |
| GTM: buyer, pain, wedge | `docs/gtm_brief.md` (buyer, Tufts amendment costs, pricing hypothesis, product comparison) |

## Where HydraDB and SelfGraph do real work

| What | Where |
|---|---|
| Ontology: entity and relation types, synonyms, `max_count` endpoints | `src/trialgraph/schema.py:58` (`ENTITY_TYPES`), relations from line 158 |
| Graph opened on HydraDB with strict schema validation | `src/trialgraph/ingest.py:448` (`open_graph`, `schema_mode="strict"` at line 455) |
| Deterministic ingestion of each protocol version with its `event_time` | `src/trialgraph/ingest.py:343`, `src/trialgraph/ingest.py:429` (`insert.text`) |
| Write batches of 25 relations (HydraDB full-scan workaround) | `src/trialgraph/ingest.py:412` |
| No-LLM answerability gate | `src/trialgraph/graph_rag.py:157` (`check_answerable`) |
| PPR passage retrieval with numbered evidence | `src/trialgraph/graph_rag.py:170` (`retrieve(..., strategy="ppr", numbered=True)`) |
| Per-trial typed-edge traversal (the fact table) | `src/trialgraph/graph_rag.py:244` (`neighbors(trial, depth=2)`) |
| Point-in-time reads (`as_of`) for the amendment redline | `src/trialgraph/api.py:567` (`neighbors(..., as_of=at)`), `src/trialgraph/api.py:94` (`redline`) |
| Reviewer sign-off in a separate namespace | `src/trialgraph/api.py:659` (`relations.certify`) |

## Later rerun: `trialgraph_v2`

A separate, disclosed rerun after the published run; the published TrialGraph row (89.6%) is unchanged.
- What changed: `router.classify` sends aggregate questions to fixed, read-only Cypher templates in
  `src/trialgraph/benchmark_aggregate.py`; the LLM only phrases the computed result. Other questions take the
  normal path. It ran on namespace `trialgraph_eval_v2` (`scripts/ingest_eval_v2.py`, `scripts/eval_v2.py`).
- The templates were written on the dev half only (`reports/split/dev.json`, seed 20261214). The held-out test
  half (`reports/split/test.json`) is the headline: 96.0% (166/173), against 93.1% (161/173) for the SQL agent
  and 89.0% (154/173) for published TrialGraph. All 347 questions, which include dev: 96.3% against 92.8%.
- Against published TrialGraph: 24 wrong-to-right flips, 1 right-to-wrong.
- 163 questions took a template. Those answers cite computed template rows, not protocol text, and are
  recorded `grounded=null`; none has a checkable protocol citation. On the other path, 181 of 182 answers
  (99.5%) pass the verbatim citation check.
- Cost $2.43 for the run. Evidence: `reports/eval_v2_results.json`, `reports/eval_v2_compare.json`; `make verify`
  checks the v2 claims in `claims.json` against them. It does not re-grade the v2 records; only
  `eval_results.json` records are re-graded.
- Not replayable: the LLM replay cache holds the four original systems only, so `make eval-replay` does not
  cover `trialgraph_v2` (or the SQL agent and LightRAG).

## Where TrialGraph loses or is limited

- The text-to-SQL agent scores higher: 92.8% against TrialGraph's 89.6%. The benchmark's answers were
  produced by SQL over tables of the same shape as the agent's, so this benchmark favours it. It wins
  Evidence Synthesis (94.8% against 81.2%), ties Multi-Hop and Subset Reasoning, and TrialGraph leads
  Cross-Comparison (90.1% against 89.0%). Code: `src/trialgraph/sql_agent.py`.
- LightRAG, a generic LLM-extracted graph, scores 62.5% with 34.9% citation grounding
  (`src/trialgraph/lightrag_baseline.py`). That supports the schema-first design, not graphs in general.
- The benchmark does not score what TrialGraph is built for: precedent checks over free-text eligibility
  criteria parsed into typed thresholds, with citations, abstention and amendment history.
- Evidence Synthesis: Reference C (whole corpus in the prompt) scores 86.5%, TrialGraph 81.2%.
- On 6 questions a baseline is right and TrialGraph is wrong; most are "most common designation" rankings.
- TrialGraph is the slowest system (p50 15912 ms against 6938 ms for Baseline B and 6085 ms for the SQL agent).
- The fact table lists every trial and grows linearly with trial count. It is tested on 13 trials only.
- Field selection uses keyword lists written for this ontology.
- The graph comes from structured CT.gov fields; free-text protocols would need LLM extraction.
- The outcome-designation rule (posted results count, registered outcomes do not) was found by checking
  ground truth. It is disclosed and given to every system in the shared prompt.

## Repo map

| Path | What |
|---|---|
| `src/trialgraph/` | `schema.py` ontology, `ingest.py` ingestion, `graph_rag.py` TrialGraph, `vector_rag.py` baselines, `grader.py`, `eval_runner.py`, `llm.py`, `llm_cache.py` replay, `api.py` web API |
| `web/` | The web app (`make ui`); Ask and Compare serve TrialGraph v2 (`trialgraph_eval_v2`, aggregate routing on; `as_of` questions take the normal path) |
| `data/ctgov/` | Frozen CT.gov records (`snapshots/`) and version histories (`history/`) |
| `data/qa/tier_a.json` | Frozen benchmark questions and answers (CC BY 4.0) for offline re-grading |
| `data/llm_cache/` | The prompt-hash LLM cache for `make eval-replay` |
| `reports/` | `eval_results.json` (every record), `eval_summary.md`, `charts/`, `lint_report.json` |
| `claims.json` | Every headline number with its evidence file and JSON path |
| `docs/` | `x_article.md` write-up, `gtm_brief.md`, `dataset_audit.md`, `selfgraph_pr.md`, `MASTER_PLAN.md` |
| `scripts/` | `verify.py`, `replay_compare.py`, `fill_article.py`, `attribution_libs.py` |

## Known issues

- SelfGraph 0.3.0 runs edge lookups as full scans on HydraDB, so ingestion writes 25 relations per call.
- `graph.diff` works by write time, not effective date. A dated redline compares two `as_of` reads.
- `relations.list` has no `as_of` in SelfGraph 0.3.0. Our upstream fix is hydra-db/selfgraph PR #1450 (open).
- HydraDB 0.5.0 on a local folder rejects writes after a restart (hydradb#318), so the stack runs on RustFS.
- An open draft PR in this repo adds SQL-agent and LightRAG rows. Its numbers are not published here.
- The repository has no license file yet.
- `trialgraph_ckd` on the indication node (7688) was emptied twice on 2026-12-14 by an unidentified cause. The second time, its entities and all 520 of its source records were gone. Our `clear_namespace` only deletes entities, and the scratch namespaces it cleared still hold their source records, so the deletion came from somewhere else: a SelfGraph namespace drop, or a raw delete by `ns`. SelfGraph's live HydraDB store tests (`tests/test_hydradb_store.py`, `tests/test_hydradb_version_reads.py`) ran against the node in both windows. They don't explain it: every fixture writes to a fresh `unique_ns(prefix)` (prefix plus a uuid), the autouse conftest fixture only closes stores, and `HydraDBStore.initialize` only reads `_SgInit`. Still, never run SelfGraph's upstream tests against the indication or benchmark node; use a separate disposable HydraDB node on its own ports and data directory.
- SelfGraph is pinned to exactly 0.3.0. Upstream commit 493d7d7a (after 0.3.0) makes `replace_source` treat a call that repeats a stored text as the source's whole content, so when a version is written over several calls, the last call retires what the earlier calls wrote. Our ingest writes large documents and criteria in chunks, so `require_chunk_safe_selfgraph` (ingest.py) refuses chunked writes on any other version. `tests/test_criteria_versions.py` (batch=3) is the regression test. On 2026-12-14, part of the CKD graph was written with an upstream-main build. The repair found 94 trials with lost relations (89 from this retirement, 5 from upstream's different id canonicalization, which also made 9 duplicate Intervention entities, since deleted); 10,017 relations were restored by deleting each trial's relations and rewriting them, because rewriting the same text does not restore a retired relation. Evidence: `docs/evidence/ckd-graph-verification/`. They were rewritten with SelfGraph 0.3.0 plus a local keyed-seek patch (commit 11a2417122, not upstream; it replaces the Evidence `target_id IN` scan with per-value seeks). Stock 0.3.0 timed out on that namespace's size. Every source written by the repair records that build in its metadata (`selfgraph_build`).
- Integration tests that write go only to the test node (`make up-test`, Bolt 127.0.0.1:7689, `TRIALGRAPH_TEST_HYDRADB_URI`). `Settings.for_tests` refuses 7687 and 7688, and `tests/conftest.py` `write_settings` uses it. The node's data is shared by all worktrees and disposable (`make reset-test`). Never point tests, or SelfGraph's own test suite, at the benchmark or indication node.
- `trialgraph_ckd` repair (2026-12-14/15). An upstream-main SelfGraph build (see the 0.3.0 pin above) wrote part of the CKD ingest. It retired relations of 89 multi-chunk trials, and for 5 more trials it spelled intervention ids differently (micro sign to Greek mu; "~" and ">" kept), which created 9 duplicate Intervention entities. A rewrite with the same text does not bring retired relations back, and `ingest_trial` skipped those trials because their `ingest_key` matched. The repair: (1) back up the indication node (`~/trialgraph-data/backups/hydradb-ind-20261214T2351`, restore checked); (2) per trial, delete exactly the relations its current document and v3 criteria state that were not current (ids logged in `repair_deleted_ids-20261214.jsonl`), then rewrite its document and criteria: 94 trials, 10,017 relations; (3) after two pre-checks, delete the 9 duplicate Interventions (`dedupe_interventions-20261215.json`). Build: SelfGraph 0.3.0 + keyed-seek patch, commit 11a2417122 (local, not upstream). Verified: 39,092 entities; 94,596/94,596 expected relations current; 0 extra relations; 0 consistency mismatches over 1,598 groups; no relation repeats a quote from one source. Post-repair backup: `hydradb-ind-20261215T0111-postrepair`. `ingest_trial` now skips a trial only when its key matches and every relation its current document states is current; otherwise it deletes the stale relations and rewrites the trial. Every ingested trial records `selfgraph_ids`, a fingerprint of how the installed SelfGraph spells entity ids, and a write with a different fingerprint is refused (`TRIALGRAPH_ALLOW_ID_CHANGE=1` for a deliberate migration).
