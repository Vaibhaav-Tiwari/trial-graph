"""Generic intent classification for aggregate questions (Shape A plan, W3.3).

The patterns describe how people ask for counts, rankings, shares, distributions and date filters in general.
They were written from those wordings, not from tier_a questions or their failures. A question that matches
none of them returns None and goes down the normal TrialGraph path.
"""

from __future__ import annotations

import re
from typing import Literal

Intent = Literal["count", "rank", "share", "distribution", "temporal"]

_YEAR = r"((?:19|20)\d{2})"

# Order matters: the first match wins. Temporal comes first because "how many trials started after 2015" is a
# date filter before it is a count.
_PATTERNS: list[tuple[Intent, re.Pattern[str]]] = [
    ("temporal", re.compile(rf"\b(?:start(?:ed)?|began|begin|initiated|launched|first posted)\b.*?\b"
                            rf"(between)\s+{_YEAR}\s+and\s+{_YEAR}", re.IGNORECASE)),
    ("temporal", re.compile(rf"\b(?:start(?:ed)?|began|begin|initiated|launched|first posted)\b.*?\b"
                            rf"(after|before|since)\s+{_YEAR}", re.IGNORECASE)),
    ("temporal", re.compile(r"\b(?:start(?:ed)?|began|begin|initiated|launched)\s+(after|before)\b", re.IGNORECASE)),
    ("share", re.compile(r"\b(?:what|which)\s+(?:percentage|percent|proportion|fraction|share)\b|"
                         r"\bhow\s+common\b|\bwhat\s+share\b", re.IGNORECASE)),
    ("count", re.compile(r"\bhow\s+many\b|\bcount\s+(?:the|all)\b|\bnumber\s+of\b", re.IGNORECASE)),
    ("rank", re.compile(r"\b(?:most|least)\s+(?:common|frequent|frequently|often|used|widely)\b|"
                        r"\bappears?\s+most\b|\btop\s+\d*\b|\branked?\b", re.IGNORECASE)),
    ("distribution", re.compile(r"\b(?:range|distribution|spread)\s+of\b|\bwhat\s+values\b", re.IGNORECASE)),
]


def classify(question: str) -> tuple[Intent, dict[str, str]] | None:
    """(intent, parameters) for an aggregate question, or None. Temporal parameters carry the relation and years."""
    for intent, pattern in _PATTERNS:
        m = pattern.search(question)
        if not m:
            continue
        if intent != "temporal":
            return intent, {}
        groups = [g for g in m.groups() if g]
        relation = groups[0].lower()
        if relation == "between" and len(groups) == 3:
            return intent, {"relation": "between", "from": groups[1], "to": groups[2]}
        if relation == "since":
            relation = "after"
        params = {"relation": relation}
        if len(groups) > 1:
            params["from"] = groups[1]
        return intent, params
    return None
