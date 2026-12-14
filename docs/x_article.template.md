<!--
TEMPLATE. `python scripts/fill_article.py` fills every double-brace placeholder from
reports/eval_results.json and writes docs/x_article.md. It fails on a missing key, a leftover
placeholder, or any number in the output that eval_results.json does not contain. Edit this file,
not docs/x_article.md.
-->

# On SQL-generated trial questions, a text-to-SQL agent scored highest. A schema-first graph came second.

Han et al. ([arXiv:2502.11371](https://arxiv.org/abs/2502.11371)) ran RAG and GraphRAG on the same
benchmarks and found each one wins on different question types. Many GraphRAG write-ups also compare
against a vector baseline that reads less text than the graph does. We wanted a test without that gap.

We built TrialGraph: ClinicalTrials.gov protocols from
[`Parexel/clinical-trials-qa`](https://huggingface.co/datasets/Parexel/clinical-trials-qa), turned into a
graph by [SelfGraph](https://github.com/hydra-db/selfgraph) and stored in
[HydraDB](https://github.com/hydra-db/hydradb). We ran it against two vector baselines, a full-corpus
ceiling, a text-to-SQL agent and LightRAG on the same {{n_questions}} questions.

The short version: the text-to-SQL agent scored {{acc_sql}}, TrialGraph {{acc_tg}}, the full corpus in
context {{acc_c}}, LightRAG {{acc_lr}}, and token-matched hybrid RAG {{acc_b}}. Every answer in this
benchmark was produced by a SQL query over AACT-style tables, so a SQL agent is the natural fit for it.
TrialGraph's case rests on what the benchmark does not measure, covered at the end.

After the published run we made one disclosed change and reran TrialGraph as a separate system,
`trialgraph_v2`: aggregate questions (counts, rankings, shares) now go to fixed Cypher templates. The
templates were written on a dev half of the questions only. On the held-out test half, `trialgraph_v2`
scored {{v2_test_acc}} ({{v2_test_correct}} of {{v2_test_n}}) against the SQL agent's {{sql_test_acc}}
on the same questions. The published rows above stay as they were.

## Setup

Every system reads the same {{n_trials}} frozen CT.gov records. The vector baselines, Reference C and
LightRAG read the same markdown rendering of them; TrialGraph reads the graph built from them; the SQL
agent queries SQLite tables built from them. One LLM answers for all of them: `{{llm_model}}` at temperature {{llm_temperature}}, with one shared answer prompt.
One grader scores every reply against the dataset's ground truth, and an abstention counts as wrong.

| System | What goes into the prompt | Avg retrieved tokens |
|---|---|---:|
| Baseline A | dense top-10 chunks (`{{embedding_model}}`) | {{tokens_a}} |
| Baseline B | hybrid BM25 + dense with reciprocal rank fusion, filled to TrialGraph's token count | {{tokens_b}} |
| TrialGraph | a per-trial fact table built from HydraDB relations, with numbered `[n]` evidence lines | {{tokens_tg}} |
| Reference C | all {{n_trials}} protocol documents | {{tokens_c}} |
| Text-to-SQL agent | the schema, then the rows of the queries it writes (up to a few SQL steps) | {{tokens_sql}} |
| LightRAG | its own `mix` retrieval over an LLM-extracted entity graph plus raw chunks | {{tokens_lr}} |

Baseline B is the fair fight. Its token target was {{token_target}}, TrialGraph's mean, and it measured
{{tokens_b}}. Reference C is not a retrieval system. It shows what the LLM does with the whole corpus in
view, at {{tokens_ratio_c_tg}} TrialGraph's tokens per question, and its prompt grows with every trial
you add. The SQL agent and LightRAG are not token-matched: each decides its own context.

The dataset ships the SQL query behind every ground-truth answer. The SQL agent never sees those queries,
the answers or the questions when its schema and prompts are built, but its tables have the same shape
as the ones the benchmark was generated from.

## Results

| System | Accuracy | Correct | Abstained | Citation grounding |
|---|---:|---:|---:|---:|
| Baseline A | {{acc_a}} | {{correct_a}} | {{abstain_a}} | {{grounding_a}} |
| Baseline B (token-matched) | {{acc_b}} | {{correct_b}} | {{abstain_b}} | {{grounding_b}} |
| TrialGraph | **{{acc_tg}}** | {{correct_tg}} | {{abstain_tg}} | {{grounding_tg}} |
| Reference C (full corpus) | {{acc_c}} | {{correct_c}} | {{abstain_c}} | {{grounding_c}} |
| Text-to-SQL agent | **{{acc_sql}}** | {{correct_sql}} | {{abstain_sql}} | n/a (cites SQL rows) |
| LightRAG | {{acc_lr}} | {{correct_lr}} | {{abstain_lr}} | {{grounding_lr}} |

![Accuracy by question type](../reports/charts/accuracy_by_type.png)

| Question type (n) | Baseline A | Baseline B | TrialGraph | Reference C | SQL agent | LightRAG |
|---|---:|---:|---:|---:|---:|---:|
| Cross-Comparison ({{n_cross}}) | {{acc_a_cross}} | {{acc_b_cross}} | {{acc_tg_cross}} | {{acc_c_cross}} | {{acc_sql_cross}} | {{acc_lr_cross}} |
| Evidence Synthesis ({{n_synth}}) | {{acc_a_synth}} | {{acc_b_synth}} | {{acc_tg_synth}} | {{acc_c_synth}} | {{acc_sql_synth}} | {{acc_lr_synth}} |
| Multi-Hop Reasoning ({{n_multihop}}) | {{acc_a_multihop}} | {{acc_b_multihop}} | {{acc_tg_multihop}} | {{acc_c_multihop}} | {{acc_sql_multihop}} | {{acc_lr_multihop}} |
| Subset Reasoning ({{n_subset}}) | {{acc_a_subset}} | {{acc_b_subset}} | {{acc_tg_subset}} | {{acc_c_subset}} | {{acc_sql_subset}} | {{acc_lr_subset}} |

Every tier_a question asks about a set of trials or names two of them, so a correct answer needs one
field from every trial in the set. Similarity search does not deliver that. Baseline B had chunks from
{{trials_b}} trials in context on average, and TrialGraph's fact table covered all {{n_trials}}.

The SQL agent needs no such coverage: a `JOIN` with a `WHERE` clause reaches every trial in the set and
returns only the matching rows, which is why it reads {{tokens_sql}} tokens on average. On these
questions it is the strongest system. It beats TrialGraph on Evidence Synthesis ({{acc_sql_synth}} against
{{acc_tg_synth}}), ties it on Multi-Hop and Subset Reasoning, and TrialGraph leads only on
Cross-Comparison ({{acc_tg_cross}} against {{acc_sql_cross}}).

LightRAG builds its graph by asking the LLM to extract entities and relations from the text. On the same
records it scored {{acc_lr}}, with {{abstain_lr}} abstentions, and {{grounding_lr}} of its answers cite
verbatim protocol text: its entity and relation descriptions are LLM-written, so citing them fails the
verbatim check. TrialGraph's schema comes from CT.gov's structured fields. On this benchmark, a graph
with a fixed schema scored higher than a generic LLM-extracted one.

## A later rerun: aggregate templates (`trialgraph_v2`)

This is a separate row, not a replacement for the published TrialGraph result. It ran later on its own
graph namespace, `{{v2_namespace}}`, with the same model, answer prompt and grader.

What changed: a router sends aggregate questions (counts, rankings, shares, distributions, date ranges) to
fixed, read-only Cypher templates. The templates compute the number from graph rows, and the LLM only
phrases it. Every other question takes the normal TrialGraph path. The templates were developed on the dev
half of tier_a only (a seeded split, `reports/split/dev.json`); the test half was not used to write them.

| Half | `trialgraph_v2` | Published TrialGraph | SQL agent |
|---|---:|---:|---:|
| Test (held out, {{v2_test_n}} questions) | **{{v2_test_acc}}** ({{v2_test_correct}}) | {{tg_test_acc}} ({{tg_test_correct}}) | {{sql_test_acc}} ({{sql_test_correct}}) |
| Dev ({{v2_dev_n}} questions, used to write the templates) | {{v2_dev_acc}} ({{v2_dev_correct}}) | {{tg_dev_acc}} ({{tg_dev_correct}}) | {{sql_dev_acc}} ({{sql_dev_correct}}) |
| All {{v2_full_n}} (includes dev) | {{v2_full_acc}} ({{v2_full_correct}}) | {{tg_full_acc}} ({{tg_full_correct}}) | {{sql_full_acc}} ({{sql_full_correct}}) |

The test half is the number to read. The all-questions figure includes the dev half the templates were
written on, so it flatters `trialgraph_v2`.

Against the published TrialGraph run, {{v2_flips_up}} questions went from wrong to right and
{{v2_flips_down}} from right to wrong ({{v2_test_flips_up}} and {{v2_test_flips_down}} on the test half).
{{v2_routed}} questions took a template. Those answers cite computed template rows, not protocol text, so
none of them has a protocol citation we can check. Citation grounding applies only to the other path:
{{v2_unrouted_grounded}} of {{v2_unrouted_answered}} answers there ({{v2_grounding}}) cite verbatim
protocol lines. The rerun cost {{v2_total_cost}} ({{v2_cost}} per question); p50 latency was {{v2_p50}}
and p95 {{v2_p95}}.

The LLM replay cache does not cover this rerun: `make eval-replay` replays the four original systems only.

## One question, side by side

Question `653d8a1dc9af87b2`: "{{trace_question}}"

Ground truth: `{{trace_gold}}`

Baseline B saw chunks from {{trace_trials_b}} trials in {{trace_tokens_b}} tokens and answered
`{{trace_answer_b}}`. It found posted outcome designations for three trials and intervention types for
only one of them, and said so:

```text
{{trace_reply_b}}
```

TrialGraph used {{trace_tokens_tg}} tokens, covered {{trace_trials_tg}} trials, cited
{{trace_cited_tg}} evidence lines, and answered `{{trace_answer_tg}}`. Each `[n]` points to a verbatim
line of one trial's protocol: outcome designations from its posted results, intervention types from its
Interventions section. The graph walk behind each row is `Trial -> OutcomeMeasure -> OutcomeDesignation`
and `Trial -> Intervention -> InterventionType`.

```text
{{trace_reply_tg}}
```

Reference C had the whole corpus and answered `{{trace_answer_c}}`. It made two errors. It counted
NCT06127823, a trial with no posted results, by reading its registered protocol outcomes, which added
`BEHAVIORAL`. It also left NCT02059408 out of the Other Pre Specified group, which dropped `OTHER`.
The benchmark built its ground truth from posted results only.

## Where TrialGraph loses

The SQL agent scores higher overall, on {{n_questions}} questions whose answers came from SQL.

Against Reference C, Evidence Synthesis is the one category it wins. It scores {{acc_c_synth}} and TrialGraph {{acc_tg_synth}}. Our reading,
not yet tested: the ranking templates ("which outcome designation is most common") need counts across
every outcome of every trial, and the fact table lists each trial's designations once.

On {{baseline_right_tg_wrong}} questions, Baseline A or B is right and TrialGraph is wrong. Most are
ranking questions where TrialGraph answered Primary and the ground truth is Secondary.

TrialGraph is also the slowest system: p50 {{p50_tg}} against {{p50_b}} for Baseline B, or
{{p50_ratio_tg_b}}, and {{p50_sql}} for the SQL agent. A `check_answerable` gate and one `neighbors` read per trial run before the LLM call.

| System | Cost / question | p50 | p95 | Run total |
|---|---:|---:|---:|---:|
| Baseline A | {{cost_a}} | {{p50_a}} | {{p95_a}} | {{total_cost_a}} |
| Baseline B | {{cost_b}} | {{p50_b}} | {{p95_b}} | {{total_cost_b}} |
| TrialGraph | {{cost_tg}} | {{p50_tg}} | {{p95_tg}} | {{total_cost_tg}} |
| Reference C | {{cost_c}} | {{p50_c}} | {{p95_c}} | {{total_cost_c}} |
| Text-to-SQL agent | {{cost_sql}} | {{p50_sql}} | {{p95_sql}} | {{total_cost_sql}} |
| LightRAG | {{cost_lr}} | {{p50_lr}} | {{p95_lr}} | {{total_cost_lr}} |

![p50 latency vs accuracy](../reports/charts/latency_vs_accuracy.png)

Cost is query-time LLM tokens at {{price_in}} per million input tokens and {{price_out}} per million
output tokens. Reference C's figure includes prompt caching. Building the graph made no LLM calls,
because its facts come from structured CT.gov fields. The vector index took {{vector_index_seconds}} for
{{vector_chunks}} chunks with a local embedding model. LightRAG's index is not in its per-question cost:
building it took {{lr_extract_calls}} LLM extraction calls costing {{lr_extract_cost}}, for
{{lr_entities}} entities and {{lr_relations}} relations.

## What we changed during the run, and what it does to the numbers

### The outcome hint

The benchmark's outcome designations come from posted results. A protocol's registered outcomes do
not count. We found this by checking answers against ground truth, so it is a
benchmark-specific rule. TrialGraph applies it as a graph filter. Every system also gets it as one
sentence in the shared prompt. The sentence changes how the baselines fail: of Baseline A's
{{abstain_a}} abstentions, {{posted_abstain_a}} say posted results were missing from the context, and
{{posted_abstain_b}} of Baseline B's {{abstain_b}} do. Without the sentence, those replies would answer
from registered outcomes. We did not run the baselines without it.

### The grader fix

Our first grader marked a reply as an abstention if the abstain phrase appeared
anywhere in it, including in reasoning before a final `ANSWER:` line. The fixed grader reads the final
answer line only. It also stopped splitting "doesn't" into two words, and it grades listed proportion
labels against the benchmark's SQL row. We changed the grader before the final run, and all six systems
are scored by the same version. The commits are `07473a0` and `1223101`.

## Limits

The fact table lists every trial. It averaged {{fact_table_tokens}} tokens for {{n_trials}} trials,
about {{fact_tokens_per_trial}} tokens per trial, and it grows linearly with the trial count. The graph
does not yet select the trials a question needs. A larger corpus would need that selection, and we have
not built or measured it.

TrialGraph picks fact-table fields with fixed word lists written
for this ontology. A question phrased with other words falls back to intervention types and outcome
designations.

CT.gov records are already structured, so ingestion
needed no LLM extraction. That is a best case for the graph. Free-text protocol PDFs would need
extraction and would cost more to index.

These are tier_a results. The larger tier_b split has not been run.

## What the benchmark does not measure

Every tier_a question is a lookup over structured fields, which is where SQL is strongest. TrialGraph
is built for a different job: checking a draft protocol's eligibility criteria against precedent trials.
That job needs criteria parsed from free text into typed thresholds (an eGFR floor in
`mL/min/1.73 m²`, an age range), an answer that cites the protocol line behind each fact, an abstention
when the records do not support one, and the amendment history of each criterion. A SQL agent over
AACT's tables has the eligibility criteria only as one free-text column per trial. This benchmark
scores none of that, and we have not published a benchmark that does.

## Reproduce it

```bash
git clone https://github.com/Vaibhaav-Tiwari/trial-graph && cd trial-graph
make setup && make up && make ingest
make eval   # writes reports/eval_results.json, reports/eval_summary.md, reports/charts/*.png
python scripts/fill_article.py
make ui     # ask questions in the browser at http://127.0.0.1:8000/
```

A rerun will not match these numbers exactly. The Anthropic API does not return bit-identical text at
temperature 0, so a few verdicts can flip, and latency and cost depend on machine load and the network.
`python scripts/fill_article.py --check` compares this post with the committed results file. After your
own `make eval`, run `python scripts/fill_article.py`. It writes the post from your results and prints
a warning for each README cell and fixed sentence that no longer matches, for you to edit by hand.

Every number in this post comes from `reports/eval_results.json`. `scripts/fill_article.py` writes them
in and fails if any number in the post is not in that file.
