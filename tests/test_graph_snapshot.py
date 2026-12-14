"""graph_snapshot: deterministic build, checked restore that changes nothing on failure."""

from __future__ import annotations

from pathlib import Path

import pytest

from trialgraph import graph_snapshot as gs

COUNTS = {"trials": 2, "entities": 5, "sources": 2}


def _node(tmp_path: Path, name: str = "node") -> Path:
    d = tmp_path / name
    (d / "s3/hydradb/part").mkdir(parents=True)
    (d / "s3/hydradb/part/a.bin").write_bytes(b"\x00\x01" * 1000)
    (d / "s3/hydradb/b.json").write_text('{"x": 1}')
    (d / "auth-token").write_text("secret\n")
    return d


def test_build_is_deterministic_and_leaves_out_the_token(tmp_path):
    node = _node(tmp_path)
    t1 = gs.build_snapshot("t", data_dir=node, out_dir=tmp_path / "o1", counts=COUNTS, info={})
    t2 = gs.build_snapshot("t", data_dir=node, out_dir=tmp_path / "o2", counts=COUNTS, info={})
    assert gs.sha256_file(t1) == gs.sha256_file(t2)
    m = gs.read_manifest(t1)
    assert m["counts"] == COUNTS
    assert {f["path"] for f in m["files"]} == {"s3/hydradb/part/a.bin", "s3/hydradb/b.json"}


def test_restore_into_empty_dir_and_refuse_existing_store(tmp_path):
    node = _node(tmp_path)
    tar = gs.build_snapshot("t", data_dir=node, out_dir=tmp_path / "o", counts=COUNTS, info={})
    sums = tmp_path / "o" / gs.SUMS
    fresh = tmp_path / "fresh"
    gs.restore_snapshot(tar, sums, data_dir=fresh, container=None)
    assert (fresh / "s3/hydradb/part/a.bin").read_bytes() == (node / "s3/hydradb/part/a.bin").read_bytes()
    with pytest.raises(gs.SnapshotError, match="already holds a store"):
        gs.restore_snapshot(tar, sums, data_dir=fresh, container=None)
    m = gs.restore_snapshot(tar, sums, data_dir=fresh, container=None, replace=True)
    assert Path(m["moved_aside"]).exists()  # moved aside, not deleted


def test_tampered_tarball_changes_nothing(tmp_path):
    node = _node(tmp_path)
    tar = gs.build_snapshot("t", data_dir=node, out_dir=tmp_path / "o", counts=COUNTS, info={})
    data = bytearray(tar.read_bytes())
    data[len(data) // 2] ^= 0xFF
    tar.write_bytes(bytes(data))
    target = tmp_path / "target"
    with pytest.raises(gs.SnapshotError, match="does not match"):
        gs.restore_snapshot(tar, tmp_path / "o" / gs.SUMS, data_dir=target, container=None)
    assert not target.exists()


def test_build_and_restore_refuse_while_the_container_runs(tmp_path, monkeypatch):
    node = _node(tmp_path)
    tar = gs.build_snapshot("t", data_dir=node, out_dir=tmp_path / "o", counts=COUNTS, info={})
    monkeypatch.setattr(gs, "container_running", lambda name: True)
    with pytest.raises(gs.SnapshotError, match="running"):
        gs.build_snapshot("t", data_dir=node, out_dir=tmp_path / "o2", counts=COUNTS, info={}, container="x")
    with pytest.raises(gs.SnapshotError, match="running"):
        gs.restore_snapshot(tar, tmp_path / "o" / gs.SUMS, data_dir=tmp_path / "t2", container="x")
