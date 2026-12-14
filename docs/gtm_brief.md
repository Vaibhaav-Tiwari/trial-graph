# TrialGraph go-to-market brief

## Summary

| Question | Answer |
|---|---|
| Buyer | Clinical Operations and Protocol Feasibility leads at mid-size biotechs and CROs; Medical Monitors use it. |
| Pain | A substantial protocol amendment has a median direct cost of $141,000 (Phase II) and $535,000 (Phase III); sponsors judged almost half avoidable, often eligibility changes ([Getz et al. 2016](https://journals.sagepub.com/doi/abs/10.1177/2168479016632271)). |
| Why not generic RAG | Reviewers under 21 CFR Part 11 / ICH-GCP need each claim traced to a source. TrialGraph returns verbatim `[n]` citations with NCT IDs, the graph path, abstention on missing evidence, `as_of` amendment reads, and `certify` sign-off. |
| Wedge and price | Feasibility & Amendment Audit workspace over CT.gov, $30K to $150K per year; expand into internal protocol libraries. |
| Not yet tested | No customer interviews; 13-trial benchmark; internal PDFs need LLM extraction. |

## Buyer

| Role | Where | What they do today |
|---|---|---|
| Protocol Feasibility Director | Mid-size biotechs; CROs such as Parexel, IQVIA, ICON, Medpace | Compares draft eligibility criteria, comparator arms, and endpoints against precedent trials before a protocol is finalised. |
| Clinical Operations Lead | Same | Owns enrollment timelines; pays for amendments when criteria turn out too narrow. |
| Medical Monitor | Same | Signs off that a protocol claim is supported by source records. |
| Biostatistician | Same | Checks that endpoints and outcome designations match precedent studies. |

The economic buyer is the Clinical Operations or Feasibility lead. The Medical Monitor is the user who has to
trust the output.

## Pain

Protocol amendments cost money and time. Getz et al., Tufts CSDD
([Therapeutic Innovation & Regulatory Science 50(4):436-441, 2016](https://journals.sagepub.com/doi/abs/10.1177/2168479016632271)),
studied 836 protocols and measured direct costs on 52 of them:

| Finding | Value |
|---|---|
| Median direct cost to implement one substantial amendment, Phase II | $141,000 |
| Median direct cost to implement one substantial amendment, Phase III | $535,000 |
| Share of substantial amendments sponsors judged avoidable | almost half |
| Most common reasons | changes to study population demographics, eligibility criteria, and safety assessments |

These are direct costs only. They exclude enrollment delay.

Eligibility criteria are among the most common reasons for an avoidable amendment. Checking a draft's criteria
against dozens of precedent protocols is manual reading work today.

## Why they pay for this and not a chat-over-PDFs tool

Clinical teams work under FDA 21 CFR Part 11 and ICH-GCP. A reviewer cannot sign off on a summary they cannot
trace back to a source record. TrialGraph returns, for every answer:

| Output | What the reviewer checks |
|---|---|
| Numbered `[1][2]` citations | Each cites a verbatim line of a ClinicalTrials.gov record, with its NCT ID and section. |
| Graph path | The typed edges walked, for example `Trial -> Intervention -> InterventionType`. |
| Abstention | When the graph lacks the evidence, the answer says so instead of guessing. |
| `as_of` reads | The protocol as it stood on a past date, from the trial's CT.gov version history. |
| Amendment redline | Criteria added and retired between two dates (two `as_of` reads compared). |
| `certify` | A named reviewer marks a relation as checked; the record keeps who and when. |

Benchmark accuracy, cost, and latency against token-matched vector RAG are in `reports/eval_summary.md`
(produced by `make eval`). This brief quotes no accuracy number that is not in that file.

## Pricing and wedge

| Item | Proposal |
|---|---|
| Entry product | Protocol Feasibility & Amendment Audit workspace over public CT.gov records |
| Price | $30K to $150K per year, by seats and number of active protocols |
| Pricing logic (assumption, not measured) | Below the median direct cost of one avoided Phase II amendment ($141,000, Getz 2016) at the top tier |
| Expansion | Index the customer's internal protocol library and past amendments under the same graph schema |

## How TrialGraph compares with existing products

All product facts below come from each vendor's public page, read on 2026-12-14. "Not stated publicly" means
the cited pages do not say; it does not mean the product lacks the feature. We ran none of these products, so
the table carries no accuracy numbers for them. TrialGraph's own column states its limits.

We picked these six for the reasons below.

| Product | Why it is in the table |
|---|---|
| Citeline Protocol SmartDesign / Trial Design | Built on Trialtrove; the closest match to protocol design from precedent trials |
| Medidata Protocol Optimization | A protocol design tool from the largest trial-software vendor |
| H1 Trial Landscape | Trial intelligence used for feasibility and site selection |
| IQVIA Clinical Trial Analytics Services | The CRO consulting route for the same buyer |
| ClinicalTrials.gov | The free public source that the others and TrialGraph draw on |
| A general AI assistant with web search | What a team tries first, at no extra cost |

Each cell names its source, [S1] to [S9] and [T1] to [T4]; the full list follows the table.

| Feature | TrialGraph (this repo) | Citeline Protocol SmartDesign / Trial Design | Medidata Protocol Optimization | H1 Trial Landscape | IQVIA Clinical Trial Analytics Services | ClinicalTrials.gov | General AI assistant with web search (ChatGPT search) |
|---|---|---|---|---|---|---|---|
| Verbatim source citation per claim | Yes: each `[n]` points to a verbatim line of one trial's record, with its NCT id [T1] | Source trials per recommendation: "Every recommendation carries its source trials, viewable directly inside Trialtrove for review" [S1]. Verbatim clause quotes: not stated publicly | Not stated publicly [S3] | Not stated publicly [S4] | Not stated publicly [S6] | It is the source record itself [S7] | Links to web sources per answer: "Chats now include links to sources" [S9]. Verbatim quotes per claim: not stated publicly |
| Set and cross-trial questions | Yes, across all 13 trials of the benchmark set, through a per-trial fact table [T1] | Benchmarking across trials: "benchmark every protocol choice against 60,000+ curated trials" [S2] | Benchmarking across trials: "benchmark your protocols against real trial data" [S3] | Entity-linked data: trial activity, sites, PIs, claims "all linked at the entity level" [S4]. Free-form set questions: not stated publicly | Not stated publicly [S6] | Not stated publicly [S7] | Not stated publicly [S9] |
| Point-in-time protocol reads and amendment redlines | Yes: `as_of` reads and a dated redline for 5 trials with full version history [T2] | Not stated publicly [S1][S2] | Not stated publicly [S3] | Not stated publicly [S4] | Not stated publicly [S6] | Yes, per record: "see different versions of the study record and compare the changes made to the study record over time" [S7] | Not stated publicly [S9] |
| Abstention when evidence is missing | Yes: a no-LLM `check_answerable` gate plus an "INSUFFICIENT EVIDENCE" answer [T1] | Not stated publicly [S1] | Not stated publicly [S3] | Not stated publicly [S4] | Not stated publicly [S6] | Not applicable (a registry, not a question-answering tool) [S7] | Not stated publicly [S9] |
| Reviewer sign-off / audit trail | A `certify` step records who signed off which relation, in a separate review namespace [T3]. No Part 11 validation [T4] | Review is supported: "Review recommendations, forecasts, and supporting evidence in one shared workspace" [S1]. Sign-off records: not stated publicly | Not stated publicly [S3] | Not stated publicly [S4] | Not stated publicly [S6] | Not applicable [S7] | Not stated publicly [S9] |
| Data sources | 13 tier_a trials: frozen ClinicalTrials.gov v2 records and version histories, plus Parexel QA pairs [T2] | "Trialtrove, built from 58K+ unique sources ... maintained by analysts" [S1] | "cross-industry global clinical trial data from over 38,000 trials and 12 million patients" [S3] | "clinical trial activity, site and PI profiles, patient representation data, real-world claims, and performance metrics" [S4] | Not stated on the cited page [S6] | Study records submitted by sponsors, run by the National Library of Medicine [S8] | "third-party search providers, as well as content provided directly by our partners" [S9] |
| Deployment and pricing model | Prototype with public source code, run locally with Docker (no license chosen yet) [T2]. Proposed workspace at $30K to $150K a year, an untested hypothesis [T4] | Sales-led: "Talk to a Citeline expert about access" [S1] | Sales-led: "Want to explore pricing or next steps? Connect with a specialist" [S3] | Account-based: "Reach out to your H1 account team" [S5] | Consulting service (listed under R&D Consulting) [S6]. Price not stated publicly | Free: "available to all requesters ... at no charge" [S8] | Consumer product. Price not stated on the cited page [S9] |
| Reproducible public benchmark | Yes, small: 347 questions over 13 trials, `make eval` [T1]. Not production scale | Not stated publicly [S1][S2] | Not stated publicly [S3] | Not stated publicly [S4] | Not stated publicly [S6] | Not applicable [S7] | Not stated publicly [S9] |

TrialGraph's limits are real and stated here.
- The benchmark set is 13 trials. It is not tested at production scale, and the fact table grows with the
  trial count.
- The graph comes from structured CT.gov fields. Internal protocol PDFs would need LLM extraction.
- We have done no customer interviews. Buyer, price and wedge are hypotheses.

The competitors sell breadth, with tens of thousands of trials curated by analysts. TrialGraph
offers something narrower: a cited, checkable answer to a cross-trial question, read as of a date, with an
abstention when the graph lacks the evidence. A credible path is to sit on top of a licensed dataset, not
to replace one.

### Sources (all accessed 2026-12-14)

| Key | Source |
|---|---|
| S1 | Citeline, Protocol SmartDesign: https://www.citeline.com/en/products-services/clinical/protocol-smartdesign |
| S2 | Citeline, Protocol Optimization & Trial Design: https://citeline.com/solutions/trial-design/ |
| S3 | Medidata, Protocol Optimization: https://www.medidata.com/en/clinical-trial-products/clinical-operations/protocol-optimization |
| S4 | H1, "The AI Infrastructure Behind Modern Clinical Trials": https://h1.com/blog/the-ai-infrastructure-behind-modern-clinical-trials/ |
| S5 | H1 Help Center, "How can I get access to Trial Landscape?": https://support.h1.co/hc/en-us/articles/4409303032983-How-can-I-get-access-to-Trial-Landscape |
| S6 | IQVIA, Clinical Trial Analytics Services: https://www.iqvia.com/solutions/research-and-development/consulting/clinical-trial-analytics-services |
| S7 | ClinicalTrials.gov, How to Read a Study Record (Record History tab): https://clinicaltrials.gov/study-basics/how-to-read-study-record |
| S8 | ClinicalTrials.gov, Terms and Conditions: https://clinicaltrials.gov/about-site/terms-conditions |
| S9 | OpenAI, Introducing ChatGPT search: https://openai.com/index/introducing-chatgpt-search/ |
| T1 | This repo: `reports/eval_results.json`, `docs/x_article.md`, `src/trialgraph/graph_rag.py` |
| T2 | This repo: [docs/architecture.md](architecture.md) "Protocol amendment history", [docs/attribution.md](attribution.md), `data/ctgov/` |
| T3 | This repo: `src/trialgraph/api.py` (certify writes to the review namespace) |
| T4 | This brief: "Pricing and wedge" and "Risks we have not tested" |

## Risks we have not tested

- No customer interviews yet. The buyer and price are hypotheses.
- Benchmark covers 13 trials (tier_a). Internal protocol libraries are larger and messier.
- The graph is built from structured CT.gov fields. Internal protocols are PDFs and need LLM extraction,
  which will lower accuracy and add indexing cost.
- Part 11 validation of the software itself is out of scope for this prototype.
