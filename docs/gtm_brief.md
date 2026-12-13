# TrialGraph go-to-market brief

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

## Risks we have not tested

- No customer interviews yet. The buyer and price are hypotheses.
- Benchmark covers 13 trials (tier_a). Internal protocol libraries are larger and messier.
- The graph is built from structured CT.gov fields. Internal protocols are PDFs and need LLM extraction,
  which will lower accuracy and add indexing cost.
- Part 11 validation of the software itself is out of scope for this prototype.
