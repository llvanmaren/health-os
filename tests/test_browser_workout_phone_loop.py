"""The active-set loop on a 430x932 phone: one tap per set, reversible removal.

Audit slice 4. Every assertion here is about the shipped shell driven in a real
Chromium at the owner's actual device width, with a touch pointer so the custom
workout keypad is the one in play. Static assets come from disk and every
``/api/*`` call is stubbed, so there is no server, no database and no real
health data.
"""
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401

PHONE = {"width": 430, "height": 932}


def _phone(browser, shell_server, *, exercises=("Synthetic press",), sets=3):
    """A signed-in Workouts tab with an active session and ``sets`` empty sets."""
    page = browser.new_page(viewport=dict(PHONE), has_touch=True, is_mobile=True)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _route_api(page, {"expired": False})

    def contain(route, request):
        if urlparse(request.url).hostname not in ("127.0.0.1", "localhost"):
            route.abort()
        else:
            route.fallback()

    page.route("**/*", contain)
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)")
    page.locator('[data-target="workouts-panel"]').click()
    page.locator("#start-workout").click()
    page.evaluate(
        """({ exercises, sets }) => {
            document.querySelector('#sets').replaceChildren();
            exercises.forEach(name => addExerciseGroup(name, sets));
            window.scrollTo(0, 0);
        }""",
        {"exercises": list(exercises), "sets": sets},
    )
    assert page.evaluate("matchMedia('(pointer: coarse) and (max-width: 1023px)').matches")
    return page, errors


def _weight(page, index):
    return page.locator(".set-weight").nth(index)


# --------------------------------------------------------------------------
# Completing a set hands the keypad to the next one
# --------------------------------------------------------------------------


def _reveal_remove_set(page):
    """Ledger slice 3: the per-set minus lives behind "Edit sets".

    A set row is a number, the ghost of last time, two fields and a check --
    five tappable things on a 76px-wide column was the finding. The removal
    affordance and its 8-second undo are unchanged; they are one tap further
    away, and this helper is that tap.
    """
    # S35: "Edit sets" is a row of the exercise's ⋯ menu, so each one is
    # opened first; the toggle itself and its aria-pressed are unchanged.
    for block in page.locator('.exercise-block').all():
        toggle = block.locator('.edit-sets')
        if toggle.get_attribute('aria-pressed') != 'true':
            block.locator('.exercise-menu-toggle').click()
            toggle.click()

def test_three_sets_cost_two_taps_each(browser, shell_server):
    """Completing a set used to dismiss the keypad, so every set cost an extra tap."""
    page, errors = _phone(browser, shell_server)
    try:
        _weight(page, 0).click()
        expect(page.locator("#workout-keypad")).to_be_visible()
        expect(_weight(page, 0)).to_be_focused()

        for index in range(2):
            page.locator(".done-set").nth(index).click()
            # The keypad stays up and lands on the next set's weight: tap
            # Complete, type, tap Complete.
            expect(page.locator("#workout-keypad")).to_be_visible()
            expect(_weight(page, index + 1)).to_be_focused()
            assert page.evaluate("activeWorkoutInput === document.activeElement")

        # The last set has no successor, so there is nothing to hand over to and
        # nothing may break.
        page.locator(".done-set").nth(2).click()
        assert page.locator(".set-done").count() == 3
        assert not errors
    finally:
        page.close()


def test_completion_skips_sets_that_are_already_done(browser, shell_server):
    page, errors = _phone(browser, shell_server)
    try:
        page.locator(".done-set").nth(1).click()
        _weight(page, 0).click()
        page.locator(".done-set").nth(0).click()

        # Set 2 is already complete, so the keypad belongs to set 3.
        expect(_weight(page, 2)).to_be_focused()
        assert not errors
    finally:
        page.close()


def test_a_tap_outside_the_keypad_still_dismisses_it(browser, shell_server):
    """The Complete exemption must not turn into a keypad that never closes."""
    page, errors = _phone(browser, shell_server)
    try:
        _weight(page, 0).click()
        expect(page.locator("#workout-keypad")).to_be_visible()
        page.locator("#workout-summary").click()

        expect(page.locator("#workout-keypad")).to_be_hidden()
        assert page.evaluate("activeWorkoutInput") is None
        assert not errors
    finally:
        page.close()


# --------------------------------------------------------------------------
# Remove set is reversible
# --------------------------------------------------------------------------

def test_a_removed_set_comes_back_with_its_numbers(browser, shell_server):
    """Remove sits one 2px gap from Complete at this width, so mis-taps happen."""
    page, errors = _phone(browser, shell_server)
    try:
        page.evaluate(
            """() => {
                const rows = [...document.querySelectorAll('.set-row')];
                rows.forEach((row, index) => {
                    row.querySelector('.set-weight').value = String(60 + index);
                    row.querySelector('.set-reps').value = String(8 + index);
                });
            }"""
        )
        _reveal_remove_set(page)
        page.locator(".remove-set").nth(1).click()
        assert page.locator(".set-row").count() == 2
        # The offer stands below the whole set list, on screen, not in the
        # message area below the whole exercise list.
        offer = page.locator("#set-undo-row")
        expect(offer).to_contain_text("Set 2 removed")
        box = offer.bounding_box()
        assert 0 <= box["y"] and box["y"] + box["height"] <= PHONE["height"]
        assert page.locator("#undo-remove-set").bounding_box()["height"] >= 44

        page.locator("#undo-remove-set").click()

        assert page.locator(".set-row").count() == 3
        assert page.locator(".set-index").nth(1).input_value() == "2"
        assert _weight(page, 1).input_value() == "61"
        assert page.locator(".set-reps").nth(1).input_value() == "9"
        assert [pill.strip() for pill in page.locator(".set-index-pill").all_inner_texts()] == ["1", "2", "3"]
        assert page.locator("#set-undo-row").count() == 0
        assert not errors
    finally:
        page.close()


def test_the_undo_offer_sits_under_add_set_and_not_inside_the_list(browser, shell_server):
    """Owner feedback on #338: the offer interrupted the rows being read down."""
    page, errors = _phone(browser, shell_server)
    try:
        _reveal_remove_set(page)
        page.locator(".remove-set").nth(1).click()
        offer = page.locator("#set-undo-row")
        expect(offer).to_be_visible()

        # Structure: the set container holds sets and nothing else, and the
        # offer is the very next element after Add set.
        assert page.evaluate(
            """() => [...document.querySelector('.exercise-sets').children]
                .every(child => child.classList.contains('set-row'))"""
        )
        assert page.evaluate(
            """() => document.querySelector('.add-set-wide').nextElementSibling?.id"""
        ) == "set-undo-row"

        # Geometry: below every remaining set and below the Add set button.
        box = offer.bounding_box()
        add_set = page.locator(".add-set-wide").first.bounding_box()
        for index in range(page.locator(".set-row").count()):
            row = page.locator(".set-row").nth(index).bounding_box()
            assert box["y"] >= row["y"] + row["height"]
        assert box["y"] >= add_set["y"] + add_set["height"]
        assert box["y"] + box["height"] <= PHONE["height"]

        # Quiet: a muted line rather than a box competing with the sets.
        assert page.evaluate(
            """() => getComputedStyle(document.querySelector('#set-undo-row')).borderTopStyle"""
        ) == "none"

        # Still reversible from there, with the set back in its own place.
        page.locator("#undo-remove-set").click()
        assert [pill.strip() for pill in page.locator(".set-index-pill").all_inner_texts()] == ["1", "2", "3"]
        assert not errors
    finally:
        page.close()


def test_the_offer_does_not_move_the_remaining_sets(browser, shell_server):
    """The point of the move: the rows above keep their position on screen."""
    page, errors = _phone(browser, shell_server)
    try:
        before = [
            page.locator(".set-row").nth(index).bounding_box()["y"]
            for index in (0, 2)
        ]
        _reveal_remove_set(page)
        page.locator(".remove-set").nth(1).click()
        expect(page.locator("#set-undo-row")).to_be_visible()
        after = [
            page.locator(".set-row").nth(index).bounding_box()["y"]
            for index in (0, 1)
        ]

        # Set 1 has not moved at all; set 3 moves up into the removed row's
        # place rather than being pushed back down by the offer.
        assert after[0] == before[0]
        assert after[1] < before[1]
        assert not errors
    finally:
        page.close()


def test_a_restored_set_keeps_its_completion_and_effort(browser, shell_server):
    page, errors = _phone(browser, shell_server)
    try:
        page.locator(".done-set").nth(0).click()
        page.evaluate("() => { document.querySelector('.set-row .set-rpe').value = '8'; }")
        _reveal_remove_set(page)
        page.locator(".remove-set").nth(0).click()
        page.locator("#undo-remove-set").click()

        assert page.locator(".set-row").first.evaluate("row => row.classList.contains('set-done')")
        assert page.locator(".set-rpe").first.input_value() == "8"
        assert page.evaluate("workoutSets()[0].rpe") == 8
        assert not errors
    finally:
        page.close()


def test_the_undo_offer_expires_and_leaves_the_set_removed(browser, shell_server):
    page, errors = _phone(browser, shell_server)
    try:
        assert page.evaluate("SET_UNDO_WINDOW_MS") == 8000
        _reveal_remove_set(page)
        page.locator(".remove-set").nth(1).click()
        page.wait_for_selector("#undo-remove-set", state="detached", timeout=15000)

        assert page.locator(".set-row").count() == 2
        assert page.locator("#set-undo-row").count() == 0
        assert not errors
    finally:
        page.close()


def test_only_one_removal_is_offered_at_a_time(browser, shell_server):
    """A second removal replaces the first offer rather than stacking on it."""
    page, errors = _phone(browser, shell_server)
    try:
        _reveal_remove_set(page)
        page.locator(".remove-set").nth(1).click()
        _reveal_remove_set(page)
        page.locator(".remove-set").nth(1).click()

        assert page.locator("#set-undo-row").count() == 1
        # The label is the number the lifter saw on the row it replaced.
        expect(page.locator("#set-undo-row")).to_contain_text("Set 2 removed")
        assert [pill.strip() for pill in page.locator(".set-index-pill").all_inner_texts()] == ["1"]
        page.locator("#undo-remove-set").click()
        # The first removal is past its offer, so only the second comes back.
        assert page.locator(".set-row").count() == 2
        assert not errors
    finally:
        page.close()


# --------------------------------------------------------------------------
# The rest pill says when rest is over, and stays out of the inset
# --------------------------------------------------------------------------

def test_the_rest_pill_flips_to_go_instead_of_vanishing(browser, shell_server):
    page, errors = _phone(browser, shell_server)
    try:
        page.locator(".done-set").nth(0).click()
        expect(page.locator(".rest-pill")).to_be_visible()
        expect(page.locator("#rest-time")).to_have_text("2:00")

        page.evaluate("() => { restEndTime = Date.now() - 1000; resumeRestTimer(); }")

        expect(page.locator(".rest-pill")).to_be_visible()
        expect(page.locator("#rest-time")).to_have_text("Go")
        expect(page.locator("#rest-label")).to_have_text("Rest done")
        expect(page.locator("#rest-skip")).to_have_text("Clear")
        assert page.locator(".rest-pill").evaluate("pill => pill.classList.contains('rest-ready')")

        page.locator("#rest-skip").click()
        expect(page.locator(".rest-pill")).to_be_hidden()
        assert page.evaluate("restReady") is False
        assert not errors
    finally:
        page.close()


def test_starting_the_next_rest_clears_the_go_state(browser, shell_server):
    page, errors = _phone(browser, shell_server)
    try:
        page.locator(".done-set").nth(0).click()
        page.evaluate("() => { restEndTime = Date.now() - 1000; resumeRestTimer(); }")
        expect(page.locator("#rest-time")).to_have_text("Go")

        page.locator(".done-set").nth(1).click()

        expect(page.locator("#rest-time")).to_have_text("2:00")
        expect(page.locator("#rest-label")).to_have_text("Rest")
        assert page.evaluate("restReady") is False
        assert not errors
    finally:
        page.close()


def test_the_rest_pill_stays_on_screen_while_the_keypad_is_open(browser, shell_server):
    page, errors = _phone(browser, shell_server)
    try:
        page.locator(".done-set").nth(0).click()
        expect(page.locator(".rest-pill")).to_be_visible()
        expect(page.locator("#workout-keypad")).to_be_visible()

        pill = page.locator(".rest-pill").bounding_box()
        keypad = page.locator("#workout-keypad").bounding_box()
        assert page.evaluate("document.body.classList.contains('keypad-open')")
        # Clear of the top inset, fully visible, and above the keypad.
        assert pill["y"] >= 8
        assert pill["y"] + pill["height"] <= keypad["y"]
        assert pill["x"] >= 0 and pill["x"] + pill["width"] <= PHONE["width"]
        assert not errors
    finally:
        page.close()


# --------------------------------------------------------------------------
# A relaunch mid-session lands back on Workouts
# --------------------------------------------------------------------------

def test_a_relaunch_mid_workout_returns_to_workouts_with_the_draft(browser, shell_server):
    page, errors = _phone(browser, shell_server)
    try:
        page.evaluate(
            """() => {
                document.querySelector('.set-weight').value = '62.5';
                document.querySelector('.set-reps').value = '8';
                saveWorkoutDraft();
            }"""
        )
        page.reload(wait_until="load")
        page.wait_for_selector("#app-card:not(.hidden)")

        # No tab tap: the shell comes back where the session was.
        expect(page.locator("#workouts-panel")).to_be_visible()
        expect(page.locator("#overview-panel")).to_be_hidden()
        assert page.evaluate("sessionStorage.getItem('health-os-active-tab')") == "workouts-panel"
        page.locator("#resume-workout").click()
        assert page.locator(".set-weight").first.input_value() == "62.5"
        assert not errors
    finally:
        page.close()


def test_a_fresh_session_still_opens_on_today(browser, shell_server):
    """Persistence is "where I was", so an untouched session must land on Today."""
    page = browser.new_page(viewport=dict(PHONE), has_touch=True, is_mobile=True)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _route_api(page, {"expired": False})
    try:
        page.goto(shell_server, wait_until="load")
        page.wait_for_selector("#app-card:not(.hidden)")

        expect(page.locator("#overview-panel")).to_be_visible()
        assert page.evaluate("sessionStorage.getItem('health-os-active-tab')") == "overview-panel"
        assert not errors
    finally:
        page.close()


def test_a_tampered_stored_tab_falls_back_to_today(browser, shell_server):
    page = browser.new_page(viewport=dict(PHONE), has_touch=True, is_mobile=True)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _route_api(page, {"expired": False})
    try:
        page.goto(shell_server, wait_until="load")
        page.wait_for_selector("#app-card:not(.hidden)")
        page.evaluate("sessionStorage.setItem('health-os-active-tab', 'does-not-exist')")
        page.reload(wait_until="load")
        page.wait_for_selector("#app-card:not(.hidden)")

        expect(page.locator("#overview-panel")).to_be_visible()
        assert not errors
    finally:
        page.close()


@pytest.mark.parametrize("target", ["nutrition-panel", "trends-panel", "settings-panel"])
def test_every_tab_is_remembered(browser, shell_server, target):
    page = browser.new_page(viewport=dict(PHONE), has_touch=True, is_mobile=True)
    _route_api(page, {"expired": False})
    try:
        page.goto(shell_server, wait_until="load")
        page.wait_for_selector("#app-card:not(.hidden)")
        page.locator(f'[data-target="{target}"]').click()
        page.reload(wait_until="load")
        page.wait_for_selector("#app-card:not(.hidden)")

        expect(page.locator(f"#{target}")).to_be_visible()
    finally:
        page.close()
