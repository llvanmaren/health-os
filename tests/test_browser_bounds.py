"""tests/browser_bounds.bounded: a stuck browser promise fails fast instead of hanging."""

from __future__ import annotations

import time

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from tests.browser_bounds import bounded


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content("<main><p id=target data-n=7>synthetic</p></main>")
            yield page
        finally:
            browser.close()


def test_a_promise_that_never_settles_fails_inside_the_deadline(page):
    started = time.monotonic()
    with pytest.raises(PlaywrightError, match="did not settle within 300 ms"):
        page.evaluate(bounded("() => new Promise(() => {})", 300))
    assert time.monotonic() - started < 10


def test_the_resolved_value_and_the_argument_pass_through(page):
    assert page.evaluate(bounded("async n => n * 2"), 21) == 42
    assert page.evaluate(bounded("() => 'plain value'")) == "plain value"


def test_a_rejection_is_still_reported_as_itself(page):
    with pytest.raises(PlaywrightError, match="synthetic rejection"):
        page.evaluate(bounded("() => Promise.reject(new Error('synthetic rejection'))"))


def test_locator_evaluate_gets_the_element_then_the_argument(page):
    result = page.locator("#target").evaluate(bounded("(node, extra) => node.dataset.n + extra"), "!")
    assert result == "7!"


def test_a_trailing_line_comment_cannot_swallow_the_wrapper(page):
    assert page.evaluate(bounded("() => 5 // a trailing comment")) == 5


@pytest.mark.parametrize("source", ["loadStatus()", "Promise.all([])", ""])
def test_only_function_sources_are_accepted(source):
    with pytest.raises(ValueError):
        bounded(source)


def test_the_timeout_must_be_positive():
    with pytest.raises(ValueError):
        bounded("() => 1", 0)
