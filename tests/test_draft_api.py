"""POST /draft-check: the HTTP edge over W3.2's check_request (validation, error mapping, pass-through)."""

from __future__ import annotations

from types import SimpleNamespace as NS

from fastapi.testclient import TestClient

from trialgraph import draft_api
from trialgraph.api import create_app
from trialgraph.compare import HybridBaseline, RequestGuard
from trialgraph.config import Settings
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

EGFR = "mL/min/1.73m2"


def response(req: DraftCheckRequest) -> DraftCheckResponse:
    """A small DraftCheckResponse with one parsed eGFR criterion and one unparsed clause."""
    ev = Evidence(nct_id="draft", quote="eGFR of 25 mL/min/1.73 m2 or more", section="Draft")
    egfr = CriterionProps(kind="inclusion", category="lab", parse_status="parsed", confidence=1.0,
                          variable="egfr", operator=">=", value=25.0, unit=EGFR, parser="rules", evidence=ev)
    dist = [AggRow(key=f"egfr|inclusion|>=|{v}|{EGFR}", value=len(m), members=m)
            for v, m in (("15", ["NCT00000001"]), ("25", ["NCT00000002", "NCT00000003"]), ("30", ["NCT00000004"]))]
    share = AggRow(key="uses", value=4, members=[f"NCT0000000{i}" for i in range(1, 5)])
    return DraftCheckResponse(
        indication=req.indication, before=req.before,
        coverage=Coverage(full_history=0, snapshots_since=10, current_only=0, total=10),
        criteria=[CriterionResult(draft=egfr, share=share, of_trials=10, distribution=dist,
                                  position=DraftPosition(stricter_than=0.25, looser_than=0.25, comparable=4),
                                  amendments=[], query_ids=["share", "distribution"])],
        unparsed=["Type 1 diabetes"], elapsed_ms=1.0)


def make(draft_check_fn=None):
    return create_app(settings=Settings(), graphs=NS(), answer_fn=lambda *a, **k: None,
                      options_lookup=lambda q: None, hybrid=HybridBaseline(lambda: (None, 0), lambda: None),
                      guard=RequestGuard(0, 0), draft_check_fn=draft_check_fn)


def test_default_calls_w32_check_request_and_returns_its_response(monkeypatch):
    import trialgraph.draft_check

    seen = []

    async def check_request(req):
        seen.append(req)
        return response(req)

    monkeypatch.setattr(trialgraph.draft_check, "check_request", check_request)
    with TestClient(make()) as c:
        r = c.post("/draft-check", json={"indication": "ckd", "text": "eGFR >= 25", "before": "2020-01-01"})
    body = r.json()
    assert r.status_code == 200
    assert body == response(seen[0]).model_dump(mode="json")  # passed through unchanged, no extra fields
    assert seen[0].text == "eGFR >= 25" and str(seen[0].before) == "2020-01-01"


def test_empty_draft_is_rejected():
    with TestClient(make(lambda req: None)) as c:
        r = c.post("/draft-check", json={"indication": "ckd", "text": "   "})
    assert r.status_code == 422 and "Paste" in r.json()["detail"]


def test_unknown_indication_is_404():
    async def unknown(req):
        raise KeyError(req.indication)

    async def lookup(req):
        raise LookupError(req.indication)

    for fn in (unknown, lookup):
        with TestClient(make(fn)) as c:
            r = c.post("/draft-check", json={"indication": "nope", "text": "x"})
        assert r.status_code == 404 and "nope" in r.json()["detail"]


def test_value_error_is_422_with_its_message():
    async def nothing(req):
        raise ValueError("No criteria found in the draft text.")

    with TestClient(make(nothing)) as c:
        r = c.post("/draft-check", json={"indication": "ckd", "text": "x"})
    assert r.status_code == 422 and "No criteria" in r.json()["detail"]


def test_oversized_drafts_are_413():
    async def never(req):
        raise AssertionError("the check must not run for an oversized draft")

    with TestClient(make(never)) as c:
        big = c.post("/draft-check", json={"indication": "ckd", "text": "x" * 50_001})
        long = c.post("/draft-check", json={"indication": "ckd", "text": "\n".join(["* a"] * 201)})
    assert big.status_code == 413 and long.status_code == 413


def test_preset_endpoint():
    with TestClient(make()) as c:
        p = c.get("/draft-check/preset").json()
    assert p["indication"] == "ckd" and p["text"] == draft_api.CKD_PRESET
    assert "Inclusion Criteria" in p["text"] and "Exclusion Criteria" in p["text"]


def test_inconsistent_counts_are_503_with_the_guard_message():
    async def guard(req):
        raise RuntimeError("age/inclusion: 37 comparable trials exceed 36 trials using the variable")

    with TestClient(make(guard)) as c:
        r = c.post("/draft-check", json={"indication": "ckd", "text": "Age 18 or older"})
    assert r.status_code == 503 and "inconsistent counts" in r.json()["detail"] and "exceed" not in r.json()["detail"]


def test_unreachable_indication_graph_is_503_never_a_stub():
    from selfgraph.errors import StoreError

    for exc in (ConnectionRefusedError("connection refused on 7688"), StoreError("HydraDB unavailable")):
        async def down(req, exc=exc):
            raise exc

        with TestClient(make(down)) as c:
            r = c.post("/draft-check", json={"indication": "ckd", "text": "Age 18 or older"})
        assert r.status_code == 503 and "not reachable" in r.json()["detail"]
        assert "criteria" not in r.json()
