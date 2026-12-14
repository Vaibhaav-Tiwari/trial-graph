"""Text-to-SQL agent baseline: an LLM writes SQLite queries over the same 13 ClinicalTrials.gov records.

Database. `build_database` loads the frozen CT.gov snapshots (`data/ctgov/snapshots`, current versions) into
SQLite. It keeps exactly the fields `ingest.build_document` renders into the markdown every other system reads,
so the agent sees the same information, in tables instead of text:

| Table | Columns |
|---|---|
| studies | nct_id, official_title, brief_title, overall_status, study_type, phase, start_date, first_posted_date, enrollment, lead_sponsor |
| design | nct_id, allocation, intervention_model, primary_purpose, masking |
| conditions | nct_id, condition |
| interventions | nct_id, name, intervention_type |
| outcomes | nct_id, outcome_type, measure, time_frame, source (`results` = posted results, `registered` = protocol) |
| eligibilities | nct_id, sex, minimum_age, maximum_age, healthy_volunteers, child, adult, older_adult (0/1) |
| eligibility_criteria | nct_id, kind (`inclusion` / `exclusion`), criterion |

Enum columns keep the CT.gov spellings (`DRUG`, `PRIMARY`, `PHASE2`); dates keep the record's form (`2013-01`).

No leakage. Nothing here reads the QA dataset: not its `sql_query` or `sql_response` columns, not its gold
answers, not its questions. The schema prompt lists table and column names, types, row counts and, for
enum-like columns (CT.gov codes, lowercase tags, 0/1 flags) with at most 15 distinct values, those values, which is what an agent inspecting the database would
see. There are no few-shot examples. The tier_a question and its answer options reach the agent the same way
they reach every system, through the eval runner.

Agent. claude-sonnet-4-6 at temperature 0 (the shared `LiteLLM`). Up to `MAX_SQL_STEPS` turns: the model
writes one SELECT, sees its rows or error, and either writes another or replies DONE. Queries run on a
read-only connection with a time limit and a row cap. Every successful result, oldest first, becomes the
numbered context (`[n]` = one result row, numbered across results; above `CONTEXT_TOKEN_CAP` tokens the oldest
results are dropped first and the cut is stated in the context) for the shared answer prompt and options rule, so grading matches the other systems.
The SQL turns get the same outcome-designation sentence the shared answer prompt carries.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from trialgraph.config import Settings
from trialgraph.ingest import _parse_criteria
from trialgraph.llm import LLM, answer_from_context, cited_numbers, count_tokens, is_abstention
from trialgraph.models import Citation

MAX_SQL_STEPS = 4
QUERY_TIMEOUT_S = 2.0
PREVIEW_ROWS = 50  # rows the agent sees after each query
CONTEXT_ROWS = 200  # rows kept per query result
CONTEXT_TOKEN_CAP = 6000  # tokens of query results passed to the answer prompt; the most recent are kept
ENUM_MAX_DISTINCT = 15

TABLES: dict[str, list[tuple[str, str]]] = {
    "studies": [("nct_id", "TEXT PRIMARY KEY"), ("official_title", "TEXT"), ("brief_title", "TEXT"),
                ("overall_status", "TEXT"), ("study_type", "TEXT"), ("phase", "TEXT"), ("start_date", "TEXT"),
                ("first_posted_date", "TEXT"), ("enrollment", "INTEGER"), ("lead_sponsor", "TEXT")],
    "design": [("nct_id", "TEXT"), ("allocation", "TEXT"), ("intervention_model", "TEXT"),
               ("primary_purpose", "TEXT"), ("masking", "TEXT")],
    "conditions": [("nct_id", "TEXT"), ("condition", "TEXT")],
    "interventions": [("nct_id", "TEXT"), ("name", "TEXT"), ("intervention_type", "TEXT")],
    "outcomes": [("nct_id", "TEXT"), ("outcome_type", "TEXT"), ("measure", "TEXT"), ("time_frame", "TEXT"),
                 ("source", "TEXT")],
    "eligibilities": [("nct_id", "TEXT"), ("sex", "TEXT"), ("minimum_age", "TEXT"), ("maximum_age", "TEXT"),
                      ("healthy_volunteers", "INTEGER"), ("child", "INTEGER"), ("adult", "INTEGER"),
                      ("older_adult", "INTEGER")],
    "eligibility_criteria": [("nct_id", "TEXT"), ("kind", "TEXT"), ("criterion", "TEXT")],
}

_PROTOCOL_OUTCOME_KEYS = (("primaryOutcomes", "PRIMARY"), ("secondaryOutcomes", "SECONDARY"),
                          ("otherOutcomes", "OTHER_PRE_SPECIFIED"))


def _one(text: Any) -> Any:
    return " ".join(text.split()) if isinstance(text, str) else text


def study_rows(study: dict[str, Any]) -> dict[str, list[tuple]]:
    """One CT.gov v2 record as rows per table. Only the fields `ingest.build_document` renders."""
    ps = study["protocolSection"]
    ident, status, design = ps["identificationModule"], ps.get("statusModule", {}), ps.get("designModule", {})
    nct = ident["nctId"]
    official = _one(ident.get("officialTitle") or ident.get("briefTitle") or nct)
    info = design.get("designInfo") or {}
    phases = [p for p in design.get("phases", []) if p != "NA"]
    elig = ps.get("eligibilityModule") or {}
    ages = set(elig.get("stdAges", []))
    rows: dict[str, list[tuple]] = {t: [] for t in TABLES}
    rows["studies"].append((
        nct, official, _one(ident.get("briefTitle") or official), status.get("overallStatus"),
        design.get("studyType"), "/".join(phases) or None, (status.get("startDateStruct") or {}).get("date"),
        (status.get("studyFirstPostDateStruct") or {}).get("date"), (design.get("enrollmentInfo") or {}).get("count"),
        _one((ps.get("sponsorCollaboratorsModule") or {}).get("leadSponsor", {}).get("name")),
    ))
    rows["design"].append((nct, info.get("allocation"), info.get("interventionModel"), info.get("primaryPurpose"),
                           (info.get("maskingInfo") or {}).get("masking")))
    for cond in (ps.get("conditionsModule") or {}).get("conditions", []):
        rows["conditions"].append((nct, _one(cond)))
    for iv in (ps.get("armsInterventionsModule") or {}).get("interventions", []):
        rows["interventions"].append((nct, _one(iv["name"]), iv.get("type", "OTHER")))
    outcomes = ps.get("outcomesModule") or {}
    for key, kind in _PROTOCOL_OUTCOME_KEYS:
        for o in outcomes.get(key, []):
            rows["outcomes"].append((nct, kind, _one(o["measure"]), _one(o.get("timeFrame")), "registered"))
    results = ((study.get("resultsSection") or {}).get("outcomeMeasuresModule") or {}).get("outcomeMeasures", [])
    for m in results:
        rows["outcomes"].append((nct, m.get("type", "OTHER_PRE_SPECIFIED"), _one(m["title"]), _one(m.get("timeFrame")),
                                 "results"))
    if elig:
        hv = elig.get("healthyVolunteers")
        rows["eligibilities"].append((nct, elig.get("sex"), elig.get("minimumAge"), elig.get("maximumAge"),
                                      None if hv is None else int(bool(hv)), int("CHILD" in ages),
                                      int("ADULT" in ages), int("OLDER_ADULT" in ages)))
        for kind, text in _parse_criteria(elig.get("eligibilityCriteria", "")):
            rows["eligibility_criteria"].append((nct, kind, text))
    return rows


def snapshot_paths(settings: Settings) -> list[Path]:
    return sorted((settings.data_dir / "ctgov" / "snapshots").glob("NCT*.json"))


def build_database(settings: Settings, path: Path | None = None) -> Path:
    """Write the SQLite file (default `data/cache/sql_agent/trials.sqlite`); rebuilt when the snapshots change."""
    paths = snapshot_paths(settings)
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in paths) + json.dumps(TABLES).encode()).hexdigest()[:16]
    path = path or settings.cache_dir / "sql_agent" / f"trials-{digest}.sqlite"
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        for table, cols in TABLES.items():
            con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} {t}' for c, t in cols)})")
        for p in paths:
            for table, rows in study_rows(json.loads(p.read_text())).items():
                marks = ", ".join("?" * len(TABLES[table]))
                con.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
        con.commit()
    finally:
        con.close()
    tmp.replace(path)
    return path


def schema_prompt(db: Path) -> str:
    """Tables, columns, types, row counts, and the values of low-cardinality columns. Nothing question-specific."""
    con = _connect(db)
    try:
        lines = []
        for table, cols in TABLES.items():
            n = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            lines.append(f"TABLE {table} ({n} rows)")
            for col, typ in cols:
                distinct = con.execute(f"SELECT COUNT(DISTINCT {col}) FROM {table}").fetchone()[0]
                desc = f"  {col} {typ.split()[0]}"
                if col != "nct_id" and 0 < distinct <= ENUM_MAX_DISTINCT:
                    vals = [r[0] for r in con.execute(f"SELECT DISTINCT {col} FROM {table} ORDER BY 1")]
                    if all(v is None or _ENUM_VALUE.fullmatch(str(v)) for v in vals):
                        desc += f"  values: {', '.join(map(str, vals))}"
                lines.append(desc)
        return "\n".join(lines)
    finally:
        con.close()


# An enum-like value: a CT.gov code (DRUG, PHASE1/PHASE2), a lowercase tag (results) or a 0/1 flag. Titles,
# dates, ages, counts and names are data, not vocabulary, so the schema prompt does not list them.
_ENUM_VALUE = re.compile(r"[A-Z][A-Z0-9_/]*|[a-z]+|[01]")


def _connect(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, check_same_thread=False)
    con.execute("PRAGMA query_only = 1")
    return con


@dataclass
class QueryResult:
    sql: str
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False
    error: str | None = None


_WRITE_RE = re.compile(r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|vacuum)\b", re.IGNORECASE)


def run_query(db: Path, sql: str, *, timeout_s: float = QUERY_TIMEOUT_S, max_rows: int = CONTEXT_ROWS) -> QueryResult:
    """Run one SELECT on a read-only connection with a time limit and a row cap; errors come back as text."""
    stmt = sql.strip().rstrip(";").strip()
    if not re.match(r"^(select|with)\b", stmt, re.IGNORECASE) or ";" in stmt or _WRITE_RE.search(stmt):
        return QueryResult(sql, error="only a single SELECT statement is allowed")
    con = _connect(db)
    deadline = time.monotonic() + timeout_s
    con.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
    try:
        cur = con.execute(stmt)
        rows = cur.fetchmany(max_rows + 1)
        return QueryResult(sql, [d[0] for d in cur.description or []], rows[:max_rows], len(rows) > max_rows)
    except sqlite3.Error as exc:
        msg = "query exceeded the time limit" if "interrupted" in str(exc) else str(exc)
        return QueryResult(sql, error=msg)
    finally:
        con.close()


def _render_rows(res: QueryResult, limit: int) -> list[str]:
    return ["; ".join(f"{c}={v}" for c, v in zip(res.columns, row, strict=True)) for row in res.rows[:limit]]


def format_preview(res: QueryResult) -> str:
    if res.error:
        return f"ERROR: {res.error}"
    if not res.rows:
        return "0 rows"
    shown = _render_rows(res, PREVIEW_ROWS)
    more = len(res.rows) - len(shown)
    tail = f"\n... {more} more rows" if more > 0 else ""
    cap = f" (capped at {CONTEXT_ROWS})" if res.truncated else ""
    return f"{len(res.rows)} rows{cap}:\n" + "\n".join(shown) + tail


SQL_SYSTEM = """You query a SQLite database of ClinicalTrials.gov study records to collect the facts needed to
answer a question. Every table has nct_id. Schema:

{schema}

An "outcome designation" means the outcome_type of an outcome measure with posted results
(outcomes.source = 'results'), not the outcomes registered in the protocol (source = 'registered').

Reply with exactly one SQLite SELECT statement in a ```sql block. You will see its result and can then write
another query. When a result you have seen holds what the question needs, reply with the single word DONE.
Prefer queries that return the underlying values with nct_id, so an answer can cite rows; keep results under
{rows} rows. You have at most {steps} queries."""


@dataclass
class SQLRun:
    answer: str
    abstained: bool
    citations: list[Citation]
    items: dict[int, Citation]
    context: str
    retrieved_tokens: int  # tokens of the numbered result context passed to the answer prompt
    latency_ms: float
    cost_usd: float  # every SQL turn plus the answer call
    input_tokens: int
    output_tokens: int
    sql_steps: int
    llm_calls: int
    final_sql: str | None
    final_error: bool  # the last query the agent ran returned an error
    queries: list[dict[str, Any]]
    schema_tokens: int
    result_rows: int | None  # rows across successful results; None when no query succeeded
    context_note: dict = field(default_factory=dict)  # results used, and any dropped by CONTEXT_TOKEN_CAP


def _extract_sql(text: str) -> str | None:
    m = re.search(r"```(?:sql)?\s*(.+?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    m = re.search(r"^\s*((?:select|with)\b.+)$", text, re.DOTALL | re.IGNORECASE | re.MULTILINE)
    return m.group(1).strip() if m else None


def _result_block(res: QueryResult, first_n: int, max_rows: int | None = None) -> tuple[list[str], list[Citation]]:
    rows = _render_rows(res, CONTEXT_ROWS if max_rows is None else max_rows)
    nct_col = res.columns.index("nct_id") if "nct_id" in res.columns else None
    cites = [Citation(n=first_n + i, nct_id=str((res.rows[i][nct_col] if nct_col is not None else "") or ""),
                      section="SQL result row", text=text) for i, text in enumerate(rows)]
    lines = [f"SQL query:\n{res.sql}", f"Result ({len(res.rows)} rows):"] + [f"[{c.n}] {c.text}" for c in cites]
    if not cites:
        lines.append("(no rows)")
    if res.truncated:
        lines.append(f"(result capped at {CONTEXT_ROWS} rows)")
    return lines, cites


def result_context(results: list[QueryResult], token_cap: int = CONTEXT_TOKEN_CAP) -> tuple[str, dict[int, Citation], dict]:
    """Numbered context from every successful query, oldest first; [n] runs across all of them.

    When the results exceed `token_cap`, the oldest results are dropped first, then rows from the end of the
    oldest result kept, so the most recent results survive. The third value records what was dropped.
    """
    good = [r for r in results if not r.error]
    if not good:
        return "No SQL query returned a result.", {}, {"results_used": 0, "results_dropped": 0, "rows_dropped": 0}
    kept: list[QueryResult] = []
    used = 0
    for res in reversed(good):
        cost = count_tokens("\n".join(_result_block(res, 1)[0]))
        if kept and used + cost > token_cap:
            break
        kept.insert(0, res)
        used += cost
    dropped_results = len(good) - len(kept)
    rows_dropped = 0
    # If even the kept results exceed the cap (one large result), trim rows of the oldest kept result.
    while len(kept) >= 1 and used > token_cap:
        oldest = kept[0]
        n_rows = len(_render_rows(oldest, CONTEXT_ROWS))
        if n_rows <= 1:
            break
        keep_rows = max(1, int(n_rows * token_cap / used) - 1)
        rows_dropped += n_rows - keep_rows
        oldest = QueryResult(oldest.sql, oldest.columns, oldest.rows[:keep_rows], True, None)
        kept[0] = oldest
        used = sum(count_tokens("\n".join(_result_block(r, 1)[0])) for r in kept)
    lines = ["SQL queries run against the trial database, oldest first, with their results:"]
    if dropped_results or rows_dropped:
        lines.append(f"(context cap {token_cap} tokens: {dropped_results} older results and {rows_dropped} rows "
                     "left out; the most recent results are kept)")
    items: dict[int, Citation] = {}
    for res in kept:
        block, cites = _result_block(res, len(items) + 1)
        lines += [""] + block
        items |= {c.n: c for c in cites}
    note = {"results_used": len(kept), "results_dropped": dropped_results, "rows_dropped": rows_dropped}
    return "\n".join(lines), items, note


class SQLAgent:
    def __init__(self, db: Path, llm: LLM, *, max_steps: int = MAX_SQL_STEPS) -> None:
        self.db = db
        self.llm = llm
        self.max_steps = max_steps
        self.schema = schema_prompt(db)
        self.system = SQL_SYSTEM.format(schema=self.schema, rows=CONTEXT_ROWS, steps=max_steps)

    async def answer(self, question: str, options: list[str] | None = None) -> SQLRun:
        start = time.perf_counter()
        cost, tin, tout, calls = 0.0, 0, 0, 0
        history: list[QueryResult] = []
        opts = f"\nAnswer options: {', '.join(options)}" if options else ""
        while len(history) < self.max_steps:
            turns = "\n\n".join(f"Query {i}:\n{r.sql}\nResult: {format_preview(r)}" for i, r in enumerate(history, 1))
            user = f"Question: {question}{opts}" + (f"\n\nQueries so far:\n\n{turns}" if turns else "")
            user += f"\n\nQueries left: {self.max_steps - len(history)}."
            reply = await self.llm.complete(self.system, user)
            calls += 1
            cost += reply.cost_usd
            tin += reply.input_tokens
            tout += reply.output_tokens
            if history and reply.text.strip().upper().startswith("DONE"):
                break
            sql = _extract_sql(reply.text)
            if sql is None:
                break
            history.append(await asyncio.to_thread(run_query, self.db, sql))
        context, items, cap_note = result_context(history)
        final = await answer_from_context(self.llm, question, context, options)
        calls += 1
        cost += final.cost_usd
        cited = [k for k in cited_numbers(final.text) if k in items]
        return SQLRun(
            answer=final.text.strip(),
            abstained=is_abstention(final.text),
            citations=[items[k] for k in cited],
            items=items,
            context=context,
            retrieved_tokens=count_tokens(context),
            latency_ms=(time.perf_counter() - start) * 1000,
            cost_usd=cost,
            input_tokens=tin + final.input_tokens,
            output_tokens=tout + final.output_tokens,
            sql_steps=len(history),
            llm_calls=calls,
            final_sql=history[-1].sql if history else None,
            final_error=bool(history and history[-1].error),
            queries=[{"sql": r.sql, "error": r.error, "rows": len(r.rows)} for r in history],
            schema_tokens=count_tokens(self.system),
            result_rows=sum(len(r.rows) for r in history if not r.error) if any(not r.error for r in history) else None,
            context_note=cap_note,
        )
