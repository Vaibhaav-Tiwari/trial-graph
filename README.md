<div align="center">

# TrialGraph

**Ask a question across a set of clinical trial protocols. TrialGraph reads every trial in the set, cites its
evidence, and tells you what changed in each amendment.**

[![Live demo](https://img.shields.io/badge/live_demo-trialgraph--demo.vercel.app-0b5cad)](https://trialgraph-demo.vercel.app)
[![Python 3.11](https://img.shields.io/badge/python-3.11-3776ab?logo=python&logoColor=white)](pyproject.toml)
[![make verify](https://img.shields.io/badge/make_verify-52%2F52_checks-1a7f37)](docs/benchmark.md#check-the-numbers)
[![HydraDB](https://img.shields.io/badge/graph-HydraDB-566272)](https://github.com/hydra-db/hydradb)
[![SelfGraph](https://img.shields.io/badge/SDK-SelfGraph-566272)](https://github.com/hydra-db/selfgraph)
[![Benchmark](https://img.shields.io/badge/benchmark-Parexel%2Fclinical--trials--qa-ff9d00)](https://huggingface.co/datasets/Parexel/clinical-trials-qa)
[![Hackathon](https://img.shields.io/badge/built_for-HydraDB_Prove_It_hackathon-7a4f86)](https://luma.com/hlswhrnt)

[Live demo](https://trialgraph-demo.vercel.app) · [Benchmark](docs/benchmark.md) · [Architecture](docs/architecture.md) · [Article](docs/x_article.md)

</div>

![Protocol check: a draft's eGFR threshold compared with 876 CKD trials, each precedent cited](docs/assets/gif-protocol-check.gif)

## What it does

- **Amendments.** Open any trial as it stood on any date, and get a dated redline of the eligibility clauses an
  amendment added, revised or retired.
- **Compare.** Send one question to hybrid RAG and to TrialGraph side by side, with each answer graded against the
  benchmark and the trials each system read.
- **Cited answers.** Answers cite the protocol line behind each fact as `[n]` and show the graph path. Counting
  answers show the rows they counted. TrialGraph abstains when the records do not hold the answer.
- **Protocol check.** Paste a draft's eligibility criteria and see how precedent chronic kidney disease trials set
  each threshold, with every trial one click away.

Similarity search answers from the few passages closest to a question. A question about a set of trials needs
every trial in the set, so TrialGraph stores ClinicalTrials.gov records as typed facts in a
[HydraDB](https://github.com/hydra-db/hydradb) graph built with [SelfGraph](https://github.com/hydra-db/selfgraph),
each fact tied to the protocol line it came from and the date it took effect.

![TrialGraph architecture: build the graph with SelfGraph on HydraDB, then Ask/Compare and Protocol check](docs/assets/architecture.svg)

## Try it

**Hosted demo:** [trialgraph-demo.vercel.app](https://trialgraph-demo.vercel.app) replays answers recorded from the
live system, labelled with the date and commit. Questions outside the recorded set point you here.

**Run it locally** (needs Docker, [uv](https://github.com/astral-sh/uv) and an Anthropic key in `.env`):

```bash
make setup     # Python 3.11 environment with the locked versions
make up        # HydraDB and its S3 store in Docker
make ingest && make ui    # build the graph, then open http://127.0.0.1:8000/
```

Check every published number offline, with no key, Docker or network: `make setup && make verify`.

## Results

347 tier_a questions over 13 trials, one LLM (`anthropic/claude-sonnet-4-6`, temperature 0.0) and one grader for
every system. Numbers come from `reports/eval_results.json`.

| System | Accuracy | Cost / question | p50 |
|---|---:|---:|---:|
| Text-to-SQL agent | **92.8%** | $0.01264 | 6085 ms |
| TrialGraph (published run, v1) | 89.6% | $0.01172 | 15912 ms |
| Full corpus in context | 82.1% | $0.01553 | 8977 ms |
| LightRAG | 62.5% | $0.08244 | 12414 ms |
| Hybrid RAG, token-matched | 16.4% | $0.01122 | 6938 ms |
| Dense RAG | 8.1% | $0.00775 | 5140 ms |
| *Later rerun:* `trialgraph_v2` (all 347, includes the dev half) | 96.3% | $0.00699 | 8016 ms |

- The benchmark's answers come from SQL over structured trial tables, so a SQL agent fits it best. TrialGraph is
  also the slowest system.
- `trialgraph_v2` is a disclosed rerun that routes counting questions to fixed graph queries written on a dev half
  of the questions. On the held-out test half it scores 96.0% (166/173), against 93.1% (161/173) for the SQL agent.
  The hosted demo and `make ui` run v2.

![Accuracy by question type](reports/charts/accuracy_by_type.png)

Per-type scores, tokens, citation checks, the v2 split and how to rerun it: [docs/benchmark.md](docs/benchmark.md).

## Learn more

| Topic | Where |
|---|---|
| Ingestion, amendment history, runtime, SelfGraph notes | [docs/architecture.md](docs/architecture.md) |
| Web app views and API endpoints | [docs/web-app.md](docs/web-app.md) |
| CKD indication graph for Protocol check | [docs/indication-data.md](docs/indication-data.md) |
| Hosted demo (recorded answers) | [deploy/README.md](deploy/README.md) |
| Buyer, pain and pricing | [docs/gtm_brief.md](docs/gtm_brief.md) |
| Guide for AI reviewers | [AGENTS.md](AGENTS.md), [llms.txt](llms.txt), [claims.json](claims.json) |

## Attribution

Questions from [Parexel/clinical-trials-qa](https://huggingface.co/datasets/Parexel/clinical-trials-qa) (CC BY 4.0).
Protocol records from [ClinicalTrials.gov](https://clinicaltrials.gov), processed 2026-12-11, frozen in
`data/ctgov/` and reformatted as described in the attribution notes. Full credits for data, software, models and
research: [docs/attribution.md](docs/attribution.md). This repository does not yet include its own license file.
