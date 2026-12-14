"""W7: build_release packages a frozen corpus; fetch_data verifies and unpacks it."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


build = _load("build_release")
fetch_data = _load("fetch_data")


@pytest.fixture
def release(tmp_path: Path) -> Path:
    corpus = tmp_path / "src/indications/ckd/2026-12-14"
    corpus.mkdir(parents=True)
    for n in ("NCT00000001", "NCT00000002"):
        (corpus / f"{n}.json").write_text(json.dumps({"nct": n}))
    hist = tmp_path / "src/history"
    (hist / "NCT00000001").mkdir(parents=True)
    (hist / "NCT00000001/changes.json").write_text("[]")
    (hist / "NCT09999999").mkdir()  # not in the corpus: left out
    (hist / "NCT09999999/changes.json").write_text("[]")
    crit = tmp_path / "src/ckd_criteria_v3.json"
    crit.write_text(json.dumps({"version": "ckd-criteria-v3", "generated_at": "2026-12-14T11:59:07+00:00",
                                "clauses": [{}, {}, {}]}))
    ext = tmp_path / "src/extract_v2.json"
    ext.write_text(json.dumps({"version": 2, "entries": {"a": 1}}))
    out = tmp_path / "out"
    build.build_release("t1", indication="ckd", corpus_dir=corpus, history_dir=hist, criteria_file=crit,
                        extract_cache=ext, out_dir=out)
    return out


def test_release_contains_manifest_and_checksums(release: Path) -> None:
    tar = release / "trialgraph-data-t1.tar.gz"
    assert (release / "SHA256SUMS").read_text() == f"{build.sha256_file(tar)}  {tar.name}\n"
    import tarfile
    with tarfile.open(tar) as t:
        names = t.getnames()
        manifest = json.loads(t.extractfile("MANIFEST.json").read())
    assert {f["path"] for f in manifest["files"]} == set(names) - {"MANIFEST.json"}
    assert "data/ctgov/history/NCT00000001/changes.json" in names
    assert not any("NCT09999999" in n for n in names)
    assert manifest["counts"] == {"files": 5, "corpus_trials": 2, "history_trials": 1, "history_files": 1, "history_with_versions": 0,
                                  "criteria_clauses": 3, "extract_entries": 1}


def test_release_notes_have_attribution_and_dates(release: Path) -> None:
    notes = (release / "RELEASE_NOTES.md").read_text()
    assert "ClinicalTrials.gov" in notes and "National Library of Medicine" in notes
    assert "Corpus frozen from ClinicalTrials.gov: 2026-12-14" in notes
    assert "2026-12-14T11:59:07+00:00" in notes
    assert build.sha256_file(release / "trialgraph-data-t1.tar.gz") in notes


def test_build_is_deterministic(release: Path, tmp_path: Path) -> None:
    first = (release / "SHA256SUMS").read_text()
    src = tmp_path / "src"
    build.build_release("t1", indication="ckd", corpus_dir=src / "indications/ckd/2026-12-14",
                        history_dir=src / "history", criteria_file=src / "ckd_criteria_v3.json",
                        extract_cache=src / "extract_v2.json", out_dir=release)
    assert (release / "SHA256SUMS").read_text() == first


def test_manifest_has_no_build_time(release: Path) -> None:
    import tarfile
    with tarfile.open(release / "trialgraph-data-t1.tar.gz") as t:
        manifest = json.loads(t.extractfile("MANIFEST.json").read())
    assert "packaged_at" not in manifest["dates"]
    assert "- Packaged: " in (release / "RELEASE_NOTES.md").read_text()


def test_fetch_extracts_into_data(release: Path, tmp_path: Path) -> None:
    dest = tmp_path / "clone"
    written = fetch_data.fetch("t1", dest=dest, download=fetch_data.local_download(release))
    assert len(written) == 5
    assert json.loads((dest / "data/cache/indications/ckd/2026-12-14/NCT00000002.json").read_text()) == \
        {"nct": "NCT00000002"}
    assert (dest / "data/cache/criteria/extract_v2.json").exists()
    assert fetch_data.fetch("t1", dest=dest, download=fetch_data.local_download(release)) == []  # rerun: no-op


def test_checksum_mismatch_raises_and_writes_nothing(release: Path, tmp_path: Path) -> None:
    sums = release / "SHA256SUMS"
    sums.write_text("0" * 64 + sums.read_text()[64:])
    dest = tmp_path / "clone"
    with pytest.raises(fetch_data.ChecksumError):
        fetch_data.fetch("t1", dest=dest, download=fetch_data.local_download(release))
    assert not dest.exists()


def test_existing_different_file_is_not_overwritten(release: Path, tmp_path: Path) -> None:
    dest = tmp_path / "clone"
    f = dest / "data/cache/criteria/extract_v2.json"
    f.parent.mkdir(parents=True)
    f.write_text("local edit")
    with pytest.raises(fetch_data.ChecksumError, match="differ"):
        fetch_data.fetch("t1", dest=dest, download=fetch_data.local_download(release))
    assert f.read_text() == "local edit"
    assert not (dest / "data/cache/indications").exists()


def test_clock_change_keeps_tarball_checksum(release: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime as real

    class Later(real):
        @classmethod
        def now(cls, tz=None):
            return real(2031, 1, 1, tzinfo=tz)

    first_sums, first_notes = (release / "SHA256SUMS").read_text(), (release / "RELEASE_NOTES.md").read_text()
    monkeypatch.setattr(build, "datetime", Later)
    src, out = tmp_path / "src", tmp_path / "out2"
    build.build_release("t1", indication="ckd", corpus_dir=src / "indications/ckd/2026-12-14",
                        history_dir=src / "history", criteria_file=src / "ckd_criteria_v3.json",
                        extract_cache=src / "extract_v2.json", out_dir=out)
    assert (out / "SHA256SUMS").read_text() == first_sums
    notes = (out / "RELEASE_NOTES.md").read_text()
    assert "Packaged: 2031-01-01" in notes and notes != first_notes


def test_build_info_goes_into_manifest_and_notes(release: Path, tmp_path: Path) -> None:
    import tarfile
    src, out = tmp_path / "src", tmp_path / "out_b"
    build.build_release("t1", indication="ckd", corpus_dir=src / "indications/ckd/2026-12-14",
                        history_dir=src / "history", criteria_file=src / "ckd_criteria_v3.json",
                        extract_cache=src / "extract_v2.json", out_dir=out,
                        build={"selfgraph": "0.3.0 + 11a2417122", "verification": {"trials": 2}})
    with tarfile.open(out / "trialgraph-data-t1.tar.gz") as t:
        assert json.loads(t.extractfile("MANIFEST.json").read())["build"]["selfgraph"] == "0.3.0 + 11a2417122"
    assert "0.3.0 + 11a2417122" in (out / "RELEASE_NOTES.md").read_text()
