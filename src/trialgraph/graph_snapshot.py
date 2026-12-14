"""Snapshot a HydraDB node's data directory as a release asset, and restore it (`make graph-snapshot`, `make fetch-graph`).

A snapshot is the node's object store (``<data dir>/s3``, the RustFS volume) taken while the node is stopped. The
``auth-token`` file is a secret and is never included; ``make up-ind`` writes one when it is missing.

- ``build_snapshot`` writes ``trialgraph-graph-<version>.tar.gz`` (deterministic: sorted members, mtime 0),
  ``SHA256SUMS-graph`` and a ``MANIFEST.json`` inside the tarball with every file's SHA-256 and the graph counts
  (trials, entities, sources) measured on the node before it was stopped.
- ``restore_snapshot`` checks the tarball against SHA256SUMS-graph, refuses while the node's container runs, and
  refuses to touch an existing store unless ``replace`` is set (the old store is moved aside, not deleted). It
  unpacks into a temporary directory next to the target, checks every file against the manifest, then renames it
  into place, so a failure leaves the data directory as it was.
- ``graph_counts`` counts trials, entities and sources in a namespace; ``fetch-graph`` compares them with the
  manifest after the node starts.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

ASSET_PREFIX = "trialgraph-graph"
SUMS = "SHA256SUMS-graph"  # the data asset in the same release has SHA256SUMS
STORE_DIR = "s3"


class SnapshotError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def container_running(name: str) -> bool:
    out = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True,
                         check=False)
    return out.returncode == 0 and out.stdout.strip() == "true"


def _add(tar: tarfile.TarFile, name: str, size: int, fileobj) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode, info.uid, info.gid, info.uname, info.gname = size, 0, 0o644, 0, 0, "", ""
    tar.addfile(info, fileobj)


def build_snapshot(version: str, *, data_dir: Path, out_dir: Path, counts: dict[str, int], info: dict[str, Any],
                   container: str | None = None) -> Path:
    """Write the snapshot tarball and SHA256SUMS-graph into out_dir; refuse while ``container`` runs."""
    if container and container_running(container):
        raise SnapshotError(f"{container} is running; stop the node (make down-ind) so the store is consistent")
    store = data_dir / STORE_DIR
    files = sorted(p for p in store.rglob("*") if p.is_file())
    if not files:
        raise SnapshotError(f"no files under {store}")
    listing = [{"path": f"{STORE_DIR}/{p.relative_to(store).as_posix()}", "sha256": sha256_file(p),
                "bytes": p.stat().st_size} for p in files]
    manifest = {"version": version, "counts": counts, "info": info, "files": listing}
    out_dir.mkdir(parents=True, exist_ok=True)
    tar_path = out_dir / f"{ASSET_PREFIX}-{version}.tar.gz"
    with tar_path.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as gz, \
            tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
        blob = json.dumps(manifest, indent=1, sort_keys=True).encode()
        _add(tar, "MANIFEST.json", len(blob), io.BytesIO(blob))
        for p, entry in zip(files, listing, strict=True):
            with p.open("rb") as f:
                _add(tar, entry["path"], entry["bytes"], f)
    (out_dir / SUMS).write_text(f"{sha256_file(tar_path)}  {tar_path.name}\n")
    return tar_path


def read_manifest(tar_path: Path) -> dict[str, Any]:
    with tarfile.open(tar_path, "r:gz") as tar:
        return json.loads(tar.extractfile("MANIFEST.json").read())


def check_sums(tar_path: Path, sums_path: Path) -> None:
    sums = dict(reversed(line.split(None, 1)) for line in sums_path.read_text().splitlines() if line.strip())
    if sums.get(tar_path.name) != sha256_file(tar_path):
        raise SnapshotError(f"{tar_path.name}: SHA-256 does not match {sums_path.name}")


def _safe(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] != STORE_DIR:
        raise SnapshotError(f"refusing member path {name!r}")
    return p


def restore_snapshot(tar_path: Path, sums_path: Path, *, data_dir: Path, container: str | None,
                     replace: bool = False) -> dict[str, Any]:
    """Unpack the snapshot's store into data_dir/s3; return the manifest. Nothing changes unless every check passes."""
    check_sums(tar_path, sums_path)
    if container and container_running(container):
        raise SnapshotError(f"{container} is running; stop the node first (make down-ind)")
    target = data_dir / STORE_DIR
    if target.exists() and any(target.iterdir()) and not replace:
        raise SnapshotError(f"{target} already holds a store; pass replace to move it aside and restore")
    data_dir.mkdir(parents=True, exist_ok=True)
    manifest = read_manifest(tar_path)
    want = {f["path"]: f for f in manifest["files"]}
    with tempfile.TemporaryDirectory(dir=data_dir, prefix=".restore-") as tmp:
        seen = set()
        with tarfile.open(tar_path, "r:gz") as tar:
            for m in tar:
                if m.name == "MANIFEST.json":
                    continue
                rel = _safe(m.name)
                entry = want.get(m.name)
                if entry is None or not m.isfile():
                    raise SnapshotError(f"{m.name}: not a file the manifest lists")
                out = Path(tmp) / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(m) as src, out.open("wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                if sha256_file(out) != entry["sha256"]:
                    raise SnapshotError(f"{m.name}: SHA-256 does not match the manifest")
                seen.add(m.name)
        if seen != set(want):
            raise SnapshotError(f"{len(set(want) - seen)} manifest files are missing from the tarball")
        if target.exists():
            aside = data_dir / f"{STORE_DIR}.before-restore-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
            target.rename(aside)
            manifest["moved_aside"] = str(aside)
        (Path(tmp) / STORE_DIR).rename(target)
    return manifest


async def graph_counts(graph, namespace: str) -> dict[str, int]:
    """Trials, entities and sources in a namespace, by direct counts (readiness() returns no counts on big stores)."""
    async def count(query: str) -> int:
        return int((await graph.run_cypher(query, {"ns": namespace})).rows[0]["c"])

    return {"trials": await count("MATCH (n:Trial) WHERE n.ns = $ns RETURN count(*) AS c"),
            "entities": await count("MATCH (n:Entity) WHERE n.ns = $ns RETURN count(*) AS c"),
            "sources": await count("MATCH (n:Source) WHERE n.ns = $ns RETURN count(*) AS c")}
