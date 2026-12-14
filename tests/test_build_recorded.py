"""scripts/build_recorded.py: the hosted build refuses to ship an index.html that loads files it does not have."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_recorded import missing_assets


def test_missing_assets_names_local_files_index_html_loads_but_the_build_lacks(tmp_path):
    (tmp_path / "index.html").write_text(
        '<link rel="stylesheet" href="style.css"><link rel="stylesheet" href="vendor/driver.css">'
        '<link rel="icon" href="data:image/svg+xml,x"><a href="#/ask">Ask</a><a href="https://example.org/">x</a>'
        '<script src="app.js?v=2"></script><script src="/vendor/driver.iife.js"></script>')
    (tmp_path / "style.css").write_text("")
    (tmp_path / "app.js").write_text("")
    assert missing_assets(tmp_path) == ["vendor/driver.css", "vendor/driver.iife.js"]
    (tmp_path / "vendor").mkdir()
    for name in ("driver.css", "driver.iife.js"):
        (tmp_path / "vendor" / name).write_text("")
    assert missing_assets(tmp_path) == []


def test_bust_cache_tags_local_scripts_and_styles_with_their_content_hash(tmp_path):
    from build_recorded import bust_cache

    (tmp_path / "index.html").write_text(
        '<link rel="stylesheet" href="style.css"><link rel="icon" href="data:image/svg+xml,x">'
        '<script src="app.js"></script><script src="https://cdn.example.org/x.js"></script><a href="#/ask">Ask</a>')
    (tmp_path / "style.css").write_text("a{}")
    (tmp_path / "app.js").write_text("1")
    bust_cache(tmp_path)
    html = (tmp_path / "index.html").read_text()
    assert 'href="style.css?v=' in html and 'src="app.js?v=' in html
    assert 'src="https://cdn.example.org/x.js"' in html and 'href="data:image/svg+xml,x"' in html and 'href="#/ask"' in html
    before = html
    (tmp_path / "app.js").write_text("2")  # a changed file gets a new URL
    (tmp_path / "index.html").write_text(before.replace(before[before.index("app.js?v="):].split('"')[0], "app.js"))
    bust_cache(tmp_path)
    assert (tmp_path / "index.html").read_text() != before
