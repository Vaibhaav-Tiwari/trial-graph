# On SQL-generated trial questions, a text-to-SQL agent scored highest. A schema-first graph came second.

Han et al. ([arXiv:2502.11371](https://arxiv.org/abs/2502.11371)) ran RAG and GraphRAG on the same
benchmarks and found each one wins on different question types. Many GraphRAG write-ups also compare
against a vector baseline that reads less text than the graph does. We wanted a test without that gap.

We built TrialGraph: ClinicalTrials.gov protocols from
[`Parexel/clinical-trials-qa`](https://huggingface.co/datasets/Parexel/clinical-trials-qa), turned into a
graph by [SelfGraph](https://github.com/hydra-db/selfgraph) and stored in
[HydraDB](https://github.com/hydra-db/hydradb). We ran it against two vector baselines, a full-corpus
ceiling, a text-to-SQL agent and LightRAG on the same 347 questions.

The short version: the text-to-SQL agent scored 92.8%, TrialGraph 89.6%, the full corpus in
context 82.1%, LightRAG 62.5%, and token-matched hybrid RAG 16.4%. Every answer in this
benchmark was produced by a SQL query over AACT-style tables, so a SQL agent is the natural fit for it.
TrialGraph's case rests on what the benchmark does not measure, covered at the end.

After the published run we made one disclosed change and reran TrialGraph as a separate system,
`trialgraph_v2`: aggregate questions (counts, rankings, shares) now go to fixed Cypher templates. The
templates were written on a dev half of the questions only. On the held-out test half, `trialgraph_v2`
scored 96.0% (166 of 173) against the SQL agent's 93.1%
on the same questions. The published rows above stay as they were.

## Setup

Every system reads the same 13 frozen CT.gov records. The vector baselines, Reference C and
LightRAG read the same markdown rendering of them; TrialGraph reads the graph built from them; the SQL
agent queries SQLite tables built from them. One LLM answers for all of them: `anthropic/claude-sonnet-4-6` at temperature 0.0, with one shared answer prompt.
One grader scores every reply against the dataset's ground truth, and an abstention counts as wrong.

| System | What goes into the prompt | Avg retrieved tokens |
|---|---|---:|
| Baseline A | dense top-10 chunks (`BAAI/bge-small-en-v1.5`) | 981 |
| Baseline B | hybrid BM25 + dense with reciprocal rank fusion, filled to TrialGraph's token count | 1637 |
| TrialGraph | a per-trial fact table built from HydraDB relations, with numbered `[n]` evidence lines | 1649 |
| Reference C | all 13 protocol documents | 25987 |
| Text-to-SQL agent | the schema, then the rows of the queries it writes (up to a few SQL steps) | 298 |
| LightRAG | its own `mix` retrieval over an LLM-extracted entity graph plus raw chunks | 20785 |

Baseline B is the fair fight. Its token target was 1649, TrialGraph's mean, and it measured
1637. Reference C is not a retrieval system. It shows what the LLM does with the whole corpus in
view, at 15.8x TrialGraph's tokens per question, and its prompt grows with every trial
you add. The SQL agent and LightRAG are not token-matched: each decides its own context.

The dataset ships the SQL query behind every ground-truth answer. The SQL agent never sees those queries,
the answers or the questions when its schema and prompts are built, but its tables have the same shape
as the ones the benchmark was generated from.

## Results

| System | Accuracy | Correct | Abstained | Citation grounding |
|---|---:|---:|---:|---:|
| Baseline A | 8.1% | 28 | 285 | 98.4% |
| Baseline B (token-matched) | 16.4% | 57 | 210 | 100.0% |
| TrialGraph | **89.6%** | 311 | 2 | 100.0% |
| Reference C (full corpus) | 82.1% | 285 | 5 | 99.7% |
| Text-to-SQL agent | **92.8%** | 322 | 0 | n/a (cites SQL rows) |
| LightRAG | 62.5% | 217 | 35 | 34.9% |

![Accuracy by question type](../reports/charts/accuracy_by_type.png)

| Question type (n) | Baseline A | Baseline B | TrialGraph | Reference C | SQL agent | LightRAG |
|---|---:|---:|---:|---:|---:|---:|
| Cross-Comparison (181) | 12.2% | 18.2% | 90.1% | 81.8% | 89.0% | 70.7% |
| Evidence Synthesis (96) | 5.2% | 24.0% | 81.2% | 86.5% | 94.8% | 62.5% |
| Multi-Hop Reasoning (16) | 6.2% | 6.2% | 100.0% | 87.5% | 100.0% | 25.0% |
| Subset Reasoning (54) | 0.0% | 0.0% | 100.0% | 74.1% | 100.0% | 46.3% |

Every tier_a question asks about a set of trials or names two of them, so a correct answer needs one
field from every trial in the set. Similarity search does not deliver that. Baseline B had chunks from
7.2 trials in context on average, and TrialGraph's fact table covered all 13.

The SQL agent needs no such coverage: a `JOIN` with a `WHERE` clause reaches every trial in the set and
returns only the matching rows, which is why it reads 298 tokens on average. On these
questions it is the strongest system. It beats TrialGraph on Evidence Synthesis (94.8% against
81.2%), ties it on Multi-Hop and Subset Reasoning, and TrialGraph leads only on
Cross-Comparison (90.1% against 89.0%).

LightRAG builds its graph by asking the LLM to extract entities and relations from the text. On the same
records it scored 62.5%, with 35 abstentions, and 34.9% of its answers cite
verbatim protocol text: its entity and relation descriptions are LLM-written, so citing them fails the
verbatim check. TrialGraph's schema comes from CT.gov's structured fields. On this benchmark, a graph
with a fixed schema scored higher than a generic LLM-extracted one.

## A later rerun: aggregate templates (`trialgraph_v2`)

This is a separate row, not a replacement for the published TrialGraph result. It ran later on its own
graph namespace, `trialgraph_eval_v2`, with the same model, answer prompt and grader.

What changed: a router sends aggregate questions (counts, rankings, shares, distributions, date ranges) to
fixed, read-only Cypher templates. The templates compute the number from graph rows, and the LLM only
phrases it. Every other question takes the normal TrialGraph path. The templates were developed on the dev
half of tier_a only (a seeded split, `reports/split/dev.json`); the test half was not used to write them.

| Half | `trialgraph_v2` | Published TrialGraph | SQL agent |
|---|---:|---:|---:|
| Test (held out, 173 questions) | **96.0%** (166) | 89.0% (154) | 93.1% (161) |
| Dev (174 questions, used to write the templates) | 96.6% (168) | 90.2% (157) | 92.5% (161) |
| All 347 (includes dev) | 96.3% (334) | 89.6% (311) | 92.8% (322) |

The test half is the number to read. The all-questions figure includes the dev half the templates were
written on, so it flatters `trialgraph_v2`.

Against the published TrialGraph run, 24 questions went from wrong to right and
1 from right to wrong (13 and 1 on the test half).
163 questions took a template. Those answers cite computed template rows, not protocol text, so
none of them has a protocol citation we can check. Citation grounding applies only to the other path:
181 of 182 answers there (99.5%) cite verbatim
protocol lines. The rerun cost $2.43 ($0.00699 per question); p50 latency was 8016 ms
and p95 45337 ms.

The LLM replay cache does not cover this rerun: `make eval-replay` replays the four original systems only.

## One question, side by side

Question `653d8a1dc9af87b2`: "Which intervention types appear in both Other Pre Specified outcome designation (priority level) trials and Primary outcome designation (priority level) trials?"

Ground truth: `Drug, Other`

Baseline B saw chunks from 5 trials in 1646 tokens and answered
`OTHER`. It found posted outcome designations for three trials and intervention types for
only one of them, and said so:

```text
I need to find trials with "Other Pre Specified" outcome designations (posted results) and trials with "Primary" outcome designations (posted results), then find intervention types that appear in both groups.

**Trials with Other Pre Specified outcome designations (posted results):**
- NCT04198623 [3]: Has Other Pre Specified outcomes posted
- NCT02059408 [6]: Has Other Pre Specified outcomes posted (Testing Time, Testing Cost)

**Trials with Primary outcome designations (posted results):**
- NCT02344537 [7]: Has Primary outcomes posted (Fatigue, Pain Interference, Global Health)
- NCT02059408 [6]: Has Primary outcomes posted (Change in Blood Pressure)

Now I need to find intervention types for these trials.

**NCT04198623** interventions: Not provided in context.

**NCT02059408** interventions [9]:
- Screen-Educate (type: Other)
- Screen-Educate and Intensify Treatment (type: Other)

NCT02059408 appears in BOTH groups (has both Other Pre Specified and Primary outcome designations posted) [6], with intervention type: OTHER.

**NCT02344537** interventions: Not provided in context.

So NCT02059408 has intervention type "OTHER" and appears in both groups.

For NCT04198623 (Other Pre Specified only) and NCT02344537 (Primary only), intervention types are not provided in the context, so I cannot determine if they share types.

The intervention type that appears in both Other Pre Specified outcome designation trials AND Primary outcome designation trials is OTHER (from NCT02059408, which has both types of posted outcomes) [6][9].

ANSWER: OTHER
```

TrialGraph used 1646 tokens, covered 13 trials, cited
24 evidence lines, and answered `DRUG, OTHER`. Each `[n]` points to a verbatim
line of one trial's protocol: outcome designations from its posted results, intervention types from its
Interventions section. The graph walk behind each row is `Trial -> OutcomeMeasure -> OutcomeDesignation`
and `Trial -> Intervention -> InterventionType`.

```text
I need to find which intervention types appear in trials that have "Other Pre Specified" outcome designations AND also appear in trials that have "Primary" outcome designations.

First, let me identify trials with "Other Pre Specified" outcome designations:
- NCT01435018: Other Pre Specified, Primary, Secondary [6] → Drug interventions [5]
- NCT02059408: Other Pre Specified, Primary, Secondary [12] → Other interventions [11]
- NCT04198623: Other Pre Specified, Primary, Secondary [27] → Drug interventions [26]

So trials with "Other Pre Specified" have intervention types: Drug, Other

Now let me identify trials with "Primary" outcome designations (all trials with posted results have Primary):
- NCT01279954: Primary [3] → Drug [2]
- NCT01435018: Primary [6] → Drug [5]
- NCT01601847: Primary [9] → Drug, Dietary Supplement [8]
- NCT02059408: Primary [12] → Other [11]
- NCT02344537: Primary [15] → Behavioral [14]
- NCT02403622: Primary [18] → Drug [17]
- NCT02683993: Primary [21] → Device [20]
- NCT02812966: Primary [24] → Device [23]
- NCT04198623: Primary [27] → Drug [26]
- NCT04288089: Primary [30] → Drug [29]
- NCT04472611: Primary [33] → Drug [32]
- NCT04671017: Primary [36] → Biological [35]

Trials with Primary have: Drug, Dietary Supplement, Other, Behavioral, Device, Biological

Now, the question asks which intervention types appear in BOTH "Other Pre Specified" trials AND "Primary" trials.

"Other Pre Specified" trials have: Drug, Other
"Primary" trials have: Drug, Dietary Supplement, Other, Behavioral, Device, Biological

Intersection: Drug, Other

ANSWER: DRUG, OTHER
```

Reference C had the whole corpus and answered `DRUG, BEHAVIORAL`. It made two errors. It counted
NCT06127823, a trial with no posted results, by reading its registered protocol outcomes, which added
`BEHAVIORAL`. It also left NCT02059408 out of the Other Pre Specified group, which dropped `OTHER`.
The benchmark built its ground truth from posted results only.

## Where TrialGraph loses

The SQL agent scores higher overall, on 347 questions whose answers came from SQL.

Against Reference C, Evidence Synthesis is the one category it wins. It scores 86.5% and TrialGraph 81.2%. Our reading,
not yet tested: the ranking templates ("which outcome designation is most common") need counts across
every outcome of every trial, and the fact table lists each trial's designations once.

On 6 questions, Baseline A or B is right and TrialGraph is wrong. Most are
ranking questions where TrialGraph answered Primary and the ground truth is Secondary.

TrialGraph is also the slowest system: p50 15912 ms against 6938 ms for Baseline B, or
2.3x, and 6085 ms for the SQL agent. A `check_answerable` gate and one `neighbors` read per trial run before the LLM call.

| System | Cost / question | p50 | p95 | Run total |
|---|---:|---:|---:|---:|
| Baseline A | $0.00775 | 5140 ms | 9307 ms | $2.69 |
| Baseline B | $0.01122 | 6938 ms | 11488 ms | $3.89 |
| TrialGraph | $0.01172 | 15912 ms | 21390 ms | $4.07 |
| Reference C | $0.01553 | 8977 ms | 14570 ms | $5.39 |
| Text-to-SQL agent | $0.01264 | 6085 ms | 12576 ms | $4.39 |
| LightRAG | $0.08244 | 12414 ms | 18510 ms | $28.61 |

![p50 latency vs accuracy](../reports/charts/latency_vs_accuracy.png)

Cost is query-time LLM tokens at $3 per million input tokens and $15 per million
output tokens. Reference C's figure includes prompt caching. Building the graph made no LLM calls,
because its facts come from structured CT.gov fields. The vector index took 12.9 s for
234 chunks with a local embedding model. LightRAG's index is not in its per-question cost:
building it took 131 LLM extraction calls costing $3.03, for
554 entities and 800 relations.

## What we changed during the run, and what it does to the numbers

### The outcome hint

The benchmark's outcome designations come from posted results. A protocol's registered outcomes do
not count. We found this by checking answers against ground truth, so it is a
benchmark-specific rule. TrialGraph applies it as a graph filter. Every system also gets it as one
sentence in the shared prompt. The sentence changes how the baselines fail: of Baseline A's
285 abstentions, 168 say posted results were missing from the context, and
133 of Baseline B's 210 do. Without the sentence, those replies would answer
from registered outcomes. We did not run the baselines without it.

### The grader fix

Our first grader marked a reply as an abstention if the abstain phrase appeared
anywhere in it, including in reasoning before a final `ANSWER:` line. The fixed grader reads the final
answer line only. It also stopped splitting "doesn't" into two words, and it grades listed proportion
labels against the benchmark's SQL row. We changed the grader before the final run, and all six systems
are scored by the same version. The commits are `07473a0` and `1223101`.

## Limits

The fact table lists every trial. It averaged 1226 tokens for 13 trials,
about 94 tokens per trial, and it grows linearly with the trial count. The graph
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
