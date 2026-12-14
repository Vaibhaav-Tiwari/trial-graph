"""Download a data release and unpack it into this clone (plan W7.2).

It downloads ``trialgraph-data-<version>.tar.gz`` and ``SHA256SUMS`` from the GitHub release ``data-<version>``,
checks the tarball against ``SHA256SUMS``, then checks every member against ``MANIFEST.json``. Nothing is written
under ``dest`` until all checks pass. A file that already exists with different content is an error, not an
overwrite; an identical one is left as is.

Usage: python scripts/fetch_data.py --version 2026-12-14.1 [--dest .] [--from-dir DIR]
``--from-dir`` reads the two files from a local directory instead of downloading them.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
REPO = "Vaibhaav-Tiwari/trial-graph"
ASSET_PREFIX = "trialgraph-data"

Download = Callable[[str, Path], None]


class ChecksumError(RuntimeError):
    pass


def github_download(version: str) -> Download:
    base = f"https://github.com/{REPO}/releases/download/data-{version}/"

    def get(name: str, to: Path) -> None:
        with urllib.request.urlopen(base + name, timeout=120) as r, to.open("wb") as f:
            shutil.copyfileobj(r, f)
    return get


def local_download(folder: Path) -> Download:
    def get(name: str, to: Path) -> None:
        shutil.copyfile(folder / name, to)
    return get


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe(name: str) -> str:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] != "data":
        raise ChecksumError(f"refusing member path {name!r}")
    return str(p)


def fetch(version: str, *, dest: Path, download: Download) -> list[Path]:
    """Verify and unpack the release into ``dest``; return the files written (new ones only)."""
    tar_name = f"{ASSET_PREFIX}-{version}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        download("SHA256SUMS", t / "SHA256SUMS")
        download(tar_name, t / tar_name)
        sums = dict(reversed(line.split(None, 1)) for line in (t / "SHA256SUMS").read_text().splitlines() if line)
        blob = (t / tar_name).read_bytes()
        if sums.get(tar_name) != _sha(blob):
            raise ChecksumError(f"{tar_name}: SHA-256 does not match SHA256SUMS")
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            members = {m.name: m for m in tar.getmembers()}
            if "MANIFEST.json" not in members:
                raise ChecksumError("MANIFEST.json missing from the tarball")
            manifest = json.loads(tar.extractfile(members["MANIFEST.json"]).read())
            listed = {f["path"] for f in manifest["files"]}
            extra = set(members) - listed - {"MANIFEST.json"}
            if extra:
                raise ChecksumError(f"tarball has files the manifest does not list: {sorted(extra)[:5]}")
            payload: dict[str, bytes] = {}
            for f in manifest["files"]:
                name = _safe(f["path"])
                m = members.get(name)
                if m is None or not m.isfile():
                    raise ChecksumError(f"{name}: listed in the manifest but missing from the tarball")
                data = tar.extractfile(m).read()
                if _sha(data) != f["sha256"]:
                    raise ChecksumError(f"{name}: SHA-256 does not match the manifest")
                payload[name] = data
    conflicts = [n for n, data in payload.items() if (dest / n).exists() and (dest / n).read_bytes() != data]
    if conflicts:
        raise ChecksumError(f"{len(conflicts)} existing files differ from the release, e.g. {conflicts[0]}; "
                            "move them aside to fetch")
    written = []
    for name, data in sorted(payload.items()):
        out = dest / name
        if out.exists():
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        written.append(out)
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", required=True)
    ap.add_argument("--dest", type=Path, default=ROOT)
    ap.add_argument("--from-dir", type=Path, help="read the release files from this directory")
    a = ap.parse_args(argv)
    if not a.version:
        print("set DATA_VERSION, e.g. make fetch-data DATA_VERSION=2026-12-14.1", file=sys.stderr)
        return 2
    dl = local_download(a.from_dir) if a.from_dir else github_download(a.version)
    try:
        written = fetch(a.version, dest=a.dest, download=dl)
    except urllib.error.HTTPError as e:
        print(f"fetch-data: {e.url} returned HTTP {e.code}; is data-{a.version} a published release of {REPO}? "
              "Nothing written", file=sys.stderr)
        return 1
    except ChecksumError as e:
        print(f"fetch-data: {e}; nothing written", file=sys.stderr)
        return 1
    print(f"fetch-data: release data-{a.version} verified; {len(written)} files written under {a.dest / 'data'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
