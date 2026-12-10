"""S53 item 7: the copy pass, and the plates strip that reads "80 kg · per side:".

The shell is served from disk with every /api/* call stubbed (the S30 harness),
so this holds no database and no real health data.
"""
from pathlib import Path

import pytest

from tests.test_browser_plates_and_keypad_s30 import _arrive, _chip, _phone, _strip_is_open
from tests.test_browser_session_expiry_v70 import browser, shell_server  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


def test_the_old_strings_are_gone_and_the_new_ones_ship():
    app = (STATIC / "app.js").read_text()
    html = (STATIC / "index.html").read_text()
    for old in ("Stale —", "correction audit is retained", "Nearby Undo", "Correction method",
                "original 10-minute deadline"):
        assert old not in app and old not in html, old
    assert "'Entry deleted. You can undo for 10 minutes.'" in app
    assert "<p><strong>Entry deleted.</strong> Undo is available for 10 minutes.</p>" in app
    assert "Undo is available for 10 minutes.` :" in app
    assert "<label>What to change <select id=\"entry-method\">" in html
    assert '<p class="plates-head"><strong id="plates-target">—</strong><span class="plates-label">· per side:</span></p>' in html


@pytest.mark.parametrize("width,height", [(375, 812), (430, 932)])
def test_plates_strip_reads_total_then_per_side_on_one_line(browser, shell_server, width, height):  # noqa: F811
    page = _phone(browser, shell_server, width, height)
    try:
        _arrive(page, "weight focused")
        _chip(page).click()
        page.wait_for_timeout(300)
        assert _strip_is_open(page)
        head = page.evaluate("""() => { const h = document.querySelector('#plates-strip .plates-head');
          const t = h.querySelector('#plates-target').getBoundingClientRect(), l = h.querySelector('.plates-label').getBoundingClientRect();
          return {first: h.firstElementChild.id, target: h.querySelector('#plates-target').textContent.trim(),
                  label: h.querySelector('.plates-label').textContent.trim(), sameLine: Math.abs(t.top - l.top) < 4 || Math.abs(t.bottom - l.bottom) < 4,
                  labelAfter: l.left >= t.right - 0.5}; }""")
        assert head == {"first": "plates-target", "target": "100 kg", "label": "· per side:",
                        "sameLine": True, "labelAfter": True}, head
        chips = [chip.inner_text().strip() for chip in page.locator("#plates-chips .plate-chip").all()]
        assert chips == ["25", "15"]
        overflow = page.evaluate("""() => { const s = document.querySelector('#plates-strip');
          return {page: document.documentElement.scrollWidth - innerWidth, strip: s.scrollWidth - s.clientWidth}; }""")
        assert overflow == {"page": 0, "strip": 0}, overflow
    finally:
        page.close()


def test_a_stale_plan_signal_names_itself(browser, shell_server):  # noqa: F811
    page = _phone(browser, shell_server, 430, 932)
    try:
        labels = page.evaluate("""() => {
          const stale = {status: 'stale', as_of: '2026-11-17', signal_date: '2026-11-13'};
          const tagged = id => planFreshnessLabel({...stale, action_id: id});
          return {
            workout: tagged('training_gap'),
            food: tagged('nutrition_gap'),
            other: tagged('pain_injury_abstain'),
            none: planFreshnessLabel(stale),
            inherited: tagged('constructor'),
            date: friendlyDate('2026-11-13'),
          }; }""")
        date = labels.pop("date")
        assert labels == {
            "workout": f"Based on your last workout, {date}",
            "food": f"Based on your last food log, {date}",
            "other": f"Last updated {date}",
            "none": f"Last updated {date}",
            "inherited": f"Last updated {date}",
        }, labels
    finally:
        page.close()
