"""Every local asset web/index.html loads is tracked in git: a global gitignore (`vendor/`) once dropped the vendored
libraries silently, so the tour and tooltips worked only on the author's disk."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_local_asset_in_index_html_is_tracked():
    html = (ROOT / "web" / "index.html").read_text()
    refs = {m for m in re.findall(r'(?:src|href)="([^"#:]+)"', html) if not m.startswith(("/", "data:"))}
    assert {"vendor/driver.iife.js", "vendor/driver.css", "vendor/floating-ui.dom.umd.min.js"} <= refs
    tracked = set(subprocess.run(["git", "ls-files", "web"], cwd=ROOT, capture_output=True, text=True,
                                 check=True).stdout.split())
    missing = sorted(r for r in refs if f"web/{r}" not in tracked)
    assert missing == [], f"referenced by web/index.html but not in git: {missing}"


def test_vendored_libraries_keep_their_licenses():
    tracked = subprocess.run(["git", "ls-files", "web/vendor"], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.split()
    assert {"web/vendor/LICENSE-driver.js", "web/vendor/LICENSE-floating-ui"} <= set(tracked)
