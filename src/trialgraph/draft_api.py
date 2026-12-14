"""POST /draft-check: how precedent trials in an indication use each criterion of a pasted draft (Shape A W4).

The check itself is W3.2's ``draft_check`` (aggregation over the indication namespace). This module is only the
HTTP edge: it validates the request, calls the check, and labels where the numbers came from.

The check is chosen in this order: ``create_app(draft_check_fn=...)``; the ``TRIALGRAPH_DRAFT_CHECK``
environment variable (``module:function``); ``trialgraph.draft_check.draft_check`` when it is installed (W3.2,
``await draft_check(draft_text, indication, before)``); otherwise ``stub_draft_check``, a fixed and clearly
labelled sample (``source: "stub"``) so the UI can be built and tested. The UI shows the label.

Errors: an empty draft is 422; an unknown indication (``KeyError``/``LookupError``) is 404; a draft over 50 kB or
200 lines is 413.
"""

from __future__ import annotations

import importlib
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException

from trialgraph.contracts import (
    AggRow,
    Coverage,
    CriterionProps,
    CriterionResult,
    DraftCheckRequest,
    DraftCheckResponse,
    DraftPosition,
    Evidence,
)

log = logging.getLogger(__name__)

DraftCheckFn = Callable[[DraftCheckRequest], Awaitable[DraftCheckResponse]]

# A real CKD inclusion/exclusion draft in ClinicalTrials.gov style, used as the UI preset.
CKD_PRESET = """Inclusion Criteria:
* Age 18 years or older
* Estimated glomerular filtration rate (eGFR) of 25 to 60 mL/min/1.73 m2
* Urine albumin-to-creatinine ratio (UACR) of 200 mg/g or more
* On a stable maximum tolerated dose of an ACE inhibitor or ARB for at least 4 weeks

Exclusion Criteria:
* Serum potassium greater than 5.5 mmol/L
* Kidney transplant recipient or on chronic dialysis
* Type 1 diabetes
* Systolic blood pressure above 160 mmHg"""

EGFR = "mL/min/1.73m2"


def _row(key: str, members: list[str]) -> AggRow:
    return AggRow(key=key, value=len(members), members=members, evidence=[f"relation:{key}:{m}" for m in members])


def _trials(start: int, n: int) -> list[str]:
    return [f"NCT{start + i:08d}" for i in range(n)]


def stub_response(req: DraftCheckRequest) -> DraftCheckResponse:
    """Fixed sample shaped exactly like the live check (illustrative trial ids, not CT.gov records)."""
    ev = Evidence(nct_id="draft", quote="Estimated glomerular filtration rate (eGFR) of 25 to 60 mL/min/1.73 m2",
                  section="Draft")
    egfr_low = CriterionProps(kind="inclusion", category="lab", parse_status="parsed", confidence=1.0,
                              variable="egfr", operator=">=", value=25.0, unit=EGFR, parser="rules", evidence=ev)
    egfr_high = egfr_low.model_copy(update={"operator": "<=", "value": 60.0})
    k_ev = Evidence(nct_id="draft", quote="Serum potassium greater than 5.5 mmol/L", section="Draft")
    potassium = CriterionProps(kind="exclusion", category="lab", parse_status="parsed", confidence=1.0,
                               variable="potassium", operator=">", value=5.5, unit="mmol/L", parser="rules",
                               evidence=k_ev)
    age_ev = Evidence(nct_id="draft", quote="Age 18 years or older", section="Draft")
    age = CriterionProps(kind="inclusion", category="demographic", parse_status="parsed", confidence=1.0,
                         variable="age", operator=">=", value=18.0, unit="years", parser="rules", evidence=age_ev)
    low_dist = [_row(f"egfr|inclusion|>=|{v}|{EGFR}", _trials(s, n))
                for v, s, n in (("15", 10_000_001, 9), ("20", 10_000_101, 14), ("25", 10_000_201, 21),
                                ("30", 10_000_301, 33), ("45", 10_000_401, 12))]
    high_dist = [_row(f"egfr|inclusion|<=|{v}|{EGFR}", _trials(s, n))
                 for v, s, n in (("45", 10_000_501, 8), ("59", 10_000_601, 19), ("60", 10_000_701, 26),
                                 ("75", 10_000_801, 11), ("90", 10_000_901, 6))]
    k_dist = [_row(f"potassium|exclusion|>|{v}|mmol/L", _trials(s, n))
              for v, s, n in (("5", 10_001_001, 7), ("5.5", 10_001_101, 18), ("6", 10_001_201, 5))]
    egfr_share = _row("uses", sorted({m for r in low_dist + high_dist for m in r.members}))
    return DraftCheckResponse(
        indication=req.indication, before=req.before,
        coverage=Coverage(full_history=61, snapshots_since=0, current_only=815, total=876),
        criteria=[
            CriterionResult(draft=age, share=_row("uses", _trials(10_002_001, 640)), of_trials=876,
                            distribution=[], position=None, amendments=[], query_ids=["share"],
                            note=None),
            CriterionResult(draft=egfr_low, share=egfr_share, of_trials=876, distribution=low_dist,
                            position=DraftPosition(stricter_than=0.258, looser_than=0.506, comparable=89),
                            amendments=[], query_ids=["share", "distribution"]),
            CriterionResult(draft=egfr_high, share=egfr_share, of_trials=876, distribution=high_dist,
                            position=DraftPosition(stricter_than=0.243, looser_than=0.386, comparable=70),
                            amendments=[], query_ids=["share", "distribution"]),
            CriterionResult(draft=potassium, share=_row("uses", _trials(10_003_001, 30)), of_trials=876,
                            distribution=k_dist, position=DraftPosition(stricter_than=0.233, looser_than=0.167,
                                                                        comparable=30),
                            amendments=[], query_ids=["share", "distribution"]),
        ],
        unparsed=["Urine albumin-to-creatinine ratio (UACR) of 200 mg/g or more",
                  "On a stable maximum tolerated dose of an ACE inhibitor or ARB for at least 4 weeks",
                  "Kidney transplant recipient or on chronic dialysis", "Type 1 diabetes",
                  "Systolic blood pressure above 160 mmHg"],
        elapsed_ms=0.0,
    )


async def stub_draft_check(req: DraftCheckRequest) -> DraftCheckResponse:
    return stub_response(req)


MAX_BYTES = 50_000
MAX_LINES = 200


def _live_w32() -> DraftCheckFn | None:
    """W3.2's entry point, adapted to the request model; None when it is not installed yet."""
    try:
        from trialgraph.draft_check import draft_check  # type: ignore[attr-defined]
    except ImportError:
        return None

    async def live(req: DraftCheckRequest) -> DraftCheckResponse:
        return await draft_check(req.text, req.indication, req.before)

    return live


def _from_env() -> tuple[DraftCheckFn, str]:
    target = os.environ.get("TRIALGRAPH_DRAFT_CHECK", "")
    if target:
        module, _, name = target.partition(":")
        return getattr(importlib.import_module(module), name), "live"
    live = _live_w32()
    if live is not None:
        return live, "live"
    return stub_draft_check, "stub"


def make_router(draft_check_fn: DraftCheckFn | None = None, *, source: str | None = None) -> APIRouter:
    if draft_check_fn is None:
        draft_check_fn, source = _from_env()
    source = source or "live"
    router = APIRouter()

    @router.get("/draft-check/preset")
    async def draft_preset() -> dict[str, Any]:
        return {"indication": "ckd", "label": "Chronic kidney disease", "text": CKD_PRESET}

    @router.post("/draft-check")
    async def draft_check(body: DraftCheckRequest) -> dict[str, Any]:
        """Per draft criterion: the parsed reading, the share of precedent trials using it, the threshold
        distribution and the draft's position. Unparsed clauses are listed, never guessed."""
        if not body.text.strip():
            raise HTTPException(422, "Paste the draft's eligibility criteria first.")
        if len(body.text.encode()) > MAX_BYTES:
            raise HTTPException(413, f"The draft is over {MAX_BYTES // 1000} kB. Paste only the eligibility section.")
        if sum(1 for line in body.text.splitlines() if line.strip()) > MAX_LINES:
            raise HTTPException(413, f"The draft has over {MAX_LINES} lines. Paste only the eligibility section.")
        try:
            result = await draft_check_fn(body)
        except LookupError as exc:  # unknown indication (KeyError included)
            raise HTTPException(404, f"No precedent corpus for indication {body.indication!r}.") from exc
        except ValueError as exc:  # the check found nothing to read in the text
            raise HTTPException(422, str(exc)) from exc
        return {**result.model_dump(mode="json"), "source": source}

    return router
