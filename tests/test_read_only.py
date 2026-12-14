"""Public-demo settings: read-only mode turns sign-off off, and /draft-check is rate-limited."""

from __future__ import annotations

from fastapi.testclient import TestClient
from test_api import FakeGraph, Handles, _seed

from trialgraph.api import create_app
from trialgraph.compare import HybridBaseline, RequestGuard
from trialgraph.config import Settings


def make(tmp_path, *, read_only=None, guard=None, draft_check_fn=None):
    eval_g, review_g = FakeGraph("trialgraph_eval", read_only=True), FakeGraph("trialgraph_review")
    _seed(eval_g)
    app = create_app(settings=Settings(data_dir=tmp_path, reports_dir=tmp_path), graphs=Handles(eval_g, review_g),
                     answer_fn=lambda *a, **k: None, options_lookup=lambda q: None,
                     hybrid=HybridBaseline(lambda: (None, 0), lambda: None), guard=guard or RequestGuard(0, 0),
                     draft_check_fn=draft_check_fn, read_only=read_only)
    return app, eval_g, review_g


def test_read_only_refuses_certify_and_writes_nothing(tmp_path):
    app, eval_g, review_g = make(tmp_path, read_only=True)
    with TestClient(app) as c:
        r = c.post("/certify", json={"relation_id": "relation:4", "by": "someone"})
        health = c.get("/health").json()
    assert r.status_code == 403 and "turned off" in r.json()["detail"]
    assert review_g.writes == 0 and eval_g.writes == 0
    assert health["read_only"] is True


def test_read_only_comes_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIALGRAPH_READ_ONLY", "1")
    app, _, review_g = make(tmp_path)
    with TestClient(app) as c:
        assert c.post("/certify", json={"relation_id": "relation:4"}).status_code == 403
    monkeypatch.setenv("TRIALGRAPH_READ_ONLY", "0")
    app, _, review_g = make(tmp_path)
    with TestClient(app) as c:
        assert c.post("/certify", json={"relation_id": "relation:4"}).status_code == 200
    assert review_g.writes > 0


def test_draft_check_is_rate_limited(tmp_path):
    async def check(req):
        from test_draft_api import response

        return response(req)

    app, _, _ = make(tmp_path, guard=RequestGuard(2, 0), draft_check_fn=check)
    with TestClient(app) as c:
        codes = [c.post("/draft-check", json={"indication": "ckd", "text": "eGFR >= 25"}).status_code
                 for _ in range(3)]
    assert codes == [200, 200, 429]


def test_ui_hides_certify_in_read_only_mode():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "web" / "app.js").read_text()
    assert "READ_ONLY = Boolean(h.read_only)" in js and "Sign-off off on this demo" in js




def test_image_installs_like_make_setup():
    """The image must match `make setup`: locked versions and the patched SelfGraph (the compose stack's
    seed-ind job writes to the indication node, which refuses stock SelfGraph)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    docker = (root / "Dockerfile").read_text()
    assert "uv pip sync --system --no-cache requirements.lock" in docker
    assert "python scripts/patch_selfgraph.py --check" in docker and "COPY patches ./patches" in docker
    ignored = {line.strip().rstrip("/") for line in (root / ".dockerignore").read_text().splitlines()}
    assert not {"patches", "requirements.lock", "scripts"} & ignored


def test_app_container_sees_the_version_histories():
    """Review on #44: Protocol check's coverage labels read TRIALGRAPH_HISTORY_DIR, whose default is a developer's
    home directory; the app service must set an in-container path and mount the fetched histories there."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[1] / "docker-compose.deploy.yml").read_text()
    app = compose[compose.index("\n  app:"):compose.index("\n  seed:")]
    assert "TRIALGRAPH_HISTORY_DIR: /app/data/ctgov/history" in app
    assert "TRIALGRAPH_SNAPSHOT_ROOT: /app/data/ctgov/snapshots" in app
    assert "${DATA_INPUTS_DIR:-./data}/ctgov/history:/app/data/ctgov/history:ro" in app
