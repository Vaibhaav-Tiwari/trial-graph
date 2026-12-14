"""Apply patches/selfgraph-0.3.0-keyed-seek.patch to the installed selfgraph 0.3.0 (run by `make setup`).

The patch replaces HydraDBStore.match_nodes' `IN` label scan with keyed seeks; see the notice at the top of the
patch file. The script checks the installed hydradb.py before and after:

- stock 0.3.0 hash: apply the patch with `patch`, then require the patched hash;
- patched hash already: do nothing (setup can rerun);
- anything else: refuse and change nothing.

It then writes selfgraph/_trialgraph_build.json, which ingest.selfgraph_install() records in source metadata
as the build '0.3.0+seek-11a2417122'.

Usage: python scripts/patch_selfgraph.py [--check]   (--check only reports, exit 1 if not patched)
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATCH = ROOT / "patches/selfgraph-0.3.0-keyed-seek.patch"
TARGET = "stores/hydradb.py"
VERSION = "0.3.0"
BUILD = "0.3.0+seek-11a2417122"
STOCK_SHA = "f466c0c454531e2f2b19afbdfa3a78b744909ea040ceff98992350314cc12716"
PATCHED_SHA = "c4b8b99c140be10d06c4194b383b61440c29d9bede6192a72d2890b826ab6813"
MARKER = "_trialgraph_build.json"


class PatchError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package_dir() -> Path:
    spec = importlib.util.find_spec("selfgraph")
    if spec is None or not spec.origin:
        raise PatchError("selfgraph is not installed")
    return Path(spec.origin).parent


def apply(pkg: Path, *, version: str) -> str:
    """Patch pkg/stores/hydradb.py in place; return 'applied' or 'already patched'. Raise PatchError otherwise."""
    if version != VERSION:
        raise PatchError(f"selfgraph {version} is installed; the patch is for {VERSION} only")
    target = pkg / TARGET
    before = sha256(target)
    if before == PATCHED_SHA:
        status = "already patched"
    elif before != STOCK_SHA:
        raise PatchError(f"{target} has sha256 {before}, neither stock {VERSION} nor the patched build; not patching")
    else:
        if shutil.which("patch") is None:
            raise PatchError("the `patch` program is needed to apply the selfgraph patch")
        with tempfile.TemporaryDirectory() as tmp:
            # Patch a copy, check it, then replace the installed file, so a failure leaves the install unchanged.
            work = Path(tmp) / "selfgraph" / TARGET
            work.parent.mkdir(parents=True)
            shutil.copyfile(target, work)
            run = subprocess.run(["patch", "-p2", "-s", "-d", tmp, "-i", str(PATCH)], capture_output=True, text=True, check=False)
            if run.returncode != 0:
                raise PatchError(f"patch failed: {run.stdout}{run.stderr}")
            if sha256(work) != PATCHED_SHA:
                raise PatchError(f"patched file has sha256 {sha256(work)}, expected {PATCHED_SHA}; not installing it")
            shutil.copyfile(work, target)
        status = "applied"
    if sha256(target) != PATCHED_SHA:
        raise PatchError(f"{target} does not have the patched sha256 after patching")
    (pkg / MARKER).write_text(json.dumps({"build": BUILD, "patch": PATCH.name, "file": TARGET,
                                          "sha256_before": STOCK_SHA, "sha256_after": PATCHED_SHA}, indent=1) + "\n")
    return status


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="report whether the installed selfgraph is patched")
    a = ap.parse_args(argv)
    from importlib.metadata import version

    try:
        pkg = package_dir()
        if a.check:
            ok = sha256(pkg / TARGET) == PATCHED_SHA and (pkg / MARKER).exists()
            print(f"selfgraph {version('selfgraph')}: {'patched, ' + BUILD if ok else 'NOT patched'}")
            return 0 if ok else 1
        status = apply(pkg, version=version("selfgraph"))
    except PatchError as e:
        print(f"patch_selfgraph: {e}", file=sys.stderr)
        return 1
    print(f"patch_selfgraph: {status}; selfgraph build {BUILD} ({pkg / TARGET})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
