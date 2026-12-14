# Web app (`make ui`)


`src/trialgraph/api.py` (FastAPI) serves the API and the static app in `web/` from one process
(http://127.0.0.1:8000/). Ask and Compare answer with **TrialGraph v2**: namespace `trialgraph_eval_v2` with
aggregate routing on, the system of the `trialgraph_v2` rerun ([benchmark](benchmark.md#results-in-full)). A question about how often something occurs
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
decisions and the "will not do" list are in [`docs/design-brief.md`](design-brief.md). Fonts (Public Sans,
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
