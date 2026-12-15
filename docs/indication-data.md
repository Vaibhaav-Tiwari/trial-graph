# Indication data (CKD)


The CKD indication graph runs on its own HydraDB node (`make up-ind`, Bolt 7688). Both paths read a GitHub
release `data-<v>` of this repository; nothing is scraped from CT.gov and no LLM is called. No release has
been published yet.

**Recommended: restore the verified graph.** `make fetch-graph DATA_VERSION=<v>` downloads
`trialgraph-graph-<v>.tar.gz`, checks it against `SHA256SUMS-graph`, **stops the indication node**
(`make down-ind`), restores its store into `INDICATION_HYDRADB_DATA_DIR` (an existing store is refused;
`REPLACE=1` moves it aside instead of deleting it), starts the node and checks the trial, entity and source
counts against the snapshot's manifest. `GRAPH_FROM=<dir>` reads a local copy instead of downloading.

**Optional: rebuild from the frozen inputs**, in this order:

| Step | Command | What it writes | Measured time |
|---|---|---|---|
| 1 | `make setup` | the locked environment, with SelfGraph 0.3.0 patched to `0.3.0+seek-11a2417122` (see below) | about a minute |
| 2 | `make fetch-data DATA_VERSION=<v>` | the frozen records, histories, `ckd_criteria_v3.json` and the extraction cache under `data/` | seconds (15 MB) |
| 3 | `make up-ind && make ingest-indication IND=ckd` | the trial records | 20 trials: 37 s. 250 trials: 224 s (`reports/write_path_seek_batch100.json`) |
| 4 | `make ingest-criteria IND=ckd` | the normalized criteria (`data/cache/criteria/ckd_criteria_v3.json`) | 20 trials: 23 s |

Cost: $0. Neither step calls an LLM; the criteria come normalized in the release. Write time per trial
grows with the namespace (2.65x from 25 to 250 trials in the measurement above), so a linear estimate
understates the full 876 trials. The full 876-trial rebuild has not been rerun end to end with the released
inputs. The version histories in the release are for the amendment work; no ingest reads them yet.

**Why SelfGraph is patched.** The published graph was written with SelfGraph 0.3.0 plus a keyed-seek
change to `HydraDBStore.match_nodes` (one keyed seek per value instead of an `IN` label scan); stock 0.3.0
timed out at this namespace's size. `make setup` applies
[`patches/selfgraph-0.3.0-keyed-seek.patch`](../patches/selfgraph-0.3.0-keyed-seek.patch) (Apache-2.0, with
its modification notice) and checks the file's SHA-256 before and after; it refuses on any mismatch. Each
ingested source records the build in its metadata (`selfgraph_install`).

## Repair and verification of `trialgraph_ckd` (2026-12-14/15)

An upstream-main SelfGraph build wrote part of the first CKD ingest. It retired relations of 89 trials written in
several chunks, and for 5 trials it spelled intervention ids differently, which created 9 duplicate Interventions.
The repair:
1. Backed up the indication node (`~/trialgraph-data/backups/hydradb-ind-20261214T2351`, restore checked).
2. For each trial, deleted exactly the relations its current document and criteria state that were not current, then
   rewrote the trial: 94 trials, 10,017 relations.
3. Deleted the 9 duplicate Interventions after two pre-checks.

The criteria were then rewritten from v4 (260 changed trials) and v4.1 (3 trials). Build: SelfGraph 0.3.0 plus the
keyed-seek patch, `0.3.0+seek-11a2417122`, recorded in each source's metadata.

Verified after the v4.1 rewrite:

| Check | Result |
|---|---|
| Completeness against v4.1 | 876/876 trials; 93,834 expected relations all current |
| Per-(variable, kind) consistency | 1,534 groups, 0 mismatches |
| eGFR | 168 trials as inclusion, 30 as exclusion |

Backups and logs (maintainer's machine, `~/trialgraph-data/backups/`): pre-repair `hydradb-ind-20261214T2351`,
post-repair `hydradb-ind-20261215T0111-postrepair`, pre-v4 `hydradb-ind-20261215T0156-prev4`; the deleted relation ids,
per-trial repair counts, `v4_1_delta_run-20261215.md` and `completeness_v41-20261215.json`.

`ingest_trial` now skips a trial only when its key matches and every relation of its current document is current;
otherwise it deletes the stale relations and rewrites the documents. Each ingested trial records `selfgraph_ids`, and a
write from a build that spells ids differently is refused.
