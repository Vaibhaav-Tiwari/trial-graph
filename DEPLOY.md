# Deploying TrialGraph

This is preparation only. Nothing here creates an account, a server or a public URL; a person decides where and
when to deploy.

## What runs

| Service | Image | Holds | Memory seen in use |
|---|---|---|---|
| `app` | `Dockerfile` (FastAPI serving the API and `web/`) | code, committed data, cached models | under 1 GB |
| `bench-hydradb` + `bench-s3` (RustFS) | `ghcr.io/hydra-db/hydradb`, `rustfs/rustfs` | `trialgraph_eval`: the 13 benchmark trials | 1.3 GB (14 Dec, serving) |
| `ind-hydradb` + `ind-s3` (RustFS) | same | `trialgraph_<indication>`: CKD for the Protocol check | 3.7 GB of a 5 GB cap during the full CKD ingest |

`docker-compose.deploy.yml` runs all of it. The two graph nodes are separate on purpose: HydraDB's edge lookups
scan every namespace on a node, so indication data on the benchmark node would slow every benchmark query (we
measured scans 2.7 to 4 times slower before the split). Each node stores its data in its own RustFS (S3)
store, because HydraDB 0.5.0 cannot write to a local-filesystem store after a restart
([hydradb#318](https://github.com/hydra-db/hydradb/issues/318)).

Only the app's port is published, on `127.0.0.1` by default. Put a TLS reverse proxy (Caddy or nginx) in
front. Bolt (7687) stays on the compose network.

## Configuration

Copy `deploy.env.example` to `deploy.env` (gitignored) and fill it in.

| Variable | Purpose | Public-demo value |
|---|---|---|
| `BENCH_HYDRADB_TOKEN`, `IND_HYDRADB_TOKEN` | node auth; also write each to `$DEPLOY_DATA_DIR/{bench,ind}/auth-token` | 32+ random characters |
| `HYDRADB_S3_ACCESS_KEY`, `HYDRADB_S3_SECRET_KEY` | RustFS credentials (internal network only) | random |
| `LLM_API_KEY`, `LLM_PROVIDER`, `LLM_MODEL` | Ask and Compare; the other views work without a key | `anthropic`, `claude-sonnet-4-6` |
| `TRIALGRAPH_READ_ONLY` | `1`: `/certify` answers 403 and the UI hides Certify; nothing is written to any graph | `1` |
| `TRIALGRAPH_RATE_LIMIT_PER_MIN` | requests per minute on `/query`, `/query/stream`, `/compare`, `/draft-check` (per process) | `20` |
| `TRIALGRAPH_MAX_SPEND_USD` | LLM spend cap per process; past it, LLM endpoints answer 429 until a restart | `5` |
| `BENCH_HYDRADB_MEM_LIMIT`, `IND_HYDRADB_MEM_LIMIT` | container memory caps | `3g`, `4g` |
| `APP_BIND`, `APP_PORT` | where the app listens on the host | `127.0.0.1`, `8000` |

The limits are per process. The image runs one uvicorn worker, so they are also per container.

## Health checks

- `app`: the image's `HEALTHCHECK` calls `/health` every 30 s and fails unless `status` is `ok`. `/health`
  reports whether the benchmark node answers (`hydradb`), whether an LLM key is set, `read_only`, and the
  comparison index state, spend and limits.
- RustFS: an HTTP health check in compose; HydraDB starts only after its bucket exists.
- HydraDB: the image has no curl or wget, so there is no container health check. The app's `/health` is the
  signal; `GET /readyz` on the admin port (9090) works from inside the network.

## Getting the data in

1. **Benchmark graph** (`trialgraph_eval`), from the committed CT.gov records, with no LLM calls:

   ```bash
   docker compose -f docker-compose.deploy.yml --env-file deploy.env --profile seed run --rm seed
   ```

   It writes the 13 tier_a trials with their amendment history (about 3 to 5 minutes).
2. **Indication graph** (`trialgraph_ckd`):
   - **Planned:** `make fetch-data` downloads Worker C's release asset (a snapshot of the indication node's
     store) and unpacks it into `$DEPLOY_DATA_DIR/ind/s3` before `ind-hydradb` starts. This avoids rebuilding
     the indication graph on the server. **Status:** the target and the asset are not on `main` yet; this
     section will name the asset and its checksum when they land.
   - **Today's fallback:** run `python -m trialgraph.ingest --indication ckd` against the deploy node from the
     app image (the same entry point as `make ingest-indication`). It fetches the CT.gov records and runs the
     criteria normaliser, so it takes much longer and needs network access; a full CKD ingest took over an hour
     on a laptop.
3. **Backups:** the graphs live in `$DEPLOY_DATA_DIR/{bench,ind}/s3`. Stop the stack and copy those
   directories, or snapshot the disk or volume. The benchmark graph can always be rebuilt from git; the
   indication graph is the one worth backing up.

## Where to host it

All three options run the same image and compose file. Memory decides the size: the two nodes plus the app
need about 6 GB in steady state and more during an ingest, so 8 GB is the minimum and 16 GB gives headroom.

| | Single VM with Docker (e.g. Hetzner Cloud) | Fly.io Machines | Render |
|---|---|---|---|
| Shape | one VM runs `docker-compose.deploy.yml` as is | app + 2 HydraDB + 2 RustFS Machines, each with a volume for its store | web service (app) + 4 private services, each with a persistent disk |
| Cost (verify before ordering) | 4 vCPU / 8 GB / 160 GB disk: about €14–16.50/month after Hetzner's 2026 increases ([bitdoze](https://www.bitdoze.com/hetzner-cloud-cost-optimized-plans/), [whtop](https://www.whtop.com/plans/hetzner.com/128287)) | RAM at $6/GB/month ([Fly.io 2026 pricing update](https://fly.io/pricing-update/)), so about 8 GB across machines is roughly $48+/month before CPU; volumes $0.15/GB/month ([Fly.io pricing](https://fly.io/docs/about/pricing/)) | disks $0.25/GB/month; an 8 GB private service is listed at about $175/month ([Render pricing](https://render.com/pricing)), and the nodes need two of them |
| HydraDB persistence | local disk under `$DEPLOY_DATA_DIR`; snapshot the VM disk | one volume per RustFS Machine; a volume lives on one host, so snapshot it | one persistent disk per RustFS service; a service with a disk cannot scale out |
| Getting indication data there | `scp`/`rsync` the store, or `make fetch-data` on the VM | `fly ssh sftp` into the volume, or run the fetch inside the Machine | upload through a one-off job with the disk mounted |
| Operations | you patch the OS and run the TLS proxy | TLS, private networking and restarts managed; compose has to be translated into `fly.toml` files | managed TLS and deploys; compose has to be translated into a `render.yaml` blueprint |
| Fit | **recommended**: cheapest, and the compose file is the deployment | good if the demo needs a managed edge | the most expensive here, because both nodes need large private instances |

Prices were read on 14 Dec 2026 from the sources linked; providers changed prices several times in 2026, so check
the live pricing pages before ordering.

## Local test of the full stack

On a machine already running the dev stacks, run the deploy stack under another project name and port:

```bash
DEPLOY_PROJECT=tg-deploy-test DEPLOY_DATA_DIR=/tmp/tg-deploy APP_PORT=18000 \
  docker compose -f docker-compose.deploy.yml --env-file deploy.env up -d --build
docker compose -p tg-deploy-test -f docker-compose.deploy.yml --env-file deploy.env --profile seed run --rm seed
curl -fsS http://127.0.0.1:18000/health
```

It shares nothing with the dev nodes on 7687 and 7688.
