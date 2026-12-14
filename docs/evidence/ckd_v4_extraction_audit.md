# CKD eligibility extraction v4: independent accuracy audit

**Input.** `ckd_criteria_v4.json` (trial-graph-6 artifacts). Normalizer commit 774330f, 876 trials, 16,477 clauses, of which 4,184 are parsed (5,609 criteria). Source text: the snapshots in `/Users/vaibhaav/trialgraph-data/ctgov-snapshots/2026-12-14/<NCT>.json`, with markdown escapes removed.

**Method.** Offline, $0, judged by me from the source text. I did not read trial-graph-6's quality report.
- The sample is seeded (`random.Random(20261215)`) and drawn over parsed *criteria*, one bound each, so a range "25–60" contributes two criteria. Script: `/tmp/qa7/audit/sample.py`; the sample with all fields is in `ckd_v4_audit_sample.json`.
- Strata: **A** = eGFR, creatinine or UACR (pool 389). **B** = other numeric comparisons: labs, age, BMI, BP, NYHA (pool 1,945). **C** = present/absent (pool 3,275). 50 from each, plus 50 unparsed clauses.
- Each criterion is judged on variable, kind (inclusion/exclusion, checked against the section heading in the source), operator, value, unit and presence vs absence. It is correct only if every field is right.
- This measures **precision only**, not whether all bounds of a clause were captured.

## Precision (Wilson 95% CI)
| Stratum | Correct | Precision |
|---|---:|---|
| A eGFR / creatinine / UACR | 50/50 | 100.0% [92.9, 100.0] |
| B other numeric | 48/50 | 96.0% [86.5, 98.9] |
| C presence / absence | 49/50 | 98.0% [89.5, 99.6] |
| All (unweighted) | 147/150 | 98.0% [94.3, 99.3] |

All 50 kinds matched their source section except #131. The four apparent mismatches from my automatic heading check (#142, #143, #153, #169) were my heuristic's mistake; I checked each by hand. The unit conversions I sampled are right: 270 mg/dL → 14.99 mmol/L, 3.5 mg/dL phosphate → 1.13 mmol/L, HbA1c 10% → 85.8 mmol/mol, Hb 9.0 g/dL → 90 g/L, creatinine 2.0 mg/dL → 176.8 µmol/L. The v3 inversion case is fixed: #133 NCT01887600 "positive for … HIV; HBsAg; or anti-HCV Ab" is stored as exclusion `anti_hcv_antibody present`.

## Every error
1. **#52 (B, value/unit malformed).** "Blood aspartate aminotransferase/alanine aminotransferase (ALT/AST) concentration exceeds three times Upper Normal Limit of Normal (UNL)" is stored as `alt_ast > "three times Upper Normal Limit of Normal (UNL)"`, unit None. Expected: `> 3 xULN`, the form #69 uses (`bilirubin <= 1.5 xULN`). The value is a string, so it cannot be compared numerically, and the combined `alt_ast` variable matches neither `alt` nor `ast`.
2. **#82 (B, value/unit malformed).** "Activated partial thromboplastin time (aPTT) > upper limit of normal (ULN)" is stored as `aptt > "upper limit of normal"`, unit None. Expected: `> 1 xULN`.
3. **#131 (C, kind inverted).** NCT04132648, "Autonomic disorders?" sits under "Exclusion Criteria for health older subjects will include answering yes to the following questions". It is stored as **inclusion** `autonomic_disorder present`. That reads as requiring the disorder, the opposite of the protocol. It also belongs to the healthy-control cohort, not the CKD cohort.

## Error classes
- **ULN-relative threshold stored as free text** (2 of 50 in B, 4% [1.1, 13.5]). Any "× ULN" phrasing the rules don't turn into a number becomes a non-numeric value.
- **Kind taken from the wrong heading in multi-cohort trials** (1 of 50 in C). The trial has separate inclusion/exclusion lists per cohort, and a question-style list ("answering yes to …") was read as inclusion.
- **Lost scope (not counted as an error; reported for awareness).** #99 "ESA users: Hb ≥9.0 g/dL" and #22 "Participants not on dialysis must have eGFR <60" are stored unconditionally. #131 also mixes cohorts. Precedent statistics may over-count these subgroup-only thresholds.

## Unparsed sample (50)
**7 of 50 should obviously have parsed: 14.0% [7.0, 26.2].** Each is a numeric threshold on a variable v4 parses elsewhere, or pregnancy, the third most common parsed variable:
- #164 "Pregnancy, or women intending to become pregnant…" (exclusion), and #200 "Pregnancy, anticipated pregnancy, or breastfeeding": `pregnancy` / `breastfeeding` present.
- #172 "systolic blood pressure> 180 mmHg or diastolic blood pressure> 100 mmHg": sbp > 180, dbp > 100.
- #175 "serum total calcium >10.5 mg/dl (>2.6 mmol/l) or <7.6 mg/dl (1.9 mmol/l)": calcium bounds, with mmol/L already given.
- #187 "Plasma iPTH ≥350 pg/mL (35 pmol/L) and <1000 pg/mL": ipth bounds.
- #188 "male or female, 30 to 80 years of age": age bounds.
- #195 "Serum Ca: ≥ 8.4 mg/dL and < 9.8 mg/dL", unparsed with the reason "no canonical unit". This is a **unit-table gap**: calcium in mg/dL is not converted here, although the same conversion is needed for #175.

**About 17 more are plausible misses:** condition or medication presence and timing clauses of the kind stratum C parses in other trials. Examples: #153 AKI within 12 weeks, #163 stroke/TIA/MI within 24 weeks, #194 drug or alcohol abuse, #198 IV iron within 4 weeks, #156 mTOR inhibitors, #191 immunotherapy within 6 months. Counting these, 24/50 = 48% [34.8, 61.5] of unparsed clauses carry a criterion a reader would extract. Recall on presence and timing clauses is the larger gap, not precision.

The rest are correctly left unparsed: consent and administrative text, lead-in lines, junk such as #169 ">>", and investigator judgement.

## Limits
- One judge (me), 50 per stratum: a CI half-width of up to about 7 points. Precision only.
- I did not check whether the parsed clauses also captured every other bound in their text.
- Strata are unweighted. Weighted by pool size, overall precision is about 97.5%.

# Addendum: amendment changes (`ckd_amendments_v1.json`)
**Method.**
- "Counted" means `change` ∈ {added, removed, threshold_changed}: 164 changes in 90 trials. The file has no explicit stricter/looser field, so I judged direction from the before and after values.
- Seeded sample of 40 (`random.Random(20261215)`). Script: `/tmp/qa7/amend/sample.py`; sample: `ckd_amendments_v1_audit_sample.json`.
- Each change was checked against the eligibility text of `version_from` and `version_to` in `~/trialgraph-data/ctgov-history/<NCT>/v<N>.json`, with the HTML stripped. A change is correct only if it is real, its direction is right, and its values and units are right.

**Precision: 34/40 = 85.0%, Wilson 95% CI [70.9, 92.9].**
- Of the 34 real changes, every value, unit and implied direction is right. Examples: NCT03831464 eGFR ≤90 → ≤70 (stricter); NCT01847092 exclusion UACR >2000 → >3500 (looser); NCT04500665 UACR ≥200 → >30 (looser); NCT05099770 HbA1c <9.5% → ≤9.5%, stored as 80.33 mmol/mol; NCT05836220 Hb 8.5 g/dL → 85 g/L.
- All 6 errors are **changes that did not happen** (false amendments), not wrong values.

| # | Trial, versions | Stored | What the versions show | Class |
|---|---|---|---|---|
| 2 | NCT01617681 v1→v2 | exclusion potassium >5.3 mmol/L **removed** | v2 still has "Serum potassium >5.3 mmol/L"; the bullets were merged into one line | formatting / line merge |
| 11 | NCT01356849 v0→v1 | inclusion age ≥18 **removed** | v1 has "1 .Patient is > or = 18 years old."; bullets became numbers | formatting / list renumbering |
| 4 | NCT02836574 v11→v13 | inclusion SBP <150 **added** | v11 already has "blood pressure less than 150/90 at the Screening Visit, prior to renal biopsy…"; only the suffix was trimmed | edit of trailing text read as new clause |
| 24 | NCT01986855 v0→v1 | exclusion positive pregnancy test **added** | v0 already has "- Has a positive urine pregnancy test" (inline dashes, reflowed into bullets in v1) | formatting / reflow |
| 30 | NCT01305200 v27→v45 | inclusion negative pregnancy test **removed** | v45 Exclusion: "Females of childbearing potential must have a negative pregnancy test" | moved between sections / reworded, requirement kept |
| 28 | NCT06217302 v4→v7 | exclusion DBP >95 **removed** (also SBP) | v7 Inclusion: "Blood pressure ≤155/95 mmHg at screening, or b. …" | moved between sections (and loosened by an alternative), not removed |

**Error classes.**
- **Formatting-only edits counted as amendments: 4/40.** Bullet ↔ number, merged lines, reflowed inline lists. Matching clauses after normalizing whitespace and list markers, and comparing whole-document criterion sets before diffing, would remove these.
- **Section moves counted as removals: 2/40.** A requirement moved from exclusion to inclusion, or the reverse, with its polarity flipped. Matching across sections with inverted polarity would catch it.
- Because these inflate amendment counts and "added/removed" precedent statistics, any user-facing "N amendments" figure is currently overstated by about 15% (95% CI 7.1–29.1%).

**Notes (not errors).**
- NCT05832931 and NCT05836220 carry identical iPTH changes (sister protocols). Both are real.
- NCT07029503 v1→v2 eGFR <10 → "<20 (first cohort) / <10 (remainder)" is stored as both bounds with the cohort scope lost, the same subgroup-scope issue as in the clause audit.

# Re-audit: new ckd_criteria_v4.json (PR #52 head 4140791) and ckd_amendments_v2.json
- **Known errors #52, #82 and #131: PASS.** All three are now unparsed (refused), so no wrong data remains.
- **Free-text threshold class: PARTIAL, 19 → 14.** The ALT/AST and aPTT ULN cases are gone. Still stored as text values with `<`/`>` operators:
  - "lower limit of normal" / "LLN" for folate and B12: NCT02586402, NCT03799627, NCT04621331, NCT04707768.
  - "two times upper reference levels" for transaminases: NCT02284230.
  - Child-Pugh "B" is a legitimate ordinal and not an error.
- **Fresh seeded sample of 30 parsed clauses (seed 20261216): 30/30 correct, Wilson 95% [88.6, 100].**
- **10 of the 364 "scoped (cohort or subgroup)" unparsed clauses: scoping is right 10/10.** Each sits under a cohort, study-part or phase heading ("Exclusion Criteria for Study Part 1", "Additional criteria for Conversion cohort", "double-blind phase") or in an "any of / one of the following" alternatives list, where storing it as a hard criterion would be wrong. One item is a re-screening note, not a criterion; harmless.
- **Amendments v2: 15 seeded counted changes, 13/15 = 86.7%, Wilson 95% [62.1, 96.3].** Values, units and direction are right on all 13 real changes. The 2 errors repeat the v1 classes:
  - **NCT01222884 v6→v11, ferritin "added" (inclusion < 800).** v6 already had exclusion "Serum ferritin > 800 ng/ml". This is a section move with flipped polarity, not an addition.
  - **NCT07645300 v0→v1, eGFR < 45 "removed".** v1 still has "GFR … CKD-EPI formula < 45 ml/min/1.73 m2 but 15 mL/min/1.73m2". The clause was reworded and expanded, not removed.

# Final-file re-audit: ckd_criteria_v4_1.json
**File:** `/Users/vaibhaav/.ao/data/artifacts/trial-graph-6/ckd_criteria_v4_1.json`
**sha256:** `229d6f01392e1a918054f45a69a43c6dba762cec5155e22f21f45abbf04e7924`
**normalizer.git_commit:** `0f222c0`. 4,112 parsed clauses. Offline, $0, judged by me against the snapshot eligibility text.

- **Known errors: PASS.** NCT02044653 (ALT/AST "three times Upper Normal Limit"), NCT03358030 (aPTT "> upper limit of normal") and NCT04132648 ("Autonomic disorders?") are all unparsed.
- **NSAIDs / non-MASH: PASS.** NCT06794593 "Use of NSAIDs (Non-Steroidal Anti-Inflammatory Drugs)" and NCT06939816 "Known non-MASH liver disease." are unparsed. NCT06794593's separate clause "Treatment with NSAIDs." is parsed as exclusion `nsaids present`, which is correct and not inverted. No `absent` remains on either trial.
- **Fresh seeded sample (`random.Random(20261218)`, 30 parsed criteria): 30/30 correct, Wilson 95% [88.6, 100].**
  - Variable, kind (checked against the source section), operator, value and unit are right on all 30.
  - Checked conversions: Hb 12.5 g/dL → 125 g/L. Unit-native values: bilirubin ≥ 2 × ULN → 2 xULN; weight ≥ 50 kg; BMI > 40.
  - Absence reading: "Tolvaptan naïve" → `prior_tolvaptan absent` (inclusion), correct.
  - Sample: `ckd_v4_1_final_sample.json`.
- **Verdict: PASS.** Combined with the earlier fresh samples (30/30 on the 4140791 build), every parsed criterion I sampled after the guards is correct. Still true and worth stating in the blog: recall is the weaker side (see the unparsed analysis above), and amendment counts include about 13–15% false changes.
