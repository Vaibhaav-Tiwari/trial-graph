"""web/strip.js: merging same-value thresholds on the Protocol check strip is display-only (runs in Node)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STRIP = Path(__file__).resolve().parents[1] / "web" / "strip.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

DIST = [
    {"key": "egfr|inclusion|>=|25|mL/min/1.73m2", "value": 40, "members": ["NCT00000001", "NCT00000002"]},
    {"key": "egfr|inclusion|>|25|mL/min/1.73m2", "value": 12, "members": ["NCT00000003"]},
    {"key": "egfr|inclusion|>=|30|mL/min/1.73m2", "value": 3, "members": ["NCT00000004"]},
]


def run_node(expr: str):
    script = f"const S = require({json.dumps(str(STRIP))}); const D = {json.dumps(DIST)}; " \
             f"process.stdout.write(JSON.stringify({expr}));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_merged_point_lists_each_operator_with_its_own_count():
    pts = run_node("S.mergeByValue(D).map(p => ({value: p.value, n: p.n, label: S.partsLabel(p), "
                   "parts: p.parts.map(x => ({op: x.op, n: x.n, members: x.row.members}))}))")
    assert [p["value"] for p in pts] == [25, 30]
    at25 = pts[0]
    assert at25["label"] == "≥ 25 mL/min/1.73m2: 40 trials; > 25 mL/min/1.73m2: 12 trials"
    assert at25["n"] == 52  # the point's size; the per-operator counts stay as the API gave them
    assert at25["parts"] == [{"op": ">=", "n": 40, "members": ["NCT00000001", "NCT00000002"]},
                             {"op": ">", "n": 12, "members": ["NCT00000003"]}]
    assert pts[1]["label"] == "≥ 30 mL/min/1.73m2: 3 trials"


def test_strip_js_is_loaded_and_used_by_the_page():
    web = STRIP.parent
    assert '<script src="strip.js"></script>' in (web / "index.html").read_text()
    js = (web / "app.js").read_text()
    assert "Strip.mergeByValue(c.distribution)" in js and "Strip.partsLabel(p)" in js
