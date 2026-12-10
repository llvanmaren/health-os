"""The shipped cardio surface, read off the delivered assets (S17).

These assertions are about the files the browser is actually served: where the
cardio card sits in Workouts, which fields the form offers, that the list reuses
the history markup the tab already uses, and that the desktop grid places the
new card explicitly rather than leaving it to auto-placement.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text()
CSS = (ROOT / "app/static/styles.css").read_text()
APP = (ROOT / "app/static/app.js").read_text()


def _panel(panel_id: str, next_panel_id: str) -> str:
    start = INDEX.index(f'id="{panel_id}"')
    return INDEX[start:INDEX.index(f'id="{next_panel_id}"', start)]


WORKOUTS = _panel("workouts-panel", "nutrition-panel")
CARD = WORKOUTS[WORKOUTS.index('id="cardio-card"'):WORKOUTS.index('class="card recent-card"')]


def test_cardio_lives_in_workouts_between_this_week_and_recent() -> None:
    """Cardio is training, so it belongs beside lifting, not in Trends."""
    assert 'id="cardio-card"' in WORKOUTS
    assert WORKOUTS.index('id="workout-week-heading"') < WORKOUTS.index('id="cardio-card"')
    assert WORKOUTS.index('id="cardio-card"') < WORKOUTS.index('class="card recent-card"')
    for panel, following in (("overview-panel", "workouts-panel"),
                             ("nutrition-panel", "trends-panel"),
                             ("trends-panel", "settings-panel")):
        assert "cardio" not in _panel(panel, following)


def test_one_add_cardio_action_opens_one_hidden_form() -> None:
    assert CARD.count('id="add-cardio"') == 1
    # Ledger slice 6: the one add action is the card-head link, labelled
    # "Add" beside the "Cardio" heading, with its accessible name unchanged.
    assert '<button id="add-cardio" type="button" class="ledger-link" aria-label="Add cardio">Add</button>' in CARD
    # One shared style, not a button of its own: the Ledger's accent text
    # link, the same primitive every card head uses.
    assert ".ledger-link {" in (ROOT / "app/static/styles.css").read_text(encoding="utf-8")
    assert 'id="cardio-form" class="form two-col s6-form hidden"' in CARD
    assert CARD.count("<form") == 1


def test_the_form_asks_for_exactly_the_six_values_a_session_has() -> None:
    labels = re.findall(r"<label[^>]*>([^<]*)<", CARD)
    assert [label.strip() for label in labels] == [
        "Type", "Minutes", "Distance km", "Effort", "Date", "Note",
    ]
    activities = re.findall(r'<option value="(\w*)">', CARD[CARD.index('id="cardio-activity"'):CARD.index('id="cardio-duration"')])
    assert activities == ["walk", "run", "bike", "row", "other"]
    efforts = re.findall(r'<option value="(\w*)">', CARD[CARD.index('id="cardio-effort"'):CARD.index('id="cardio-date"')])
    # '' first: an unanswered effort is an option, not a default of "moderate".
    assert efforts == ["", "easy", "moderate", "hard"]
    assert 'id="cardio-effort"' in CARD and ">Not recorded</option>" in CARD


def test_minutes_is_the_one_required_number_and_is_phone_typable() -> None:
    minutes = CARD[CARD.index('id="cardio-duration"'):]
    minutes = minutes[:minutes.index("/>") + 2]
    assert 'type="number"' in minutes and "required" in minutes
    assert 'inputmode="numeric"' in minutes
    assert 'min="1"' in minutes and 'max="1440"' in minutes
    distance = CARD[CARD.index('id="cardio-distance"'):]
    distance = distance[:distance.index("/>") + 2]
    assert "required" not in distance
    assert 'inputmode="decimal"' in distance
    assert 'maxlength="500"' in CARD


def test_the_save_button_is_online_gated_and_cancel_is_secondary() -> None:
    # S22: Save reaches its form by name, because the two controls moved out of
    # the field grid so the message line could sit above them.
    assert 'id="cardio-save" type="submit" form="cardio-form" class="full" data-online-required' in CARD
    assert 'id="cardio-cancel" type="button" class="full secondary"' in CARD
    assert 'id="cardio-message" class="message" role="status"' in CARD


def test_a_refused_save_prints_its_reason_above_the_button_that_caused_it() -> None:
    """Visual review s01: the reason was printed below the fold of the phone."""
    assert CARD.index('id="cardio-message"') < CARD.index('id="cardio-save"')
    assert CARD.index('id="cardio-save"') < CARD.index('id="cardio-list"')
    # And outside the field grid, so closing the form cannot hide the
    # confirmation the save just wrote to it.
    assert CARD.index("</form>") < CARD.index('id="cardio-message"')
    assert 'id="cardio-actions" class="cardio-actions hidden"' in CARD
    assert "#workouts-panel .cardio-card .cardio-actions { display: grid;" in CSS
    # The panel's own secondary ink would otherwise print a 422 as a hint.
    assert "#workouts-panel .message.error { color: var(--danger); }" in CSS


def test_the_logged_list_reuses_the_markup_the_tab_already_uses() -> None:
    assert 'id="cardio-list" class="timeline-list"' in CARD
    cardio = APP[APP.index("// >>> CARDIO_SESSIONS"):APP.index("// <<< CARDIO_SESSIONS")]
    rendered = cardio[cardio.index("function renderCardioSessions"):cardio.index("function closeCardioForm")]
    assert 'class="timeline-item"' in rendered
    assert 'class="mini-actions"' in rendered
    assert 'class="secondary compact" data-action="edit-cardio"' in rendered
    assert 'class="danger compact" data-action="delete-cardio"' in rendered
    assert "data-server-write data-online-required" in rendered
    # Every owner-entered value in a row goes through the shared escaper.
    assert "${item.note}" not in rendered
    assert rendered.count("escapeHtml") >= 6
    assert '<p class="muted">No cardio logged yet.' in rendered


def test_a_deleted_session_is_announced_as_unrecoverable() -> None:
    """There is no cardio tombstone, so the prompt must not imply an undo."""
    cardio = APP[APP.index("// >>> CARDIO_SESSIONS"):APP.index("// <<< CARDIO_SESSIONS")]
    deleted = cardio[cardio.index("async function deleteCardioSession"):]
    assert "window.confirm(" in deleted
    assert "It is not kept anywhere else." in deleted
    assert "#cardio-undo" not in APP


def test_the_desktop_grid_places_the_cardio_card_explicitly() -> None:
    """Auto-placement would collide with the explicitly placed Recent column."""
    grid = CSS[CSS.index("#workouts-panel:not(.hidden):not(.workout-is-active) { display: grid;"):]
    grid = grid[:grid.index("\n}") if "\n}" in grid[:2000] else 2000]
    placed = re.findall(
        r"#workouts-panel:not\(\.workout-is-active\) > \.([\w-]+) \{ grid-column: (\d+); grid-row: ([^;]+); \}",
        grid,
    )
    columns = {name: column for name, column, _ in placed}
    rows = {name: row for name, _, row in placed}
    assert columns["cardio-card"] == "1"
    assert columns["recent-card"] == "2"
    assert rows["strong-workout-card"] == "1"
    assert rows["workout-week"] == "2"
    assert rows["cardio-card"] == "3"
    assert rows["workout-template-management-card"] == "4"
    # Recent still spans the whole left column beside it.
    assert rows["recent-card"] == "1 / span 4"


def test_the_cardio_card_wears_the_panels_own_chrome_and_no_new_colour() -> None:
    rules = [line for line in CSS.splitlines() if "cardio" in line]
    assert rules, "the cardio card declares no styles at all"
    # S34 (design sprint slice 2): .card itself has no border now, so the
    # cardio card's own `border: 0` override is gone and its corner is the
    # one group radius token rather than a literal.
    assert "#workouts-panel > .cardio-card { padding: 18px; border-radius: var(--radius-lg); }" in CSS
    for rule in rules:
        assert "#" not in rule.split("{", 1)[-1], f"a raw colour entered the cardio rules: {rule}"
        assert "rgb" not in rule and "hsl" not in rule, rule
