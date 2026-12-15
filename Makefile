SHELL := /bin/bash
PY ?= .venv/bin/python
SPLIT ?= tier_a
# Absolute path keeps docker compose and the token file pointing at one place.
HYDRADB_DATA_DIR ?= $(CURDIR)/.hydradb
export HYDRADB_DATA_DIR
HYDRADB_TOKEN ?= local-development-token-32-bytes
CONTAINER := trialgraph-hydradb
S3_CONTAINER := trialgraph-s3

.PHONY: setup lock up down status ingest ingest-indication rebuild lint test eval eval-core eval-merge eval-v2 ui snapshot up-ind down-ind up-test down-test reset-test verify eval-replay eval-replay-smoke llm-cache fetch-data fetch-graph graph-snapshot ingest-criteria

# Installs the exact versions in requirements.lock, so a fresh clone gets the environment the published run
# replays with (an embedding-library upgrade changes dense/hybrid retrieval and misses the LLM cache).
setup:
	uv venv -p 3.11 --allow-existing .venv
	uv pip sync -p .venv requirements.lock
	uv pip install -p .venv --no-deps -e .
	$(PY) scripts/patch_selfgraph.py

# Regenerate requirements.lock after changing dependencies in pyproject.toml.
lock:
	uv pip compile pyproject.toml --extra dev --universal --python-version 3.11 -o requirements.lock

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

# Indication (product) node: docker-compose.ind.yml, Bolt 127.0.0.1:7688. Shape A data such as the CKD corpus
# goes here, never on the benchmark node. Like `up`, this reuses a running container.
INDICATION_HYDRADB_DATA_DIR ?= $(CURDIR)/.hydradb-ind
export INDICATION_HYDRADB_DATA_DIR
# One source of truth for the indication node's token: the same default as Settings.indication_hydradb_token, and
# exported, so the token file written below and the Python processes make starts agree.
INDICATION_HYDRADB_TOKEN ?= local-development-token-32-bytes
export INDICATION_HYDRADB_TOKEN
IND_CONTAINER := trialgraph-hydradb-ind

up-ind:
	@if [ "$$(docker inspect -f '{{.State.Running}}' $(IND_CONTAINER) 2>/dev/null)" = "true" ]; then \
		echo "$(IND_CONTAINER) already running"; \
	else \
		mkdir -p "$(INDICATION_HYDRADB_DATA_DIR)/s3"; \
		[ -f "$(INDICATION_HYDRADB_DATA_DIR)/auth-token" ] || { printf '%s\n' '$(INDICATION_HYDRADB_TOKEN)' > "$(INDICATION_HYDRADB_DATA_DIR)/auth-token"; chmod 600 "$(INDICATION_HYDRADB_DATA_DIR)/auth-token"; }; \
		docker compose -f docker-compose.ind.yml up -d; \
	fi
	@for i in $$(seq 1 60); do curl -fsS http://127.0.0.1:9091/readyz >/dev/null 2>&1 && echo "indication HydraDB ready" && exit 0; sleep 2; done; echo "indication HydraDB not ready after 120s" >&2; exit 1

down-ind:
	docker compose -f docker-compose.ind.yml down

# Integration-test node: docker-compose.test.yml, Bolt 127.0.0.1:7689. Tests that write go only here
# (tests/conftest.py write_settings, Settings.for_tests), never to 7687 or 7688. Its data directory is shared by
# every worktree, so all test runs use one node; the data is disposable (`make reset-test`).
TEST_HYDRADB_DATA_DIR ?= $(HOME)/trialgraph-data/hydradb-test
export TEST_HYDRADB_DATA_DIR
TEST_HYDRADB_TOKEN ?= local-development-token-32-bytes
export TEST_HYDRADB_TOKEN
TEST_CONTAINER := trialgraph-hydradb-test

up-test:
	@if [ "$$(docker inspect -f '{{.State.Running}}' $(TEST_CONTAINER) 2>/dev/null)" = "true" ]; then \
		echo "$(TEST_CONTAINER) already running"; \
	else \
		mkdir -p "$(TEST_HYDRADB_DATA_DIR)/s3"; \
		[ -f "$(TEST_HYDRADB_DATA_DIR)/auth-token" ] || { printf '%s\n' '$(TEST_HYDRADB_TOKEN)' > "$(TEST_HYDRADB_DATA_DIR)/auth-token"; chmod 600 "$(TEST_HYDRADB_DATA_DIR)/auth-token"; }; \
		docker compose -f docker-compose.test.yml up -d; \
	fi
	@for i in $$(seq 1 60); do curl -fsS http://127.0.0.1:9092/readyz >/dev/null 2>&1 && echo "test HydraDB ready" && exit 0; sleep 2; done; echo "test HydraDB not ready after 120s" >&2; exit 1

down-test:
	docker compose -f docker-compose.test.yml down

# Deletes the test node's data. Only the test node: the path must end in hydradb-test.
reset-test: down-test
	@case "$(TEST_HYDRADB_DATA_DIR)" in *hydradb-test) rm -rf "$(TEST_HYDRADB_DATA_DIR)/s3";; *) echo "refusing to delete $(TEST_HYDRADB_DATA_DIR)" >&2; exit 1;; esac

status:
	$(PY) -m trialgraph.ingest --status

ingest: up
	$(PY) -m trialgraph.ingest --split $(SPLIT)

# Writes a frozen indication corpus (python -m trialgraph.corpus) into trialgraph_$(IND); never trialgraph_eval.
IND ?= ckd
ingest-indication: up-ind
	$(PY) -m trialgraph.ingest --indication $(IND)

# Deletes every entity in the namespace and writes it again; use after changing ingest code.
rebuild: up
	$(PY) -m trialgraph.ingest --split $(SPLIT) --rebuild

lint: up
	$(PY) -m ruff check src tests
	$(PY) -m trialgraph.ingest --lint-only

test:
	$(PY) -m pytest -q

# Reruns every published benchmark number, in order (needs LLM_API_KEY in .env; about $55 and 2 h, see AGENTS.md):
#   1. eval-core:  TrialGraph, Baseline A (dense), Baseline B (hybrid), Reference C (full corpus)
#   2. eval-merge: the Text-to-SQL agent and LightRAG, merged into the same reports/eval_results.json
#   3. eval-v2:    the disclosed TrialGraph v2 row (trialgraph_eval_v2 ingest, then scripts/eval_v2.py)
# Writes reports/eval_results.json, eval_summary.md, charts/, eval_v2_results.json and eval_v2_compare.json.
# Sub-makes keep the order even under make -j.
eval: up
	$(MAKE) eval-core
	$(MAKE) eval-merge
	$(MAKE) eval-v2

# The four original systems only. Ingests the split first only if the namespace is empty.
eval-core: up
	$(PY) -m trialgraph.eval_runner --split $(SPLIT)

# Adds the SQL agent and LightRAG to the eval-core result (LightRAG builds its index first).
eval-merge: up
	$(PY) -m trialgraph.eval_runner --split $(SPLIT) --merge --systems sql,lightrag

# TrialGraph v2: writes trialgraph_eval_v2 (never trialgraph_eval), then a fresh run (old checkpoint removed),
# then the dev/test/full comparison against the published TrialGraph and SQL rows.
eval-v2: up
	$(PY) scripts/ingest_eval_v2.py
	rm -f reports/eval_v2_checkpoint.jsonl
	$(PY) scripts/eval_v2.py run
	$(PY) scripts/eval_v2.py compare --sql-results reports/eval_results.json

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

# Offline check of every published number: no API key, no Docker, no network. Re-grades the stored replies.
verify:
	$(PY) scripts/verify.py

# Rebuild data/llm_cache/tier_a.json.gz from the published replies: runs the real pipeline against HydraDB,
# answers each prompt with the published reply for that question, and stores it under the prompt's hash.
llm-cache: up
	TRIALGRAPH_REPORTS_DIR=$(CURDIR)/reports/replay-build $(PY) -m trialgraph.eval_runner --split $(SPLIT) --record-cache reports/eval_results.json \
		--checkpoint reports/replay-build/checkpoint.jsonl
	$(PY) scripts/replay_compare.py reports/replay-build/eval_results.json

# Full pipeline against HydraDB with every LLM call served from the cache: no API key, $0.
# A cache miss fails the question instead of calling the API. Compares the result with the published run.
eval-replay: up
	TRIALGRAPH_REPORTS_DIR=$(CURDIR)/reports/replay $(PY) -m trialgraph.eval_runner --split $(SPLIT) --llm-cache data/llm_cache/tier_a.json.gz \
		--checkpoint reports/replay/checkpoint.jsonl
	$(PY) scripts/replay_compare.py reports/replay/eval_results.json

# First N questions per system (default 20) from the cache. Baseline B uses the published token target, so its
# contexts and cache keys match the full run.
REPLAY_LIMIT ?= 20
eval-replay-smoke: up
	TRIALGRAPH_REPORTS_DIR=$(CURDIR)/reports/replay-smoke $(PY) -m trialgraph.eval_runner --split $(SPLIT) --limit $(REPLAY_LIMIT) \
		--llm-cache data/llm_cache/tier_a.json.gz \
		--hybrid-target $$($(PY) -c "import json; print(json.load(open('reports/eval_results.json'))['meta']['hybrid_target_tokens'])")
	$(PY) scripts/replay_compare.py reports/replay-smoke/eval_results.json --subset

# Download a data release (GitHub release data-<DATA_VERSION>), verify its checksums and unpack it into data/, so
# `make ingest-indication IND=ckd` rebuilds the indication graph with no CT.gov requests and no extraction spend.
DATA_VERSION ?=
# DATA_FROM: a local directory holding the release files, read instead of downloading them
DATA_FROM ?=
fetch-data:
	@test -n "$(DATA_VERSION)" || { echo "set DATA_VERSION, e.g. make fetch-data DATA_VERSION=2026-12-14.1" >&2; exit 2; }
	$(PY) scripts/fetch_data.py --version $(DATA_VERSION) $(if $(DATA_FROM),--from-dir $(DATA_FROM))

# The normalized criteria for an indication (W2 output) into trialgraph_$(IND), after `make ingest-indication`.
CRITERIA ?= data/cache/criteria/$(IND)_criteria_v3.json
ingest-criteria: up-ind
	$(PY) -m trialgraph.criteria_ingest --indication $(IND) --criteria $(CRITERIA)

# Fast path: restore the verified indication graph from the release snapshot instead of rebuilding it.
# Downloads trialgraph-graph-<v>.tar.gz (or reads it from GRAPH_FROM=<dir>), checks SHA256SUMS-graph, stops the
# indication node, restores its store (REPLACE=1 moves an existing store aside first), starts the node and
# checks trials, entities and sources against the snapshot manifest.
GRAPH_VERSION ?= $(DATA_VERSION)
GRAPH_FROM ?=
fetch-graph:
	@test -n "$(GRAPH_VERSION)" || { echo "set GRAPH_VERSION (or DATA_VERSION)" >&2; exit 2; }
	$(PY) scripts/fetch_graph.py download --version $(GRAPH_VERSION) $(if $(GRAPH_FROM),--from-dir $(GRAPH_FROM))
	$(MAKE) down-ind
	$(PY) scripts/fetch_graph.py restore --version $(GRAPH_VERSION) --data-dir "$(INDICATION_HYDRADB_DATA_DIR)" \
		--container $(IND_CONTAINER) $(if $(REPLACE),--replace)
	$(MAKE) up-ind
	$(PY) scripts/fetch_graph.py verify --version $(GRAPH_VERSION) --namespace trialgraph_$(IND)

# Maintainers: snapshot the indication node for a release (counts first, then the store with the node stopped).
graph-snapshot:
	@test -n "$(GRAPH_VERSION)" || { echo "set GRAPH_VERSION" >&2; exit 2; }
	mkdir -p release/$(GRAPH_VERSION)
	$(PY) scripts/fetch_graph.py counts --namespace trialgraph_$(IND) > release/$(GRAPH_VERSION)/graph-counts.json
	$(MAKE) down-ind
	$(PY) scripts/fetch_graph.py build --version $(GRAPH_VERSION) --data-dir "$(INDICATION_HYDRADB_DATA_DIR)" \
		--counts release/$(GRAPH_VERSION)/graph-counts.json --out-dir release/$(GRAPH_VERSION) --container $(IND_CONTAINER)
	$(MAKE) up-ind
