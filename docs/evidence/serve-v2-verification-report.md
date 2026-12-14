# PR #50 verification report: serve TrialGraph v2, failure handling, QA phase 1 defects

Branch `orchestrator/trial-graph-4/serve-v2`, head **b9dc16d**. Written 2026-12-15 (IST). All evidence paths are relative to this file.

## Summary

| Bar | Result |
|---|---|
| A. Live == benchmark (347 tier_a via live HTTP /query) | **347/347 answered, correctness agrees 347/347** (334 correct live, 334 recorded); 340/347 identical final strings, the 7 others are wording only and correct on both sides; cost $2.42 |
| A. Example links + user question via /compare | 7/7 HTTP 200; TrialGraph correct on all 6 benchmark examples; the unanswerable example abstains |
| B/C. Cold-start / failure matrix, real server restarts | 11 states on b9dc16d, **70/70 checks pass**, screenshots at 1280 and 390 for each state (QA phase 2 was running on the same benchmark node at the same time) |
| D. Bombadil, compare + Ask flows | 4 runs × 4 min on b9dc16d (1280 + 390, normal + random failures): **0 violations**, 0 HTTP 500s, 0 connections to the indication node |
| Unit tests | **752 passed, 0 failed** (`pytest -m "not integration"`, venv synced from requirements.lock); `make verify` 52/52; `fill_article.py --check` passes |
| Browser regression tests | tests/e2e: 12 passed (D1, D2, D3, D4, D6, D9, D10, D11, D12, D14, D15, whitespace submit) |
| D17 cold start (real restarts of :8000) | first start, no cache: port 3.8 s, comparison index ready 108 s (benchmark node shared with QA); restart with the cache: port 1.7 s, **index ready 5.3 s**; first compare after a cached start: 11 s, correct |

## A. Live == benchmark

- Run: the user's server on :8000, restarted from a frozen copy of PR head 39a451b with a spend cap of $15 and no rate limit for this run only (both back to defaults afterwards). `live347/tg4-live347.py` sent HTTP `POST /query` at concurrency 2, graded each reply with the app's own `/benchmark/grade`, and compared against `reports/eval_v2_results.json`. Raw rows: `live347/tg4-live347.jsonl`.
- 347/347 HTTP 200, 0 retries, 0 errors. 163 routed to templates (the recorded run also routed 163).
- **Correctness disagreements: none.** Data-integrity read: the post-restart trialgraph_eval_v2 gives the same graded results as the recorded run on every question.
- The 7 final-string differences (all correct on both sides):

| id | live | recorded |
|---|---|---|
| c54af03c18b12f53 | 100.0%, ALL | ALL (100.0%, Very Common) |
| 6888e9398481dad2 | "Wheezing in Black Preterm Infants" uses DRUG and DIETARY_SUPPLEMENT; "Abatacept/Uveitis" uses DRUG. | "Wheezing in Black Preterm Infants" uses DRUG and DIETARY_SUPPLEMENT; "Abatacept in Uveitis" uses DRUG only. |
| 51bb331451376794 | NCT02059408 is f (children not eligible), NCT01279954 is t (children eligible) | NCT02059408 (CKD/BP trial): f, NCT01279954 (Abatacept/Uveitis trial): t |
| f01c6ff716c08528 | NCT02059408: OTHER, NCT02812966: DEVICE | NCT02059408 = OTHER, NCT02812966 = DEVICE |
| 186ed0ff8977d268 | t, t | t |
| 56f218d04829c2b5 | NCT04288089 intervention type is DRUG; NCT04671017 intervention type is BIOLOGICAL. | NCT04288089 (H3B-6545/Palbociclib breast cancer study) = DRUG; NCT04671017 (VLA2001 COVID-19 vaccine study) = BIOLOGICAL |
| beb6c9b855ed2503 | NCT04198623: DRUG; NCT01601847: DRUG, DIETARY_SUPPLEMENT | NCT04198623 uses DRUG; NCT01601847 uses DRUG and DIETARY_SUPPLEMENT |

- D7 (published losses fc6f7c80b45826f5 and 646d709d10bb14fe): both now answer **Secondary**, correct and routed.
- Example links (`live347/tg4-examples.json`, served on head 157d30e, the commit before 5c6760f, which only changed compare messages):

| example | gold | TrialGraph | hybrid RAG |
|---|---|---|---|
| overview/compare link id: Which intervention types appear in both Other Pre Specified outcome de… | Drug, Other | DRUG, OTHER (correct) | OTHER (incorrect) |
| compare preset id: Which intervention types appear in both Other Pre Specified outcome de… | Drug, Other | DRUG, OTHER (correct) | OTHER (incorrect) |
| compare preset q: Compare the adult eligibility status of "An Openlabel, Phase II Trial … | t | t, t (correct) | (no final answer) (incorrect) |
| ask preset: Which intervention types appear in both Other Pre Specified outcome de… | Drug, Other | DRUG, OTHER (correct) | OTHER (incorrect) |
| ask preset: What is the per-patient site budget of the abatacept uveitis trial?… | None | abstained | (no final answer) (not graded) |
| ask preset: Compare the adult eligibility status of "An Openlabel, Phase II Trial … | t | t, t (correct) | (no final answer) (incorrect) |
| user question: Which outcome designation (priority level) is most frequently used in … | Secondary | Secondary (correct) | SECONDARY (correct) |

Protocol check's preset was not run live: the indication node 7688 is off-limits while its repair runs. Its error path is covered in the matrix (graph-down state, pointed at a dead port).

## B/C. Cold-start and failure matrix

`matrix/matrix.py` starts the real app (`trialgraph.api:app_factory`, head at the time of the run) once per state with that state's environment, acts in Chrome as soon as the port opens, checks where each message renders and that no internal names appear, screenshots at 1280, then resizes to 390 in the same DOM state. Protocol check always pointed at a dead port (7698), never 7688. Per-state results: `matrix/<state>.json`; server logs: `matrix/<state>-server.log`.

| state | env | checks | what is checked | screenshots |
|---|---|---|---|---|
| cold-compare | `{}` | 7/7 | graph column answered Secondary; graph column marked Correct; no error in either column; status cleared after the answer; computed rows shown; no internal names in body; no uncaught page errors | [cold-compare-waiting-1280.png](matrix/cold-compare-waiting-1280.png), [cold-compare-waiting-390.png](matrix/cold-compare-waiting-390.png), [cold-compare-done-1280.png](matrix/cold-compare-done-1280.png), [cold-compare-done-390.png](matrix/cold-compare-done-390.png) |
| warmup-off | `{"TRIALGRAPH_COMPARE_WARMUP": "0"}` | 7/7 | graph column answered Secondary; graph column marked Correct; no error in either column; status cleared after the answer; computed rows shown; no internal names in body; no uncaught page errors | [warmup-off-waiting-1280.png](matrix/warmup-off-waiting-1280.png), [warmup-off-waiting-390.png](matrix/warmup-off-waiting-390.png), [warmup-off-done-1280.png](matrix/warmup-off-done-1280.png), [warmup-off-done-390.png](matrix/warmup-off-done-390.png) |
| index-fails | `{"TRIALGRAPH_REPORTS_DIR": "/tmp/tg4-matrix/no-reports", "TRIALGRAPH_GRAPH_WARMUP": "0"}` | 5/5 | failure shown in the shared status; columns hidden (not blamed on TrialGraph); no internal names in body; retry with the same question sends a new request; no uncaught page errors | [index-fails-failed-1280.png](matrix/index-fails-failed-1280.png), [index-fails-failed-390.png](matrix/index-fails-failed-390.png) |
| graph-down | `{"HYDRADB_URI": "neo4j://127.0.0.1:7699"}` | 16/16 | header says the graph is not responding; compare names the graph, not the index; columns hidden while the graph is down; no internal names in body; Ask shows the graph cause; no internal names in #answer; Amendments shows a readable error (not a bare 500); Amendments controls disabled; no internal names in body; Protocol check says the precedent graph is not reachable; no internal names in body; benchmark renders content with the graph down; no internal names in body; overview renders content with the graph down; no internal names in body; no uncaught page errors | [graph-down-compare-1280.png](matrix/graph-down-compare-1280.png), [graph-down-compare-390.png](matrix/graph-down-compare-390.png), [graph-down-ask-1280.png](matrix/graph-down-ask-1280.png), [graph-down-ask-390.png](matrix/graph-down-ask-390.png), [graph-down-amendments-1280.png](matrix/graph-down-amendments-1280.png), [graph-down-amendments-390.png](matrix/graph-down-amendments-390.png), [graph-down-check-1280.png](matrix/graph-down-check-1280.png), [graph-down-check-390.png](matrix/graph-down-check-390.png), [graph-down-benchmark-1280.png](matrix/graph-down-benchmark-1280.png), [graph-down-benchmark-390.png](matrix/graph-down-benchmark-390.png), [graph-down-overview-1280.png](matrix/graph-down-overview-1280.png), [graph-down-overview-390.png](matrix/graph-down-overview-390.png) |
| no-key | `{"TRIALGRAPH_ENV_FILE": "/tmp/tg4-matrix/nokey.env", "LLM_API_KEY": null, "TRIALGRAPH_GRAPH_WARMUP": "0"}` | 8/8 | compare: button disabled without a key; compare: reason shown; no internal names in body; ask: button disabled without a key; ask: reason shown; no internal names in body; no answer requests were sent; no uncaught page errors | [no-key-compare-1280.png](matrix/no-key-compare-1280.png), [no-key-compare-390.png](matrix/no-key-compare-390.png), [no-key-ask-1280.png](matrix/no-key-ask-1280.png), [no-key-ask-390.png](matrix/no-key-ask-390.png) |
| spend-cap | `{"TRIALGRAPH_MAX_SPEND_USD": "0.001", "TRIALGRAPH_GRAPH_WARMUP": "0"}` | 6/6 | first compare answers; cap shown in the shared status; no error inside a column; no internal names in body; Ask shows the cap; no uncaught page errors | [spend-cap-capped-1280.png](matrix/spend-cap-capped-1280.png), [spend-cap-capped-390.png](matrix/spend-cap-capped-390.png), [spend-cap-ask-capped-1280.png](matrix/spend-cap-ask-capped-1280.png), [spend-cap-ask-capped-390.png](matrix/spend-cap-ask-capped-390.png) |
| rate-limit | `{"TRIALGRAPH_RATE_LIMIT_PER_MIN": "1", "TRIALGRAPH_GRAPH_WARMUP": "0"}` | 3/3 | rate limit shown in the shared status; no internal names in body; no uncaught page errors | [rate-limit-limited-1280.png](matrix/rate-limit-limited-1280.png), [rate-limit-limited-390.png](matrix/rate-limit-limited-390.png) |
| questions | `{"TRIALGRAPH_GRAPH_WARMUP": "0"}` | 7/7 | empty question sends nothing; very long question refused in the status; no internal names in body; non-benchmark question: both columns answer; non-benchmark question: no verdict, no gold; no internal names in body; no uncaught page errors | [questions-empty-1280.png](matrix/questions-empty-1280.png), [questions-empty-390.png](matrix/questions-empty-390.png), [questions-long-1280.png](matrix/questions-long-1280.png), [questions-long-390.png](matrix/questions-long-390.png), [questions-nontier-1280.png](matrix/questions-nontier-1280.png), [questions-nontier-390.png](matrix/questions-nontier-390.png) |
| as-of | `{"TRIALGRAPH_GRAPH_WARMUP": "0"}` | 3/3 | as_of answers without the computed table; no internal names in body; no uncaught page errors | [as-of-asof-1280.png](matrix/as-of-asof-1280.png), [as-of-asof-390.png](matrix/as-of-asof-390.png) |
| double-submits | `{"TRIALGRAPH_GRAPH_WARMUP": "0"}` | 4/4 | double-click sends one compare (not counting index-warming 503 + auto resubmit); Ask button locked while answering; triple-click sends one Ask; no uncaught page errors | [double-submits-after-1280.png](matrix/double-submits-after-1280.png), [double-submits-after-390.png](matrix/double-submits-after-390.png) |
| concurrent | `{"TRIALGRAPH_MAX_CONCURRENT_ANSWERS": "1", "TRIALGRAPH_SLOT_WAIT_S": "2", "TRIALGRAPH_GRAPH_WARMUP": "0"}` | 4/4 | one tab saw 'busy, retrying'; both tabs finished with an answer; no 500s; no uncaught page errors | [concurrent-busy-other-1280.png](matrix/concurrent-busy-other-1280.png), [concurrent-done-1280.png](matrix/concurrent-done-1280.png), [concurrent-done-390.png](matrix/concurrent-done-390.png) |

Notes:
- cold-compare: the port opened 1.3 s after launch; Compare was clicked straight away. The shared status "Preparing the comparison index…" showed with the columns hidden, then the question was resubmitted automatically and answered Secondary, Correct. Same with `TRIALGRAPH_COMPARE_WARMUP=0`.
- Recovery without a manual retry: index warming, busy (no free answer slot) and graph offline (e2e `test_d11`: the comparison goes out by itself once the graph is back). A failed index build, a missing key, the spend cap and the rate limit cannot recover without an operator, so they show the cause and stop.
- The Benchmark page shows `make eval` and `.env` on purpose in its "Reproduce" section. The leak check excludes that section and `<code>`/`<pre>` text; everything else is checked.
- Harness fix during the run: Compare starts on the hashchange tick after the click, so the first harness version sometimes read the previous enabled button. It now waits 1 s after the click. One double-click count also included the index-warming 503 plus its automatic resubmit; that pair is now counted as one submit.

## D. Bombadil

Spec `bombadil-final/spec-flows.ts`, stub `bombadil-final/stub_app.py` (the real app and UI with fake answers; the index takes 25 s to build in the normal runs; in the CHAOS runs each side fails at random: graph down 15%, no key 10%). Bombadil 0.7.10, headless Chrome, 4 min each, head b9dc16d. Results: `bombadil-final/results.txt`.

Properties: `globalErrorsNeverInAColumn` (index, limits, graph offline and busy never render inside one system's column), `noBlankBesideError` (a column's own error never sits beside a blank column), `compareNeverBlankWhenDone`, `askNeverBlankWhenDone`, `askLockedWhileAnswering`, `noInternalNames` (Bolt URIs, key names, env vars, paths, "Baseline", "Internal Server Error", Traceback), plus Bombadil's no uncaught exceptions/rejections.

| run | width | trace steps | /compare | /query/stream | failed sides / streams exercised | violations | 500s |
|---|---|---|---|---|---|---|---|
| compare, normal | 1280 | 1780 | 61 | 108 | 0 | 0 | 0 |
| ask, normal | 390 | 1752 | 55 | 91 | 0 | 0 | 0 |
| compare, random failures | 1280 | 1775 | 58 | 114 | 37 | 0 | 0 |
| ask, random failures | 390 | 1744 | 40 | 118 | 37 | 0 | 0 |

**Incident, fixed.** An earlier round of these stub servers left Protocol check's live data source in place. When Bombadil clicked the CKD preset, `/draft-check` reached the indication node 7688 during its repair hold (35 connections), and the orchestrator stopped the servers. The stub and the e2e test servers now force the indication URI to a dead port (7698) and inject a draft check that raises; the matrix already did. This round recorded 0 connections to 7688. The stub server has a fake key: with no key the buttons are now disabled (D10), and one intermediate run that forgot the key explored without sending answers. Its result is not counted here. An earlier set of 4 runs on an earlier head of this branch (2,316–2,569 steps each) also found 0 violations. Busy retries were not reached in Bombadil (the Ask lock stops multiple answers from one tab); the matrix `concurrent` state and the unit tests cover them.

## Defect map (QA phase 1 + orchestrator)

| defect | fix | regression test | evidence |
|---|---|---|---|
| D1 cold-start Compare gives up after 30 s, error under TrialGraph | /compare 503 carries `X-Compare-Index: warming`; UI hides both columns, shows one status, polls /health (up to 10 min) and resubmits | e2e `test_d1_cold_compare_waits_for_the_index_and_finishes`; `test_compare.py::test_503_while_the_index_warms…` | matrix cold-compare, warmup-off |
| D2 Compare can't be retried with the same text | `goCompare()` runs directly when the hash is unchanged | e2e `test_d2_same_question_can_be_resubmitted` | matrix index-fails (retry sends again) |
| D3 Ask no in-flight lock; abandoned streams hold connections → 500 | Ask button locked + AbortController; `QuerySlots` (2 answers at once, 20 s wait) → 503 `X-Busy` / SSE `busy` event that the UI retries; client disconnect cancels the work (`_until_disconnect`, the stream generator holds its slot); Bolt pool 8, acquisition 5 s, connect 5 s | `test_answers_beyond_the_slots_get_busy_not_500`, `test_stream_without_a_slot_sends_a_busy_event`, `test_a_disconnected_client_cancels_the_answer`, e2e `test_d3_ask_is_locked_while_answering` | matrix double-submits, concurrent (one tab saw "busy", both finished, no 500s); Bombadil `askLockedWhileAnswering` |
| D4 one side's error kills both columns | /compare returns `graph_error` / `hybrid_error` per side; each column renders its own result or error; a cause shared by both sides shows once in the status | `test_compare_renders_each_side_on_its_own`, `test_compare_hybrid_failure_keeps_the_graph_answer`, e2e `test_d4…` | matrix no-key; Bombadil `noBlankBesideError` on chaos runs |
| D5 leaks (Bolt URIs, key file path, make targets, "Baseline B", env var names) | `public_errors.py` maps graph / key / LLM / timeout / internal failures to plain text and logs the cause; global exception handler; /health error sanitized; draft-check, benchmark 404, rate-limit and spend-cap texts rewritten | `test_public_errors_hide_internals`, `test_no_internal_names_in_user_facing_text` (UI strings + every HTTPException detail), `test_query_with_graph_down…`, `test_query_without_a_model_key…` | matrix leak check in every state; Bombadil `noInternalNames` |
| D6 "t, t" | benchmark t/f answers render as "Yes" / "No" in every render path that has the options (Ask final answer, both Compare columns, the options note); the raw code no longer shows | e2e `test_d6_true_false_answers_read_as_words` | — |
| D7 PRIMARY on outcome-designation rankings | served graph is TrialGraph v2 with aggregate routing | `tests/test_serve_v2.py` | A: both ids Secondary; 347/347 agree |
| D8 / health hangs, no timeouts | /health probe 3 s → degraded; answers time out at 150 s with a plain 504; header refreshes every 20 s with an 8 s fetch timeout | `test_health_reports_degraded_instead_of_hanging` | matrix graph-down header |
| D11 graph offline, Compare blames the index | Compare checks /health first: "The graph database is not responding…", sent as soon as it is back | e2e `test_d11_graph_offline_names_the_real_cause_and_recovers` | matrix graph-down |
| D12 Amendments bare 500 | cause: `/trials` had no error mapping, so the OSError surfaced as 500. Now: global handler → 503 plain message; the page shows an error state, disables its controls, retries on the next visit | `test_trials_with_graph_down_is_a_readable_503`, e2e `test_d12_amendments_error_state` | matrix graph-down amendments shots |
| load_facts 30 s timeouts | facts cached on disk per namespace + graph fingerprint (`data/cache/aggregate_facts/`), 3 attempts with backoff, loaded first in the warm-up; if unavailable the answer takes the normal path with a visible note | `test_facts_load_from_the_disk_cache_without_the_graph`, `test_unavailable_facts_fall_back_with_a_label`, `test_a_slow_aggregate_load_is_retried_once` | :8000 restarts after the cache existed: index ready in 18–42 s |
| D9 nav cut off at 390 px | the nav wraps to a second row on phones; no horizontal scroll | e2e `test_d9_all_nav_links_visible_on_a_phone` | matrix */*-390.png |
| D10 buttons enabled without a key; "12 trials" | no key → Ask and Compare disabled with "Answers are off: this server has no language model key configured." The "12 trials" is the evidence graph counting trials that have edges in the drawn evidence, not the corpus (13). The caption now says "from N trials (trials whose facts produced no edge are not drawn)". | e2e `test_d10_no_key_disables_answers_with_a_reason` | matrix no-key (0 answer requests sent) |
| D13 raw index error; /health internals | index failure → fixed user message, raw cause to logs only; `/health` error fields sanitized; with `TRIALGRAPH_READ_ONLY=1` (the #44 deploy flag) /health returns only status, hydradb, hydradb_error, llm_key_present, compare_index | `test_index_failure_is_never_shown_verbatim`, `test_public_health_hides_internals` | matrix index-fails |
| D14 Compare locked up to 180 s while waiting | the button is free while waiting (index, graph offline, busy); a new question supersedes the waiting one. Locked only while a request is out | e2e `test_d14_new_question_supersedes_a_waiting_one` | matrix double-submits |
| D1 text "about 15 s" | removed from the API message | `test_compare.py` 503 contract | — |
| E warm-up depends on one long query | facts: disk first (namespace + fingerprint; newest cache if the fingerprint read itself fails), then refreshed live in the background and swapped in if changed. Warm-up warms each read separately; one failure is logged and the rest stay warm | `test_cached_facts_refresh_in_the_background`, `test_warm_up_survives_one_failing_read` | :8000 restart: index ready in 18–42 s, facts served from `data/cache/aggregate_facts/` |
| D15 "14 of 13 trials" + source-id leak | the v2 graph holds per-trial source entities (`criteria:NCT02683993`). The context the model reads is unchanged (answers stay identical to the benchmark run), but trials in context, citations and computed members map to distinct real NCT ids, so the id never reaches the API. Counted answers say "Counted over all 13 trials; N are in the counted groups" instead of "N of 13 reached the model" | `test_trials_in_context_are_distinct_real_nct_ids`, e2e `test_d15_counted_answer_coverage_label` | `d15-d16/d15-compare-adult-*.png` (13 of 13, Yes, Yes) |
| D16 pages contradict the live app | `/benchmark/summary` carries `live` (v2 test half 166/173 = 96.0% vs SQL 93.1% and published 89.0%; all 347 = 96.3%; 163 counted; per-loss `live_correct`). Overview and Benchmark label the rows "Published benchmark run (TrialGraph v1)" and add "The live app: TrialGraph v2" with the README's disclosures; the losses table adds a "Live app (v2)" column and "Compare live" links | `test_summary_labels_the_live_v2_system_and_its_view_of_v1_losses` | `d15-d16/d16-overview-*.png`, `d16-benchmark-*.png` |
| D17 slow cold start | the hybrid index's chunk vectors are cached under `data/cache/hybrid_index/`, keyed by chunk texts + embedding model + fastembed version + chunk size; the query embedder loads on the first question | `test_hybrid_index_cache_skips_embedding_and_ranks_the_same` (identical rankings and contexts; a changed corpus re-embeds) | 108 s → 5.3 s (summary table) |
| Nits | "1 question per minute"; a whitespace-only submit says "Type a question first." and clears the earlier result or error (Ask and Compare) | e2e `test_whitespace_submit_clears_old_output`; `test_compare.py` rate limit | — |
| very long / empty questions | 422 "Type a question first." / over 2,000 characters refused | `test_very_long_and_empty_questions_are_refused_plainly` | matrix questions |

## F. test_chunk_guard

Root cause: my worktree's `.venv` had drifted from the lock. `kuzu==0.11.3` and `lightrag-hku==1.5.8` are in `requirements.lock` but were not installed, so `KuzuStore` raised `StoreError: the 'kuzu' package is required` and test_chunk_guard ×2 + test_lightrag_baseline failed. In a fresh `make setup` venv (uv, from the PR #48 lock) on main 731fe51: 720 passed, 0 failed. After `uv pip sync requirements.lock` in this worktree, PR #50 at 3d19bba: 746 passed, 0 failed. The SelfGraph pin guard works; my earlier "fails on main" was wrong.

## Not covered / known gaps

- Protocol check happy path, Certify, keyboard-only submit: not tested here (7688 off-limits; out of scope).
- Bombadil and the e2e tests run against fake answers; the matrix and A runs use the real graph and model. None of this proves the whole system correct; it covers the states listed.
- The 347-question live run used head 39a451b's answer code; D15's change maps ids only at the output, so answers are unchanged. Later commits changed error handling, slots and the facts cache, not the answer path. The example links and the user's question were rechecked on the later head.
