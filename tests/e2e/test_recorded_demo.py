"""Browser tests for the hosted demo (scripts/build_recorded.py): the built static site, served with no API server,
answers from deploy/recorded/ at desktop and phone widths. Skipped unless Playwright and Chrome are installed and a
recording exists:

    PYTHONPATH=<playwright site-packages> .venv/bin/python -m pytest tests/e2e/test_recorded_demo.py -m e2e

With TRIALGRAPH_DEMO_URL set, the same tests run against that deployment instead of a local build.
"""

from __future__ import annotations

import functools
import json
import os
import re
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
RECORDED = ROOT / "deploy" / "recorded"
sys.path.insert(0, str(ROOT / "scripts"))
pytestmark = [pytest.mark.e2e, pytest.mark.skipif(not (RECORDED / "index.json").exists(), reason="no recording")]

SHOWCASE = "Which outcome designation (priority level) is most frequently used in trials using Drug interventions?"
ASK_EXAMPLE = ("Which intervention types appear in both Other Pre Specified outcome designation (priority level) trials "
               "and Primary outcome designation (priority level) trials?")
# Internal names the rendered pages must never show.
TEXT_LEAK = re.compile(r"trialgraph_\w+|neo4j://|bolt://|127\.0\.0\.1|/Users/|graph_rag|hydradb_|namespace|"
                       r"Traceback|undefined|NaN|\[object Object\]")


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    if url := os.environ.get("TRIALGRAPH_DEMO_URL"):  # a deployed copy of this build (checked after promotion)
        yield url.rstrip("/")
        return
    from build_recorded import build

    out = tmp_path_factory.mktemp("site") / "dist"
    build(out)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(out)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(params=[(1280, 900), (390, 844)], ids=["desktop", "phone"])
def page(site, request):
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        w, h = request.param
        pg = browser.new_page(viewport={"width": w, "height": h})
        pg.errors, pg.bad = [], []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.on("console", lambda m: m.type == "error" and pg.errors.append(m.text))
        pg.on("response", lambda r: r.status >= 500 and pg.bad.append(f"{r.status} {r.url}"))
        pg.on("requestfailed", lambda r: pg.errors.append(f"request failed: {r.url} ({r.failure})"))
        pg.site = site
        yield pg
        assert not pg.errors, pg.errors
        assert not pg.bad, pg.bad
        browser.close()


def check_page(pg):
    text = pg.inner_text("body")
    assert not (m := TEXT_LEAK.search(text)), f"internal name on the page: {m.group(0)!r}"
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), "horizontal overflow"


def meta():
    return json.loads((RECORDED / "index.json").read_text())["meta"]


def test_overview_and_banner(page):
    page.goto(page.site + "/#/")
    page.wait_for_selector("#overview-results .result-row.is-graph")
    banner = page.inner_text("#recorded-banner")
    assert "recorded from the live system" in banner and meta()["commit"][:7] in banner
    page.wait_for_function("document.querySelector('#health').textContent === 'Recorded answers'")
    check_page(page)


def test_ask_example_is_labelled(page):
    page.goto(page.site + "/#/ask")
    page.click(f'.preset[data-q="{ASK_EXAMPLE}"]')
    page.wait_for_selector("#answer .recorded-note")
    assert page.is_visible("#answer .final, #answer .reasoning-text")
    assert page.inner_html("#ask-graph").strip()
    check_page(page)


def test_ask_outside_the_recording(page):
    page.goto(page.site + "/#/ask")
    page.fill("#question", "Which trials enrol people over 90 years old with a pet goldfish?")
    page.click("#query-form button[type=submit]")
    page.wait_for_selector("#answer .recorded-miss")
    miss = page.inner_text("#answer")
    assert "recorded" in miss and "make ui" in miss
    assert page.get_attribute("#answer .recorded-miss a", "href") == "https://github.com/Vaibhaav-Tiwari/trial-graph"
    assert not page.query_selector("#answer .final")  # no made-up answer
    check_page(page)


def test_compare_example_link_and_showcase(page):
    page.goto(page.site + "/#/")
    page.click("text=Try a question vector RAG gets wrong")
    page.wait_for_selector("#compare-status .recorded-note")
    page.wait_for_selector("#col-graph .final, #col-graph .reasoning-text")
    page.wait_for_selector("#col-hybrid .final, #col-hybrid .reasoning-text")
    assert page.is_visible("#compare-gold")
    check_page(page)
    page.fill("#compare-question", SHOWCASE)
    page.click("#compare-form button[type=submit]")
    page.wait_for_function(f"decodeURIComponent(location.hash).includes({json.dumps(SHOWCASE)})")
    page.wait_for_selector("#compare-status .recorded-note")
    page.wait_for_selector("#col-graph .final")
    check_page(page)


def test_amendments(page):
    page.goto(page.site + "/#/amendments")
    page.wait_for_selector("#redline h2")
    page.wait_for_selector("#snapshot h2")
    dates = page.query_selector_all("#versions .version")
    if dates:  # the first trial listed has amendment history: every date button reads a recorded redline
        for d in dates[1:]:
            d.click()
            page.wait_for_function("!document.querySelector('#redline').textContent.includes('Reading both dates')")
            assert not page.query_selector("#redline .error, #snapshot .error"), page.inner_text("#redline")
    check_page(page)


def test_protocol_check_preset(page):
    page.goto(page.site + "/#/check")
    page.click("#check-preset")
    if json.loads((RECORDED / "index.json").read_text()).get("check"):
        page.wait_for_selector("#check-results .recorded-note")
        page.wait_for_selector("#check-results .check-row")
    else:  # recorded without the indication node: says so, shows nothing made up
        page.wait_for_selector("#check-results .recorded-miss")
    check_page(page)


def test_benchmark_and_certify(page):
    page.goto(page.site + "/#/benchmark")
    page.wait_for_selector("#bench .result-row.is-graph")
    assert "Compare live" not in page.inner_text("#bench")
    # The accuracy chart at the top: one bar per system plus the labelled v2 rerun, highest first.
    page.wait_for_selector("#bench-chart .bar-row")
    labels = [t.strip() for t in page.locator("#bench-chart .bar-label").all_inner_texts()]
    assert "TrialGraph v1 (published run)" in labels and any(t.startswith("TrialGraph v2") for t in labels)
    values = [float(v.rstrip("%")) for v in page.locator("#bench-chart .bar-value").all_inner_texts()]
    assert values == sorted(values, reverse=True)
    check_page(page)
    # Read-only: no write action is offered.
    page.goto(page.site + "/#/ask")
    page.click(f'.preset[data-q="{ASK_EXAMPLE}"]')
    page.wait_for_selector("#answer .recorded-note")
    page.click("#view-ask .edge-list summary")
    page.evaluate("document.querySelectorAll('#path details').forEach((d) => { d.open = true; })")
    assert "turned off on this public demo" in page.inner_text("#signoff-note")
    assert page.query_selector_all("#path .edge"), "no edges shown"
    assert not page.query_selector_all("button.certify, .certify")


def test_overview_landing_judges_and_pickers(page):
    """Site rework: plain value proposition, numbers from the results files, a judges' guide that says what this
    deployment is, and question pickers that offer only questions this recording answers."""
    page.goto(page.site + "/#/")
    page.wait_for_selector('[data-stat="test"]')
    assert "876 real kidney-disease trials" in page.inner_text("#overview-title")
    page.wait_for_function("document.querySelector('[data-stat-label=\"test\"]').textContent.includes('of 173')")
    assert "recorded answers" in page.inner_text("#judges-mode")
    nav = [t.strip() for t in page.locator(".site-nav a").all_inner_texts()]
    assert nav == ["Overview", "Protocol check", "Amendments", "Ask", "Compare", "Benchmark"]
    check_page(page)
    page.goto(page.site + "/#/compare")
    big = []  # the picker must not download the 4.7 MB results file
    page.on("request", lambda r: r.url.split("?")[0].endswith("/reports/eval_results.json") and big.append(r.url))
    page.click("#view-compare .picker summary")
    page.wait_for_selector("#view-compare .picker-item")
    note = page.inner_text("#view-compare .picker-note")
    items = page.locator("#view-compare .picker-item").count()
    assert "have recorded comparisons" in note and 0 < items < 347, note
    assert not big, big
    page.locator("#view-compare .picker-item").first.click()  # a listed question really answers
    page.wait_for_selector("#col-graph .final, #col-graph .reasoning-text")
    check_page(page)
