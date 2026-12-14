# Attribution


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
  - Field values are not edited. Details are in [How ingestion works](architecture.md#how-ingestion-works) and in
    [`docs/dataset_audit.md`](dataset_audit.md).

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
