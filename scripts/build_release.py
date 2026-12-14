"""Package a frozen indication corpus as a release asset (plan W7.1).

The tarball holds every file under the repo-relative path where the code reads it by default, so
``scripts/fetch_data.py`` can unpack it into a fresh clone and ``make ingest-indication`` runs with no CT.gov
request and no extraction spend:

- ``data/cache/indications/<key>/<date>/``: the frozen records (``trialgraph.corpus``);
- ``data/ctgov/history/<NCT>/``: the version histories (``data_loader.history_dir``);
- ``data/cache/criteria/<criteria file>``: the normalized criteria (W2 output);
- ``data/cache/criteria/extract_v<N>.json``: the extraction cache (``criteria.extract``).

``MANIFEST.json`` inside the tarball lists every file with its SHA-256. Next to the tarball the script writes
``SHA256SUMS`` (tarball and manifest) and ``RELEASE_NOTES.md`` (CT.gov attribution, processing dates, counts).
The tarball is deterministic: sorted members, fixed mtime, owner and mode.

Usage:
  python scripts/build_release.py --version 2026-12-14.1 --indication ckd \\
      --corpus-dir ~/trialgraph-data/indications/ckd/2026-12-14 --history-dir ~/trialgraph-data/ctgov-history \\
      --criteria-file .../ckd_criteria_v3.json --extract-cache .../extract_v2.json --out-dir /tmp/release
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import tarfile
from datetime import UTC, datetime
from pathlib import Path

ASSET_PREFIX = "trialgraph-data"
CTGOV_ATTRIBUTION = (
    "Trial records and version histories come from ClinicalTrials.gov (https://clinicaltrials.gov), a service of "
    "the U.S. National Library of Medicine, retrieved through its v2 API. The records are unchanged copies of the "
    "API responses. The criteria files are derived from them by TrialGraph (clause splitting and LLM extraction) "
    "and are not part of ClinicalTrials.gov."
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith("."))


def collect(indication: str, *, corpus_dir: Path, history_dir: Path, criteria_file: Path,
            extract_cache: Path) -> list[tuple[str, Path, str]]:
    """(component, source path, repo-relative destination) for every file in the release."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", corpus_dir.name):
        raise ValueError(f"corpus dir must be the frozen date folder (YYYY-MM-DD), got {corpus_dir.name!r}")
    nct_ids = {p.stem for p in corpus_dir.glob("NCT*.json")}
    if not nct_ids:
        raise ValueError(f"no NCT*.json records in {corpus_dir}")
    items = [("corpus", p, f"data/cache/indications/{indication}/{corpus_dir.name}/{p.relative_to(corpus_dir)}")
             for p in _files(corpus_dir)]
    for folder in sorted(history_dir.iterdir()):
        if folder.is_dir() and folder.name in nct_ids:
            items += [("history", p, f"data/ctgov/history/{folder.name}/{p.relative_to(folder)}") for p in _files(folder)]
    items.append(("criteria", criteria_file, f"data/cache/criteria/{criteria_file.name}"))
    items.append(("extract_cache", extract_cache, f"data/cache/criteria/{extract_cache.name}"))
    return items


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode, info.uid, info.gid, info.uname, info.gname = len(data), 0, 0o644, 0, 0, "", ""
    tar.addfile(info, io.BytesIO(data))


def _dates(corpus_dir: Path, criteria_file: Path) -> dict[str, str]:
    criteria_meta = json.loads(criteria_file.read_text())
    return {"corpus_frozen": corpus_dir.name,
            "criteria_generated_at": str(criteria_meta.get("generated_at", "unknown")),
            "criteria_version": str(criteria_meta.get("version", criteria_file.stem)),
            "criteria_file": criteria_file.name}


def release_notes(version: str, indication: str, manifest: dict, tar_name: str, tar_sha: str,
                  packaged_at: str) -> str:
    """The notes sit outside the tarball, so the packaging time here does not change its checksum."""
    c, d = manifest["counts"], manifest["dates"]
    return "\n".join([
        f"# TrialGraph data {version}",
        "",
        f"The frozen `{indication}` indication corpus, so a fresh clone can rebuild `trialgraph_{indication}` with "
        "no CT.gov requests and no extraction spend: `make fetch-data DATA_VERSION=" + version + "`, then "
        f"`make up-ind && make ingest-indication IND={indication}` (trial records), then "
        f"`make ingest-criteria IND={indication} CRITERIA=data/cache/criteria/{manifest['dates']['criteria_file']}` "
        "(normalized criteria). No ingest reads the version histories yet. `make setup` patches SelfGraph to the "
        "build listed below. To restore the verified graph instead of rebuilding it, use `make fetch-graph` "
        "with the graph snapshot asset of the same release.",
        "",
        "## Source and attribution",
        "",
        CTGOV_ATTRIBUTION,
        "",
        "## Processing dates",
        "",
        f"- Corpus frozen from ClinicalTrials.gov: {d['corpus_frozen']}",
        f"- Criteria file `{d['criteria_version']}` generated: {d['criteria_generated_at']}",
        f"- Packaged: {packaged_at}",
        "",
        "## Contents",
        "",
        f"- {c['corpus_trials']} trial records (`data/cache/indications/{indication}/{d['corpus_frozen']}/`)",
        (f"- version-history folders for {c['history_trials']} of those trials ({c['history_files']} files, "
         f"`data/ctgov/history/`); {c['history_with_versions']} hold protocol versions (`v<N>.json`), the "
         "others only the change list (`changes.json`)"),
        f"- criteria file: {c['criteria_clauses']} clauses (`data/cache/criteria/`)",
        f"- extraction cache: {c['extract_entries']} entries (`data/cache/criteria/`)",
        f"- {c['files']} files in total; `MANIFEST.json` in the tarball lists each with its SHA-256",
        "",
        *_build_section(manifest.get("build")),
        ("The benchmark data for `make eval-replay` (tier_a records, QA set, LLM replay cache) is in the repository "
        "itself and is not part of this asset."),
        "",
        "## Checksums",
        "",
        "```",
        f"{tar_sha}  {tar_name}",
        "```",
        "",
    ])


def _build_section(build: dict | None) -> list[str]:
    """Release-notes lines for the optional build record (the graph build these inputs were verified with)."""
    if not build:
        return []
    lines = ["## Graph build these inputs were verified with", ""]
    lines += [f"- {k}: {json.dumps(v) if isinstance(v, (dict, list)) else v}" for k, v in build.items()]
    return lines + [""]


def build_release(version: str, *, indication: str, corpus_dir: Path, history_dir: Path, criteria_file: Path,
                  extract_cache: Path, out_dir: Path, build: dict | None = None) -> Path:
    """Write the tarball, SHA256SUMS and RELEASE_NOTES.md into ``out_dir``; return the tarball path."""
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]*", version):
        raise ValueError(f"bad version {version!r}")
    items = collect(indication, corpus_dir=corpus_dir, history_dir=history_dir, criteria_file=criteria_file,
                    extract_cache=extract_cache)
    files = [{"path": dest, "component": comp, "sha256": sha256_file(src), "bytes": src.stat().st_size}
             for comp, src, dest in items]
    crit = json.loads(criteria_file.read_text())
    ext = json.loads(extract_cache.read_text())
    counts = {"files": len(files),
              "corpus_trials": sum(1 for f in files if f["component"] == "corpus" and Path(f["path"]).name.startswith("NCT")),
              "history_trials": len({f["path"].split("/")[3] for f in files if f["component"] == "history"}),
              "history_files": sum(1 for f in files if f["component"] == "history"),
              "history_with_versions": len({f["path"].split("/")[3] for f in files if f["component"] == "history"
                                            and re.fullmatch(r"v\d+\.json", Path(f["path"]).name)}),
              "criteria_clauses": len(crit.get("clauses", [])),
              "extract_entries": len(ext.get("entries", {}))}
    manifest = {"version": version, "indication": indication, "counts": counts,
                "dates": _dates(corpus_dir, criteria_file), "files": files}
    if build:
        manifest["build"] = build
    out_dir.mkdir(parents=True, exist_ok=True)
    tar_name = f"{ASSET_PREFIX}-{version}.tar.gz"
    tar_path = out_dir / tar_name
    with tar_path.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as gz, \
            tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
        _add_bytes(tar, "MANIFEST.json", json.dumps(manifest, indent=1, sort_keys=True).encode())
        for _comp, src, dest in items:
            _add_bytes(tar, dest, src.read_bytes())
    tar_sha = sha256_file(tar_path)
    (out_dir / "SHA256SUMS").write_text(f"{tar_sha}  {tar_name}\n")
    (out_dir / "RELEASE_NOTES.md").write_text(release_notes(version, indication, manifest, tar_name, tar_sha,
                                                                    datetime.now(UTC).replace(microsecond=0).isoformat()))
    return tar_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", required=True)
    ap.add_argument("--indication", required=True)
    for flag in ("--corpus-dir", "--history-dir", "--criteria-file", "--extract-cache", "--out-dir"):
        ap.add_argument(flag, type=Path, required=True)
    ap.add_argument("--build-info", type=Path, help="JSON recorded as the manifest's 'build' (graph build, verification)")
    a = ap.parse_args(argv)
    tar = build_release(a.version, indication=a.indication, corpus_dir=a.corpus_dir.expanduser(),
                        history_dir=a.history_dir.expanduser(), criteria_file=a.criteria_file.expanduser(),
                        extract_cache=a.extract_cache.expanduser(), out_dir=a.out_dir.expanduser(),
                        build=json.loads(a.build_info.read_text()) if a.build_info else None)
    print(f"wrote {tar} ({tar.stat().st_size} bytes), {a.out_dir / 'SHA256SUMS'}, {a.out_dir / 'RELEASE_NOTES.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
