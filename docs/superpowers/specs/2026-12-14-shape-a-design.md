# TrialGraph Shape A: eligibility benchmark and amendment-risk check

Status: draft for the human's approval, 2026-12-14. When approved, it is committed to the repo as
`docs/superpowers/specs/2026-12-14-shape-a-design.md`.

## 1. Intent and why

The hackathon organizer's feedback: "build the product, and make the internal implementation so strong that it
beats RAG on benchmarks." Our own results back it. A text-to-SQL agent scores 92.8% on tier_a against
TrialGraph's 89.6% (draft PR #16), because the benchmark is structured questions generated from SQL. So the
product has to win on work that neither similarity search nor SQL over registry fields can do alone.

The needs research (`artifacts/trial-graph-5/trialgraph-needs-research.md`) found that the strongest pain is
protocol amendments. 76% of protocols are amended, 3.3 times on average, 77% of those amendments are judged
unavoidable, and about 16% change eligibility (Tufts 2024, ACRP 2026). A second strong pain is feasibility
built on guesses (SCRS). Practitioners judge criteria against "other studies with similar criteria".

**The product, in one line:** a protocol design or feasibility lead pastes their draft eligibility criteria. For
each criterion, TrialGraph shows how every precedent trial in the same indication handles it, how many trials use
it and at what threshold, and which precedent trials later amended it. Every number comes from a graph query
and lists the cited trials behind it.

**Who uses it:** protocol design and feasibility leads at sponsors and CROs. Secondary users are medical writers
and medical monitors.

## 2. Goals

1. **Indication-scale corpus.** One demo indication, with every interventional Phase 2/3 trial in it (a few
   hundred to about 1,500), ingested into HydraDB through SelfGraph, in its own namespace. The 13-trial
   benchmark namespace stays untouched.
2. **Criterion normalization (SelfGraph doing real text-to-graph work).** Each free-text eligibility clause
   becomes a typed `EligibilityCriterion` with `variable`, `operator`, `value`, `unit`, `category`
   (demographic, lab, disease, prior therapy, comorbidity, procedure, other) and `kind`
   (inclusion/exclusion). The clause's verbatim text and NCT id stay attached as evidence. When a clause can't
   be parsed with confidence, it is stored as raw text and marked `unparsed`. It is never guessed.
3. **Draft check.** The user pastes draft criteria. The same extractor normalizes them. Each draft criterion is
   matched to precedent criteria with the same `variable`. The output shows:
   - the share of precedent trials that use the criterion;
   - the threshold distribution, with the draft's position in it (for example "stricter than 80% of trials");
   - the precedent trials that amended this variable later, and how (dated redline);
   - every count's member trials, cited.
4. **Exact aggregation in the graph.** Counts, shares, rankings and distributions come from read-only Cypher
   over HydraDB, never from the LLM doing arithmetic. The LLM only phrases results, and it may only cite rows
   the query returned.
5. **Amendment signal.** It uses version history where we have it: browser-collected history plus our own daily
   snapshots from 2026-12-14. Each precedent trial carries a coverage label: `full history`,
   `snapshots since <date>`, or `current only`. The UI never implies history we don't have.

   > **Note (2026-12-14, approved by the orchestrator):** the "full" coverage label is **"full eligibility history"**: version 0 and every eligibility-changing version (moduleLabels include Eligibility, or none listed) are on disk, or eligibility never changed and its text is on disk. It is not every version of the record. The labels, used verbatim in the API and UI, are "full eligibility history", "eligibility history partial (N of M eligibility versions)", "snapshots since <date>" and "current only" (`trialgraph.coverage`).

6. **Export and sign-off.** A cited report (HTML first, PDF if cheap) of the draft check. A reviewer can certify
   rows, using the existing review namespace.
7. **Benchmark carry-over.** The same aggregation layer answers tier_a counting and ranking questions. We rerun
   the TrialGraph tier_a eval and report it honestly next to SQL (92.8%). The target is to match or beat SQL, but
   we report whatever happens.

## 3. Non-goals (this round)

- Patient-level feasibility counts. That needs EHR or claims data, which we don't have.
- Site performance analytics.
- Uploading private protocol PDFs (Shape B). Paste text is the input. PDF parsing can come later.
- Accounts, multi-tenancy, Part 11 validation.
- Indications beyond the one demo indication, except that ingestion must be config-driven so a second one is a
  config change.

## 4. Anti-goals (failure even if it works)

- Any number shown without its member trials and the query behind it.
- The LLM computing counts or thresholds.
- Normalization that silently guesses: wrong units, wrong operator direction, merged variables.
- Implying amendment history we don't have.
- Generic AI-slop UI (the design brief in `artifacts/trial-graph-4/design-brief.md` applies).
- Slowing the 13-trial benchmark path or changing its published numbers without saying so.

## 5. Constraints

- **CT.gov history:** the documented v2 API serves current records only. The history endpoint blocks scripts.
  History therefore comes from (a) slow browser collection for priority trials and (b) our own daily snapshots.
  Worker A is scoping both (`amendment-history-plan.md`, in progress), including the terms check.
- **HydraDB/SelfGraph write path:** edge lookups are full scans, and one 101-relation write took the node from
  0.4 to 3.4 GiB. Writes are batched at 25 relations. Ingesting about 1,000 trials is a scale risk. The first task
  in the ingestion workstream is to measure it, and to fix it or work around it (per-trial batches, a namespace
  per indication, a container memory limit raised if needed). Upstream fixes go through the same
  issue-then-PR flow with the human.
- **Cost:** the LLM extracts each clause once at ingest. Estimate before running, with caching keyed by clause
  hash, and a cap of $25 for the first indication unless the human raises it.
- **Same honesty rules as the benchmark:** no leakage, every number traceable, losses stated.

## 6. Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| **A. Eligibility benchmark + amendment risk** | Uses public data. Makes SelfGraph and HydraDB do work a vector index or SQL can't do alone. Normalization is hard. | **Chosen by the human** |
| B. Protocol Q&A with page and section citations | Matches the single best quote, but needs private PDFs and is a crowded space | Later |
| C. Competitor trial monitor | Bi-temporal at its core, but lower willingness to pay | Becomes A's retention loop (daily snapshots → "a precedent trial amended this criterion" alerts), after A works |

**Normalization method (my call):** use a rules-first layer, with SelfGraph's LLM extraction as the fallback.
- Rules handle the high-volume, high-precision cases: age, sex, BMI, ECOG/Karnofsky, common labs with units
  (eGFR, creatinine, ALT/AST, bilirubin, HbA1c, hemoglobin, platelets, ANC), pregnancy and contraception.
  These rules are deterministic and free, and they are easy to test.
- SelfGraph extraction with a strict schema handles the rest: disease, prior therapy, comorbidity. It writes typed
  properties, keeps a confidence score, and runs schema validation.
- Anything below confidence is stored as `unparsed`.
- Why not LLM-only: it costs more, varies more, and wrongly parsed numbers are hard to catch. Why not
  rules-only: free-text disease and therapy clauses need it.

**Matching draft to precedent:** same `variable` key, plus unit conversion. For non-numeric variables, there is
a synonym/concept table seeded from the extractor output and reviewed. No embeddings are needed for v1.

## 7. Design

**Data flow:**
CT.gov v2 query (indication + phase + years) → frozen snapshot records → `build_document` → structured facts
(existing ingest) + clause normalization (new) → HydraDB namespace `trialgraph_<indication>` → Cypher
aggregation API → Draft Check UI.

**New or changed modules:**
- `src/trialgraph/indications.py`: config for each indication (CT.gov query and namespace).
- `src/trialgraph/criteria/` (`rules.py`, `extract.py`, `units.py`, `concepts.py`): normalization, with
  fixtures of real clauses and expected parses.
- `src/trialgraph/aggregate.py`: read-only, namespace-filtered Cypher queries. They return rows plus member
  NCT ids and evidence relation ids.
- `src/trialgraph/draft_check.py` and `POST /draft-check`: takes draft text, normalizes it, aggregates, and
  returns per-criterion results. LLM phrasing is optional and only over returned rows.
- `graph_rag.py`: route counting, ranking and distribution questions to `aggregate.py` (this is the
  benchmark carry-over).
- `web/`: a "Protocol check" view as the product's main screen. It contains the paste box, one row per draft
  criterion (precedent share, threshold strip with the draft marked, amended-by list, cited trials drawer), the
  coverage labels and a report export. It is built on PR #15's design system.
- `snapshots.py` and the history collector: from Worker A's plan.

**Demo indication:** chosen from Worker A's watch-set proposal by these criteria, in order:
1. eligibility rich in numeric thresholds (labs, organ function);
2. a few hundred Phase 2/3 trials;
3. sponsor and CRO relevance;
4. history coverage achievable in the pilot window.

Leading candidates are type 2 diabetes, chronic kidney disease and non-small cell lung cancer. NSCLC has heavy
lab and organ-function criteria and constant amendments, but it is large. CKD is smaller, and its eGFR
thresholds make a sharp demo.

## 8. Workstreams (parallel)

| # | Workstream | Owner | Depends on |
|---|---|---|---|
| W1 | Indication ingestion at scale + write-path measurement/fix | worker (Phase 1 worker after the SelfGraph PR) | demo indication pick |
| W2 | Criterion normalization (rules + SelfGraph extraction + unit/concept tables + fixtures) | Worker C | none (fixtures from CT.gov text) |
| W3 | Cypher aggregation API + benchmark routing + TG eval rerun | Worker A after the snapshots work | W1 schema |
| W4 | Protocol check UI + export | Worker B after the latency work | W3 contract |
| W5 | History: snapshots (started) + browser collection | Worker A | terms check |
| W6 | Latency (in progress) | Worker B | none |

Contracts between workstreams are fixed first: the `EligibilityCriterion` property schema and the
`/draft-check` response shape, both written into this doc's plan.

## 9. Success criteria

- End to end on the demo indication: paste a real Phase 2/3 draft (taken from a held-out CT.gov trial in the
  indication) and get per-criterion precedent results in under 10 s. Every number is clickable to its member
  trials and quotes.
- Normalization quality: on a hand-labelled sample of 200 clauses, precision is ≥ 95% for parsed numeric
  criteria. The rest are `unparsed`, and their rate is reported.
- The benchmark rerun is reported next to SQL, honestly.
- TrialGraph p50 is at or below hybrid RAG's (W6 target).
- No AI-slop UI. axe shows 0 violations. Bombadil properties cover the new flows.

## 10. Calls made after the builder check (orchestrator's calls; the human can override)

1. **Speed over breadth.** There is no stated deadline; the human wants it as soon as possible. Build order:
   - **Core v1:** ingestion → normalization → aggregation → Protocol check UI on the demo indication.
   - **Then:** the amendment signal on whatever history exists.
   - **Then:** export/sign-off, the benchmark carry-over and alerts.
   Each step ships as it lands. PDF export is optional; HTML export is enough.
2. **Amendment signal: required, with honest coverage.** Browser collection is prioritized by need. First come
   precedent trials that use the draft's key variables, in the demo indication; then the rest. If the terms check
   forbids scripted or browser collection, the fallback is our own snapshots plus the 5 existing histories,
   with coverage labels. Success criterion added: the coverage share of precedent trials with full history is
   shown on screen and reported.
3. **Held-out demo without leakage.**
   - The demo draft is a held-out trial's first registered version, from its history.
   - Its precedents are only trials first posted before that date. `aggregate.py` takes a `before` date filter
     on every query.
   - Whether the trial's later amendments hit a variable the product flagged is reported as an exploratory
     check on a small labelled set (n ≥ 10 held-out trials with history), labelled exploratory.
4. **Precedent definition.**
   - Interventional, Phase 2, Phase 2/3 or Phase 3.
   - **All statuses**, including terminated, withdrawn and suspended.
   - First posted 2010 or later.
   - If the indication exceeds 1,500 trials, restrict to first posted 2015 or later, and say so.
   The demo corpus equals the snapshot watch set for that indication. The orchestrator makes the final
   indication pick from Worker A's proposal.
5. **Benchmark routing fairness.**
   - Routing to aggregation uses generic intent classes (count, rank, share, distribution, temporal filter),
     written without reading tier_a failure ids.
   - tier_a is split once with a fixed seed into dev and test halves. Routing is developed on dev only.
     Results are reported for the test half and the full set, with the split disclosed.
   - Queries are fixed templates with parameters. No LLM-written Cypher, so the method stays distinct from the
     SQL agent's.
6. **Labelling.**
   - The 200-clause sample is labelled by a different worker from the one who writes the rules.
   - It is reported as model-labelled ("agent-labelled, not expert-validated").
   - The human may spot-check 30 clauses if they want an expert signal. That's optional and doesn't block
     anything.
7. **Reproducibility.**
   - The frozen indication corpus (snapshot, history, extraction cache) is published as a versioned GitHub
     release asset on the project repo.
   - A new `make fetch-data` target downloads and checksums it, so a fresh clone reruns everything without
     re-scraping or re-extracting. The repo stays small.
   - Release notes keep the CT.gov attribution and processing dates.

## 11. Left to the builders

- Exact Cypher queries and indexes.
- Concept-table seeding method.
- The report export format.
- The rule set's exact patterns.
- Whether streaming applies to the draft check.

All of these are within the anti-goals above.
