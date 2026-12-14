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


def test_draft_check_is_not_blocked_by_the_spend_cap(tmp_path):
    """Review on #44: a draft check makes no model call, so a spent cap must not take Protocol check down."""

    async def check(req):
        from test_draft_api import response

        return response(req)

    guard = RequestGuard(0, 5.0)
    guard.spent_usd = 7.5  # /query, /compare and /query/stream have spent past the cap
    app, _, _ = make(tmp_path, guard=guard, draft_check_fn=check)
    with TestClient(app) as c:
        assert c.post("/draft-check", json={"indication": "ckd", "text": "eGFR >= 25"}).status_code == 200
        assert c.post("/query", json={"question": "Which trials?"}).status_code == 429  # model endpoints stop


def test_coverage_defaults_follow_the_data_dir_not_a_home_directory(monkeypatch, tmp_path):
    from pathlib import Path

    from trialgraph import coverage
    from trialgraph.config import REPO_ROOT

    for var in ("TRIALGRAPH_HISTORY_DIR", "TRIALGRAPH_SNAPSHOT_ROOT", "TRIALGRAPH_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    assert coverage.default_history_dir() == REPO_ROOT / "data" / "ctgov" / "history"
    assert coverage.default_snapshot_root() == REPO_ROOT / "data" / "ctgov" / "snapshots"
    # Review on #44: the reader's default must be where `make snapshot` writes.
    from trialgraph.config import Settings
    from trialgraph.snapshots import snapshot_root

    assert coverage.default_snapshot_root() == snapshot_root(Settings.from_env())
    monkeypatch.setenv("TRIALGRAPH_DATA_DIR", str(tmp_path))
    assert coverage.default_history_dir() == tmp_path / "ctgov" / "history"
    monkeypatch.setenv("TRIALGRAPH_HISTORY_DIR", "/srv/h")
    monkeypatch.setenv("TRIALGRAPH_SNAPSHOT_ROOT", "/srv/s")
    assert (coverage.default_history_dir(), coverage.default_snapshot_root()) == (Path("/srv/h"), Path("/srv/s"))


def test_no_code_default_points_into_a_home_directory():
    """Defaults must work on a judge's fresh clone; examples in docstrings and comments may mention paths."""
    import ast
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    bad = []
    for path in [*(root / "src").rglob("*.py"), *(root / "scripts").glob("*.py")]:
        tree = ast.parse(path.read_text())
        docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                      if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                      and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
                    and re.match(r"^(/Users/|/home/|~/)", node.value)):
                bad.append(f"{path.relative_to(root)}:{node.lineno}: {node.value}")
    assert bad == []


def test_seed_ind_writes_the_criteria_protocol_check_needs():
    """Review on #44: trial records alone leave Protocol check with "no precedents" for every criterion; the
    seed job must also run criteria_ingest, and pick the criteria file before writing anything."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[1] / "docker-compose.deploy.yml").read_text()
    job = compose[compose.index("\n  seed-ind:"):]
    ingest = job.index('python -m trialgraph.ingest --indication "$$IND"')
    criteria = job.index('python -m trialgraph.criteria_ingest --indication "$$IND" --criteria "$$crit"')
    assert job.index("_criteria_*.json") < ingest < criteria


def test_build_context_carries_only_tracked_histories_and_no_daily_snapshots():
    """Review on #44: the image must not grow with `make fetch-data` / `make snapshot` output on the host. The
    histories kept in the build context are exactly the ones git tracks."""
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    lines = [line.strip() for line in (root / ".dockerignore").read_text().splitlines()]
    assert "data/ctgov/history/*" in lines
    assert {"data/ctgov/snapshots/*/", "data/ctgov/snapshots/latest.json"} <= set(lines)
    kept = {line[len("!data/ctgov/history/"):] for line in lines if line.startswith("!data/ctgov/history/")}
    tracked = subprocess.run(["git", "ls-files", "data/ctgov/history"], cwd=root, capture_output=True, text=True,
                             check=True).stdout.split()
    assert kept == {path.split("/")[3] for path in tracked}


def test_deploy_md_local_test_exports_its_variables_once():
    """Review on #44: inline `VAR=... cmd` applied only to the first command; later commands fell back to
    deploy.env's paths and port and recreated the stack there."""
    import re
    from pathlib import Path

    doc = (Path(__file__).resolve().parents[1] / "DEPLOY.md").read_text()
    block = doc[doc.index("## Local test of the full stack"):]
    block = block[block.index("```bash"):block.index("```", block.index("```bash") + 7)]
    assert "export DEPLOY_PROJECT=tg-deploy-test DEPLOY_DATA_DIR=/tmp/tg-deploy APP_PORT=18000" in block
    assert not re.search(r"^\s*(DEPLOY_PROJECT|DEPLOY_DATA_DIR|APP_PORT)=\S+ .*docker compose", block, re.MULTILINE)
    assert " -p " not in block
