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
_BULLET = re.compile(r"^(?:[*\-•]|\d+\s?[.)])\s*")
_QUOTE = re.compile(r"^[>\s]+|[>\s:]+$")
_ENUM = re.compile(r"^(?:[*\-•]|\d+\s?[.)]|[A-Za-z][.)])\s*")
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


# A long cohort header: "Exclusion Criteria for health older subjects will include answering yes to the following
# questions:". It starts like a label and ends with ":" (or "the following ..."); its "for ..." part is the cohort.
_LONG_HEADER = re.compile(r"^((?:[\w/-]+\s+){0,4}?)(inclusion|exclusion)\s+criteria\b(.*)$", re.IGNORECASE)
_QUALIFIER = re.compile(r"^\s*(for\s+.+?)(?:\s+(?:will|must|shall|includes?|included|are|is|answering)\b.*)?$",
                        re.IGNORECASE)


def _header(line: str) -> tuple[str, str | None] | None:
    """(kind, cohort qualifier or None) when the line is a section header, else None."""
    bare = _QUOTE.sub("", _ENUM.sub("", _QUOTE.sub("", line)))
    m = _HEADER.match(bare)
    if m and len(bare) < _HEADER_MAX:
        suffix = (m.group(3) or "").strip()
        bare_suffix = "" if suffix.startswith("(") or suffix.lower().startswith("for ") else suffix  # qualifiers
        if not set(f"{m.group(1)} {bare_suffix}".lower().split()) & _SENTENCE_WORDS:
            q = suffix if suffix.lower().startswith("for ") else None
            return m.group(2).lower(), q
    m = _LONG_HEADER.match(bare)
    ends_like_header = line.rstrip().endswith(":") or re.search(r"\bthe following\b", bare, re.IGNORECASE)
    if (m and ends_like_header and not _BULLET.match(line) and len(bare) < 200
            and not set(m.group(1).lower().split()) & _SENTENCE_WORDS):
        q = _QUALIFIER.match(m.group(3) or "")
        return m.group(2).lower(), (q.group(1).strip() if q else None)
    return None


def _header_kind(line: str) -> str | None:
    h = _header(line)
    return h[0] if h else None


# Lead-ins that scope the clauses after them to a subgroup ("ESA users:") or make them alternatives ("must meet one
# of the following:"). "All of the following" and generic "Patients must have:" don't scope. Alternatives scope only
# inclusion items: in an exclusion list "excluded if any of the following" is how every item already reads.
_ALTERNATIVES = re.compile(r"\b(?:one of|any of|either|at least one|one or more)\b", re.IGNORECASE)
# "Adults with CKD defined as:" and "CKD stage G1-G3, requirements:" define the whole trial's population: no cue.
_SUBGROUP = re.compile(r"\b(?:users?|cohort|part|group|arm|women|men|females?|males?|children|adolescents|"
                       r"dialysis|transplant\w*)\b", re.IGNORECASE)
_GENERIC = re.compile(r"^(?:the\s+)?(?:patients?|participants?|subjects?|individuals?)\s+(?:must|should|will|need|have|has|"
                      r"are|is)\b|\ball (?:of )?the following\b", re.IGNORECASE)


def _scoping_lead_in(item: str, kind: Kind) -> bool:
    if not item.rstrip().endswith(":"):
        return False
    if _ALTERNATIVES.search(item):
        return kind == "inclusion"
    return bool(_SUBGROUP.search(item)) and not _GENERIC.search(item)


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


def split_clauses_scoped(text: str) -> list[tuple[Kind, str, str | None]]:
    """(kind, clause, scope) in split_clauses order. ``scope`` is set when the clause applies to a subgroup only:
    under a cohort header in a trial with two or more differently qualified headers of the same kind
    ("Exclusion Criteria for healthy subjects"), or after a lead-in that names a subgroup or introduces alternatives
    ("ESA users:", "must meet one of the following:"). Such a clause must not be stored as applying to everyone."""
    text = html_to_text(text)
    kind: Kind = "inclusion"
    cohort: str | None = None
    lead_in: str | None = None
    lead_indent = 0
    nested = any(re.match(r"^[ \t]+(?:[*\-•]|\d+\s?[.)])", raw) for raw in text.splitlines())  # sub-lists are indented
    rows: list[tuple[Kind, str, str | None, str | None]] = []  # kind, clause, cohort, lead-in scope
    qualifiers: dict[str, set[str]] = {"inclusion": set(), "exclusion": set()}
    for raw in text.splitlines():
        line = raw.strip().replace("\\<", "<").replace("\\>", ">").replace("\\[", "[").replace("\\]", "]")
        if not line:
            continue
        # A header is a label ("Key Inclusion Criteria:", "A. Exclusion Criteria:", "* Inclusion Criteria") or a long
        # cohort header ending in ":". A clause that mentions the criteria ("* Not meeting all inclusion criteria")
        # is not: reading it as a header would flip the kind of every clause after it.
        header = _header(line)
        if header:
            kind, cohort = header  # type: ignore[assignment]
            lead_in = None
            if cohort:
                qualifiers[kind].add(cohort.lower())
            continue
        item = _BULLET.sub("", line).strip()
        if not item:
            continue
        indent = len(raw) - len(raw.lstrip())
        if nested and lead_in and indent <= lead_indent:
            lead_in = None  # back at the lead-in's level: its sub-list ended
        if item.endswith(":"):  # a lead-in closes the previous scope and opens its own
            lead_in = item.rstrip(":").strip() if _scoping_lead_in(item, kind) else None
            lead_indent = indent
            rows.append((kind, item, cohort, None))
            continue
        rows.append((kind, item, cohort, lead_in))
    out = []
    for k, item, c, li in rows:
        scope = c if c and len(qualifiers[k]) >= 2 else None
        if li:
            scope = f"{scope}; {li}" if scope else li
        out.append((k, item, scope))
    return out


def split_clauses(text: str) -> list[tuple[Kind, str]]:
    """(kind, clause) for each clause, in order; text before any header is inclusion. HTML (history versions) is
    rendered to text first."""
    return [(k, t) for k, t, _ in split_clauses_scoped(text)]
