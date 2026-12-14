# Draft check on real CKD precedents: worked eGFR and potassium examples

Date: 2026-12-14. Data: `trialgraph_ckd` on the indication HydraDB node, read-only. It holds 203 CKD trials (trial-graph-2's 200-trial subset plus 3 profiled trials), with documents and normalized eligibility criteria from `ckd_criteria_v3.json`. trial-graph-2's consistency check found 0 mismatches across 569 (variable, kind) groups. Code: commit `7c14407` (PR #39, on top of main `a370033`).

## The draft

```
Inclusion Criteria:
* eGFR >= 30 mL/min/1.73m2
Exclusion Criteria:
* Serum potassium > 5.5 mmol/L
```

How to reproduce:

```python
from trialgraph.draft_check import draft_check
resp = await draft_check(DRAFT)  # indication="ckd", before=None
```

## How to read the numbers

- **Share:** how many precedent trials state a criterion of the same kind (inclusion or exclusion) on the same variable.
- **Binding threshold:** when a trial states two bounds of the same kind and direction (for example eGFR >= 15 and eGFR >= 25 in separate clauses), the strictest one decides who it admits. Each trial counts once, at that bound.
- **Position:** the share of those trials that the draft is stricter or looser than. Stricter means the criterion admits fewer patients:
  - inclusion `>= X`: a higher X is stricter;
  - exclusion "exclude if `> X`": a lower X is stricter, because it excludes more.

  Ties count as neither.
- **Counts:** every count comes from a read-only Cypher `count(*)` and carries the member NCT ids in the response. The LLM computes nothing.

## Example 1: eGFR >= 30 mL/min/1.73m2 (inclusion)

**Share:** 146 of 203 precedent trials have an eGFR inclusion criterion. 114 of them state a lower bound in mL/min/1.73m2; those are the comparable ones.

**Binding thresholds (one per trial, 114 trials):**

| eGFR lower bound | Trials |
|---:|---:|
| 10 | 4 |
| 15 | 27 |
| 20 | 17 |
| 25 | 17 |
| 26 | 1 |
| **30 (the draft)** | **36** |
| 40 | 1 |
| 45 | 4 |
| 50 | 1 |
| 60 | 4 |
| 90 | 2 |

**Position:** the draft is stricter than 57.9% of comparable precedents (66 trials whose bound is below 30, so they admit more patients). It is looser than 10.5% (12 trials whose bound is above 30). 36 trials use 30, the most common binding bound.

**Statements behind it:** precedents state 117 eGFR lower bounds; a trial with two bounds appears twice in this list, but only once in the table above.

| Threshold | Statements |
|---|---:|
| >= 10 | 3 |
| > 10 | 1 |
| >= 15 | 25 |
| > 15 | 3 |
| >= 20 | 17 |
| >= 25 | 17 |
| > 25 | 1 |
| >= 26 | 1 |
| >= 30 | 35 |
| > 30 | 2 |
| >= 40 | 1 |
| >= 45 | 3 |
| > 45 | 1 |
| >= 50 | 1 |
| >= 60 | 2 |
| > 60 | 2 |
| > 90 | 2 |

## Example 2: exclude serum potassium > 5.5 mmol/L

**Share:** 8 of 203 precedent trials exclude on potassium with a lower cutoff ("exclude if above X"). All 8 are comparable.

**Binding thresholds (one per trial, 8 trials):**

| Exclude potassium above (mmol/L) | Trials |
|---:|---:|
| 4.9 | 1 |
| 5.0 | 4 |
| 5.3 | 1 |
| **5.5 (the draft)** | **1** |
| 5.7 | 1 |

**Position:** the draft is stricter than 12.5% of comparable precedents (the 1 trial that excludes only above 5.7). It is looser than 75% (6 trials that already exclude at 5.3 or below, so they exclude more patients). 1 trial ties.

## Limits

- **Subset, not the whole indication:** 203 of the 876 trials in the CKD watch set (Phase 2, 2/3 or 3, first posted 2010 or later). trial-graph-2 chose eGFR-first, so eGFR shares are higher than in the full set.
- **Precedent wording:** precedent criteria come from rules-based normalization of the registry text. Clauses the normalizer can't parse with confidence are left out of these counts, never guessed.
- **History coverage:** 1 of the 203 trials has full amendment history so far; the rest are labelled `snapshots since 2026-12-14`. History collection for the CKD set is running, so amendment counts aren't shown yet.
- **Timing:** this call took 16.6 s, the first call after start, including the graph connection. Warm calls on the same data took 7.8 to 8.1 s for a 6-line draft.
- **Source:** ClinicalTrials.gov, records fetched through the documented v2 API on 2026-12-13 and 2026-12-14. Values are as registered.
