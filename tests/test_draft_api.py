"""POST /draft-check: request validation, source labelling, the stub sample's consistency, and live wiring."""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from trialgraph import draft_api
from trialgraph.api import create_app
from trialgraph.compare import HybridBaseline, RequestGuard
from trialgraph.config import Settings
from trialgraph.contracts import DraftCheckRequest, parse_constraint_name


def make(draft_check_fn=None):
    return create_app(settings=Settings(), graphs=NS(), answer_fn=lambda *a, **k: None,
                      options_lookup=lambda q: None, hybrid=HybridBaseline(lambda: (None, 0), lambda: None),
                      guard=RequestGuard(0, 0), draft_check_fn=draft_check_fn)


def test_stub_is_labelled_and_shaped_like_the_contract(monkeypatch):
    import sys

    monkeypatch.delenv("TRIALGRAPH_DRAFT_CHECK", raising=False)
    monkeypatch.setitem(sys.modules, "trialgraph.draft_check", None)  # W3.2 not installed: the stub answers
    with TestClient(make()) as c:
        r = c.post("/draft-check", json={"indication": "ckd", "text": draft_api.CKD_PRESET})
    body = r.json()
    assert r.status_code == 200 and body["source"] == "stub"
    assert body["coverage"]["total"] == 876 and body["unparsed"]
    assert {c["draft"]["parse_status"] for c in body["criteria"]} == {"parsed"}


def test_stub_positions_agree_with_their_distributions():
    """The sample must not show numbers its own rows contradict (same rule as draft_check.position)."""
    resp = draft_api.stub_response(DraftCheckRequest(indication="ckd", text="x"))
    for c in resp.criteria:
        if not c.distribution:
            continue
        family = "lower" if c.draft.operator in (">", ">=") else "upper"
        stricter = looser = total = 0
        for r in c.distribution:
            v = parse_constraint_name(r.key)[3]
            total += int(r.value)
            if v == c.draft.value:
                continue
            tighter = c.draft.value > v if family == "lower" else c.draft.value < v
            stricter += int(r.value) if tighter else 0
            looser += 0 if tighter else int(r.value)
        assert c.position.comparable == total
        assert c.position.stricter_than == pytest.approx(stricter / total, abs=1e-3)
        assert c.position.looser_than == pytest.approx(looser / total, abs=1e-3)


def test_empty_draft_is_rejected():
    with TestClient(make()) as c:
        r = c.post("/draft-check", json={"indication": "ckd", "text": "   "})
    assert r.status_code == 422 and "Paste" in r.json()["detail"]


def test_live_function_is_called_and_labelled_live():
    seen = []

    async def live(req: DraftCheckRequest):
        seen.append(req)
        return draft_api.stub_response(req)

    with TestClient(make(live)) as c:
        body = c.post("/draft-check", json={"indication": "ckd", "text": "eGFR >= 30", "before": "2020-01-01"}).json()
    assert body["source"] == "live"
    assert seen[0].text == "eGFR >= 30" and str(seen[0].before) == "2020-01-01"


def test_unknown_indication_is_404():
    async def live(req):
        raise LookupError(f"no indication {req.indication!r}")

    with TestClient(make(live)) as c:
        r = c.post("/draft-check", json={"indication": "nope", "text": "x"})
    assert r.status_code == 404 and "nope" in r.json()["detail"]


def test_key_error_is_404_and_value_error_is_422():
    async def unknown(req):
        raise KeyError(req.indication)

    async def nothing(req):
        raise ValueError("No criteria found in the draft text.")

    with TestClient(make(unknown)) as c:
        assert c.post("/draft-check", json={"indication": "xyz", "text": "x"}).status_code == 404
    with TestClient(make(nothing)) as c:
        r = c.post("/draft-check", json={"indication": "ckd", "text": "x"})
    assert r.status_code == 422 and "No criteria" in r.json()["detail"]


def test_oversized_drafts_are_413():
    with TestClient(make()) as c:
        big = c.post("/draft-check", json={"indication": "ckd", "text": "x" * 50_001})
        long = c.post("/draft-check", json={"indication": "ckd", "text": "\n".join(["* a"] * 201)})
    assert big.status_code == 413 and long.status_code == 413


def test_w32_entry_point_is_adapted_when_installed(monkeypatch):
    import sys
    import types

    calls = []

    async def draft_check(draft_text, indication="ckd", before=None):
        calls.append((draft_text, indication, before))
        return draft_api.stub_response(DraftCheckRequest(indication=indication, text=draft_text))

    monkeypatch.delenv("TRIALGRAPH_DRAFT_CHECK", raising=False)
    monkeypatch.setitem(sys.modules, "trialgraph.draft_check", types.SimpleNamespace(draft_check=draft_check))
    with TestClient(make()) as c:
        body = c.post("/draft-check", json={"indication": "ckd", "text": "eGFR >= 30"}).json()
    assert body["source"] == "live" and calls == [("eGFR >= 30", "ckd", None)]


def test_preset_endpoint():
    with TestClient(make()) as c:
        p = c.get("/draft-check/preset").json()
    assert p["indication"] == "ckd" and "Inclusion Criteria" in p["text"] and "Exclusion Criteria" in p["text"]


def test_env_var_selects_a_live_function(monkeypatch):
    monkeypatch.setenv("TRIALGRAPH_DRAFT_CHECK", "trialgraph.draft_api:stub_draft_check")
    with TestClient(make()) as c:
        body = c.post("/draft-check", json={"indication": "ckd", "text": "eGFR >= 30"}).json()
    assert body["source"] == "live"
