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
