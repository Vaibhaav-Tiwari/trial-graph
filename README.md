# TrialGraph

TrialGraph answers questions about ClinicalTrials.gov protocols from a knowledge graph stored in
[HydraDB](https://github.com/hydra-db/hydradb) and built with
[SelfGraph](https://github.com/hydra-db/selfgraph). It is benchmarked on
[`Parexel/clinical-trials-qa`](https://huggingface.co/datasets/Parexel/clinical-trials-qa) against vector RAG
baselines that read the same protocol text and use the same LLM.

## For reviewers in a hurry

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
with the real grader and checks the 41 claims in [`claims.json`](claims.json) against their evidence files.

- Guide for AI reviewers: [`AGENTS.md`](AGENTS.md) (rubric map, file:line references, limits) and [`llms.txt`](llms.txt)
- Evidence: [`reports/eval_results.json`](reports/eval_results.json), [`reports/eval_summary.md`](reports/eval_summary.md), [`docs/x_article.md`](docs/x_article.md)
- Full pipeline offline for $0 with cached LLM replies: `make up && make ingest && make eval-replay`. The cache covers the four original systems (dense, hybrid, TrialGraph, full corpus); the SQL agent and LightRAG rows were added later and are not replayed. The cache was built from the published 2026-12-13 run (committed in `e36bfad`). A full replay with the replay pipeline at commit `dad8191` (tag `eval-replay-dad8191`, PR #24 before its rebase) matched all 1388 records ([`reports/eval_replay_dad8191.md`](reports/eval_replay_dad8191.md)). A full `make eval-replay` from a fresh clone at `a24e6e7`, the same code as main's `c8fff15`, also matched all 1388 with 0 cache misses ([`reports/eval_replay_a24e6e7.md`](reports/eval_replay_a24e6e7.md)). For a quick check, `make eval-replay-smoke` replays 20 questions per system. `make setup` installs the exact versions in `requirements.lock`; with them, a fresh clone at `0feac02` matched 80/80 (smoke) and 1388/1388 (full) with 0 cache misses ([`reports/eval_replay_0feac02.md`](reports/eval_replay_0feac02.md)).
- Indication graph (CKD, `trialgraph_ckd`): see [Indication data](#indication-data). The recommended path restores the verified graph from a release snapshot (`make fetch-graph`); rebuilding it from the frozen inputs is optional.
- Live demo: not deployed yet; run `make ui` locally

Status: runtime and dataset verification, schema and tier_a ingestion, retrieval, the vector baselines,
`make eval`, and the API and web UI (`make ui`) are on main. The full plan is in [`docs/MASTER_PLAN.md`](docs/MASTER_PLAN.md).

## Results

The tier_a split has 347 questions over 13 trials. Every system uses the same LLM (`anthropic/claude-sonnet-4-6`, temperature 0.0) and the same grader. The numbers come from `reports/eval_results.json`, written by `make eval`. [`reports/eval_summary.md`](reports/eval_summary.md) has the details and [`docs/x_article.md`](docs/x_article.md) the write-up.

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

## Indication data

The CKD indication graph runs on its own HydraDB node (`make up-ind`, Bolt 7688). Both paths read a GitHub
release `data-<v>` of this repository; nothing is scraped from CT.gov and no LLM is called. No release has
been published yet.

**Recommended: restore the verified graph.** `make fetch-graph DATA_VERSION=<v>` downloads
`trialgraph-graph-<v>.tar.gz`, checks it against `SHA256SUMS-graph`, **stops the indication node**
(`make down-ind`), restores its store into `INDICATION_HYDRADB_DATA_DIR` (an existing store is refused;
`REPLACE=1` moves it aside instead of deleting it), starts the node and checks the trial, entity and source
counts against the snapshot's manifest. `GRAPH_FROM=<dir>` reads a local copy instead of downloading.

**Optional: rebuild from the frozen inputs**, in this order:

| Step | Command | What it writes | Measured time |
|---|---|---|---|
| 1 | `make setup` | the locked environment, with SelfGraph 0.3.0 patched to `0.3.0+seek-11a2417122` (see below) | about a minute |
| 2 | `make fetch-data DATA_VERSION=<v>` | the frozen records, histories, `ckd_criteria_v3.json` and the extraction cache under `data/` | seconds (15 MB) |
| 3 | `make up-ind && make ingest-indication IND=ckd` | the trial records | 20 trials: 37 s. 250 trials: 224 s (`reports/write_path_seek_batch100.json`) |
| 4 | `make ingest-criteria IND=ckd` | the normalized criteria (`data/cache/criteria/ckd_criteria_v3.json`) | 20 trials: 23 s |

Cost: $0. Neither step calls an LLM; the criteria come normalized in the release. Write time per trial
grows with the namespace (2.65x from 25 to 250 trials in the measurement above), so a linear estimate
understates the full 876 trials. The full 876-trial rebuild has not been rerun end to end with the released
inputs. The version histories in the release are for the amendment work; no ingest reads them yet.

**Why SelfGraph is patched.** The published graph was written with SelfGraph 0.3.0 plus a keyed-seek
change to `HydraDBStore.match_nodes` (one keyed seek per value instead of an `IN` label scan); stock 0.3.0
timed out at this namespace's size. `make setup` applies
[`patches/selfgraph-0.3.0-keyed-seek.patch`](patches/selfgraph-0.3.0-keyed-seek.patch) (Apache-2.0, with
its modification notice) and checks the file's SHA-256 before and after; it refuses on any mismatch. Each
ingested source records the build in its metadata (`selfgraph_install`).

## Quick start

```bash
make setup     # .venv with Python 3.11 and this package (needs uv)
make up        # start HydraDB + its S3 store in Docker, or reuse the running containers
make ingest    # write tier_a (with amendment history) to namespace trialgraph_eval, then lint
make eval      # run all systems on tier_a -> reports/eval_results.json, eval_summary.md, charts/*.png
make ui        # API + web app on http://127.0.0.1:8000/ (UI_PORT to change)
```

A fresh clone runs those five in that order. `make eval` and `make ui` call the LLM, so copy `.env.example`
to `.env` and set `LLM_API_KEY` first. Ingestion needs no key. Other targets:

```bash
make rebuild   # clear the namespace and ingest again
make test      # unit tests; the HydraDB round-trip test runs when port 7687 is open
make lint      # ruff, then SelfGraph graph lint -> reports/lint_report.json
```

### Rerunning the benchmark

A rerun of `make eval` will not reproduce the committed numbers exactly:

- The Anthropic API does not return bit-identical text at temperature 0, so a few verdicts can flip.
- Latency and cost depend on machine load and the network, so they will differ.
- `python scripts/fill_article.py --check` compares the article with the committed
  `reports/eval_results.json`. After your own `make eval`, run `python scripts/fill_article.py`.
  It writes the article from your results and exits 0. It fails only if an article number is missing from
  your results file. A `warning:` line names each README `## Results` cell and each fixed article sentence
  (for example "Evidence Synthesis is the one category Reference C wins") that your results no longer
  support. Edit those by hand.

## Runtime

| Item | Value |
|---|---|
| Image | `ghcr.io/hydra-db/hydradb:latest`, v0.5.0 (the plan's `hydra-db/hydradb` does not exist on Docker Hub) |
| Object store | RustFS (`rustfs/rustfs:latest`), S3-compatible, inside the compose network only |
| Compose project / containers | `trialgraph` / `trialgraph-hydradb`, `trialgraph-s3` (plus the one-shot `trialgraph-s3-init`) |
| Ports (loopback only) | Bolt `7687`, HTTP `8443`, admin `9090` (`/readyz`) |
| Data directory | `$HYDRADB_DATA_DIR`, default `./.hydradb`; holds `s3/` (the graph) and `auth-token` |
| Auth | any user name, password = contents of `auth-token` (dev default `local-development-token-32-bytes`) |
| SelfGraph | 0.3.0, `HydraDBStore("neo4j://127.0.0.1:7687", auth=("neo4j", token))` |
| Namespace | `trialgraph_eval` |

Why the S3 store: with `CLOUD_PROVIDER=local`, HydraDB 0.5.0 rejects every write after its first restart on a
non-empty store ("`PutMode::Update` not yet implemented by LocalFileSystem",
[hydradb#318](https://github.com/hydra-db/hydradb/issues/318)). The fix is merged on HydraDB `main` but not in a
published image. We hit it after one restart. RustFS supports conditional puts; a write, restart, write, delete
cycle passes on it.

### Sharing one HydraDB across git worktrees

Only one HydraDB container runs. Its names and ports are fixed, so a second `docker compose up` from another
worktree would collide. The ingested graph lives in `/Users/vaibhaav/trial-graph/.hydradb` (the main checkout,
gitignored), so it outlives any worktree.

From another worktree:

1. Check the container is up: `docker ps --filter name=trialgraph` and `curl -fsS http://127.0.0.1:9090/readyz`.
2. `make up` is safe to run. It sees the running container, prints the graph data directory, waits for
   readiness, and does not start a second node.
3. Connect with the defaults (`HYDRADB_URI=neo4j://127.0.0.1:7687`, `HYDRADB_TOKEN`,
   `TRIALGRAPH_NAMESPACE=trialgraph_eval`). `python -m trialgraph.ingest --status` prints the namespace counts.
4. Treat `trialgraph_eval` as read-only. Phase 2 code should only call reads (`retrieve`, `search`,
   `check_answerable`, `find_path`, `neighbors`, `diff`). Write experiments go in their own namespace.

If the containers are down, start them against the shared directory, not a fresh one:

```bash
HYDRADB_DATA_DIR=/Users/vaibhaav/trial-graph/.hydradb make up
```

## How ingestion works

`src/trialgraph/ingest.py` turns each CT.gov v2 record into one markdown document with `##` sections
(Identification, Status, Sponsor, Conditions, Design, Interventions, Registered Outcomes, Outcome Measures
(posted results), Eligibility). It builds SelfGraph facts from the same structured fields. Every relation's
evidence quote is a line of that markdown. Documents go in through
`insert.text(..., chunking="markdown", facts=...)`, so:

- No LLM extraction runs and nothing is billed. The fields are already structured.
- Passages keep their `[section: ...]` header for citations.
- Entity ids are deterministic. Shared values use the name (`interventiontype:drug`). Trial-scoped clauses use a
  hash of their text (`eligibilitycriterion:nct01435018-inc-<sha1>`), so an amended clause is a new entity and
  the old relation is retired, not silently renamed.
- Writes use `schema_mode="strict"` against the ontology in `src/trialgraph/schema.py`.
- Each trial stores an `ingest_key` (hash of its document sequence). A rerun skips trials whose key matches,
  and clears and rewrites a trial whose key changed.
- Relations go in at most 25 per call (`WRITE_BATCH`). SelfGraph 0.3.0 looks up existing edges with
  `WHERE r.sid IN $sids`, which HydraDB 0.5.0 runs as a full edge scan. One 101-relation call took the node from
  0.4 GiB to 3.4 GiB of memory, and two such calls exhausted the 7.7 GiB Docker VM. Only the last call of a
  document passes `replace_source=True`. Chunked and single-call writes gave identical relation ids, revisions,
  and `as_of` snapshots on NCT01601847.

The vector baselines in Phase 2 index the current markdown documents.

Source data is committed under `data/ctgov/`, so every checkout ingests the same records:
`snapshots/<NCT>.json` holds the 13 tier_a records as fetched on 2026-12-13, and `history/<NCT>/` holds the
protocol version history below.

### Protocol amendment history

Five tier_a trials carry their full ClinicalTrials.gov version history (`changes.json` plus `v<N>.json` per
version). Each version is written in order with its `changes[].date` as `event_time`. The last document is the
newest version's protocol plus the current record's posted results. It does not use the current record's
protocol text: the v2 API formats eligibility text differently from the history pages, and re-splitting
unchanged criteria would look like an amendment. `data_loader.load_history` turns the history pages' HTML criteria lists into
bullets and unescapes HTML entities.

| Trial | Versions | First | Last |
|---|---:|---|---|
| NCT01435018 | 22 | 2011-09-14 | 2021-09-24 |
| NCT01601847 | 10 | 2012-05-17 | 2018-05-08 |
| NCT02059408 | 11 | 2014-02-10 | 2019-12-18 |
| NCT04671017 | 9 | 2020-12-15 | 2022-04-19 |
| NCT06127823 | 7 | 2023-11-08 | 2026-07-03 |

Point-in-time reads use valid time. `neighbors("trial:nct01435018", as_of=...)` returns 70 relations as of
2012-01-01 and 181 as of 2026-12-01; between 2016-01-01 and 2020-01-01, 135 relations were added and 30 retired.
`graph.diff(since, until)` reads by write time, not by these dates, so a dated redline compares two `as_of`
reads.

`tests/test_amendments.py` checks two real amendments against live HydraDB:

| Trial | Field | Before | After | Effective |
|---|---|---|---|---|
| NCT02059408 | Phase (`HAS_PHASE`) | Phase 3 | N/A (relation retired) | 2017-04-18 |
| NCT01601847 | Inclusion criterion | baseline 25(OH) D level < 15 ng/ml | < 10 ng/ml | 2016-01-08 |

For each one it asserts the `as_of` read on the day before and on the effective date. It also asserts that
`graph.diff(since, until)` over the amending version's write window lists the retired relation, and that a
different window does not.

### tier_a ingestion result

From `reports/lint_report.json` and the `make ingest` log:

| Count | Value |
|---|---:|
| Trials (sources) | 13 |
| Documents written (59 versions + 13 current records) | 72 |
| Relations retired by amendments | 131 |
| Entities (current and retired) | 819 |
| Current relations | 1076 |
| Critical lint issues (`type_off_schema`, `unsupported_fact`, `unresolved_placeholder`) | 0 |
| `orphan_entity` (clauses only past versions stated) | 91 |

The full ingest has more `REQUIRES_CRITERION` relations than an ingest of the current records alone. The
history pages' criteria markup splits some criteria into more bullets.

| Entity type | Count | Relation type (current) | Count |
|---|---:|---|---:|
| EligibilityCriterion | 399 | REQUIRES_CRITERION | 372 |
| OutcomeMeasure | 330 | HAS_OUTCOME | 297 |
| Intervention | 23 | HAS_DESIGNATION | 297 |
| Condition | 21 | TARGETS_CONDITION | 21 |
| Trial | 13 | HAS_INTERVENTION_TYPE | 20 |
| Sponsor | 12 | USES_INTERVENTION | 19 |
| StudyDesign | 7 | SPONSORED_BY | 13 |
| InterventionType | 6 | HAS_STUDY_DESIGN | 13 |
| Phase | 5 | HAS_MIN_AGE | 11 |
| OutcomeDesignation | 3 | HAS_PHASE | 8 |
| | | HAS_MAX_AGE | 5 |

## Go-to-market

Full brief: [`docs/gtm_brief.md`](docs/gtm_brief.md).

| Question | Answer |
|---|---|
| Buyer | Clinical Operations and Protocol Feasibility leads at mid-size biotechs and CROs; Medical Monitors use it. |
| Pain | A substantial protocol amendment has a median direct cost of $141,000 (Phase II) and $535,000 (Phase III); sponsors judged almost half avoidable, often eligibility changes ([Getz et al. 2016](https://journals.sagepub.com/doi/abs/10.1177/2168479016632271)). |
| Why not generic RAG | Reviewers under 21 CFR Part 11 / ICH-GCP need each claim traced to a source. TrialGraph returns verbatim `[n]` citations with NCT IDs, the graph path, abstention on missing evidence, `as_of` amendment reads, and `certify` sign-off. |
| Wedge and price | Feasibility & Amendment Audit workspace over CT.gov, $30K to $150K per year; expand into internal protocol libraries. |
| Not yet tested | No customer interviews; 13-trial benchmark; internal PDFs need LLM extraction. |

## Web app (`make ui`)

`src/trialgraph/api.py` (FastAPI) serves the API and the static app in `web/` from one process
(http://127.0.0.1:8000/). Ask and Compare answer with **TrialGraph v2**: namespace `trialgraph_eval_v2` with
aggregate routing on, the system of the `trialgraph_v2` rerun above. A question about how often something occurs
is answered from fixed graph queries and shows the counted rows as "Computed from the graph" (counts, not
protocol citations). A question with an "as of" date skips routing and takes the normal retrieval path, because
the templates read current records only. `TRIALGRAPH_SERVE_NAMESPACE` and `TRIALGRAPH_AGGREGATE_ROUTING=0`
override this. Overview and Benchmark label the published run (TrialGraph v1) and the live system (v2) separately.

Startup warms the graph cache and the comparison index in the background (`TRIALGRAPH_GRAPH_WARMUP=0` /
`TRIALGRAPH_COMPARE_WARMUP=0` turn them off). The aggregate facts and the hybrid index's chunk vectors are cached
under `data/cache/` (keyed by namespace + graph fingerprint, and by corpus + embedding model), so a restart does
not depend on the slow queries or re-embedding. At most `TRIALGRAPH_MAX_CONCURRENT_ANSWERS` (2) answers run at
once; others get a "busy" reply the UI retries. Failures show plain messages; causes go to the server log.

The app has six views:

| View | What it shows |
|---|---|
| Overview | The problem in one sentence; each system's accuracy and mean trials in context, read from `reports/eval_results.json` at request time; how an answer is made; where TrialGraph loses |
| Compare | One question to hybrid RAG and to TrialGraph side by side: final answer, correct or incorrect against the benchmark answer, trials reached out of 13, tokens, latency, cost, citations, and TrialGraph's evidence graph |
| Ask | One question to TrialGraph, optionally as the protocols stood on a date, with the evidence graph and an edge list that carries the Certify sign-off |
| Amendments | A trial as of any date, and a redline against an earlier date |
| Protocol check | A pasted draft's eligibility criteria against precedent trials in an indication (the indication node) |
| Benchmark | Result rows, accuracy, cost and speed, accuracy by question type, both charts, the questions TrialGraph gets wrong, and how to reproduce the run |

The evidence graph is hand-rolled SVG (`web/graph.js`). Trials on the left link to the shared values they
reach (intervention types, outcome designations, eligibility); select a trial to expand its intermediate facts,
or any other node to open the citations behind it. The edge list under it is the same data as text. Design
decisions and the "will not do" list are in [`docs/design-brief.md`](docs/design-brief.md). Fonts (Public Sans,
Source Serif 4) are self-hosted under the SIL Open Font License; nothing loads from a CDN.

| Endpoint | What it does |
|---|---|
| `GET /health` | HydraDB reachability, namespaces, whether an LLM key is set |
| `POST /query` | `{question, as_of?}` -> `graph_rag.answer()` on TrialGraph v2; answer, `[n]` citations, traversal path, tokens, latency, cost; `computed` rows when routed |
| `GET /path?src=&dst=` | `find_path` between two entity ids, as typed edges with relation ids |
| `GET /trials` | the 13 benchmark trials; `has_history` and amendment dates for the 5 with version history |
| `GET /trials/{nct}/snapshot?as_of=` | the trial's relations as they stood on a date |
| `GET /diff?nct_id=&since=&until=` | dated redline: added, revised, retired clauses |
| `POST /certify` | Medical Monitor sign-off on one relation (`relation_id`, or `src_id` + `rel_type` + `dst_id`) |
| `GET /certifications?ids=&edges=` | sign-off status by relation id or by `src\|REL\|dst` edge key |
| `POST /compare` | `{question, as_of?}` -> TrialGraph (v2) and hybrid RAG answers, run concurrently; each side's own result or error (`graph_error`, `hybrid_error`); the benchmark answer and options for a benchmark question; trials covered by each |
| `GET /benchmark/summary` | per-system results, losses and run metadata from `reports/eval_results.json`; the live system's (v2) figures from `reports/eval_v2_compare.json` |
| `GET /benchmark/questions/{id}` | one benchmark question with every system's recorded answer |
| `POST /benchmark/grade` | `{question, replies}` -> correct or incorrect for each reply to a benchmark question, with `make eval`'s deterministic rules |
| `GET /reports/eval_results.json`, `/reports/eval_summary.md`, `/reports/charts/{name}` | the benchmark's source files |

Redlines come from two `as_of` reads of the trial, not from `graph.diff`, because `graph.diff` reads by write
time. Clause ids hash the clause text, so an edited clause reads as one retired and one added relation. The API
reports such a pair as `revised` when relation type and clause kind (inclusion, exclusion, registered, results)
match and the texts are at least 50% similar (`difflib`). Example, NCT01601847 from 2012-06-01 to 2018-12-31:
`30 0/7-36 6/7 weeks gestational age` became `28 0/7-36 6/7 weeks`, and `baseline 25(OH) D level < 15 ng/ml`
became `< 10 ng/ml`.

Certification never writes to `trialgraph_eval`, so benchmark runs read the graph `make ingest` built. `/certify`
copies the relation, its two endpoint entities, and its evidence quotes into `trialgraph_review`
(`TRIALGRAPH_REVIEW_NAMESPACE`) under the same relation id, then calls `relations.certify(id, by=...)` there.
The `[certified]` badge reads from that namespace.

## Dataset notes

See [`docs/dataset_audit.md`](docs/dataset_audit.md). Two findings matter for Phase 2:

- The benchmark's outcome designations come from posted-results outcome measures. Registered protocol outcomes
  give 0 of 11 correct answers on the designation-filter templates; results outcomes give 11 of 11.
  `OutcomeMeasure.properties.source` records which kind each one is.
- `datasets.load_dataset` fails on tier_b; `data_loader.load_qa` reads the parquet files directly.

## SelfGraph API facts that differ from the plan

| Plan says | Installed SelfGraph 0.3.0 |
|---|---|
| `graph.lint(...)` | No `lint` method. `await graph.readiness()` returns `.lint` (list of `LintIssue(code, count, sample)`) and `.counts`. CLI: `selfgraph readiness`. |
| `max_count=1` "where supported" | Supported on relation endpoints: `{"from": {"types": [...], "max_count": 1}}`, enforced with `contradiction="supersede"`. |
| `retrieve(..., skip_hubs=True, numbered=True)` | Both exist. `max_tier` is a `SelfGraph(...)` constructor option, not a `retrieve` argument. |
| `check_answerable(question, depth=3)` | Exists. Returns `verdict` in `answerable` / `partial` / `not_answerable` / `uncertain`, plus `hub_only`, `missing`, `connected`. |
| `relations.certify(rid)` | Signature is `relations.certify(id, *, by: str)`; `by` (who signs off) is required. `relations.uncertify` also exists. |
| `graph.diff(since, until)` | Exists: `diff(since, until=None, *, entity=None, cursor=None, limit=None)`. It reads by write time, not valid time, so it cannot redline protocol versions by their effective dates. |
| `relations.list(..., as_of=)` (time reference doc) | `relations.list` takes no `as_of`; it raises `unknown option 'as_of'`. Use `neighbors(id, as_of=...)` or `retrieve(..., as_of=...)`. List `limit` is capped at 1000. |
| Synonyms | `synonyms` and `aliases` are fields on schema `EntityType` and `RelationType`. Value synonyms (`pediatric` for `Child`) are entity aliases. |
| Entity deletion | Deleting every entity in a namespace leaves its source records; there is no source delete in 0.3.0. |

## Attribution

This project builds on the data, software and research below. Licenses come from each project's own
dataset card, repository or package metadata, checked on 2026-12-13.

### Data

**Parexel/clinical-trials-qa** ([Hugging Face](https://huggingface.co/datasets/Parexel/clinical-trials-qa)), by
Parexel. The dataset card gives the license as `cc-by-4.0` and states "QA Pairs: CC BY 4.0 - Free to use
with attribution". We use its tier_a questions and answers unchanged at revision
`1b733a9247023d5f93148215482964a7f88f7dea`. The card asks users to cite it as "Clinical Trials QA: A
Multi-Tier RAG Benchmark" (Parexel, 2026, Hugging Face).

**ClinicalTrials.gov.** The protocol records come from ClinicalTrials.gov, a database of the U.S. National
Library of Medicine. Its [Terms and Conditions](https://clinicaltrials.gov/about-site/terms-conditions)
(last updated January 31, 2023) ask anyone who publishes or distributes the data to attribute the source as
ClinicalTrials.gov, keep the data current, display the date ClinicalTrials.gov processed it, and describe
any modifications. The terms also state that the data "carry an international copyright outside the United
States and its Territories or Possessions" and that some data may be subject to third-party copyright.
The dataset card above describes the protocol documents as public domain; we follow the ClinicalTrials.gov
terms where the two differ.

- Source: ClinicalTrials.gov, through the v2 API (current records) and the study history pages (versions).
- Processing date: the 13 current records carry `versionHolder` 2026-12-11. We fetched them on 2026-12-13
  and saved the history pages the same day.
- Not kept current: `data/ctgov/` is a frozen snapshot, so the benchmark reruns on the same records. For
  current information, read the trial on ClinicalTrials.gov.
- Modifications:
  - Each record is rendered as one markdown document with `##` sections.
  - History-page strings are HTML-unescaped, and HTML eligibility lists are rewritten as `* ` bullets.
  - Graph facts are derived from the structured fields.
  - Field values are not edited. Details are in "How ingestion works" above and in
    [`docs/dataset_audit.md`](docs/dataset_audit.md).

### Graph storage and SDK

- [HydraDB](https://github.com/hydra-db/hydradb), graph database. License: Elastic License 2.0 (ELv2). We
  run the published image `ghcr.io/hydra-db/hydradb`.
- [SelfGraph](https://github.com/hydra-db/selfgraph), knowledge-graph SDK. License: Apache License 2.0.
- [RustFS](https://github.com/rustfs/rustfs), the S3-compatible object store in `docker-compose.yml`. License: Apache License 2.0.

### Models

- **Anthropic API**, model `claude-sonnet-4-6`, answers every question for every system in `make eval`
  and serves answers in `make ui`. Use is subject to
  [Anthropic's Commercial Terms](https://www.anthropic.com/legal/commercial-terms). No model weights are
  redistributed.
- **[BAAI/bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5)**, the local embedding model for
  both vector baselines. License on the model card: MIT.
- **[fastembed](https://github.com/qdrant/fastembed)**, by Qdrant, which runs that model. License: Apache
  License 2.0.

### Research

- Haoyu Han, Li Ma, Yu Wang, Harry Shomer, Yongjia Lei, Zhisheng Qi, Kai Guo, Zhigang Hua, Bo Long, Hui
  Liu, Charu C. Aggarwal and Jiliang Tang. "RAG vs. GraphRAG: A Systematic Evaluation and Key Insights."
  [arXiv:2502.11371](https://arxiv.org/abs/2502.11371), 2025. The article cites it for its framing.

### Python libraries

The direct dependencies in `pyproject.toml`, plus `litellm`, which carries the LLM calls through
`selfgraph[llm]`. The table is generated from installed package metadata by
`python scripts/attribution_libs.py`; rerun it after changing dependencies.

| Library | Version | License (from package metadata) |
|---|---|---|
| [selfgraph](https://pypi.org/project/selfgraph/) | 0.3.0 | Apache-2.0 |
| [datasets](https://pypi.org/project/datasets/) | 5.2.0 | Apache 2.0 |
| [huggingface_hub](https://pypi.org/project/huggingface_hub/) | 1.33.0 | Apache-2.0 |
| [pandas](https://pypi.org/project/pandas/) | 3.1.2 | BSD-3-Clause |
| [pyarrow](https://pypi.org/project/pyarrow/) | 26.0.1 | Apache-2.0 |
| [httpx](https://pypi.org/project/httpx/) | 0.29.0 | BSD-3-Clause |
| [pydantic](https://pypi.org/project/pydantic/) | 2.14.4 | MIT |
| [fastapi](https://pypi.org/project/fastapi/) | 0.168.0 | MIT |
| [uvicorn](https://pypi.org/project/uvicorn/) | 0.56.0 | BSD-3-Clause |
| [matplotlib](https://pypi.org/project/matplotlib/) | 3.11.2 | Python Software Foundation License |
| [fastembed](https://pypi.org/project/fastembed/) | 0.9.1 | Apache-2.0 |
| [tiktoken](https://pypi.org/project/tiktoken/) | 0.14.0 | MIT License |
| [pytest](https://pypi.org/project/pytest/) | 9.2.0 | MIT |
| [ruff](https://pypi.org/project/ruff/) | 0.17.7 | MIT |
| [litellm](https://pypi.org/project/litellm/) | 1.113.4 | MIT |

This repository does not yet include its own license file.
