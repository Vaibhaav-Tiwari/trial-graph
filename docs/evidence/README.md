# Evidence copied into the repository

These files were produced outside the repository by the worker sessions that ran each check. They are copied
here unchanged so a reader can open them. Paths inside them (for example `/tmp/...`, `~/trialgraph-data/...`,
screenshot folders) refer to the machine they ran on; screenshots are not included.

| File | What it is | Produced by, when |
|---|---|---|
| [`ckd_v4_extraction_audit.md`](ckd_v4_extraction_audit.md) | Independent precision audits of CKD criteria builds, each naming its input. First audit, normalizer commit `774330f`: 147/150 = 98.0% [94.3, 99.3], every error listed, unparsed-recall gap (24/50). Re-audit of the PR #52 head `4140791` build (before `c99d441`/v4 and `0f222c0`/v4.1, so not of the final file): fresh sample 30/30 = 100% [88.6, 100], the known errors refused, scoped clauses 10/10; amendment-change check 13/15 on an earlier amendments build. Final-file re-audit of v4.1 (`229d6f01`, `0f222c0`): fresh sample 30/30 parsed criteria = 100% [88.6, 100], every known error and both inverted rows unparsed (sample: `ckd_v4_1_final_sample.json`) | trial-graph-7, 2026-12-15 |
| [`ckd_v4_audit_sample.json`](ckd_v4_audit_sample.json) | The seeded audit sample with every field judged | same |
| [`ckd_criteria_v4_1.json`](ckd_criteria_v4_1.json) | **The final CKD criteria file (v4.1)**: sha256 `229d6f01...`, normalizer commit `0f222c0`; 4,112 parsed clauses, 5,531 criteria, 822 trials; 0 presence-inverted rows. Differs from v4 (`be2c8075`, commit `c99d441`) in 2 parsed clauses in 2 trials (two inverted "absent" rows found in the final review, now unparsed) plus the reason text of 1 unparsed clause | trial-graph-6, 2026-12-15 |
| [`ckd_criteria_v4_1_changed_trials.json`](ckd_criteria_v4_1_changed_trials.json) | Trials whose parsed criteria (variable, operator, value, unit, kind) changed from v3 to v4.1: 124 (93 more differ in display only) | trial-graph-6, 2026-12-15 |
| [`ckd_criteria_v4_changed_trials.json`](ckd_criteria_v4_changed_trials.json) | Earlier v4 (`be2c8075`) version of the same comparison: trials whose parsed criteria (variable, operator, value, unit, kind) changed from v3 to v4: 123 (93 more differ in display only); for `ckd_criteria_v4.json` sha256 `be2c8075...`, normalizer commit `c99d441`; superseded by v4.1 | trial-graph-6, 2026-12-15 |
| [`serve-v2-verification-report.md`](serve-v2-verification-report.md) | Live app against the benchmark (347/347 agree), the 11-state failure matrix (70/70), property-based fuzz runs | trial-graph-4, PR #50, 2026-12-15 |
| [`draft-check-evidence-ckd-v3.md`](draft-check-evidence-ckd-v3.md) | Protocol check worked examples on 203 CKD trials with the **v3** criteria (before the PR #52 fixes) | trial-graph-3, 2026-12-14 |
| [`ckd-graph-verification/`](ckd-graph-verification/) | CKD graph repair and verification, summarized below | trial-graph-2, 2026-12-14 to 15 |

## CKD graph repair and verification (`ckd-graph-verification/`)

- `repair_summary-20261214.json`: 94 trials had relations that were no longer current, 10,017 in total; after
  the repair (delete each affected trial's relations, then rewrite them) 0 were stale. 89 of the 94 lost them
  to SelfGraph's chunked-write retirement on an upstream-main build (see `AGENTS.md`, Known issues); in the
  other 5, only intervention edges were affected, from the ID canonicalization difference below.
- `dedupe_interventions-20261215.json`: upstream SelfGraph main builds entity ids differently from 0.3.0
  (micro sign µ U+00B5 becomes Greek μ U+03BC; `>`, `~`, `-` are kept). Writing one namespace with both
  builds made 9 duplicate Intervention entities in those 5 trials. Each was checked to be referenced only by
  its own trial and to have a 0.3.0 counterpart, then deleted (`deleted: 9`).
- `final_verify.txt`: **after the v4.1 rewrite**, full completeness against `ckd_criteria_v4_1.json`: 876/876 trials, 93,834 expected relations all current, 0 missing, 0 failing trials. (Its v3-era content is in git history.)
- `verify_final.txt`: entity and edge counts by type, lint and consistency for the **v3** graph, with eGFR criteria in 179 inclusion and 30 exclusion trials (not rerun after the rewrite; consistency and eGFR after the rewrite, 1,534 groups / 0 mismatches and 168 / 30, are in `v4_1_delta_run-20261215.md`).

- `v4_1_delta_run-20261215.md`: the rewrite to the final criteria file. 260 trials were rewritten from v4, then the 3 trials that differ in v4.1 (sha256 `229d6f01...` asserted before writing). It covers the per-trial results, the 2 relation ids deleted for NCT06939816 and why, 1,534 (variable, kind) groups with 0 mismatches, and eGFR in 168 inclusion and 30 exclusion trials.
- `v4_of_variable_classification-20261215.json`: v3-only `OF_VARIABLE` edges in the 27 trials the rewrite flagged. 71 still-current rows are 62 distinct shared Constraint->Variable edges, each still stated by at least one v4.1 trial (0 stated by none); 31 rows (31 edges) were retired.
- `audit_shared_evidence-20261215.json`: read-only audit of whether the repair's deletes removed other trials' evidence (SelfGraph's relation delete drops every evidence row on the relation). Of the 10,019 deleted relation ids, 86 started at a shared entity, all `HAS_INTERVENTION_TYPE` and each stated by only the trial it was deleted for; every trial stating one still has its own evidence row (0 missing).

`repair_summary`, `dedupe_interventions` and `verify_final.txt` cover the earlier graph,
written with the **v3** criteria. The rewrite to the final criteria (260 trials from v4, then the 3-trial v4.1
delta) is done and recorded in `v4_1_delta_run-20261215.md` and `v4_of_variable_classification-20261215.json`.
The full completeness check of all 876 trials against v4.1 passed; `final_verify.txt` now holds it.
