"""The keyed-seek patch to selfgraph 0.3.0: hash-checked application, and the seek behaviour it installs."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("patch_selfgraph", ROOT / "scripts/patch_selfgraph.py")
ps = importlib.util.module_from_spec(spec)
sys.modules["patch_selfgraph"] = ps
spec.loader.exec_module(ps)


def _installed_target() -> Path:
    return ps.package_dir() / ps.TARGET


def _fake_pkg(tmp_path: Path, content: bytes) -> Path:
    pkg = tmp_path / "selfgraph"
    (pkg / "stores").mkdir(parents=True)
    (pkg / ps.TARGET).write_bytes(content)
    return pkg


def _stock_bytes() -> bytes:
    """The stock 0.3.0 file, rebuilt by reversing the patch on the installed (patched) copy."""
    import shutil
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "selfgraph" / ps.TARGET
        work.parent.mkdir(parents=True)
        shutil.copyfile(_installed_target(), work)
        subprocess.run(["patch", "-R", "-p2", "-s", "-d", tmp, "-i", str(ps.PATCH)], check=True)
        return work.read_bytes()


def test_installed_selfgraph_is_the_patched_build():
    assert ps.sha256(_installed_target()) == ps.PATCHED_SHA, "run make setup (it applies the selfgraph patch)"
    from trialgraph.ingest import selfgraph_install

    assert ps.BUILD in selfgraph_install()


def test_patch_applies_to_stock_and_is_idempotent(tmp_path):
    stock = _stock_bytes()
    assert ps.hashlib.sha256(stock).hexdigest() == ps.STOCK_SHA
    pkg = _fake_pkg(tmp_path, stock)
    assert ps.apply(pkg, version="0.3.0") == "applied"
    assert ps.sha256(pkg / ps.TARGET) == ps.PATCHED_SHA
    assert ps.apply(pkg, version="0.3.0") == "already patched"
    assert (pkg / ps.MARKER).exists()


def test_unknown_file_or_version_is_refused_and_left_unchanged(tmp_path):
    pkg = _fake_pkg(tmp_path, b"# some other selfgraph\n")
    with pytest.raises(ps.PatchError, match="neither stock"):
        ps.apply(pkg, version="0.3.0")
    assert (pkg / ps.TARGET).read_bytes() == b"# some other selfgraph\n"
    assert not (pkg / ps.MARKER).exists()
    with pytest.raises(ps.PatchError, match="for 0.3.0 only"):
        ps.apply(_fake_pkg(tmp_path / "b", _stock_bytes()), version="0.3.1")


def test_seek_probe_single_key_any_of_uses_keyed_seeks_not_an_in_scan():
    from selfgraph.stores.hydradb import HydraDBStore

    store = HydraDBStore("bolt://127.0.0.1:1")  # never connects: _run is replaced below
    queries: list[str] = []

    async def fake_run(query, params=None, *, reads=None):
        queries.append(query)
        return SimpleNamespace(rows=[])

    store._run = fake_run
    asyncio.run(store.match_nodes("ns", "Evidence", any_of={"target_id": ["a", "b", "a"]}))
    assert len(queries) == 2  # one seek per distinct value
    assert all(" IN " not in q for q in queries)


def _stale_marker(monkeypatch, tmp_path):
    """A stock hydradb.py beside a leftover marker, as after `uv pip install --reinstall selfgraph`."""
    import json
    from importlib import metadata

    pkg = tmp_path / "selfgraph"
    (pkg / "stores").mkdir(parents=True)
    (pkg / ps.TARGET).write_bytes(_stock_bytes())
    (pkg / ps.MARKER).write_text(json.dumps({"build": ps.BUILD, "file": ps.TARGET, "sha256_after": ps.PATCHED_SHA}))
    real = metadata.distribution("selfgraph")

    class Dist:
        version = real.version

        def read_text(self, name):
            return real.read_text(name)

        def locate_file(self, path):
            return tmp_path / path

    monkeypatch.setattr(metadata, "distribution", lambda name: Dist())


def test_stale_marker_is_not_reported_as_the_patched_build(monkeypatch, tmp_path):
    from trialgraph.ingest import selfgraph_install, selfgraph_patch_state

    _stale_marker(monkeypatch, tmp_path)
    build, note = selfgraph_patch_state()
    assert build is None and "stale patch marker" in note
    assert ps.BUILD not in selfgraph_install()


def test_indication_writes_refuse_stock_selfgraph_unless_overridden(monkeypatch, tmp_path):
    from trialgraph.ingest import require_seek_patched_selfgraph

    require_seek_patched_selfgraph()  # the installed build is patched
    _stale_marker(monkeypatch, tmp_path)
    with pytest.raises(RuntimeError, match="patched SelfGraph build"):
        require_seek_patched_selfgraph()
    monkeypatch.setenv("TRIALGRAPH_ALLOW_STOCK_SELFGRAPH", "1")
    require_seek_patched_selfgraph()
