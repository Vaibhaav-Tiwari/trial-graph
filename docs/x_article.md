<!--
DRAFT TEMPLATE. Every double-brace placeholder is filled from reports/eval_results.json by
`python scripts/fill_article.py`, which writes reports/x_article.md and fails if any
placeholder is left or any key is missing. Do not type numbers into this file.
-->

# We gave GraphRAG a fair fight on clinical trial protocols. Here is where the graph wins, and where it does not.

Han et al. ([arXiv:2502.11371](https://arxiv.org/abs/2502.11371)) compared RAG and GraphRAG on the same
benchmarks and found that neither wins everywhere: each is better on different question types. Many GraphRAG
results also compare against a vector baseline that reads less text. So we set up a test where the
baseline reads as many tokens as the graph does, and asked which questions still separate them.

The test: real ClinicalTrials.gov protocols from
[`Parexel/clinical-trials-qa`](https://huggingface.co/datasets/Parexel/clinical-trials-qa), a graph built
with [SelfGraph](https://github.com/hydra-db/selfgraph) and stored in
[HydraDB](https://github.com/hydra-db/hydradb), and the same LLM ({{llm_model}}) behind every system.

## 1. Setup and fairness rules

| Rule | How we enforce it |
|---|---|
| Same corpus | All three systems read the same markdown rendering of each CT.gov record. |
| Same LLM | {{llm_model}} answers for every system, with the same answer prompt. |
| Same token budget | Baseline B is capped at {{token_budget}} retrieved tokens and padded up to TrialGraph's average. A unit test fails if the averages drift apart. |
| Same grader | One grader scores every answer against the dataset's ground truth. |
| Same questions | Split `{{split}}`: {{n_questions}} questions, none naming an NCT ID. |

Systems:

- **Baseline A:** dense vector RAG, top-k chunks.
- **Baseline B:** hybrid BM25 + dense with reciprocal rank fusion, token-matched to TrialGraph.
- **TrialGraph:** SelfGraph `retrieve` over typed relations (`Trial -> Intervention -> InterventionType`,
  `Trial -> OutcomeMeasure -> OutcomeDesignation`), numbered `[n]` evidence, and `check_answerable`
  for abstention.

Average retrieved tokens per question: Baseline A {{tokens_a}}, Baseline B {{tokens_b}}, TrialGraph
{{tokens_tg}}.

## 2. Results

![Accuracy by question type](../reports/charts/accuracy_by_type.png)

| Question type (n) | Baseline A | Baseline B (token-matched) | TrialGraph |
|---|---:|---:|---:|
| Cross-Comparison ({{n_cross}}) | {{acc_a_cross}} | {{acc_b_cross}} | {{acc_tg_cross}} |
| Evidence Synthesis ({{n_synth}}) | {{acc_a_synth}} | {{acc_b_synth}} | {{acc_tg_synth}} |
| Subset Reasoning ({{n_subset}}) | {{acc_a_subset}} | {{acc_b_subset}} | {{acc_tg_subset}} |
| Multi-Hop Reasoning ({{n_multihop}}) | {{acc_a_multihop}} | {{acc_b_multihop}} | {{acc_tg_multihop}} |
| **All** | **{{acc_a}}** | **{{acc_b}}** | **{{acc_tg}}** |

![p50 latency vs accuracy](../reports/charts/latency_vs_accuracy.png)

<!-- WRITE AFTER FILLING: two or three sentences naming the question type with the largest gap,
     and the type where Baseline B ties or wins. Use only the numbers in the table above. -->

## 3. One trace, side by side

Question: "{{trace_question}}"

Ground truth: `{{trace_gold}}`

**Baseline B (token-matched hybrid):**

> {{trace_answer_b}}

**TrialGraph:**

> {{trace_answer_tg}}

Path walked in HydraDB:

```
{{trace_path_tg}}
```

Why the vectors miss it: a set question ("which intervention types appear in trials that report a
Secondary outcome, but not in trials that report a Primary one") needs every matching trial, not the
chunks most similar to the question. Top-k retrieval returns the closest chunks and stops. The graph
answers by walking typed edges from every `Trial` node, so a trial that shares no words with the question
is still counted.

## 4. Cost, latency, and where vectors are enough

| System | Cost / question | p50 | p95 | Citation grounding | Abstentions |
|---|---:|---:|---:|---:|---:|
| Baseline A | {{cost_a}} | {{p50_a}} | {{p95_a}} | {{grounding_a}} | {{abstain_a}} |
| Baseline B | {{cost_b}} | {{p50_b}} | {{p95_b}} | {{grounding_b}} | {{abstain_b}} |
| TrialGraph | {{cost_tg}} | {{p50_tg}} | {{p95_tg}} | {{grounding_tg}} | {{abstain_tg}} |

One-time indexing cost: TrialGraph {{index_cost_tg}} (the graph comes from structured CT.gov fields, so
ingestion calls no LLM), vector index {{index_cost_vector}}.

Where vectors are enough:

<!-- WRITE AFTER FILLING: name the question types where Baseline B is within a few points of
     TrialGraph, using the table in section 2. Do not round in TrialGraph's favour. -->

Limits of this test:

- 13 trials (tier_a). Results on the 129-trial tier_b split may differ; `SPLIT=tier_a,tier_b make eval`
  runs it.
- The protocols are current CT.gov records; the dataset's ground truth was built from an older AACT
  snapshot. A trial updated since then can disagree with its ground truth.
- The graph is built from structured fields, not LLM extraction from free text. That is a
  best case for the graph.

## 5. Reproduce it

```bash
git clone https://github.com/Vaibhaav-Tiwari/trial-graph && cd trial-graph
make setup && make up && make ingest
make eval   # writes reports/eval_results.json, reports/eval_summary.md, reports/charts/*.png
```

Every number in this post is in `reports/eval_results.json` from that run.
