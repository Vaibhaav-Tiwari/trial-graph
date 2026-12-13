# Dataset audit: `Parexel/clinical-trials-qa`

Audit date: 2026-12-13. Dataset revision: `1b733a9247023d5f93148215482964a7f88f7dea` (pinned in `src/trialgraph/config.py`).

## Verdict

We stay on `Parexel/clinical-trials-qa`. The section 4.2 fallback to `domyn/FinMultiHopQA` does not apply. Its trigger needs both conditions: (1) the dataset lacks protocol text, and (2) the ClinicalTrials.gov v2 API cannot supply the fields. Condition 1 holds. Condition 2 does not: the v2 API returns every field the tier_a questions ask about, for all 13 tier_a trials.

## Files and loading

The repo holds `data/tier_{a,b,c,d}.parquet` plus a `*_metadata.json` per tier. It bundles no PDFs and no protocol text.

`datasets.load_dataset("Parexel/clinical-trials-qa", split="tier_b")` fails with `DatasetGenerationError`. tier_b's `sql_response` structs carry a `year` field. The dataset card's feature schema does not declare it, so the cast fails. tier_a loads. `data_loader.load_qa` reads the parquet files directly through `hf_hub_download` at the pinned revision for every split.

## Columns (tier_a and tier_b are identical)

| Column | Type | Notes |
|---|---|---|
| `id` | str | 16-hex-char hash, unique |
| `question` | str | template-generated; no question names an NCT ID |
| `answer` | str | ground truth; lists are comma-separated display names (`Drug, Other`) |
| `corpus_size` | int | 13 for tier_a, 129 for tier_b |
| `question_type` | str | 4 values, below |
| `possible_answers` | array or null | closed-set options as CT.gov enums (`DRUG`, `OTHER_PRE_SPECIFIED`, `t`/`f`) |
| `qa_template` | str | 17 templates per split |
| `sql_query` | str | SQL over AACT-style tables: `studies`, `interventions`, `outcomes`, `eligibilities` |
| `sql_response` | list of structs | rows that produced the answer; some carry `nct_id` and `official_title` |
| `evidence_size` | int | number of evidence rows |

There is no `nct_ids`, `context`, or `documents` column. The card says `nct_ids` exists "in full schema", but the published parquet does not include it.

## Where protocol text comes from

1. **The tier's NCT IDs.** We recover them from `sql_response[*].nct_id` and NCT IDs written in `sql_query`. For tier_a this gives exactly 13 IDs, which equals `corpus_size`:
   `NCT01279954 NCT01435018 NCT01601847 NCT02059408 NCT02344537 NCT02403622 NCT02683993 NCT02812966 NCT04198623 NCT04288089 NCT04472611 NCT04671017 NCT06127823`.
   For tier_b the same method gives 108 of 129 IDs. The other 21 tier_b protocols are not identifiable from the dataset. `split_nct_ids(..., strict=True)` raises for tier_b for this reason.
2. **`Parexel/clinical-trials-protocols`** (revision `80614e7085a0a68d0baffaafe720a00b5dea2b3a`) holds `corpus.parquet`: 10,000 protocols with full markdown text and `tier_*_member` flags. Its tier_a flag marks 10 different trials. None of the 13 QA tier_a trials appear in it, so we do not use it.
3. **ClinicalTrials.gov v2 API** (`https://clinicaltrials.gov/api/v2/studies/{NCT_ID}`). This is the source we use. `data_loader.fetch_study` caches each record under `data/raw/ctgov/` on first fetch, so later runs read the frozen copy. `ingest.build_document` renders each record as a markdown document with `##` sections. The graph and the vector baselines both read that same document.

## Field mapping and one ground-truth finding

The tier_a and tier_b SQL reads these columns (count of references across both splits):

| AACT column | References | CT.gov v2 source |
|---|---|---|
| `outcomes.outcome_type` | 2352 | `resultsSection.outcomeMeasuresModule.outcomeMeasures[].type` |
| `interventions.intervention_type` | 2335 | `protocolSection.armsInterventionsModule.interventions[].type` |
| `eligibilities.child` / `adult` / `older_adult` | 121 / 113 / 86 | `protocolSection.eligibilityModule.stdAges` |
| `studies.start_date` | 76 | `protocolSection.statusModule.startDateStruct.date` |
| `studies.official_title` | 57 | `protocolSection.identificationModule.officialTitle` |

AACT's `outcomes` table holds the **posted-results** outcome measures, not the protocol's registered outcomes. We checked this against the 11 tier_a questions in the `synthesis_single_filter`, `subset_intersect`, `subset_except`, and `subset_common_to_both` templates that ask for intervention types by outcome designation:

| Outcome source used to compute the answer | Matches ground truth |
|---|---|
| Results-section outcome measures | 11 / 11 |
| Registered protocol outcomes | 0 / 11 |

The difference comes from NCT06127823. It has no posted results, but its protocol registers Other Pre Specified outcomes. The graph stores both kinds of outcome. Each `OutcomeMeasure` entity carries `properties.source` set to `results` or `registered`. Phase 2 answerers must use `source = results` for designation questions to match the benchmark.

The records are current CT.gov snapshots (`versionHolder` 2026-12-11), not the AACT snapshot the dataset was built from. A trial updated since then can disagree with the ground truth. The 11/11 check above found no such case for outcome designations; other fields have not been checked one by one yet.

## `question_type` distribution

| `question_type` | tier_a (347) | tier_b (529) |
|---|---:|---:|
| Cross-Comparison | 181 | 224 |
| Evidence Synthesis | 96 | 145 |
| Subset Reasoning | 54 | 89 |
| Multi-Hop Reasoning | 16 | 71 |

## `qa_template` distribution

| `qa_template` | tier_a | tier_b |
|---|---:|---:|
| cross_comparison_two_trials | 100 | 100 |
| date_range_filter | 38 | 25 |
| cross_comparison_percentage | 30 | 48 |
| synthesis_multi_filter | 30 | 48 |
| cross_comparison_prevalence | 30 | 48 |
| subset_intersect | 24 | 36 |
| subset_common_to_both | 24 | 36 |
| multi_hop_date | 14 | 71 |
| synthesis_ranking | 8 | 10 |
| cross_comparison_temporal | 8 | 11 |
| synthesis_frequency_ranking | 8 | 10 |
| cross_comparison_equality | 8 | 11 |
| date_comparison_before_after | 7 | 39 |
| subset_except | 6 | 17 |
| synthesis_single_filter | 5 | 6 |
| cross_comparison_frequency | 5 | 6 |
| multi_hop_enum | 2 | 0 |
| date_temporal_aggregate | 0 | 7 |

## `evidence_size` distribution (tier_a)

| evidence_size | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| questions | 137 | 134 | 23 | 21 | 15 | 7 | 3 | 1 | 3 | 3 |

## Answer formats Phase 2 graders must handle

| `possible_answers` set | tier_a questions |
|---|---:|
| intervention types (`DRUG`, `OTHER`, ...) | 105 |
| outcome designations (`PRIMARY`, `SECONDARY`, ...) | 87 |
| proportion labels (`NONE` ... `ALL`) | 30 |
| prevalence labels (`VERY_FEW` ... `VERY_COMMON`) | 30 |
| booleans `t` / `f` | 42 |
| `YES` / `NO` | 8 |
| trend (`INCREASED`, `DECREASED`, `STABLE`) | 7 |

`possible_answers` uses enum spelling (`DIETARY_SUPPLEMENT`), while `answer` uses display spelling (`Dietary Supplement`). Some answers are percentages (`100.0%`) or official titles.

## Protocol version history (amendments)

The documented CT.gov v2 API serves only the current record. Version history comes from the ClinicalTrials.gov
study history pages. With the human's approval, the orchestrator saved them through a browser session on
2026-12-13; this repo's code does not call the history endpoint. The files are committed under
`data/ctgov/history/<NCT>/`:

- `changes.json`: one entry per version with `version`, `date`, `status`, `moduleLabels`, `lastUpdateSubmitQcDate`.
- `v<N>.json`: `{"studyVersion": N, "study": {"protocolSection": ..., "hasResults": ...}}`, the v2 record shape.
  Versions after results posting also carry `resultsSection`.

Two format differences from the v2 API, both handled in `data_loader.load_history`:

| Difference | Handling |
|---|---|
| String values are HTML-entity-escaped (`https:&#x2F;&#x2F;...`) | `html.unescape` on every string |
| `eligibilityCriteria` is HTML (`<p>`, `<ul><li>`), not `* ` bullets | tags rewritten to lines and `* ` bullets before unescaping |

`changes[].date` is used as each version's effective date.

| Trial | Versions | First | Last |
|---|---:|---|---|
| NCT01435018 | 22 | 2011-09-14 | 2021-09-24 |
| NCT01601847 | 10 | 2012-05-17 | 2018-05-08 |
| NCT02059408 | 11 | 2014-02-10 | 2019-12-18 |
| NCT04671017 | 9 | 2020-12-15 | 2022-04-19 |
| NCT06127823 | 7 | 2023-11-08 | 2026-07-03 |
