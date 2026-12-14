"""Split CT.gov eligibility text into (kind, clause) pairs, in order.

This is the splitter behind the indication criteria files (``ckd_criteria_v1.json``): a clause's ``index`` there
is its position in this list. Indication ingestion (W1.5) uses it; the 13-trial benchmark keeps
``ingest._parse_criteria`` so trialgraph_eval's documents and keys don't change.

Differences from ``ingest._parse_criteria``:
- a section header is a label: optional bullet, enumerator ("A.", "2)") or blockquote marks, at most four words
  that are not sentence words (not, meet, all, other, further, may, ...), then "inclusion/exclusion criteria", then
  at most a short qualifier ("(US Only)", "for Part B") and a colon. So "Key Inclusion Criteria:" switches the
  section instead of becoming a clause, while "* Not meeting all inclusion criteria" or "Other Exclusion Criteria
  may apply" stay clauses;
- CT.gov's markdown escapes ``\\<``, ``\\>``, ``\\[``, ``\\]`` are removed.
"""

from __future__ import annotations

import html
import re

from trialgraph.contracts import Kind

_HEADER_MAX = 40
_BULLET = re.compile(r"^(?:[*\-•]|\d+[.)])\s*")
_QUOTE = re.compile(r"^[>\s]+|[>\s:]+$")
_ENUM = re.compile(r"^(?:[*\-•]|\d+[.)]|[A-Za-z][.)])\s*")
# A header is a label: at most four words, then "inclusion/exclusion criteria", then at most a short qualifier
# ("(US Only)", "for Part B", "include", "Disease Related").
_HEADER = re.compile(
    r"^((?:[\w/-]+\s+){0,4}?)(inclusion|exclusion)\s+criteria"
    r"((?:\s*\([^)]{0,30}\)|\s+for\s+[\w\s-]{1,25}|(?:\s+[\w-]+){1,3}))?$",
    re.IGNORECASE,
)
# Words that make the line a sentence about criteria, not a label: "Not meeting all inclusion criteria".
_SENTENCE_WORDS = {"not", "no", "meet", "meets", "meeting", "met", "fulfil", "fulfill", "fulfils", "fulfills",
                   "fulfilling", "satisfy", "satisfies", "satisfying", "all", "any", "other", "further", "may", "must",
                   "apply", "applies", "continue", "continues", "of", "per", "see", "above", "listed", "below",
                   "following", "same", "these", "those", "study's"}
_HEADER_MAX = 60


def _header_kind(line: str) -> str | None:
    bare = _QUOTE.sub("", _ENUM.sub("", _QUOTE.sub("", line)))
    m = _HEADER.match(bare)
    if not m or len(bare) >= _HEADER_MAX:
        return None
    suffix = (m.group(3) or "").strip()
    bare_suffix = "" if suffix.startswith("(") or suffix.lower().startswith("for ") else suffix  # qualifiers
    if set(f"{m.group(1)} {bare_suffix}".lower().split()) & _SENTENCE_WORDS:
        return None
    return m.group(2).lower()


_HTML_BLOCK = re.compile(r"</?(?:p|ul|ol|li|br|div)\b[^>]*>", re.IGNORECASE)


def html_to_text(text: str) -> str:
    """CT.gov history versions store eligibility as HTML; render it as the markdown-like text current records use
    (list items become "* " lines). Text without HTML block tags is returned unchanged."""
    if not _HTML_BLOCK.search(text):
        return text
    t = re.sub(r"<li\b[^>]*>", "\n* ", text, flags=re.IGNORECASE)
    t = re.sub(r"<br\s*/?>|</?(?:p|ul|ol|li|div)\b[^>]*>", "\n", t, flags=re.IGNORECASE)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t)


def split_clauses(text: str) -> list[tuple[Kind, str]]:
    """(kind, clause) for each clause, in order; text before any header is inclusion. HTML (history versions) is
    rendered to text first."""
    text = html_to_text(text)
    kind: Kind = "inclusion"
    out: list[tuple[Kind, str]] = []
    for raw in text.splitlines():
        line = raw.strip().replace("\\<", "<").replace("\\>", ">").replace("\\[", "[").replace("\\]", "]")
        if not line:
            continue
        # A header is a label ("Key Inclusion Criteria:", "A. Exclusion Criteria:", "* Inclusion Criteria"). A clause
        # that mentions the criteria ("* Not meeting all inclusion criteria") is not: reading it as a header would
        # flip the kind of every clause after it.
        header = _header_kind(line)
        if header:
            kind = header  # type: ignore[assignment]
            continue
        item = _BULLET.sub("", line).strip()
        if item:
            out.append((kind, item))
    return out
