SHELL := /bin/bash
PY ?= .venv/bin/python
SPLIT ?= tier_a
# Absolute path keeps docker compose and the token file pointing at one place.
HYDRADB_DATA_DIR ?= $(CURDIR)/.hydradb
export HYDRADB_DATA_DIR
HYDRADB_TOKEN ?= local-development-token-32-bytes
CONTAINER := trialgraph-hydradb
S3_CONTAINER := trialgraph-s3

.PHONY: setup up down status ingest rebuild lint test eval ui snapshot

setup:
	uv venv -p 3.11 .venv
	uv pip install -p .venv -e ".[dev]"

# Starts HydraDB once. If the container already runs (started from another
# worktree), this only waits for readiness and never starts a second node.
up:
	@if [ "$$(docker inspect -f '{{.State.Running}}' $(CONTAINER) 2>/dev/null)" = "true" ]; then \
		echo "$(CONTAINER) already running; graph data: $$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' $(S3_CONTAINER))"; \
	else \
		mkdir -p "$(HYDRADB_DATA_DIR)/s3"; \
		[ -f "$(HYDRADB_DATA_DIR)/auth-token" ] || { printf '%s\n' '$(HYDRADB_TOKEN)' > "$(HYDRADB_DATA_DIR)/auth-token"; chmod 600 "$(HYDRADB_DATA_DIR)/auth-token"; }; \
		docker compose up -d; \
	fi
	@for i in $$(seq 1 60); do curl -fsS http://127.0.0.1:9090/readyz >/dev/null 2>&1 && echo "HydraDB ready" && exit 0; sleep 2; done; echo "HydraDB not ready after 120s" >&2; exit 1

down:
	docker compose down

status:
	$(PY) -m trialgraph.ingest --status

ingest: up
	$(PY) -m trialgraph.ingest --split $(SPLIT)

# Deletes every entity in the namespace and writes it again; use after changing ingest code.
rebuild: up
	$(PY) -m trialgraph.ingest --split $(SPLIT) --rebuild

lint: up
	$(PY) -m ruff check src tests
	$(PY) -m trialgraph.ingest --lint-only

test:
	$(PY) -m pytest -q

# Runs TrialGraph, Baseline A and Baseline B on $(SPLIT); writes reports/eval_results.json, eval_summary.md, charts/.
# Needs LLM_API_KEY in .env. Ingests the split first only if the namespace is empty.
eval: up
	$(PY) -m trialgraph.eval_runner --split $(SPLIT)

# FastAPI serves the API and the static web/ app from one process.
UI_HOST ?= 127.0.0.1
UI_PORT ?= 8000
ui: up
	@echo "TrialGraph UI: http://$(UI_HOST):$(UI_PORT)/"
	$(PY) -m uvicorn trialgraph.api:app_factory --factory --host $(UI_HOST) --port $(UI_PORT)

# Snapshot the CT.gov watch set (documented v2 API; stores only changed records). Set TRIALGRAPH_SNAPSHOT_ROOT
# to a directory outside the worktree so snapshots outlive it.
snapshot:
	$(PY) -m trialgraph.snapshots
