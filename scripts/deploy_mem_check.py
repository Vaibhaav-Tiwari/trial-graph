"""Memory budget for the deploy stack on a shared Docker VM (DEPLOY.md, "Low-memory test").

    python scripts/deploy_mem_check.py preflight       # before `up`: do this stack's caps fit in the VM's free memory?
    python scripts/deploy_mem_check.py watch [secs]    # during the test: poll; fail on a cap breach or an OOM kill

Every service in docker-compose.deploy.yml has a mem_limit set from the environment, so the stack can never use
more than the sum of its caps. `preflight` refuses to start unless that sum, plus a margin, fits in what the VM has
free after the containers already running (the live HydraDB nodes). `watch` reads `docker stats` for this project's
containers and stops with a non-zero exit as soon as one passes 95% of its cap, the VM's free memory drops under the
margin, or a container was OOM-killed. It prints the peak per container at the end, as evidence.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time

UNITS = {"b": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "kib": 1024, "mib": 1024**2, "gib": 1024**3,
         "kb": 1000, "mb": 1000**2, "gb": 1000**3}
# The stack's services and the env var that caps each one, with docker-compose.deploy.yml's defaults.
CAPS = {"bench-hydradb": ("BENCH_HYDRADB_MEM_LIMIT", "3g"), "ind-hydradb": ("IND_HYDRADB_MEM_LIMIT", "4g"),
        "app": ("APP_MEM_LIMIT", "1500m"), "bench-s3": ("S3_MEM_LIMIT", "1g"), "ind-s3": ("S3_MEM_LIMIT", "1g")}
MARGIN = os.environ.get("MEM_MARGIN", "512m")


def to_bytes(text: str) -> int:
    m = re.fullmatch(r"\s*([\d.]+)\s*([a-zA-Z]*)\s*", text)
    if not m:
        raise ValueError(f"not a memory size: {text!r}")
    return int(float(m.group(1)) * UNITS[(m.group(2) or "b").lower()])


def gib(n: int) -> str:
    return f"{n / 1024**3:.2f} GiB"


def planned_caps(env: dict[str, str] | None = None) -> dict[str, int]:
    env = os.environ if env is None else env
    return {svc: to_bytes(env.get(var) or default) for svc, (var, default) in CAPS.items()}


def preflight_ok(vm_total: int, used_by_others: int, caps: dict[str, int], margin: int) -> tuple[bool, str]:
    free = vm_total - used_by_others
    need = sum(caps.values()) + margin
    detail = (f"VM {gib(vm_total)}, used by running containers {gib(used_by_others)}, free {gib(free)}; "
              f"this stack's caps {gib(sum(caps.values()))} + margin {gib(margin)} = {gib(need)}")
    return need <= free, detail


def parse_stats(lines: list[str]) -> dict[str, tuple[int, int]]:
    """`docker stats --format '{{json .}}'` lines -> {name: (used, limit)}."""
    out = {}
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        used, limit = (part.strip() for part in row["MemUsage"].split("/"))
        out[row["Name"]] = (to_bytes(used), to_bytes(limit))
    return out


def breaches(stats: dict[str, tuple[int, int]], project: str, threshold: float = 0.95) -> list[str]:
    return [f"{name}: {gib(used)} of {gib(limit)}" for name, (used, limit) in stats.items()
            if name.startswith(project) and limit and used >= threshold * limit]


def _docker(*args: str) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout


def _stats() -> dict[str, tuple[int, int]]:
    return parse_stats(_docker("stats", "--no-stream", "--format", "{{json .}}").splitlines())


def _oom_killed(project: str) -> list[str]:
    ids = _docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={project}").split()
    if not ids:
        return []
    states = json.loads(_docker("inspect", *ids))
    return [s["Name"].lstrip("/") for s in states if s["State"].get("OOMKilled")]


def main(argv: list[str]) -> int:
    project = os.environ.get("DEPLOY_PROJECT", "trialgraph-deploy")
    margin = to_bytes(MARGIN)
    total = int(_docker("info", "--format", "{{.MemTotal}}").strip())
    if argv[:1] == ["preflight"]:
        others = sum(used for name, (used, _) in _stats().items() if not name.startswith(project))
        ok, detail = preflight_ok(total, others, planned_caps(), margin)
        print(("OK: " if ok else "REFUSE: ") + detail)
        return 0 if ok else 1
    if argv[:1] == ["watch"]:
        until = time.time() + (float(argv[1]) if len(argv) > 1 else 1800)
        peak: dict[str, int] = {}
        while time.time() < until:
            stats = _stats()
            for name, (used, _) in stats.items():
                if name.startswith(project):
                    peak[name] = max(peak.get(name, 0), used)
            free = total - sum(used for used, _ in stats.values())
            problems = breaches(stats, project) + [f"OOM-killed: {n}" for n in _oom_killed(project)]
            if free < margin:
                problems.append(f"VM free memory {gib(free)} is under the margin {gib(margin)}")
            if problems:
                print("STOP: " + "; ".join(problems))
                return 1
            time.sleep(5)
        print("OK: peaks " + ", ".join(f"{n} {gib(b)}" for n, b in sorted(peak.items())))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
