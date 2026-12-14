"""POST /draft-check: how precedent trials in an indication use each criterion of a pasted draft (Shape A W4).

The check itself is W3.2's ``trialgraph.draft_check.check_request`` (aggregation over the indication namespace,
read-only). This module is only the HTTP edge: it validates the request, calls the check and returns the
``DraftCheckResponse`` as is. Tests inject another function with ``create_app(draft_check_fn=...)``.

Errors: an empty draft is 422; an unknown indication (``KeyError``/``LookupError``) is 404; ``ValueError`` from the
check is 422; an unreachable or unconfigured indication graph (``OSError``, ``SelfGraphError``) is 503 (cause
logged, not shown); a
``RuntimeError`` (W3.2's guard against counts that disagree, e.g. while the indication graph is
being rebuilt) is 503 with its message; a draft over 50 kB or 200 lines is 413.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from selfgraph.errors import SelfGraphError

from trialgraph.contracts import DraftCheckRequest, DraftCheckResponse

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

MAX_BYTES = 50_000
MAX_LINES = 200


async def live_draft_check(req: DraftCheckRequest) -> DraftCheckResponse:
    """W3.2's check, imported on first use so the API starts without the indication node."""
    from trialgraph.draft_check import check_request

    return await check_request(req)


def make_router(draft_check_fn: DraftCheckFn | None = None, *, guard: Any | None = None) -> APIRouter:
    """``guard``: the app's RequestGuard; a draft check makes no LLM call, so only its rate limit applies."""
    draft_check_fn = draft_check_fn or live_draft_check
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
        if guard is not None:
            guard.check_rate()  # rate only: a draft check makes no model call, so the spend cap does not apply
        try:
            result = await draft_check_fn(body)
        except LookupError as exc:  # unknown indication (KeyError included)
            raise HTTPException(404, f"No precedent corpus for indication {body.indication!r}.") from exc
        except ValueError as exc:  # the check found nothing to read in the text
            raise HTTPException(422, str(exc)) from exc
        except (OSError, SelfGraphError) as exc:  # the indication graph is down or not configured
            log.warning("draft check could not reach the indication graph: %s", exc)
            raise HTTPException(503, "The precedent graph for this indication is not reachable, so the draft "
                                     "was not checked. Try again in a minute.") from exc
        except RuntimeError as exc:  # W3.2's consistency guard: counts disagreed between its queries
            log.warning("draft check refused inconsistent counts: %s", exc)
            raise HTTPException(503, "The precedent data returned inconsistent counts (it may be changing while "
                                     "it is rebuilt), so no result is shown. Try again in a minute.") from exc
        return result.model_dump(mode="json")

    return router
