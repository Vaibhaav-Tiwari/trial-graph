# TrialGraph API + web app (FastAPI serves web/ from the same process).
#
# Build:  docker build -t trialgraph-app .
# Run:    docker compose -f docker-compose.deploy.yml up   (the app and both HydraDB stacks; see DEPLOY.md)
#
# The image carries the code, the committed data (data/ctgov, data/criteria, data/indications, data/qa,
# data/llm_cache) and reports/. Model files the app would otherwise download on first use are fetched at build
# time, so the container needs no outbound access except to the LLM API: the cl100k tokenizer, the
# BAAI/bge-small-en-v1.5 ONNX model for the hybrid baseline, and the tier_a QA parquet (answer options).
# Graph data lives in HydraDB, not in this image.
FROM python:3.11-slim AS app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TIKTOKEN_CACHE_DIR=/opt/trialgraph-cache/tiktoken \
    FASTEMBED_CACHE_PATH=/opt/trialgraph-cache/fastembed \
    HF_HUB_DISABLE_TELEMETRY=1

RUN pip install --no-cache-dir uv==0.9.*
WORKDIR /app

# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml README.md ./
COPY src/trialgraph/__init__.py src/trialgraph/__init__.py
RUN uv pip install --system --no-cache -e . && rm -rf /root/.cache

COPY src ./src
COPY web ./web
COPY data ./data
COPY reports ./reports
COPY scripts ./scripts
COPY Makefile docker-compose.yml docker-compose.ind.yml ./

# Fetch the downloaded-on-first-use files now (network at build time only).
RUN python - <<'PY'
from trialgraph.llm import count_tokens
from trialgraph.vector_rag import fastembed_embedder
from trialgraph.data_loader import load_qa
count_tokens("warm the tokenizer")
fastembed_embedder()
print("tier_a questions:", len(load_qa("tier_a")))
PY

RUN useradd --system --uid 10001 --home /app trialgraph && \
    chown -R trialgraph /app/data /app/reports /opt/trialgraph-cache
USER trialgraph

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import json,urllib.request,sys; h=json.load(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)); sys.exit(0 if h.get('status') == 'ok' else 1)"

# One worker: the read cache, the hybrid index and the RequestGuard spend counter are per process.
CMD ["uvicorn", "trialgraph.api:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
