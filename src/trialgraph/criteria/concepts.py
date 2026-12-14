"""The concept table: one key per criterion variable, with its label, category, canonical unit and synonyms.

Matching is exact on a case- and whitespace-folded name. There is no fuzzy matching: a name that is not in the
table is unknown, never mapped to the nearest key. The table is seeded with the rule variables and extended
from extractor output only after review.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel

from trialgraph.config import REPO_ROOT
from trialgraph.contracts import Category

CONCEPTS_PATH = REPO_ROOT / "data" / "criteria" / "concepts.json"


class Concept(BaseModel):
    label: str
    category: Category
    unit: str | None = None
    synonyms: list[str] = []


def _fold(name: str) -> str:
    return " ".join(name.lower().split())


@lru_cache(maxsize=4)
def load_concepts(path: Path = CONCEPTS_PATH) -> dict[str, Concept]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {key: Concept.model_validate(value) for key, value in raw.items()}


@lru_cache(maxsize=4)
def _index(path: Path = CONCEPTS_PATH) -> dict[str, str]:
    index: dict[str, str] = {}
    for key, concept in load_concepts(path).items():
        for name in (key, concept.label, *concept.synonyms):
            other = index.setdefault(_fold(name), key)
            if other != key:
                raise ValueError(f"concept name {name!r} maps to both {other!r} and {key!r}")
    return index


def canonical_variable(name: str) -> str | None:
    """The concept key for a variable name, or None when the table does not know it."""
    return _index().get(_fold(name)) if name.strip() else None
