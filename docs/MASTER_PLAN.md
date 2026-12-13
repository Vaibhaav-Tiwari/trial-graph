# TrialGraph — Autonomous Execution Master Plan (Claude 5.5 + Orchestrator.inc)

> **Role & Operating Mode**
> You are executing this specification autonomously on high reasoning settings inside a **Local Project in Orchestrator.inc** connected to a GitHub repository. You own architecture, implementation, benchmarking, verification, UI, documentation, and draft generation.
> **Human-in-the-Loop (HITL) Policy:** Do **not** pause for permission on technical decisions, file creation, refactoring, or debugging. Pause and nudge the human **only** at the explicit `[HITL CHECKPOINT]` gates below (API keys, GitHub auth for PR, X login for article, Luma submission) or if a hard external blocker occurs after 2 independent recovery attempts.

---

## 0. Mission & Hackathon Constraints

* **Project Name:** **TrialGraph** — Verifiable Clinical Trial Protocol Intelligence & Feasibility Graph.
* **Hard Rule:** Graph storage **must** run on **HydraDB** (`github.com/hydra-db/hydradb`) with **SelfGraph** (`github.com/hydra-db/selfgraph`) turning text into the graph.
* **Public Benchmark:** `Parexel/clinical-trials-qa` (Hugging Face, CC BY 4.0 QA pairs + public-domain ClinicalTrials.gov protocol PDFs/records).
* **The Bar:** Beat a fair, token-matched Vector RAG baseline on the exact same corpus and the exact same LLM. Report accuracy, cost per question (\$), and latency per question (p50/p95 ms). `make eval` must reproduce every reported number from scratch.
* **Judging Criteria (Equal Weight):**
  1. **Engineering (50%):** Real accuracy gain over a fair RAG baseline, a graph doing structural work a vector index cannot do, and reproducible numbers via `make eval`.
  2. **Go-To-Market (50%):** Clear enterprise buyer, concrete economic pain, defensible wedge, and willingness to pay.
* **Side Prizes Targeted:**
  * **SelfGraph OSS Contribution (\$50):** One focused, test-backed PR to `hydra-db/selfgraph`.
  * **Best X Article (\$50):** One data-backed technical teardown with benchmark charts and reproducible traces.

---

## 1. Environment, GitHub & Orchestrator.inc Topology

* **Execution Mode:** **Local Project in Orchestrator.inc** connected to your GitHub remote (do **not** use Orchestrator Cloud sandboxes due to storage caps, ephemeral volumes, and Docker-in-Docker limits).
* **HydraDB Runtime Strategy:** Always use the published **`hydra-db/hydradb:latest` Docker image** with a persistent local volume (`.hydradb/`). Do **not** compile HydraDB from Rust/C source (`libcypher-parser`, `libgraphblas`, `clang`).
* **`.gitignore` Contract (Commit on `main` First):** Ensure `.gitignore` excludes `.env`, `.hydradb/`, `data/raw/`, `data/cache/`, `__pycache__/`, `.pytest_cache/`, and `node_modules/`.
* **Worktree & Port Concurrency Rules (CRITICAL for Orchestrator.inc):**
  * **Phase 0 + Phase 1 (Single Worker Only):** Run Verification Gate, `Schema` definition, Docker HydraDB startup (`7687` / `9090`), and `tier_a` ingestion on **one worker branch** first, then merge to `main`. Running multiple worktrees simultaneously during ingestion will cause port collisions and corrupt the HydraDB namespace.
  * **Phase 2 (Safe Parallel Fan-Out):** Once HydraDB is running persistently and `tier_a` is ingested (read-only), Orchestrator.inc can safely fan out parallel worktrees:
    * **Worker A:** Vector RAG + Token-Matched Hybrid RRF baselines, `grader.py`, and `make eval` harness.
    * **Worker B:** FastAPI backend (`src/trialgraph/api.py`) + clinical-grade Web UI (`web/`).
    * **Worker C:** `hydra-db/selfgraph` OSS PR (in a separate fork) + benchmark charts + `docs/x_article.md`.

---

## 2. Anti-Slop & Research Writing Contract

Apply these rules strictly to **every** human-facing artifact you generate (`README.md`, `reports/eval_summary.md`, UI copy, PR description, and `docs/x_article.md`):

1. **Banned Vocabulary:** Never use *delve, tapestry, game-changer, revolutionize, seamlessly, unleash, harness, leverage (as filler), robust, cutting-edge, comprehensive, elevate, empower, paradigm shift, testament, in today's fast-paced world, unlock, supercharge, holistic, synergy*.
2. **Evidence-First Claims:** Every quantitative claim must trace directly to a generated JSON artifact (`reports/eval_results.json`) or a cited paper/repo. No unverified percentages, no rounded-up "up to X%" marketing copy.
3. **Concrete Over Abstract:** Replace vague nouns (*"actionable insights"*, *"seamless workflows"*) with exact objects (*"cross-protocol inclusion criteria conflicts"*, *"numbered `[1][2]` protocol spans"*).
4. **Short, Direct Sentences:** Prefer active voice, subject-verb-object structure, and tables over wall-of-text paragraphs. Cut throat-clearing intros (*"In the rapidly evolving landscape of..."*).
5. **Honest Failure Reporting:** Document where Vector RAG ties or wins (e.g., single-fact lookup) and where TrialGraph fails or abstains. Credible benchmarks win technical judges.

---

## 3. Human-in-the-Loop (HITL) Checkpoints

Only nudge the user (via Orchestrator / Orchestrator for Mobile) at these exact points:

* **\[HITL-1\] Environment & Credentials:** Ask the user to populate local `.env` with `LLM_API_KEY` (OpenAI or Anthropic), `HF_TOKEN` (only if required by Hugging Face rate limits), and confirm Docker is running with `hydra-db/hydradb:latest` pulled.
* **\[HITL-2\] SelfGraph OSS PR Submission:** After writing the fix, unit tests, and PR description locally, nudge the user to verify `gh` CLI authentication and confirm before pushing/opening the PR against `hydra-db/selfgraph`.
* **\[HITL-3\] Publishing X Article & Hackathon Submission:** Present the final `docs/x_article.md`, exported PNG charts, and demo recording checklist for the user to post on X, switch the GitHub repo to public (if private), and submit to Luma (`https://luma.com/hlswhrnt`).

---

## 4. Phase 0 — Verification Gate (Single Worker, Before App Code)

Do not assume SDK signatures or dataset column names. Verify both live first.

### 4.1 Verify SelfGraph & HydraDB Runtime

1. Create a Python 3.11+ virtual environment and install:
   ```bash
   pip install "selfgraph[llm]" datasets httpx pydantic fastapi uvicorn pytest matplotlib
   ```
2. Fetch and read the live SelfGraph agent guide directly from the repo so every method call matches the installed version:
   * `https://github.com/hydra-db/selfgraph/blob/main/SKILL.md`
   * Inspect installed package exports: `python -c "import selfgraph; print(dir(selfgraph))"`
3. Start HydraDB via `docker-compose.yml` using `hydra-db/hydradb:latest` mounted to `./.hydradb` (or `SELFGRAPH_START_LOCAL=1` if the local binary is already present). Confirm a smoke-test write + read + `retrieve(..., numbered=True)` succeeds against `HydraDBStore` (never fall back to SQLite or Kuzu for the final submission).

### 4.2 Verify `Parexel/clinical-trials-qa` Dataset Structure

Run a short inspection script on `tier_a` and `tier_b`:
```python
from datasets import load_dataset
for split in ["tier_a", "tier_b"]:
    ds = load_dataset("Parexel/clinical-trials-qa", split=split)
    print(split, len(ds), ds.column_names)
    print(ds[0])
```

Record in `docs/dataset_audit.md`:
1. Exact column names (`question`, `answer`, `question_type`, `nct_ids`, `context`/`documents`, etc.).
2. Whether full protocol texts/PDFs are bundled in the Hugging Face repo or fetched deterministically by NCT ID via the ClinicalTrials.gov v2 REST API (`https://clinicaltrials.gov/api/v2/studies/{NCT_ID}`).
3. Exact distribution of `question_type` across `tier_a` (347 QAs) and `tier_b` (529 QAs).

> **Fallback Rule (Automatic):** Only if `Parexel/clinical-trials-qa` lacks accessible protocol text AND ClinicalTrials.gov v2 API cannot supply the required protocol fields for `tier_a`, pivot automatically to `domyn/FinMultiHopQA` (SEC 10-K multi-hop + inter-year temporal QA) and log the reason in `docs/dataset_audit.md`. Otherwise, stay locked on `Parexel/clinical-trials-qa`.

---

## 5. Repository Architecture

Create the repository with this exact structure:

```text
trialgraph/
├── Makefile                    # make setup, make up, make ingest, make eval, make ui, make lint, make test
├── pyproject.toml
├── .gitignore                  # Ignores .env, .hydradb/, data/raw/, data/cache/, __pycache__/, node_modules/
├── .env.example
├── docker-compose.yml          # hydra-db/hydradb:latest with persistent ./.hydradb volume
├── README.md                   # Anti-slop technical README + GTM section + reproducible tables
├── docs/
│   ├── MASTER_PLAN.md          # This specification
│   ├── dataset_audit.md        # Output of Phase 0 inspection
│   ├── x_article.md            # Data-backed X teardown article (ready to publish)
│   └── gtm_brief.md            # ICP, unit economics, FDA/ICH-GCP compliance wedge
├── src/
│   └── trialgraph/
│       ├── config.py           # Centralized LLM, HydraDBStore, namespace, and budget settings
│       ├── schema.py           # SelfGraph clinical ontology (entities, relations, synonyms)
│       ├── data_loader.py      # Deterministic loader for Parexel/clinical-trials-qa + CT.gov v2 + version history
│       ├── ingest.py           # Schema-guided SelfGraph ingestion + protocol amendment versioning
│       ├── graph_rag.py        # TrialGraph retriever (PPR, skip_hubs=True, check_answerable, find_path, numbered citations)
│       ├── vector_rag.py       # Baseline 1 (Standard Vector RAG) + Baseline 2 (Token-Matched Hybrid BM25+Dense RRF)
│       ├── grader.py           # Deterministic set/boolean/exact grader + fixed-rubric LLM-as-judge
│       ├── eval_runner.py      # Runs all 3 pipelines, tracks cost/latency/tokens, writes JSON + MD + PNG charts
│       └── api.py              # FastAPI backend exposing /query, /path, /diff, /certify, /health
├── web/                        # Lightweight, clinical-grade frontend (React/Vite or clean single-page app)
├── tests/
│   ├── test_schema.py
│   ├── test_vector_fairness.py # Verifies token-budget parity between Hybrid RAG and TrialGraph
│   └── test_graph_pipeline.py
└── reports/
    ├── eval_results.json       # Raw per-question telemetry (generated by make eval)
    ├── eval_summary.md         # Markdown summary tables (generated by make eval)
    ├── lint_report.json        # SelfGraph hygiene lint output
    └── charts/                 # accuracy_by_type.png, latency_vs_accuracy.png
```

---

## 6. Technical Specification

### 6.1 Clinical Ontology (`src/trialgraph/schema.py`)

Define a strict SelfGraph `Schema` with domain synonyms so writes are validated and query terms ground deterministically:

* **Entity Types:**
  * `Trial` (keyed by NCT ID + official title)
  * `Intervention` (drug, biologic, device, dietary supplement, procedure)
  * `InterventionType` (`Biological`, `Drug`, `Dietary Supplement`, `Device`, `Behavioral`, etc.)
  * `Condition` (disease / indication)
  * `OutcomeMeasure` (primary / secondary endpoint)
  * `OutcomeDesignation` (`Primary`, `Secondary`, `Other`)
  * `EligibilityCriterion` (age range, sex, child eligibility, inclusion/exclusion rules)
  * `Sponsor`, `Phase`, `StudyDesign`
* **Relation Types:**
  * `USES_INTERVENTION` (`Trial -> Intervention`)
  * `HAS_INTERVENTION_TYPE` (`Intervention -> InterventionType`)
  * `TARGETS_CONDITION` (`Trial -> Condition`)
  * `HAS_OUTCOME` (`Trial -> OutcomeMeasure`)
  * `HAS_DESIGNATION` (`OutcomeMeasure -> OutcomeDesignation`)
  * `REQUIRES_CRITERION` (`Trial -> EligibilityCriterion`)
  * `HAS_PHASE` (`Trial -> Phase`)
  * `SPONSORED_BY` (`Trial -> Sponsor`)
* **Synonyms:** Map clinical terms explicitly (e.g., `"pediatric"` $\leftrightarrow$ `"child"`, `"biologic"` $\leftrightarrow$ `"Biological"`, `"endpoint"` $\leftrightarrow$ `"OutcomeMeasure"`, `"priority level"` $\leftrightarrow$ `"OutcomeDesignation"`).
* **Mutable Clause Cardinality:** Configure single-active-value constraints (`max_count=1` where supported by the installed SelfGraph `Schema`) on mutable protocol attributes (e.g., `EligibilityCriterion` age cutoff, `Phase`, primary endpoint) so amendments cleanly `supersede` prior revisions.

### 6.2 Ingestion & Protocol Amendment Time-Travel (`src/trialgraph/ingest.py`)

1. **Benchmark Corpus Ingestion:** Ingest all protocols referenced in `tier_a` (13 protocols) and `tier_b` into a dedicated HydraDB namespace (`trialgraph_eval`).
   * Use deterministic IDs (e.g., `trial:NCT...`) so re-runs are idempotent and do not re-bill LLM extraction when the persistent `.hydradb/` volume already contains the graph.
   * Pass structured markdown sections (`chunking="markdown"`) so every retrieved passage preserves its `[section: ...]` header.
2. **Real Protocol Amendment History (Temporal Proof):**
   * For 3–5 trials in `tier_a`, fetch real historical protocol versions from the ClinicalTrials.gov v2 study history endpoint (or versioned study snapshots) and ingest them sequentially with their real `effective_at` timestamps.
   * This powers live `as_of` point-in-time queries and `graph.diff(since, until)` amendment redlines—directly answering the hackathon prompt's requirement for *"which fact stopped being true last month."*
3. **Graph Hygiene Audit:** Run SelfGraph's `lint` check after ingestion (`unsupported_fact`, `type_off_schema`, `unresolved_placeholder`) and log the lint report in `reports/lint_report.json`.

### 6.3 TrialGraph Retrieval & Answering (`src/trialgraph/graph_rag.py`)

Implement a 4-stage pipeline using SelfGraph's native primitives:

1. **Zero-LLM Answerability Gate:** Call `await graph.check_answerable(question, depth=3)` before generation. If unanswerable or `hub_only` with no grounded path, return a structured abstention with reason.
2. **Hub-Skipping PPR Retrieval:** Call `await graph.retrieve(question, strategy="ppr", skip_hubs=True, numbered=True)` with `max_tier="balanced"` (or lowest tier that avoids per-query LLM retrieval calls) so query-time cost and latency stay tight.
3. **Explicit Path Extraction:** For multi-hop and comparison queries, fetch connecting paths via `find_path` (or read-only OpenCypher over `HydraDBStore` filtered by namespace `ns`) and pass the compact structured path alongside the numbered `result.evidence` passages (`[1]`, `[2]`, ...).
4. **Grounded Generation:** Prompt the LLM (temperature `0.0`) to answer strictly from the retrieved graph paths and numbered evidence, citing `[n]` inline for every factual claim.

### 6.4 Fair Vector RAG Baselines (`src/trialgraph/vector_rag.py`)

To preempt any accusation of a strawman baseline (cf. Han et al., arXiv:2502.11371), implement **two** baselines on the **exact same protocol text**, **exact same LLM**, and **exact same answer prompt** (temperature `0.0`):

1. **Baseline A — Standard Vector RAG:** Section-aware chunking + dense embeddings + top-$k$ cosine retrieval (`k=10`).
2. **Baseline B — Token-Matched Hybrid RRF RAG:** BM25 + dense cosine retrieval fused with Reciprocal Rank Fusion (RRF), dynamically selecting top-$k$ chunks to match **TrialGraph's exact average retrieved token budget** ($\pm 5\%$). Add a unit test (`tests/test_vector_fairness.py`) asserting token-budget parity.

---

## 7. Evaluation Harness & `make eval` Contract

Running `make eval` on a clean checkout must:

1. Ensure HydraDB is running via `docker compose up -d` (with health check) or `SELFGRAPH_START_LOCAL=1`.
2. Load the persisted graph (or ingest `tier_a` automatically if the namespace is empty).
3. Evaluate **Baseline A**, **Baseline B (Token-Matched Hybrid)**, and **TrialGraph** across the official test split (`tier_a` by default; `SPLIT=tier_a,tier_b make eval` for full 876-QA run).
4. Compute and output to `reports/eval_results.json` and `reports/eval_summary.md`:
   * **Overall Accuracy (%)** and **Accuracy Breakdown by `question_type`** (single-protocol lookup vs. cross-protocol comparison vs. multi-protocol set intersection).
   * **Average Retrieved Tokens** per system (proving Baseline B parity).
   * **Citation Grounding Rate (%)** (fraction of answers with valid `[n]` citations mapped to real protocol spans).
   * **Cost per Question (\$)** (query-time LLM + embedding cost; report one-time indexing cost separately).
   * **Latency per Question (p50 / p95 ms)**.
5. Generate two publication-grade matplotlib PNGs in `reports/charts/`:
   * `accuracy_by_type.png`: Grouped bar chart comparing Baseline A, Baseline B, and TrialGraph across query types.
   * `latency_vs_accuracy.png`: Scatter plot of p50 latency vs. accuracy with cost annotations.

---

## 8. Web Application UI Specification (`web/` + `src/trialgraph/api.py`)

Build a clean, clinical-grade interface (no generic neon AI templates; crisp white/slate medical-regulatory aesthetic):

1. **Query Bar + Preset Examples:** Pre-loaded buttons for a cross-protocol set intersection, a two-trial eligibility comparison, and an unanswerable abstention test.
2. **Verified Answer Panel:** Renders the answer with clickable inline `[1]`, `[2]` citations that highlight the exact verbatim protocol clause and NCT ID in a side drawer.
3. **HydraDB Traversal Path Viewer:** Visualizes the exact nodes and typed edges walked (`Trial -> Intervention -> InterventionType -> OutcomeDesignation`) so a Medical Monitor can verify *why* the answer is true.
4. **Protocol Amendment Time-Travel Panel:**
   * Date picker (`as_of`) to query a trial as it existed on a past date.
   * Redline diff view powered by `graph.diff(since, until)` showing added, revised, and retired clauses.
5. **Medical Monitor Sign-Off (`Certify`):** One-click button on any extracted relation calling `relations.certify(rid)` and displaying a `[certified]` badge.
6. **Live Benchmark Tab:** Renders the latest `reports/eval_summary.md` tables and charts directly inside the app.

---

## 9. Go-To-Market (GTM) Specification (`README.md` & `docs/gtm_brief.md`)

Write a crisp, concrete GTM section (no buzzwords):

* **Buyer Persona (ICP):** Clinical Operations Leads, Protocol Feasibility Directors, Biostatisticians, and Medical Monitors at mid-size biotechs and CROs (e.g., Parexel, IQVIA, ICON, Medpace).
* **Economic Pain:** Protocol design requires cross-checking eligibility criteria, comparator arms, and endpoints across dozens of precedent studies. Conflicting or overly restrictive criteria cause mid-trial protocol amendments—costing hundreds of thousands of dollars per amendment and delaying enrollment by months.
* **Why They Pay for TrialGraph Over Generic RAG:** Regulated clinical teams operate under FDA 21 CFR Part 11 / ICH-GCP auditability standards. They cannot sign off on an opaque LLM summary. TrialGraph provides deterministic graph paths, verbatim protocol clause citations, abstention on missing evidence, bi-temporal amendment diffs, and human-in-the-loop `certify` sign-off.
* **Pricing & Wedge:** Land with a Protocol Feasibility & Amendment Audit seat/workspace (\$30K–$150K/yr enterprise ACV for CROs/biotechs), expanding into internal historical protocol libraries.

---

## 10. Side-Prize Deliverables

### 10.1 SelfGraph OSS Contribution (`$50` Prize)

1. Inspect open issues on `hydra-db/selfgraph` and track any real friction encountered while building TrialGraph against `HydraDBStore`.
2. Pick **one** high-signal, focused improvement (e.g., exposing retrieval latency/token telemetry on `RetrieveResult`, fixing a `HydraDBStore` edge case with `skip_hubs=True` or `as_of`, or adding a clean schema/batch-ingest test & fix).
3. Implement the fix with regression tests, run the repo's test suite, and draft a concise PR description.
4. Trigger **\[HITL-2\]** so the user can review and submit the PR.

### 10.2 X Technical Teardown Article (`$50` Prize)

Draft `docs/x_article.md` following the Anti-Slop Contract:

* **Hook:** Cite Han et al. (arXiv:2502.11371): when you match Vector RAG's retrieved token budget, most headline GraphRAG gains vanish. So we tested HydraDB + SelfGraph on real ClinicalTrials.gov protocols (`Parexel/clinical-trials-qa`) against a token-matched hybrid RAG baseline—and isolated the exact query class where vectors mathematically hit a wall.
* **Body:**
  1. The benchmark setup (fairness rules, token-budget parity).
  2. Insert `reports/charts/accuracy_by_type.png` and `reports/charts/latency_vs_accuracy.png`.
  3. One concrete side-by-side trace: a cross-protocol set intersection where Token-Matched Hybrid RAG misses half the answer while TrialGraph walks the exact HydraDB path with `[1][2]` citations.
  4. Cost/latency breakdown and honest note on where Vector RAG is already sufficient.
  5. One-command reproducibility (`git clone ... && make eval`).
* Trigger **\[HITL-3\]** with the finished draft and charts.

---

## 11. Final Verification Checklist (Must Pass Before Handoff)

* [ ] `make test` passes (including `test_vector_fairness.py` confirming token-budget parity).
* [ ] `make eval` runs end-to-end against a live **HydraDB** Docker instance (`HydraDBStore`) and writes `reports/eval_results.json`, `reports/eval_summary.md`, and both PNG charts.
* [ ] `make lint` runs SelfGraph's graph hygiene lint and reports zero critical schema violations.
* [ ] `make ui` starts the backend + frontend cleanly; query, citation drawer, path viewer, `as_of`/`graph.diff`, and `certify` all work live.
* [ ] `README.md`, `docs/gtm_brief.md`, and `docs/x_article.md` pass an anti-slop audit (zero banned words, every number matches `reports/eval_results.json`).
* [ ] OSS PR branch is tested and ready at **\[HITL-2\]**.