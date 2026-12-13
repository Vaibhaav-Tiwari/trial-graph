"""Deterministic loaders for the Parexel QA pairs and the ClinicalTrials.gov records they ask about.

The QA parquet files are read directly at a pinned revision. ``datasets.load_dataset`` fails on
tier_b because its ``sql_response`` rows carry a ``year`` field the dataset card does not declare
(see docs/dataset_audit.md).

The dataset ships no NCT ID list for each tier. The IDs are recovered from the ``nct_id`` values
in ``sql_response`` and from NCT IDs written into ``sql_query``; for tier_a this yields exactly
the 13 protocols ``corpus_size`` names.
"""

from __future__ import annotations

import html
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from trialgraph.config import CTGOV_API, QA_DATASET, QA_REVISION, Settings

NCT_RE = re.compile(r"NCT\d{8}")
SPLITS = ("tier_a", "tier_b", "tier_c", "tier_d")


@dataclass(frozen=True)
class QAItem:
    id: str
    question: str
    answer: str
    question_type: str
    qa_template: str
    corpus_size: int
    possible_answers: list[str] | None
    sql_query: str
    sql_response: list[dict[str, Any]]
    evidence_size: int


def _parquet_path(split: str, settings: Settings) -> Path:
    from huggingface_hub import hf_hub_download

    if split not in SPLITS:
        raise ValueError(f"unknown split {split!r}; expected one of {SPLITS}")
    return Path(
        hf_hub_download(
            QA_DATASET,
            f"data/{split}.parquet",
            repo_type="dataset",
            revision=QA_REVISION,
            token=settings.hf_token,
            cache_dir=settings.cache_dir / "hf",
        )
    )


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if v is not None}


def load_qa(split: str, settings: Settings | None = None) -> list[QAItem]:
    """Load one split's QA pairs in file order."""
    import pandas as pd

    settings = settings or Settings.from_env()
    df = pd.read_parquet(_parquet_path(split, settings))
    items = []
    for rec in df.to_dict("records"):
        answers = rec["possible_answers"]
        items.append(
            QAItem(
                id=rec["id"],
                question=rec["question"],
                answer=rec["answer"],
                question_type=rec["question_type"],
                qa_template=rec["qa_template"],
                corpus_size=int(rec["corpus_size"]),
                possible_answers=None if answers is None else [str(a) for a in answers],
                sql_query=rec["sql_query"],
                sql_response=[_clean_row(dict(r)) for r in (rec["sql_response"] if rec["sql_response"] is not None else [])],
                evidence_size=int(rec["evidence_size"]),
            )
        )
    return items


def recover_nct_ids(items: list[QAItem]) -> list[str]:
    """Return the sorted NCT IDs a split's questions reference through their SQL evidence."""
    found: set[str] = set()
    for item in items:
        found.update(NCT_RE.findall(item.sql_query))
        for row in item.sql_response:
            nct = row.get("nct_id")
            if isinstance(nct, str) and NCT_RE.fullmatch(nct):
                found.add(nct)
    return sorted(found)


def split_nct_ids(split: str, settings: Settings | None = None, *, strict: bool = True) -> list[str]:
    """Recover a split's protocol IDs; with strict, fail unless the count equals the split's corpus_size."""
    items = load_qa(split, settings)
    ids = recover_nct_ids(items)
    expected = items[0].corpus_size
    if strict and len(ids) != expected:
        raise RuntimeError(
            f"{split}: recovered {len(ids)} NCT IDs from SQL evidence but corpus_size is {expected}; "
            "the remaining protocols are not identifiable from the dataset"
        )
    return ids


def fetch_study(nct_id: str, settings: Settings | None = None, *, refresh: bool = False) -> dict[str, Any]:
    """Return the ClinicalTrials.gov v2 record for one study, frozen under data/ctgov/snapshots/.

    The snapshots are committed, so every checkout ingests the same records. A missing one is fetched
    once and written there.
    The record's ``derivedSection.miscInfoModule.versionHolder`` dates the snapshot.
    """
    if not NCT_RE.fullmatch(nct_id):
        raise ValueError(f"not an NCT ID: {nct_id!r}")
    settings = settings or Settings.from_env()
    path = settings.data_dir / "ctgov" / "snapshots" / f"{nct_id}.json"
    if path.is_file() and not refresh:
        return json.loads(path.read_text())
    study = _get_json(f"{CTGOV_API}/{nct_id}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(study, indent=1, sort_keys=True))
    return study


def _get_json(url: str, *, attempts: int = 6) -> dict[str, Any]:
    """GET a JSON document, backing off on 429 and 5xx responses (Retry-After when the server sends it)."""
    delay = 2.0
    for attempt in range(attempts):
        resp = httpx.get(url, params={"format": "json"}, timeout=30.0)
        if resp.status_code != 429 and resp.status_code < 500:
            resp.raise_for_status()
            time.sleep(0.5)  # stay well under the API's rate limit on cold-cache runs
            return resp.json()
        if attempt == attempts - 1:
            resp.raise_for_status()
        retry_after = resp.headers.get("Retry-After", "")
        time.sleep(float(retry_after) if retry_after.isdigit() else delay)
        delay = min(delay * 2, 60.0)
    raise AssertionError("unreachable")


def fetch_studies(nct_ids: list[str], settings: Settings | None = None) -> dict[str, dict[str, Any]]:
    settings = settings or Settings.from_env()
    return {nct: fetch_study(nct, settings) for nct in nct_ids}


_TAG = re.compile(r"<[^>]+>")


def _clean_text(value: str) -> str:
    """Turn a history-API string into plain text: HTML lists become ``* `` bullets, entities are unescaped.

    Raw ``<`` only occurs in tags there (literal ones arrive as ``&lt;``), so tags are rewritten first.
    """
    if "<" in value:
        value = re.sub(r"(?i)<li[^>]*>", "\n* ", value)
        value = re.sub(r"(?i)<br\s*/?>|</?p[^>]*>|</?[uo]l[^>]*>|</li>", "\n", value)
        value = _TAG.sub("", value)
    return html.unescape(value)


def _clean(obj: Any) -> Any:
    if isinstance(obj, str):
        return _clean_text(obj)
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    return obj


@dataclass(frozen=True)
class StudyVersion:
    nct_id: str
    version: int
    effective_at: str  # changes[].date, the date CT.gov shows for the version
    module_labels: list[str]
    study: dict[str, Any]  # same shape as a v2 record: {"protocolSection": ..., "hasResults": ...}


def history_dir(settings: Settings | None = None) -> Path:
    """Committed protocol version histories, one folder per trial (see docs/dataset_audit.md)."""
    settings = settings or Settings.from_env()
    return settings.data_dir / "ctgov" / "history"


def history_trials(settings: Settings | None = None) -> list[str]:
    """NCT IDs that have a downloaded version history (a changes.json and at least one v<N>.json)."""
    root = history_dir(settings)
    if not root.is_dir():
        return []
    return sorted(
        d.name for d in root.iterdir()
        if NCT_RE.fullmatch(d.name) and (d / "changes.json").is_file() and any(d.glob("v*.json"))
    )


def load_history(nct_id: str, settings: Settings | None = None, *, complete: bool = True) -> list[StudyVersion]:
    """Load the downloaded protocol versions of one study, oldest first.

    Files come from ``data/ctgov/history/<NCT>/``: ``changes.json`` lists every version with its date,
    and ``v<N>.json`` holds ``{"studyVersion": N, "study": {...}}``. With ``complete``, a version listed
    in changes.json but missing on disk raises, so a partial download is never ingested silently.
    """
    folder = history_dir(settings) / nct_id
    changes = json.loads((folder / "changes.json").read_text())["changes"]
    versions = []
    missing = []
    for change in sorted(changes, key=lambda c: c["version"]):
        path = folder / f"v{change['version']}.json"
        if not path.is_file():
            missing.append(change["version"])
            continue
        doc = json.loads(path.read_text())
        if doc.get("studyVersion") != change["version"]:
            raise ValueError(f"{path}: studyVersion {doc.get('studyVersion')} != {change['version']}")
        study = _clean(doc["study"])
        found = study["protocolSection"]["identificationModule"]["nctId"]
        if found != nct_id:
            raise ValueError(f"{path}: holds {found}, expected {nct_id}")
        versions.append(StudyVersion(nct_id, change["version"], change["date"], change.get("moduleLabels", []), study))
    if complete and missing:
        raise FileNotFoundError(f"{nct_id}: versions {missing} listed in changes.json are not downloaded")
    return versions
