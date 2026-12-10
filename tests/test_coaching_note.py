"""The optional weekly note — the model input and the server-side guard (S13 step 2).

The script decides everything. A provider is only ever asked to rephrase numbers
that were already computed, and whatever it answers is treated as untrusted text:
these tests pin what may be *sent* (a small allowlisted block of numbers and
labels, no free text, no dates, no names) and what may be *shown* (at most two
short sentences containing no number the input did not already contain).

Nothing here touches a network, a database or an environment variable.
"""

from __future__ import annotations

import json

import pytest

from app import coaching_note as note


# --------------------------------------------------------------------------- #
# What the model is given
# --------------------------------------------------------------------------- #

SUGGESTION = {
    "suggestion_id": "a1b2c3d4e5f60718",
    "kind": "calorie_change",
    "rule": "pace_outside_band",
    "reason": None,
    "headline": "Try −100 kcal next week",
    "detail": "3000 → 2900 kcal a day.",
    "week_start": "2026-10-19",
    "week_end": "2026-10-25",
    "calorie_delta_kcal": -100,
    "from_calorie_target": 3000,
    "to_calorie_target": 2900,
    "changes_calorie_target": True,
    "max_step_kcal": 150,
    "policy_id": "weekly_coaching_suggestion",
    "policy_version": "1",
    "content_schema_version": 1,
    "note": None,
    "note_provider": "anthropic",
    "open": True,
    "decided": None,
    "evidence": {
        "week_start": "2026-10-19",
        "week_end": "2026-10-25",
        "safety_state": "clear",
        "goal": "gain",
        "target_rate_kg_per_week": 0.2,
        "band_position": "above",
        "band_low": 0.1,
        "band_high": 0.3,
        "band_unit": "kg_per_week",
        "observed_rate": 0.55,
        "change_kg_per_week": 0.55,
        "change_pct_per_week": 0.77,
        "food_days": 6,
        "weigh_ins": 5,
        "average_calories": 3410.0,
        "calorie_target": 3000,
        "average_protein_g": 181.0,
        "protein_target_g": 160,
        "protein_goal_days": 6,
        "completed_sessions": 3,
    },
}

LAST_DECISION = {
    "week_start": "2026-10-12",
    "week_end": "2026-10-18",
    "decision": "approved",
    "kind": "calorie_change",
    "applied": True,
    "from_calorie_target": 2900,
    "to_calorie_target": 3000,
    "action": "+100 kcal",
    "pace_kg_per_week": 0.22,
    "summary": "Last week: +100 kcal → pace +0.22 kg/wk",
}


def test_the_model_input_carries_only_allowlisted_numbers_and_labels():
    payload = note.note_input(suggestion=SUGGESTION, last_decision=LAST_DECISION)
    assert set(payload) == {"goal", "pace", "food", "training", "suggestion", "last_week"}
    assert payload["pace"] == {
        "observed_kg_per_week": 0.55,
        "weight_direction": "gaining",
        "target_kg_per_week": 0.2,
        "band_low": 0.1,
        "band_high": 0.3,
        "band_unit": "kg_per_week",
        "band_position": "above",
        "weigh_ins": 5,
    }
    assert payload["food"] == {
        "food_days": 6,
        "average_calories": 3410.0,
        "calorie_target": 3000,
        "average_protein_g": 181.0,
        "protein_target_g": 160,
        "protein_goal_days": 6,
    }
    assert payload["training"] == {"completed_sessions": 3}
    assert payload["suggestion"] == {
        "kind": "calorie_change",
        "headline": "Try −100 kcal next week",
        "detail": "3000 → 2900 kcal a day.",
        "calorie_delta_kcal": -100,
        "from_calorie_target": 3000,
        "to_calorie_target": 2900,
    }
    assert payload["last_week"] == {
        "decision": "approved",
        "kind": "calorie_change",
        "action": "+100 kcal",
        "pace_kg_per_week": 0.22,
    }


def test_the_model_input_contains_no_dates_ids_or_free_text():
    payload = note.note_input(suggestion=SUGGESTION, last_decision=LAST_DECISION)
    serialized = json.dumps(payload, sort_keys=True)
    for forbidden in ("2026-10-19", "2026-10-25", "2026-10-12", SUGGESTION["suggestion_id"],
                      "policy", "week_start", "evidence", "suggestion_id"):
        assert forbidden not in serialized, forbidden


@pytest.mark.parametrize("pace,direction", [
    (0.55, "gaining"), (0.01, "gaining"), (-0.42, "losing"), (0, "flat"), (0.0, "flat"),
    (None, None), ("0.5", None), (True, None),
])
def test_the_direction_of_the_weight_change_is_sent_as_a_word(pace, direction):
    # A provider answer once called a pace of +0.42 kg/wk "dropping", so the sign
    # is no longer left to be read off a number.
    evidence = {**SUGGESTION["evidence"], "change_kg_per_week": pace}
    payload = note.note_input(suggestion={**SUGGESTION, "evidence": evidence})
    assert payload["pace"]["weight_direction"] == direction


def test_the_direction_word_never_contradicts_the_pace_it_came_from():
    payload = note.note_input(suggestion=SUGGESTION, last_decision=LAST_DECISION)
    observed = payload["pace"]["observed_kg_per_week"]
    assert observed > 0 and payload["pace"]["weight_direction"] == "gaining"
    # It is the published pace said in a word, not a second opinion about it.
    assert payload["pace"]["weight_direction"] in ("gaining", "losing", "flat")


def test_a_week_without_a_prior_decision_sends_no_last_week_block():
    payload = note.note_input(suggestion=SUGGESTION, last_decision=None)
    assert payload["last_week"] is None


def test_the_input_fingerprint_follows_the_numbers_not_the_key_order():
    payload = note.note_input(suggestion=SUGGESTION, last_decision=LAST_DECISION)
    same = note.note_input(suggestion=dict(reversed(list(SUGGESTION.items()))),
                           last_decision=LAST_DECISION)
    assert note.input_fingerprint(payload) == note.input_fingerprint(same)
    moved = {**SUGGESTION, "evidence": {**SUGGESTION["evidence"], "food_days": 5}}
    assert note.input_fingerprint(
        note.note_input(suggestion=moved, last_decision=LAST_DECISION)
    ) != note.input_fingerprint(payload)


def test_the_prompt_is_fixed_text_and_quotes_no_user_data():
    assert note.PROMPT_VERSION == "4"
    system = note.system_prompt()
    # Asked for shorter than the guard allows, and told which word says the
    # direction — both because the provider kept failing those two ways.
    assert "At most 2 short sentences, 140 characters in total." in system
    # Stated as a count as well as a length: a 78-token answer was refused for
    # being three sentences, which the character rule alone never forbade.
    assert "Exactly 1 or 2 sentences." in system
    assert "Mention at most 2 numbers" in system
    assert "Use weight_direction for the direction of change." in system
    # The length rule is stated as a ceiling the guard enforces, so the answer
    # has somewhere to aim rather than a limit it discovers by being dropped.
    assert str(note.MAX_NOTE_CHARS) in system
    for forbidden in ("3000", "2900", "gain", "kcal a day"):
        assert forbidden not in system, forbidden


# --------------------------------------------------------------------------- #
# What may be shown: the guard
# --------------------------------------------------------------------------- #

def _guard(text):
    payload = note.note_input(suggestion=SUGGESTION, last_decision=LAST_DECISION)
    return note.validate_note(text, payload=payload)


def test_a_short_plain_note_that_only_restates_the_numbers_is_accepted():
    accepted, reason = _guard("Six logged days is solid work. Easing to 2900 kcal "
                              "should bring the pace back toward 0.2 kg a week.")
    assert reason == "ok"
    assert accepted == ("Six logged days is solid work. Easing to 2900 kcal "
                        "should bring the pace back toward 0.2 kg a week.")


def test_a_rounded_restatement_of_an_input_number_is_still_the_same_number():
    accepted, reason = _guard("The scale moved 0.6 kg a week against a 0.2 target. "
                              "Nudging to 2900 kcal is the whole change.")
    assert reason == "ok", accepted


def test_a_number_the_input_never_contained_is_refused():
    accepted, reason = _guard("Great week. Try 2750 kcal a day instead.")
    assert accepted is None and reason == "invented_number"


def test_the_guard_still_refuses_a_note_that_contradicts_the_direction_word():
    # The word is an instruction to the provider, not a new permission: the
    # numbers guard is unchanged and 2750 is still not an input number.
    accepted, reason = _guard("Weight is gaining fast. Try 2750 kcal a day.")
    assert accepted is None and reason == "invented_number"
    accepted, reason = _guard("Weight is gaining steadily and 2900 kcal is the fix.")
    assert reason == "ok", accepted


def test_a_spelled_out_number_the_input_never_contained_is_refused():
    accepted, reason = _guard("You logged four days, which is plenty to act on.")
    assert accepted is None and reason == "invented_number"


def test_a_number_written_with_a_thousands_comma_is_refused_rather_than_parsed():
    accepted, reason = _guard("Easing to 2,900 kcal keeps the pace honest.")
    assert accepted is None and reason == "invented_number"


def test_a_medical_claim_is_refused():
    for text in ("This may diagnose a thyroid problem.",
                 "A 2900 kcal target will treat the plateau.",
                 "Your symptoms suggest a protein deficiency."):
        accepted, reason = _guard(text)
        assert accepted is None and reason == "banned_word", text


def test_a_note_longer_than_the_card_allows_is_trimmed_to_what_fits():
    first = "Six logged days is solid work."
    second = "Easing to 2900 kcal should steady the pace."
    tail = "Everything after this point is padding the card has no room for " * 3
    accepted, reason = _guard(f"{first} {second} {tail.strip()}.")
    assert reason == "ok"
    # The last sentence boundary that fits, not a character count: no half word
    # and no half number survives the cut.
    assert accepted == f"{first} {second}"


def test_the_trim_drops_a_second_sentence_that_does_not_fit():
    first = "Six logged days is solid work."
    second = "Easing to 2900 kcal should steady the pace " + "by a good deal " * 15
    accepted, reason = _guard(f"{first} {second.strip()}.")
    assert reason == "ok"
    assert accepted == first


def test_a_long_answer_with_no_sentence_that_fits_is_refused():
    one_sentence = "Solid work this week and the pace sits above the band you asked for " * 6
    assert len(one_sentence) > note.MAX_NOTE_CHARS
    accepted, reason = _guard(one_sentence.strip() + ".")
    assert accepted is None and reason == "too_long"


def test_a_long_answer_that_never_ends_a_sentence_is_refused():
    accepted, reason = _guard("Solid work this week and the pace is above the band " * 6)
    assert accepted is None and reason == "too_long"


def test_the_trim_never_cuts_inside_a_number():
    first = "The pace is 0.55 kg a week against a target of 0.2."
    tail = "That is the whole story of the week and there is nothing else to add " * 4
    accepted, reason = _guard(f"{first} {tail.strip()}.")
    assert reason == "ok"
    assert accepted == first


def test_a_trimmed_note_must_still_pass_the_number_guard():
    first = "Try 2750 kcal a day instead."
    tail = "That is the only change worth making in the week ahead of you " * 4
    accepted, reason = _guard(f"{first} {tail.strip()}.")
    assert accepted is None and reason == "invented_number"


def test_the_guard_judges_the_trimmed_text_because_that_is_what_the_card_shows():
    # The dropped tail is never shown, never stored and never counted: the
    # guard's job is that the *visible* line quotes no number the card lacks.
    kept = "Six logged days is solid work. Easing to 2900 kcal should steady the pace."
    tail = "Try 2750 kcal instead and keep logging every single day of the week " * 3
    accepted, reason = _guard(f"{kept} {tail.strip()}.")
    assert reason == "ok"
    assert accepted == kept and "2750" not in accepted


def test_a_note_that_already_fits_is_returned_unchanged():
    text = "Six logged days is solid work. Easing to 2900 kcal should steady the pace."
    assert len(text) <= note.MAX_NOTE_CHARS
    assert note.trim_to_card(text) == text


def test_a_short_note_of_three_sentences_is_trimmed_to_two_and_accepted():
    # The live failure this exists for: a note well inside the card's width was
    # refused for nothing but its sentence count, and the week died noteless.
    text = "Nice week. The pace is high. Ease the calories."
    assert len(text) <= note.MAX_NOTE_CHARS
    accepted, reason = _guard(text)
    assert reason == "ok"
    assert accepted == "Nice week. The pace is high."


def test_a_short_note_with_too_many_sentences_is_trimmed_not_refused():
    text = "Nice week. The pace is high. Ease the calories. Keep weighing in."
    assert len(text) <= note.MAX_NOTE_CHARS
    assert note.trim_to_card(text) == "Nice week. The pace is high."
    accepted, reason = _guard(text)
    assert reason == "ok"
    assert accepted == "Nice week. The pace is high."


def test_a_sentence_trimmed_note_still_faces_the_number_guard():
    # The trim is not an escape hatch: the kept sentences are judged exactly as
    # an untrimmed note would be, so an invented number still loses the note.
    text = "Six logged days is solid work. Try 2750 kcal a day. Keep logging."
    assert len(text) <= note.MAX_NOTE_CHARS
    accepted, reason = _guard(text)
    assert accepted is None and reason == "invented_number"


def test_a_number_only_in_the_dropped_third_sentence_is_never_counted():
    kept = ("Six logged days is solid work. "
            "Easing to 2900 kcal should steady the pace.")
    accepted, reason = _guard(f"{kept} Try 2750 kcal instead.")
    assert reason == "ok"
    assert accepted == kept and "2750" not in accepted


def test_a_sentence_trimmed_note_still_faces_the_banned_word_guard():
    text = "Nice week. Your doctor would agree. Keep logging."
    accepted, reason = _guard(text)
    assert accepted is None and reason == "banned_word"


def test_markdown_links_and_emoji_are_refused():
    for text in ("**Great** week, keep going.", "Read https://example.com for more.",
                 "Great week \U0001f4aa keep going."):
        accepted, reason = _guard(text)
        assert accepted is None and reason == "unsupported_characters", text


def test_an_empty_or_non_string_answer_is_refused():
    for value in ("", "   ", None, 7, {"note": "hi"}):
        accepted, reason = note.validate_note(value, payload={})
        assert accepted is None and reason == "empty"


def test_surrounding_whitespace_is_normalised_before_the_length_check():
    accepted, reason = _guard("  Solid week.\n Keep the plan.  ")
    assert reason == "ok"
    assert accepted == "Solid week. Keep the plan."


def test_the_guard_never_accepts_a_note_that_narrates_its_own_instructions():
    # A colon never survives the character check, so the echo is written the one
    # way that would otherwise read as prose.
    accepted, reason = _guard("Here is your note \u2014 solid week, keep going.")
    assert accepted is None and reason == "banned_word"
    accepted, reason = _guard("Here is the answer the prompt asked for.")
    assert accepted is None and reason == "banned_word"
    accepted, reason = _guard("Here is my summary of the JSON you sent.")
    assert accepted is None and reason == "banned_word"


@pytest.mark.parametrize("reason", note.REJECTION_REASONS)
def test_every_rejection_reason_is_a_stable_machine_code(reason):
    assert reason == reason.lower()
    assert " " not in reason
