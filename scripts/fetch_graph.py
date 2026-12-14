"""Graph snapshot asset: measure, build, download, restore and verify (`make graph-snapshot`, `make fetch-graph`).

    python scripts/fetch_graph.py counts --namespace trialgraph_ckd            # node running; prints JSON
    python scripts/fetch_graph.py build --version V --data-dir D --counts C.json --out-dir O [--container N]
    python scripts/fetch_graph.py download --version V [--from-dir DIR] [--dest data/cache/graph]
    python scripts/fetch_graph.py restore --version V --data-dir D [--container N] [--replace]
    python scripts/fetch_graph.py verify --version V --namespace trialgraph_ckd  # node running

The node is the indication node unless INDICATION_HYDRADB_URI / INDICATION_HYDRADB_TOKEN point elsewhere.
Downloads come from the GitHub release data-<version>: trialgraph-graph-<version>.tar.gz and SHA256SUMS-graph.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from trialgraph import graph_snapshot as gs

REPO = "Vaibhaav-Tiwari/trial-graph"
CACHE = ROOT / "data/cache/graph"


def _names(version: str) -> tuple[str, str]:
    return f"{gs.ASSET_PREFIX}-{version}.tar.gz", gs.SUMS


async def _counts(namespace: str) -> dict[str, int]:
    from trialgraph.config import Settings
    from trialgraph.ingest import open_graph

    settings = dataclasses.replace(Settings.from_env().for_indication(), namespace=namespace)
    async with open_graph(settings) as graph:
        return await gs.graph_counts(graph, namespace)


def download(version: str, *, dest: Path, from_dir: Path | None) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in _names(version):
        if from_dir:
            shutil.copyfile(from_dir / name, dest / name)
        else:
            url = f"https://github.com/{REPO}/releases/download/data-{version}/{name}"
            with urllib.request.urlopen(url, timeout=600) as r, (dest / name).open("wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
    tar, sums = (dest / n for n in _names(version))
    gs.check_sums(tar, sums)
    return tar


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("counts")
    c.add_argument("--namespace", required=True)
    b = sub.add_parser("build")
    b.add_argument("--version", required=True)
    b.add_argument("--data-dir", type=Path, required=True)
    b.add_argument("--counts", type=Path, required=True, help="JSON from the counts command, measured before stopping")
    b.add_argument("--info", type=Path, help="JSON recorded in the manifest (namespace, image, selfgraph build)")
    b.add_argument("--out-dir", type=Path, required=True)
    b.add_argument("--container")
    d = sub.add_parser("download")
    d.add_argument("--version", required=True)
    d.add_argument("--from-dir", type=Path)
    d.add_argument("--dest", type=Path, default=CACHE)
    r = sub.add_parser("restore")
    r.add_argument("--version", required=True)
    r.add_argument("--data-dir", type=Path, required=True)
    r.add_argument("--container")
    r.add_argument("--replace", action="store_true", help="move an existing store aside and restore")
    r.add_argument("--cache", type=Path, default=CACHE)
    v = sub.add_parser("verify")
    v.add_argument("--version", required=True)
    v.add_argument("--namespace", required=True)
    v.add_argument("--cache", type=Path, default=CACHE)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "counts":
            print(json.dumps(asyncio.run(_counts(a.namespace))))
        elif a.cmd == "build":
            tar = gs.build_snapshot(a.version, data_dir=a.data_dir.expanduser(), out_dir=a.out_dir.expanduser(),
                                    counts=json.loads(a.counts.read_text()),
                                    info=json.loads(a.info.read_text()) if a.info else {}, container=a.container)
            print(f"wrote {tar} ({tar.stat().st_size} bytes) and {a.out_dir / gs.SUMS}")
        elif a.cmd == "download":
            tar = download(a.version, dest=a.dest, from_dir=a.from_dir)
            print(f"fetch-graph: {tar.name} verified against {gs.SUMS}")
        elif a.cmd == "restore":
            tar, sums = (a.cache / n for n in _names(a.version))
            m = gs.restore_snapshot(tar, sums, data_dir=a.data_dir.expanduser(), container=a.container,
                                    replace=a.replace)
            aside = f"; previous store moved to {m['moved_aside']}" if "moved_aside" in m else ""
            print(f"fetch-graph: restored {len(m['files'])} files into {a.data_dir / gs.STORE_DIR}{aside}")
        elif a.cmd == "verify":
            want = gs.read_manifest(a.cache / _names(a.version)[0])["counts"]
            got = asyncio.run(_counts(a.namespace))
            if any(got.get(k) != want.get(k) for k in want):
                print(f"fetch-graph: counts differ from the snapshot manifest: node {got}, manifest {want}",
                      file=sys.stderr)
                return 1
            print(f"fetch-graph: {a.namespace} matches the snapshot manifest: {got}")
    except (gs.SnapshotError, urllib.error.URLError, FileNotFoundError) as e:
        print(f"fetch-graph: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
