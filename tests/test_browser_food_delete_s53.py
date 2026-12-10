"""S53 item 2: deleting a food entry is one review and one confirm; Undo is one tap.

Synthetic fixtures only (the S39/S48 nutrition lane on 2026-10-14). Both server
calls (`correction-review`, then `correction`) and the audit trail stay; the
client now runs the review itself, so the sheet opens in its confirm state, and
Undo runs review + correction back to back without opening a sheet unless the
server refuses.
"""
import re

import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import (  # noqa: F401
    evidence_dir,
    fullpage,
    lane,
    select_seeded_date,
)

from app import entry_corrections

FOOD = "Partial nutrient tofu and vegetables"  # Dinner, 610 kcal
DAY = "2026-10-14"


def _kcal(client):
    return round(client.get(f"/api/status?date={DAY}").json()["nutrition"]["calories"])


def _dashboard_kcal(page):
    text = page.locator("#nutrition-dashboard").inner_text()
    numbers = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", text)]
    return numbers


def _open_dinner(page):
    page.set_viewport_size({"width": 430, "height": 932})
    page.click("[data-target=nutrition-panel]")
    select_seeded_date(page)
    group = page.locator('.meal-group[data-meal-key="Dinner"]')
    if not group.evaluate("node => node.open"):
        group.locator(":scope > summary").click()
    expect(group).to_have_attribute("open", "")
    return group


def _delete_in_three_taps(page, group):
    taps = 0
    group.get_by_role("button", name=f"Actions for {FOOD}", exact=True).click(); taps += 1
    group.get_by_role("button", name=f"Delete {FOOD}", exact=True).click(); taps += 1
    sheet = page.locator("#entry-correction-modal")
    expect(sheet).to_be_visible()
    confirm = page.locator("#entry-correction-save")
    expect(confirm).to_have_text("Delete entry")
    expect(confirm).to_be_enabled()
    # One review, one confirm: no "Review changes" step, no editable rows.
    expect(page.locator("#entry-correction-review")).to_be_hidden()
    for field in ("#entry-date", "#entry-meal", "#entry-notes"):
        expect(page.locator(field)).to_be_hidden()
    expect(sheet.locator(".s6-source")).to_be_hidden()
    expect(page.locator("#entry-correction-name")).to_contain_text(FOOD)
    confirm.click(); taps += 1
    expect(sheet).to_be_hidden()
    return taps


@pytest.mark.parametrize("width", [430])
def test_delete_is_three_taps_and_undo_is_one(fullpage, evidence_dir, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    group = _open_dinner(page)
    before = _kcal(client)
    assert 1390 in _dashboard_kcal(page) or before == 1390, (before, _dashboard_kcal(page))

    assert _delete_in_three_taps(page, group) == 3
    expect(group.get_by_text(FOOD, exact=True)).to_have_count(0)
    assert _kcal(client) == before - 610
    expect(page.locator("#nutrition-dashboard")).to_contain_text("780")
    page.screenshot(path=str(evidence_dir / "s53-food-deleted-430.png"))

    # Undo: one tap, no sheet, entry and calories back.
    page.evaluate("""() => { window.__s53SheetSeen = false;
      const sheet = document.querySelector('#entry-correction-modal');
      new MutationObserver(() => { if (!sheet.classList.contains('hidden')) window.__s53SheetSeen = true; })
        .observe(sheet, {attributes: true, attributeFilter: ['class']}); }""")
    undo = page.locator("#nutrition-entry-recovery").get_by_role(
        "button", name=f"Undo deletion of {FOOD}", exact=True)
    undo.click()
    expect(page.locator("#nutrition-entry-recovery .entry-recovery-action")).to_have_count(0)
    expect(page.locator("#nutrition-message")).to_have_text("Entry restored.")
    assert page.evaluate("window.__s53SheetSeen") is False
    expect(page.locator("#entry-correction-modal")).to_be_hidden()
    assert _kcal(client) == before
    expect(page.locator("#nutrition-dashboard")).to_contain_text("1,390")
    open_meal = page.locator('.meal-group[data-meal-key="Dinner"]')
    if not open_meal.evaluate("node => node.open"):
        open_meal.locator(":scope > summary").click()
    expect(open_meal.get_by_text(FOOD, exact=True)).to_have_count(1)
    assert not errors, errors


@pytest.mark.parametrize("width", [430])
def test_undo_refused_by_the_server_shows_the_reason_and_changes_nothing(fullpage, monkeypatch, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    group = _open_dinner(page)
    before = _kcal(client)
    _delete_in_three_taps(page, group)
    deleted = _kcal(client)
    assert deleted == before - 610

    # The 10-minute window has passed on the server.
    real = entry_corrections.time.time
    monkeypatch.setattr(entry_corrections.time, "time", lambda: real() + entry_corrections.UNDO_SECONDS + 60)
    page.locator("#nutrition-entry-recovery").get_by_role(
        "button", name=f"Undo deletion of {FOOD}", exact=True).click()
    sheet = page.locator("#entry-correction-modal")
    expect(sheet).to_be_visible()
    expect(page.locator("#entry-correction-message")).to_have_text("Undo is no longer available for this deletion.")
    expect(page.locator("#entry-correction-save")).to_be_hidden()
    expect(page.locator("#entry-correction-review")).to_be_hidden()
    page.locator("#entry-correction-close").click()
    expect(sheet).to_be_hidden()
    assert _kcal(client) == deleted
    expect(group.get_by_text(FOOD, exact=True)).to_have_count(0)
    assert not errors, errors
