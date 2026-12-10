"""The shipped daily-checklist surface, read off the delivered assets (S19).

These assertions are about the files the browser is actually served: where the
card sits on Today, that the card quotes the server's own counts instead of
recounting ticks in the browser, that the editor lives in Settings with exactly
the four actions the slice promised, and that none of it introduces a colour,
a default item or a signal the owner never entered.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text()
CSS = (ROOT / "app/static/styles.css").read_text()
APP = (ROOT / "app/static/app.js").read_text()

BLOCK = APP[APP.index("// >>> DAILY_CHECKLIST"):APP.index("// <<< DAILY_CHECKLIST")]


def _panel(panel_id: str, next_panel_id: str) -> str:
    start = INDEX.index(f'id="{panel_id}"')
    return INDEX[start:INDEX.index(f'id="{next_panel_id}"', start)]


TODAY = _panel("overview-panel", "workouts-panel")
SETTINGS = _panel("settings-panel", "exercise-picker-modal")
CARD = TODAY[TODAY.index('id="checklist-card"'):TODAY.index('id="readiness-completion"')]
EDITOR = SETTINGS[SETTINGS.index('data-settings-view="checklist"'):]


def test_the_card_is_on_today_above_the_guidance_disclosure() -> None:
    """A daily tick list is useless behind a disclosure."""
    assert 'id="checklist-card"' in TODAY
    assert TODAY.index('id="day-loop-rail"') < TODAY.index('id="checklist-card"')
    assert TODAY.index('id="checklist-card"') < TODAY.index('id="today-details"')
    for panel, following in (("workouts-panel", "nutrition-panel"),
                             ("nutrition-panel", "trends-panel"),
                             ("trends-panel", "settings-panel")):
        assert "checklist" not in _panel(panel, following)


def test_the_card_states_its_progress_in_one_status_line() -> None:
    assert 'id="checklist-heading"' in CARD and ">Checklist</h2>" in CARD
    assert 'id="checklist-progress" class="list-meta" role="status"' in CARD
    assert 'id="checklist-items"' in CARD
    assert 'id="checklist-message" class="message" role="status"' in CARD
    # No date is printed on Today: the panel shows one day and says so once.
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", CARD)


def test_the_card_carries_no_form_and_one_way_into_the_editor() -> None:
    """Writing the list belongs in Settings; Today only ticks it."""
    assert "<form" not in CARD
    assert "<input" not in CARD
    assert CARD.count('id="checklist-settings"') == 1
    # S37 (spec §3.1): the way into the editor is the group header's "Edit"
    # text action; its accessible name still says what it edits.
    assert 'aria-label="Edit checklist">Edit</button>' in CARD
    # Today keeps exactly one filled button — the next action — so the way into
    # the editor wears the group header's quiet text-link control.
    assert 'id="checklist-settings" type="button" class="ledger-link"' in CARD


def test_a_day_row_is_one_big_monochrome_toggle() -> None:
    rendered = BLOCK[BLOCK.index("function checklistDayRowMarkup"):BLOCK.index("function checklistEditorRowMarkup")]
    assert 'class="checklist-row list-row"' in rendered
    assert 'data-action="toggle-checklist"' in rendered
    # aria-pressed is the row's state: no colour and no icon font carries it.
    assert "aria-pressed=" in rendered
    assert "data-server-write data-online-required" in rendered
    # The owner's own words go through the shared escaper, never raw.
    assert "${item.name}" not in rendered
    assert "escapeHtml(item.name)" in rendered
    assert ".checklist-row { width: 100%; min-height: var(--tap); }" in CSS


def test_the_card_quotes_the_servers_own_count_and_counts_nothing_itself() -> None:
    rendered = BLOCK[BLOCK.index("function renderChecklist("):BLOCK.index("async function loadChecklist")]
    assert "checklistView.done_count" in rendered and "checklistView.total_count" in rendered
    # Nothing in the block recomputes a done count or a percentage locally.
    assert "filter(item => item.done" not in BLOCK
    assert "%" not in rendered
    for forbidden in ("streak", "Streak", "percent", "average"):
        assert forbidden not in BLOCK


def test_an_empty_list_offers_the_first_item_instead_of_examples() -> None:
    """Health OS ships no default items, so the empty state suggests, never seeds."""
    assert "No checklist items yet. Add the two or three daily things" in BLOCK
    for invented in ("Creatine", "Water", "Steps", "Stretch"):
        assert invented not in BLOCK
    assert "No items yet. Add the first one above." in BLOCK


def test_the_tick_is_dated_with_the_day_the_server_handed_back() -> None:
    toggle = BLOCK[BLOCK.index("async function toggleChecklistItem"):BLOCK.index("function closeChecklistItemForm")]
    assert "checklistView?.date" in toggle
    # The date written is still the server's own day, never one worked out in
    # the browser: `day` is read off the view and sent verbatim.
    assert "const day = checklistView?.date;" in toggle
    assert "JSON.stringify({ date: day, done })" in toggle
    # S22 (code review N13): the browser clock appears exactly once, and only to
    # decide whether the card is still showing the day the owner is standing in.
    # A PWA left open across midnight re-reads the day before writing to it.
    assert toggle.count("localDateYmd()") == 1
    assert "checklistView.date !== localDateYmd()" in toggle
    assert toggle.index("localDateYmd()") < toggle.index("const day =")
    assert "loadChecklist()" in toggle.split("localDateYmd()", 1)[1].split("const day =", 1)[0]
    assert "new Date" not in BLOCK


def test_the_tick_direction_comes_from_the_day_view_and_not_from_the_row() -> None:
    """Code review N14: a rapid tap-untap read the row the reply had not repainted."""
    toggle = BLOCK[BLOCK.index("async function toggleChecklistItem"):BLOCK.index("function closeChecklistItemForm")]
    assert "aria-pressed" not in toggle
    assert "checklistAskedFor" in toggle
    assert "const done = !asked;" in toggle
    # A late read cannot repaint the state the tick is about to change.
    assert "const requestId = ++checklistRequestId;" in toggle
    assert toggle.count("if (requestId !== checklistRequestId) return;") == 2
    # The click handler hands over the id alone: no DOM state travels with it.
    listener = APP.split("$('#checklist-items').addEventListener('click'", 1)[1][:600]
    assert "getAttribute('aria-pressed')" not in listener
    assert "toggleChecklistItem(itemId);" in listener


def test_a_failed_read_replaces_the_loading_placeholder() -> None:
    """Code review N16: "Loading checklist…" used to stand for the whole session."""
    assert 'id="checklist-items" class="list-group checklist-items today-group-body"' in CARD
    assert ">Loading checklist…</p>" in CARD
    load = BLOCK[BLOCK.index("async function loadChecklist"):BLOCK.index("async function toggleChecklistItem")]
    assert "renderChecklistUnavailable(\"Couldn't load your checklist.\")" in load
    unavailable = BLOCK[BLOCK.index("function renderChecklistUnavailable"):BLOCK.index("async function loadChecklist")]
    # The shell's own copy: offline this is the single offline sentence the
    # connectivity banner uses, never a second wording invented here.
    assert "friendlyMessage(text)" in unavailable
    assert "escapeHtml(" in unavailable
    assert "Loading" not in unavailable


def test_the_editor_is_one_settings_child_with_one_item_form() -> None:
    assert 'data-settings-open="checklist"' in SETTINGS
    assert ">Daily checklist</strong>" in SETTINGS
    assert 'id="settings-checklist-status"' in SETTINGS
    assert EDITOR.count("<form") == 1
    assert 'id="checklist-name"' in EDITOR and 'maxlength="60"' in EDITOR
    assert 'id="checklist-save" type="submit" class="full" data-online-required' in EDITOR
    assert 'id="checklist-cancel" type="button" class="full secondary hidden"' in EDITOR
    assert 'id="checklist-editor-list" class="timeline-list"' in EDITOR
    # Every item is daily: the editor offers no schedule and no target.
    labels = [label.strip() for label in re.findall(r"<label[^>]*>([^<]*)<", EDITOR)]
    assert labels == ["Item"]
    assert "every item is daily" in EDITOR


def test_the_editor_row_offers_exactly_reorder_rename_and_archive() -> None:
    rendered = BLOCK[BLOCK.index("function checklistEditorRowMarkup"):BLOCK.index("function checklistArchivedRowMarkup")]
    actions = re.findall(r'data-action="([\w-]+)"', rendered)
    assert actions == [
        "move-checklist-up", "move-checklist-down", "rename-checklist", "archive-checklist"
    ]
    # The panel's own secondary/compact buttons, and no destructive style: an
    # archive is not a delete and must not be dressed as one.
    assert rendered.count('class="secondary compact"') == 4
    assert "danger" not in rendered
    assert "disabled" in rendered, "the first item cannot be moved up"
    assert ".checklist-editor-row button[disabled] { opacity: .45; }" in CSS
    assert "escapeHtml(String(item.id))" in BLOCK


def test_archiving_says_what_it_keeps_and_can_be_undone() -> None:
    archived = BLOCK[BLOCK.index("async function setChecklistArchived"):BLOCK.index("async function moveChecklistItem")]
    assert "window.confirm(" in archived
    assert "every day you already ticked it stays in your record" in archived
    assert 'data-action="restore-checklist"' in BLOCK
    assert "Archived items stop counting from the day they were archived." in BLOCK
    # Nothing in the slice deletes an item: there is no such control or call.
    assert "method: 'DELETE'" not in BLOCK
    assert "delete" not in BLOCK.lower().replace("deleted", "")


def test_the_weekly_review_line_is_absent_unless_the_week_carries_one() -> None:
    line = APP[APP.index("function checklistReviewMetricMarkup"):APP.index("function cutReviewDate")]
    assert "checklist.status !== 'known'" in line
    assert "Number.isSafeInteger(checklist.percent_done)" in line
    assert "'% of items done'" in line
    assert "' days complete'" in line
    # The label and both numbers come from the payload, not from the client.
    assert "weeklyReviewMetricMarkup(" in line
    assert "checklistReviewMetricMarkup(week)" in APP


def test_the_checklist_styles_introduce_no_colour_of_their_own() -> None:
    rules = [line for line in CSS.splitlines() if "checklist" in line]
    assert rules, "the checklist card declares no styles at all"
    for rule in rules:
        declarations = rule.split("{", 1)[-1]
        assert "#" not in declarations, f"a raw colour entered the checklist rules: {rule}"
        assert "rgb" not in declarations and "hsl" not in declarations, rule
    # Green means done (design spec colour rule 2): the same --success fill as a
    # done set's tick, re-pointed from the ink mark S19 shipped.
    assert '.checklist-row[aria-pressed="true"] .checklist-mark { background: var(--success);' in CSS
