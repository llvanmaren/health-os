"""Source contracts for the slice 4 phone loop that a browser cannot observe.

A real safe-area inset only exists on the device, and Chromium reports
``env(safe-area-inset-top)`` as 0 at every viewport, so the geometry test in
tests/test_browser_workout_phone_loop.py cannot tell a bare ``8px`` from one
that clears the Dynamic Island. The rule itself is asserted here instead.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLES = (ROOT / "app/static/styles.css").read_text()
APP = (ROOT / "app/static/app.js").read_text()
INDEX = (ROOT / "app/static/index.html").read_text()


def test_the_keypad_open_rest_pill_clears_the_top_inset():
    rule = "body.keypad-open #workouts-panel .rest-pill {"
    assert rule in STYLES
    block = STYLES.split(rule, 1)[1].split("}", 1)[0]
    assert "top: calc(env(safe-area-inset-top, 0px) + 8px)" in block
    # The bare offset is what put the pill under the Dynamic Island.
    assert "top: 8px" not in block


def test_the_shell_still_covers_the_viewport_it_insets_against():
    assert "viewport-fit=cover" in INDEX


def test_the_ready_rest_pill_is_token_driven_and_not_a_new_colour():
    rule = "#workouts-panel .rest-pill.rest-ready {"
    assert rule in STYLES
    block = STYLES.split(rule, 1)[1].split("}", 1)[0]
    assert "var(--accent)" in block
    assert "#" not in block


def test_the_rest_label_is_addressable_rather_than_positional():
    assert 'id="rest-label"' in INDEX
    assert "$('#rest-label').textContent" in APP


def test_completion_hands_the_keypad_over_rather_than_being_an_outside_tap():
    assert "if (event.target.closest?.('.done-set')) return;" in APP
    assert "focusNextIncompleteSet" in APP
    # showWorkoutKeypad owns the scroll; the focus call must not add its own.
    assert "input.focus({ preventScroll: true });" in APP


def test_the_undo_window_is_eight_seconds():
    assert "const SET_UNDO_WINDOW_MS = 8000;" in APP


def test_the_undo_offer_is_appended_under_add_set_not_into_the_set_list():
    """Owner feedback on #338: an offer inside the list interrupts the rows."""
    block = APP.split("function offerSetUndo(", 1)[1].split("\n    }", 1)[0]
    assert "addButton.insertAdjacentElement('afterend', placeholder);" in block
    assert "container.insertBefore(placeholder" not in block


def test_the_undo_offer_is_a_quiet_row_rather_than_a_box():
    rule = "#workouts-panel .set-undo-row {"
    assert rule in STYLES
    block = STYLES.split(rule, 1)[1].split("}", 1)[0]
    # No border and no fill: it reads as a line under Add set, not a card.
    assert "border" not in block
    assert "background" not in block
    # Still a real target: the Undo button has to be tappable one-handed.
    assert "min-height: 44px" in block
