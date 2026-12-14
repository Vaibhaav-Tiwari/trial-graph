"""The low-memory deployment test: a deterministic CKD sample, and the memory-budget arithmetic of
scripts/deploy_mem_check.py (the docker calls themselves are not run here)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("deploy_mem_check", ROOT / "scripts" / "deploy_mem_check.py")
mem = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mem)


def test_sample_is_the_first_n_trials_by_nct_id():
    from trialgraph.ingest import sample_corpus

    corpus = {f"NCT0000000{i}": {"i": i} for i in (5, 1, 9, 3, 7)}
    assert list(sample_corpus(corpus, 3)) == ["NCT00000001", "NCT00000003", "NCT00000005"]
    assert sample_corpus(corpus, 0) is corpus and len(sample_corpus(corpus, 99)) == 5


def test_low_memory_caps_and_preflight():
    caps = mem.planned_caps({"BENCH_HYDRADB_MEM_LIMIT": "1200m", "IND_HYDRADB_MEM_LIMIT": "1200m",
                             "APP_MEM_LIMIT": "800m", "S3_MEM_LIMIT": "256m"})
    assert sum(caps.values()) == (1200 + 1200 + 800 + 256 + 256) * 1024**2
    margin = mem.to_bytes("512m")
    ok, detail = mem.preflight_ok(mem.to_bytes("11.67GiB"), mem.to_bytes("8.31GiB"), caps, margin)
    assert not ok and "REFUSE" not in detail  # ~3.4 GiB free: 3.6 GiB of caps + margin does not fit
    ok, _ = mem.preflight_ok(mem.to_bytes("12GiB"), mem.to_bytes("6GiB"), caps, margin)
    assert ok
    assert mem.planned_caps({})["ind-hydradb"] == 4 * 1024**3  # the compose defaults when nothing is set


def test_watch_flags_a_container_near_its_cap():
    lines = [json.dumps({"Name": "tg-deploy-lowmem-ind-hydradb-1", "MemUsage": "1.16GiB / 1.172GiB"}),
             json.dumps({"Name": "tg-deploy-lowmem-app-1", "MemUsage": "300MiB / 800MiB"}),
             json.dumps({"Name": "trialgraph-hydradb", "MemUsage": "4.9GiB / 11.67GiB"})]
    stats = mem.parse_stats(lines)
    assert mem.breaches(stats, "tg-deploy-lowmem") == ["tg-deploy-lowmem-ind-hydradb-1: 1.16 GiB of 1.17 GiB"]


def test_every_service_is_capped_from_the_environment():
    compose = (ROOT / "docker-compose.deploy.yml").read_text()
    for var, _default in mem.CAPS.values():
        assert f"mem_limit: ${{{var}:-" in compose, var
    assert 'CKD_SAMPLE: ${CKD_SAMPLE:-}' in compose and "--sample-file /tmp/sample_ncts.txt" in compose
    assert "--ncts /tmp/sample_ncts.txt" in compose
