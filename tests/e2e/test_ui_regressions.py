"""Browser regression tests for QA phase 1 UI defects (D1, D2, D3, D4, D6, D11, D12), against the real web app
served by create_app with fake answers. Skipped unless Playwright and Chrome are installed:

    PYTHONPATH=<playwright site-packages> .venv/bin/python -m pytest tests/e2e -m e2e
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from types import SimpleNamespace as NS

import pytest

pw = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from trialgraph.api import BenchmarkOptions, create_app
from trialgraph.compare import HybridBaseline, RequestGuard
from trialgraph.config import Settings
from trialgraph.models import GraphAnswer
from trialgraph.public_errors import QuerySlots

pytestmark = pytest.mark.e2e
Q = "Which outcome designation (priority level) is most frequently used in trials using Drug interventions?"
TF_Q = "Is the first trial adult-eligible?"


async def _done(v):
    return v


class Graphs:
    def __init__(self, state):
        self.state = state
        self.review = None
        self.eval = NS(entities=NS(list=self._list))

    async def _list(self, **kw):
        if self.state["graph_down"]:
            raise OSError("Couldn't connect to neo4j://127.0.0.1:7699")
        return NS(items=[], next_cursor=None)


class Hybrid(HybridBaseline):
    def __init__(self, state, build_s):
        def build():
            time.sleep(build_s)
            if state.get("index_fails"):
                raise RuntimeError("reports/eval_results.json is missing")
            return NS(chunks=[NS(nct_id=f"NCT{i}") for i in range(13)]), 1649

        super().__init__(build, lambda: None)
        self.state = state

    async def answer(self, question, options):
        await asyncio.sleep(0.2)
        if self.state.get("hybrid_fails"):
            raise RuntimeError("model exploded")
        return {"answer": "ANSWER: PRIMARY", "final_answer": "PRIMARY", "abstained": False, "citations": [],
                "trials_covered": [], "retrieved_tokens": 10, "latency_ms": 200, "cost_usd": 0.0}


def serve(*, build_s=0.0, warm=True, key="test-key", **state):
    state = {"graph_down": False, "calls": 0, **state}

    async def answer_fn(question, *, as_of=None, options=None):
        state["calls"] += 1
        if state["graph_down"]:
            raise OSError("Couldn't connect to neo4j://127.0.0.1:7699")
        await asyncio.sleep(state.get("answer_s", 0.3))
        text = "ANSWER: t, t" if question == TF_Q else "ANSWER: SECONDARY"
        computed = None if question == TF_Q else {
            "intent": "rank", "template_ids": ["outcome_designations"], "answer": "Secondary",
            "rows": [{"label": "Secondary", "value": 61, "members": ["NCT00000001", "NCT00000002"]}]}
        return GraphAnswer(answer=text, retrieved_tokens=10, latency_ms=300, computed=computed,
                           trials_in_context=["NCT00000001", "NCT00000002"] if computed else [])

    opts = BenchmarkOptions.from_items([
        {"question": Q, "id": "fc6f7c80b45826f5", "gold": "Secondary", "options": ["PRIMARY", "SECONDARY"]},
        {"question": TF_Q, "id": "tf00000000000000", "gold": "t", "options": ["t", "f"]}])
    hybrid = Hybrid(state, build_s)
    if warm:
        hybrid.start()
    async def no_draft_check(req):  # never reach the indication node from a test server
        raise OSError("indication graph disabled in this test")

    app = create_app(draft_check_fn=no_draft_check, settings=Settings(llm_api_key=key), graphs=Graphs(state), answer_fn=answer_fn, options_lookup=opts,
                     hybrid=hybrid, guard=RequestGuard(0, 0), slots=QuerySlots(2, 1))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", state, server


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        yield b
        b.close()


def page_at(browser, url):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.goto(url)
    return page


def submit_compare(page, question=Q):
    page.fill("#compare-question", question)
    page.click("#compare-form button[type=submit]")


DONE = """() => { const b = document.querySelector('#compare-form button[type=submit]');
  const st = document.querySelector('#compare-status');
  return !b.dataset.running && (st.hidden || !!st.querySelector('.error')); }"""


def wait_compare_done(page, timeout=60000):
    page.wait_for_timeout(500)  # the run starts on the hashchange tick after the click
    page.wait_for_function(DONE, timeout=timeout)


# D1: a cold start waits for the index (longer than the old 30 s budget is simulated by 8 s here) and finishes.
def test_d1_cold_compare_waits_for_the_index_and_finishes(browser):
    url, _state, server = serve(build_s=8, warm=False)
    page = page_at(browser, f"{url}/#/compare")
    submit_compare(page)
    page.wait_for_selector("#compare-status:not([hidden]) >> text=Preparing the comparison index")
    assert page.is_hidden("#compare-columns")
    wait_compare_done(page)
    assert "SECONDARY" in page.inner_text("#col-graph") and "PRIMARY" in page.inner_text("#col-hybrid")
    assert page.is_hidden("#compare-status") and "Baseline" not in page.inner_text("body")
    server.should_exit = True


# D2: clicking Compare again with the same text sends a new request.
def test_d2_same_question_can_be_resubmitted(browser):
    url, state, server = serve()
    page = page_at(browser, f"{url}/#/compare")
    submit_compare(page)
    wait_compare_done(page)
    first = state["calls"]
    page.click("#compare-form button[type=submit]")
    page.wait_for_timeout(300)
    wait_compare_done(page)
    assert state["calls"] == first + 1
    server.should_exit = True


# D4: one side failing shows its own error; the other side keeps its answer.
def test_d4_each_column_shows_its_own_result(browser):
    url, _state, server = serve(hybrid_fails=True)
    page = page_at(browser, f"{url}/#/compare")
    submit_compare(page)
    wait_compare_done(page)
    assert "SECONDARY" in page.inner_text("#col-graph")
    assert page.locator("#col-hybrid .error").count() == 1 and page.locator("#col-graph .error").count() == 0
    assert "model exploded" not in page.inner_text("body")
    server.should_exit = True


# D11: graph offline -> Compare shows the real cause, not the index; recovers by itself when the graph returns.
def test_d11_graph_offline_names_the_real_cause_and_recovers(browser):
    url, state, server = serve(graph_down=True)
    page = page_at(browser, f"{url}/#/compare")
    submit_compare(page)
    page.wait_for_selector("#compare-status >> text=graph database is not responding")
    body = page.inner_text("body")
    assert "index" not in page.inner_text("#compare-status") and "neo4j://" not in body
    state["graph_down"] = False
    wait_compare_done(page, timeout=20000)
    assert "SECONDARY" in page.inner_text("#col-graph")
    server.should_exit = True


# D3: Ask locks while in flight; three clicks send one request.
def test_d3_ask_is_locked_while_answering(browser):
    url, state, server = serve(answer_s=2)
    page = page_at(browser, f"{url}/#/ask")
    page.fill("#question", Q)
    btn = page.locator("#query-form button[type=submit]")
    btn.click()
    assert btn.is_disabled()
    for _ in range(2):
        btn.click(force=True, timeout=500, no_wait_after=True)
    page.wait_for_selector("#metrics:not(.hidden)", timeout=20000)
    assert state["calls"] == 1 and not btn.is_disabled()
    server.should_exit = True


# D6: t/f benchmark answers read as words.
def test_d6_true_false_answers_read_as_words(browser):
    url, _state, server = serve()
    page = page_at(browser, f"{url}/#/ask")
    page.fill("#question", TF_Q)
    page.click("#query-form button[type=submit]")
    page.wait_for_selector("#metrics:not(.hidden)", timeout=20000)
    final = page.inner_text("#answer .final-text")
    assert final == "Yes, Yes", final
    assert "(t)" not in page.inner_text("#answer")
    server.should_exit = True


# D12: graph offline -> Amendments shows a readable error and disables its controls.
def test_d12_amendments_error_state(browser):
    url, _state, server = serve(graph_down=True)
    page = page_at(browser, f"{url}/#/amendments")
    page.wait_for_selector("#redline .error")
    text = page.inner_text("#redline")
    assert "not responding" in text and "500" not in text and "neo4j://" not in text
    assert page.locator("#run-diff").is_disabled()
    server.should_exit = True


# D14: while one comparison waits for the index, the button is free and a different question supersedes it.
def test_d14_new_question_supersedes_a_waiting_one(browser):
    url, _state, server = serve(build_s=6, warm=False)
    page = page_at(browser, f"{url}/#/compare")
    submit_compare(page)
    page.wait_for_selector("#compare-status:not([hidden]) >> text=Preparing the comparison index")
    assert not page.locator("#compare-form button[type=submit]").is_disabled()
    submit_compare(page, TF_Q)
    wait_compare_done(page)
    assert page.input_value("#compare-question") == TF_Q
    assert "Yes, Yes" in page.inner_text("#col-graph")  # the newer question's answer is the one shown
    server.should_exit = True


# D10: no model key -> Ask and Compare are disabled with the reason on screen.
def test_d10_no_key_disables_answers_with_a_reason(browser):
    url, state, server = serve(key=None)
    for route, form in (("ask", "#query-form"), ("compare", "#compare-form")):
        page = page_at(browser, f"{url}/#/{route}")
        page.wait_for_selector(f"{form} .key-note:not([hidden])")
        assert page.locator(f"{form} button[type=submit]").is_disabled()
        assert "no language model key" in page.inner_text(f"{form} .key-note")
    assert state["calls"] == 0
    server.should_exit = True


# D9: at 390 px every section link is visible (no links hidden off-screen).
def test_d9_all_nav_links_visible_on_a_phone(browser):
    url, _state, server = serve()
    page = browser.new_page(viewport={"width": 390, "height": 844})
    page.goto(f"{url}/#/compare")
    boxes = page.eval_on_selector_all(".site-nav a", "els => els.map(e => { const r = e.getBoundingClientRect(); "
                                      "return [e.textContent.trim(), r.left, r.right]; })")
    assert len(boxes) == 6
    for name, left, right in boxes:
        assert left >= 0 and right <= 390, (name, left, right)
    assert page.evaluate("document.documentElement.scrollWidth") <= 391
    server.should_exit = True


# D15: a counted answer says it counted every trial; it never reads "N of 13 reached the model".
def test_d15_counted_answer_coverage_label(browser):
    url, _state, server = serve()
    page = page_at(browser, f"{url}/#/compare")
    submit_compare(page)
    wait_compare_done(page)
    text = page.inner_text("#col-graph")
    assert "Computed from the graph" in text and "Counted over all 13 trials; 2 are in the counted groups" in text
    assert "reached the model" not in text
    server.should_exit = True


# Nit: a whitespace-only submit says so and clears the previous result or error.
def test_whitespace_submit_clears_old_output(browser):
    url, _state, server = serve(graph_down=True)
    page = page_at(browser, f"{url}/#/ask")
    page.fill("#question", Q)
    page.click("#query-form button[type=submit]")
    page.wait_for_selector("#answer .error")
    page.fill("#question", "   ")
    page.click("#query-form button[type=submit]")
    assert "Type a question first." in page.inner_text("#answer")
    assert "not responding" not in page.inner_text("#answer")
    server.should_exit = True


# Site rework: tooltips, the guided tour, the question picker and the nav order.
def test_tooltips_explain_terms_and_close(browser):
    url, _state, server = serve()
    for w in (1280, 390):
        page = browser.new_page(viewport={"width": w, "height": 844})
        page.goto(f"{url}/#/ask")
        tip = page.locator('.tip[data-tip="as_of"]')
        tip.focus()
        page.wait_for_selector("#tooltip:not([hidden])")
        assert "as it stood" in page.inner_text("#tooltip")
        box = page.locator("#tooltip").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= w + 1  # inside the viewport, also on a phone
        page.keyboard.press("Escape")
        assert page.is_hidden("#tooltip")
        tip.click()  # a tap opens it (hover and focus fire first and must not cancel it)
        assert page.is_visible("#tooltip")
        page.wait_for_timeout(500)
        tip.click()  # a second tap closes it
        assert page.is_hidden("#tooltip")
        page.close()
    server.should_exit = True


def test_guided_tour_walks_six_pages_and_can_be_skipped(browser):
    url, _state, server = serve()
    page = page_at(browser, f"{url}/#/")
    page.click("#tour-start")
    page.wait_for_selector(".driver-popover")
    seen = [page.inner_text(".driver-popover-title")]
    for _ in range(5):
        page.click(".driver-popover-next-btn")
        page.wait_for_timeout(700)
        seen.append(page.inner_text(".driver-popover-title"))
    assert seen == ["What TrialGraph is", "Protocol check", "Amendments", "Ask", "Compare", "Benchmark"]
    assert page.evaluate("location.hash") == "#/benchmark"
    page.click(".driver-popover-next-btn")  # Done
    page.wait_for_timeout(300)
    assert page.locator(".driver-popover").count() == 0
    assert page.evaluate("localStorage.getItem('tg-tour-done')") == "1"
    page.click("#tour-start")  # re-openable, and skippable with Escape
    page.wait_for_selector(".driver-popover")
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    assert page.locator(".driver-popover").count() == 0
    server.should_exit = True


def test_question_picker_searches_all_benchmark_questions(browser):
    url, state, server = serve()
    page = page_at(browser, f"{url}/#/ask")
    page.click("#view-ask .picker summary")
    page.wait_for_selector("#view-ask .picker-item")
    assert "347 benchmark questions" in page.inner_text("#view-ask .picker-note")
    page.fill("#ask-picker-search", "Device")
    page.wait_for_timeout(200)
    first = page.locator("#view-ask .picker-item").first
    assert "device" in first.inner_text().lower()
    first.click()
    page.wait_for_selector("#metrics:not(.hidden)", timeout=20000)
    assert state["calls"] == 1
    server.should_exit = True


def test_tour_ends_when_the_visitor_navigates_away(browser):
    """QA on #61: a tour left open survived a route change and blocked clicks on the next page."""
    url, _state, server = serve()
    page = page_at(browser, f"{url}/#/")
    page.click("#tour-start")
    page.wait_for_selector(".driver-popover")
    page.evaluate("location.hash = '#/compare'")  # a nav link or a feature card, not the tour's Next
    page.wait_for_timeout(500)
    assert page.locator(".driver-popover").count() == 0
    page.click("#compare-form button[type=submit]", timeout=3000)  # the page is clickable again
    server.should_exit = True


def test_overview_numbers_and_chart_say_exactly_what_they_measure(browser):
    """QA on #61: no overclaims. The grounding stat is a count from the records; the v2 bar says it includes the
    dev half, and the caption gives the held-out comparison."""
    url, _state, server = serve()
    page = page_at(browser, f"{url}/#/")
    page.wait_for_function("document.querySelector('[data-stat=\"grounded\"]').textContent === '181 of 182'")
    assert "where the text allows" in page.inner_text("#overview-stats")
    page.goto(f"{url}/#/benchmark")
    page.wait_for_selector("#bench-chart .bar-row")
    v2 = [t for t in page.locator("#bench-chart .bar-label").all_inner_texts() if t.startswith("TrialGraph v2")]
    assert v2 and "includes the dev half" in v2[0]
    caption = page.inner_text("#bench-chart figcaption")
    assert "held-out half" in caption and "96.0%" in caption and "93.1%" in caption
    server.should_exit = True


def test_accuracy_bars_are_drawn_to_scale(browser):
    """Review on #61: flex shrink clamped the top bars to one length; each bar's width must be its value."""
    url, _state, server = serve()
    for w in (1280, 390):
        page = browser.new_page(viewport={"width": w, "height": 844})
        page.goto(f"{url}/#/benchmark")
        page.wait_for_selector("#bench-chart .bar-row")
        rows = page.evaluate("""[...document.querySelectorAll('#bench-chart .bar-row')].map(r => {
            const t = r.querySelector('.bar-track'), cs = getComputedStyle(t);
            const content = t.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
            return [parseFloat(r.querySelector('.bar-value').textContent) / 100,
                    r.querySelector('.bar-mark').getBoundingClientRect().width / content]; })""")
        for value, share in rows:
            assert abs(value - share) < 0.01, (w, value, share)
        widths = [s for _, s in rows]
        assert len({round(x, 3) for x in widths}) == len(widths)  # no two bars clamped to one length
        page.close()
    server.should_exit = True


def test_enter_in_the_picker_search_picks_a_question_not_the_form(browser):
    """Review on #61: Enter in the search box submitted the question form and reran the previous question."""
    url, state, server = serve()
    page = page_at(browser, f"{url}/#/ask")
    page.fill("#question", Q)
    page.click("#view-ask .picker summary")
    page.wait_for_selector("#view-ask .picker-item")
    page.fill("#ask-picker-search", "Device")
    page.wait_for_timeout(200)
    expected = page.locator("#view-ask .picker-item").first.get_attribute("data-q")
    page.press("#ask-picker-search", "Enter")
    page.wait_for_selector("#metrics:not(.hidden)", timeout=20000)
    assert page.input_value("#question") == expected  # the picked question ran, not the old one
    assert state["calls"] == 1
    server.should_exit = True
