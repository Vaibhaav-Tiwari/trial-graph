"""Split CT.gov eligibility text into (kind, clause) pairs, in order.

This is the splitter behind the indication criteria files (``ckd_criteria_v1.json``): a clause's ``index`` there
is its position in this list. Indication ingestion (W1.5) uses it; the 13-trial benchmark keeps
``ingest._parse_criteria`` so trialgraph_eval's documents and keys don't change.

Differences from ``ingest._parse_criteria``:
- a short line (under 40 characters) containing "inclusion criteria" or "exclusion criteria" is a section header,
  so "Key Inclusion Criteria:" switches the section instead of becoming a clause;
- CT.gov's markdown escapes ``\\<``, ``\\>``, ``\\[``, ``\\]`` are removed.
"""

from __future__ import annotations

import re

from trialgraph.contracts import Kind

_HEADER_MAX = 40
_BULLET = re.compile(r"^(?:[*\-•]|\d+[.)])\s*")


def split_clauses(text: str) -> list[tuple[Kind, str]]:
    """(kind, clause) for each clause, in order; text before any header is inclusion."""
    kind: Kind = "inclusion"
    out: list[tuple[Kind, str]] = []
    for raw in text.splitlines():
        line = raw.strip().replace("\\<", "<").replace("\\>", ">").replace("\\[", "[").replace("\\]", "]")
        if not line:
            continue
        low = line.lower().rstrip(":")
        if "inclusion criteria" in low and len(low) < _HEADER_MAX:
            kind = "inclusion"
            continue
        if "exclusion criteria" in low and len(low) < _HEADER_MAX:
            kind = "exclusion"
            continue
        item = _BULLET.sub("", line).strip()
        if item:
            out.append((kind, item))
    return out
