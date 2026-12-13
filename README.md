# TrialGraph

TrialGraph answers questions about ClinicalTrials.gov protocols from a knowledge graph stored in
[HydraDB](https://github.com/hydra-db/hydradb) and built with
[SelfGraph](https://github.com/hydra-db/selfgraph). It is benchmarked on
[`Parexel/clinical-trials-qa`](https://huggingface.co/datasets/Parexel/clinical-trials-qa) against vector RAG
baselines that read the same protocol text and use the same LLM.

Status: Phase 0 (runtime and dataset verification) and Phase 1 (schema and tier_a ingestion) are done.
Retrieval, baselines, `make eval`, and the UI arrive in Phase 2. The full plan is in
[`docs/MASTER_PLAN.md`](docs/MASTER_PLAN.md).

## Quick start

```bash
make setup     # .venv with Python 3.11 and this package (needs uv)
make up        # start HydraDB in Docker, or reuse the running container
make ingest    # fetch tier_a records, write them to namespace trialgraph_eval, lint
make test      # unit tests; the HydraDB round-trip test runs when port 7687 is open
make lint      # ruff, then SelfGraph graph lint -> reports/lint_report.json
```

Ingestion needs no LLM key. Copy `.env.example` to `.env` for later phases.

## Runtime

| Item | Value |
|---|---|
| Image | `ghcr.io/hydra-db/hydradb:latest` (the plan's `hydra-db/hydradb` does not exist on Docker Hub) |
| Compose project / container | `trialgraph` / `trialgraph-hydradb` |
| Ports (loopback only) | Bolt `7687`, HTTP `8443`, admin `9090` (`/readyz`) |
| Data directory | `$HYDRADB_DATA_DIR`, default `./.hydradb`; holds `store/` and `auth-token` |
| Auth | any user name, password = contents of `auth-token` (dev default `local-development-token-32-bytes`) |
| SelfGraph | 0.3.0, `HydraDBStore("neo4j://127.0.0.1:7687", auth=("neo4j", token))` |
| Namespace | `trialgraph_eval` |

### Sharing one HydraDB across git worktrees

Only one HydraDB container runs. Its name and ports are fixed, so a second `docker compose up` from another
worktree would collide. The ingested graph currently lives in `/Users/vaibhaav/trial-graph/.hydradb` (the main
checkout, gitignored), so it outlives any worktree.

From another worktree:

1. Check the container is up: `docker ps --filter name=trialgraph-hydradb` and
   `curl -fsS http://127.0.0.1:9090/readyz`.
2. `make up` is safe to run. It sees the running container, prints its data directory, waits for readiness, and
   does not start a second node.
3. Connect with the defaults (`HYDRADB_URI=neo4j://127.0.0.1:7687`, `HYDRADB_TOKEN`, `TRIALGRAPH_NAMESPACE=trialgraph_eval`).
   `python -m trialgraph.ingest --status` prints the namespace counts.
4. Treat `trialgraph_eval` as read-only. Phase 2 code should only call reads (`retrieve`, `search`,
   `check_answerable`, `find_path`, `neighbors`, `diff`). Write experiments go in their own namespace.

If the container is down, start it against the shared directory, not a fresh one:

```bash
HYDRADB_DATA_DIR=/Users/vaibhaav/trial-graph/.hydradb make up
```

## How ingestion works

`src/trialgraph/ingest.py` turns each CT.gov v2 record into one markdown document with `##` sections
(Identification, Status, Sponsor, Conditions, Design, Interventions, Registered Outcomes, Outcome Measures
(posted results), Eligibility). It builds SelfGraph facts from the same structured fields. Every relation's
evidence quote is a line of that markdown. The document goes in with
`insert.text(..., chunking="markdown", facts=..., replace_source=True)`, so:

- No LLM extraction runs and nothing is billed. The fields are already structured.
- Passages keep their `[section: ...]` header for citations.
- Entity ids are deterministic (`trial:nct01279954`, `interventiontype:drug`, `outcomemeasure:nct01279954-res-01`),
  and a rerun adds no revisions.
- Writes use `schema_mode="strict"` against the ontology in `src/trialgraph/schema.py`.

The vector baselines in Phase 2 index the same markdown documents.

### tier_a ingestion result

From `reports/lint_report.json`:

| Count | Value |
|---|---:|
| Trials (sources) | 13 |
| Entities | 705 |
| Relations | 1053 |
| Lint issues | 0 |

| Entity type | Count | Relation type | Count |
|---|---:|---|---:|
| EligibilityCriterion | 322 | REQUIRES_CRITERION | 349 |
| OutcomeMeasure | 297 | HAS_OUTCOME | 297 |
| Condition | 21 | HAS_DESIGNATION | 297 |
| Intervention | 19 | TARGETS_CONDITION | 21 |
| Trial | 13 | HAS_INTERVENTION_TYPE | 20 |
| Sponsor | 12 | USES_INTERVENTION | 19 |
| StudyDesign | 7 | SPONSORED_BY | 13 |
| InterventionType | 6 | HAS_STUDY_DESIGN | 13 |
| Phase | 5 | HAS_MIN_AGE | 11 |
| OutcomeDesignation | 3 | HAS_PHASE | 8 |
| | | HAS_MAX_AGE | 5 |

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
| `graph.diff(since, until)` | Exists: `diff(since, until=None, *, entity=None, cursor=None, limit=None)`; reads by known (write) time. |
| Synonyms | `synonyms` and `aliases` are fields on schema `EntityType` and `RelationType`. Value synonyms (`pediatric` for `Child`) are entity aliases. |
| Entity deletion | Deleting every entity in a namespace leaves its source records; there is no source delete in 0.3.0. |
