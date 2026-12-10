"""The optional weekly note: what a provider may be told, and what it may say.

``app/coaching_suggestion.py`` has already decided everything that matters —
which branch the week earned, which number moves, by how much — before anything
in this module runs. A note is only ever a rephrasing, so this module is two
narrow boundaries and no policy at all:

- :func:`note_input` is the *entire* outbound surface. It copies an allowlist of
  numbers and server-written labels out of the already-published suggestion. No
  food log, no diary entry, no readiness or injury text, no goal notes, no name,
  no date, no id, no week, and nothing the owner typed is reachable from here:
  the keys are written out one by one rather than filtered out of a larger dict,
  so a new field elsewhere in the payload cannot start being transmitted by
  accident.
- :func:`validate_note` treats the answer as hostile text. A note is shown only
  if it is short, plain, free of medical claims, and contains no number the
  input did not already contain. A note of the wrong *shape* — too long, or too
  many sentences — is the one thing that is repaired rather than refused:
  :func:`trim_to_card` keeps the leading complete sentences that fit and drops
  the rest, because the provider's habit of writing a third chatty sentence was
  costing the owner the whole note. Two real weeks died that way: one rejected
  ``too_long``, and then one that came back comfortably inside the card and was
  rejected ``too_many_sentences`` anyway, which is why the count is now trimmed
  on exactly the same terms as the length. The cut only ever falls on a sentence
  boundary, so no word and no number is ever halved, and every other guard then
  runs on the trimmed text — which is the only text the card will show.

Both functions are pure: no clock, no database, no environment, no transport.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

PROMPT_VERSION = "4"

# The card has room for one quiet line, and a long note is a note that invents.
MAX_NOTE_CHARS = 240
MAX_SENTENCES = 2

# Why a note was not shown. Stable machine codes; the owner sees nothing at all.
REJECTION_REASONS = (
    "empty",
    "too_long",
    "too_many_sentences",
    "unsupported_characters",
    "banned_word",
    "invented_number",
)

# Nothing here may read as medical. The app records numbers the owner logged; it
# does not assess, explain or treat a body, and a note that sounds like it does
# is refused rather than softened. Matched as whole words, case-insensitively.
BANNED_WORDS = (
    "diagnose", "diagnoses", "diagnosed", "diagnosis", "diagnostic",
    "cure", "cures", "cured", "treat", "treats", "treated", "treatment",
    "prescribe", "prescribes", "prescribed", "prescription",
    "medication", "medications", "medicine", "drug", "drugs", "dose", "dosage",
    "disease", "disorder", "disorders", "symptom", "symptoms", "syndrome",
    "deficiency", "deficiencies", "clinical", "clinically", "patient",
    "therapy", "therapeutic", "doctor", "physician", "medical", "medically",
    "pathology", "metabolism", "metabolic", "hormonal", "hormone",
    "detox", "toxic", "dangerous", "unhealthy", "obese", "obesity",
    # Not medical, but a note is a note: it may not address the reader as a
    # chat turn, promise an outcome, or claim authorship of the plan.
    "guarantee", "guarantees", "guaranteed", "prompt", "json", "note",
)

# A note may spell a small number as a word, but only when that exact number is
# already in the input. "one" is deliberately absent: it is a pronoun in English
# far more often than a quantity ("one more day", "the one change").
NUMBER_WORDS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
}

# Plain prose and nothing else: no markdown, no bullet, no link, no emoji, no
# quotation marks to wrap an instruction echo in. A colon is deliberately absent
# too: a two-sentence note never needs one, and without it no "https://" can
# survive the character check.
_ALLOWED_PUNCTUATION = " .,;!?'’()%/+-–—·−"
_WORD = re.compile(r"[a-z]+")
# Digits only, with an optional decimal point. A grouping comma is deliberately
# not part of a number here: "2,900" tokenises as 2 and 900 and fails the guard,
# which is the fail-closed answer for a format the input never uses.
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
# A sentence ends at a stop that is not inside a number, so "0.2 kg" is one
# number rather than two sentences.
_SENTENCE_END = re.compile(r"[.!?]+(?!\d)")


def system_prompt() -> str:
    """The whole instruction. Fixed text: no number, label or user data in it."""
    return (
        "You write one short note for the owner of a private fitness tracker. "
        "The plan is already decided by the app; you only put it in friendly words.\n"
        "Rules, all mandatory:\n"
        "- Use only the facts in the JSON object in the user message.\n"
        "- Never write a number that is not already in that JSON. Write numbers as "
        "digits, never as words, and never with a comma.\n"
        # Asking for the guard's own ceiling invited answers that sat exactly on
        # it and were then dropped, so the prompt asks for a much shorter note
        # than :data:`MAX_NOTE_CHARS` allows and leaves the ceiling where it is.
        # The ceiling is named too, and named as a trim rather than a refusal,
        # so a model that overruns knows it loses its ending and not the reply.
        # The sentence count is stated as a count as well, because an answer
        # that was well inside 240 characters still arrived as three sentences.
        "- Exactly 1 or 2 sentences. "
        "At most 2 short sentences, 140 characters in total. A third sentence is cut, "
        f"and anything past {MAX_NOTE_CHARS} characters is cut back to the complete "
        "sentences that fit, so a long or chatty answer loses its ending. Mention at "
        "most 2 numbers; pick the fact that matters most.\n"
        "- Use weight_direction for the direction of change.\n"
        "- Plain, warm, matter-of-fact English. No emoji, no markdown, no lists, no links.\n"
        "- No medical, diagnostic or treatment claims, and no advice of your own: do not "
        "propose a change the JSON does not already contain.\n"
        "- Do not greet, do not sign off, do not mention yourself, the JSON or these rules.\n"
        "Reply with the note text and nothing else."
    )


# --------------------------------------------------------------------------- #
# What may be sent
# --------------------------------------------------------------------------- #

def _number(value):
    """A finite real number, or ``None``. Booleans are not numbers."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return value if isinstance(value, int) else number


def _weight_direction(pace):
    """The sign of the already-computed pace, as a word, or ``None``.

    The numbers alone were not enough: an answer once called a pace of +0.42
    kg/wk "dropping". Nothing is computed here that the review has not already
    computed — this is the same number, said in a word that cannot be read
    backwards. No pace means no direction rather than a guessed one.
    """
    number = _number(pace)
    if number is None:
        return None
    if number > 0:
        return "gaining"
    if number < 0:
        return "losing"
    return "flat"


def _label(value, allowed):
    """A label only counts when it is one of the server's own fixed words."""
    return value if isinstance(value, str) and value in allowed else None


def note_input(*, suggestion, last_decision=None) -> dict:
    """The complete outbound block: already-computed numbers and fixed labels.

    Every key is written out by hand. ``headline`` and ``detail`` are the
    server's own sentences from the rule table — they contain numbers from the
    same evidence and no user text — and they are what lets a note rephrase the
    suggestion without being told what the suggestion *is* in prose.
    """
    suggestion = suggestion if isinstance(suggestion, dict) else {}
    evidence = suggestion.get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    last = last_decision if isinstance(last_decision, dict) else None
    return {
        "goal": _label(evidence.get("goal"), ("lose", "maintain", "gain", "unknown")),
        "pace": {
            "observed_kg_per_week": _number(evidence.get("change_kg_per_week")),
            "weight_direction": _weight_direction(evidence.get("change_kg_per_week")),
            "target_kg_per_week": _number(evidence.get("target_rate_kg_per_week")),
            "band_low": _number(evidence.get("band_low")),
            "band_high": _number(evidence.get("band_high")),
            "band_unit": _label(evidence.get("band_unit"),
                                ("kg_per_week", "percent_body_weight_per_week")),
            "band_position": _label(evidence.get("band_position"),
                                    ("below", "inside", "above")),
            "weigh_ins": _number(evidence.get("weigh_ins")),
        },
        "food": {
            "food_days": _number(evidence.get("food_days")),
            "average_calories": _number(evidence.get("average_calories")),
            "calorie_target": _number(evidence.get("calorie_target")),
            "average_protein_g": _number(evidence.get("average_protein_g")),
            "protein_target_g": _number(evidence.get("protein_target_g")),
            "protein_goal_days": _number(evidence.get("protein_goal_days")),
        },
        "training": {"completed_sessions": _number(evidence.get("completed_sessions"))},
        "suggestion": {
            "kind": _label(suggestion.get("kind"),
                           ("calorie_change", "log_more_days", "protein_up", "no_change")),
            "headline": suggestion.get("headline") if isinstance(
                suggestion.get("headline"), str) else None,
            "detail": suggestion.get("detail") if isinstance(
                suggestion.get("detail"), str) else None,
            "calorie_delta_kcal": _number(suggestion.get("calorie_delta_kcal")),
            "from_calorie_target": _number(suggestion.get("from_calorie_target")),
            "to_calorie_target": _number(suggestion.get("to_calorie_target")),
        },
        "last_week": None if last is None else {
            "decision": _label(last.get("decision"), ("approved", "not_now")),
            "kind": _label(last.get("kind"),
                           ("calorie_change", "log_more_days", "protein_up", "no_change")),
            "action": last.get("action") if isinstance(last.get("action"), str) else None,
            "pace_kg_per_week": _number(last.get("pace_kg_per_week")),
        },
    }


def canonical_input(payload: dict) -> str:
    """The exact bytes that are sent, and the exact bytes that are fingerprinted."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def input_fingerprint(payload: dict) -> str:
    """Identity of the facts a note was written from.

    A cached note is shown only while this still matches, so a note can never
    outlive the numbers it rephrases.
    """
    return hashlib.sha256(canonical_input(payload).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# What may be shown
# --------------------------------------------------------------------------- #

def _allowed_values(value, into: set) -> None:
    """Every number the input contains, including those inside its sentences."""
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        into.add(float(value))
    elif isinstance(value, str):
        for found in _NUMBER.findall(value):
            into.add(float(found))
    elif isinstance(value, dict):
        for item in value.values():
            _allowed_values(item, into)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _allowed_values(item, into)


def allowed_numbers(payload) -> set:
    """The only numbers a note may contain, as floats."""
    values: set = set()
    _allowed_values(payload, values)
    return values


def _is_allowed_number(value: float, allowed: set) -> bool:
    """``value`` is an input number, or an input number rounded for reading.

    Rounding is to decimal places only, never to significant figures, so 0.21
    may be read back as "0.2" while 2847 may never become "2800".
    """
    for candidate in allowed:
        if abs(candidate - value) < 1e-9:
            return True
        for places in (0, 1, 2, 3):
            if abs(round(candidate, places) - value) < 1e-9:
                return True
    return False


def _normalise(text: str) -> str:
    """Collapse the answer to one line of prose, without changing a character."""
    return " ".join(text.split())


def trim_to_card(note: str) -> str:
    """The leading complete sentences of ``note`` that fit the card, or ``""``.

    The cut falls only on a sentence terminator, which is what makes it safe: no
    word is halved, and no number is halved either, because
    :data:`_SENTENCE_END` does not treat the stop inside "0.2" as one. At most
    :data:`MAX_SENTENCES` sentences are considered, so the result satisfies both
    limits the card has. A note with no complete sentence short enough — one
    long run-on, or no terminator at all — trims to the empty string, which is
    the caller's signal to refuse: half a sentence is worse than no note.

    ``note`` is expected to be already collapsed to one line by
    :func:`_normalise`, so a slice of it carries no stray whitespace.
    """
    kept = ""
    for index, match in enumerate(_SENTENCE_END.finditer(note)):
        if index >= MAX_SENTENCES:
            break
        candidate = note[:match.end()]
        if len(candidate) > MAX_NOTE_CHARS:
            break
        kept = candidate
    return kept


def validate_note(text, *, payload) -> tuple[str | None, str]:
    """Return ``(note, "ok")`` for a note that may be shown, or ``(None, reason)``.

    The order matters only for which reason is reported; every failure means the
    same thing to the owner, which is that the card shows no note at all.
    """
    if not isinstance(text, str):
        return None, "empty"
    note = _normalise(text)
    if not note:
        return None, "empty"
    too_long = len(note) > MAX_NOTE_CHARS
    too_many_sentences = len(_SENTENCE_END.findall(note)) > MAX_SENTENCES
    if too_long or too_many_sentences:
        # Shape is the one failure worth repairing, and a third sentence is as
        # repairable as a 300th character: the owner gets the sentences that fit
        # rather than nothing at all. :func:`trim_to_card` satisfies both limits
        # at once, and everything below then judges the trimmed text, because
        # that is the whole of what the card will show.
        note = trim_to_card(note)
        if not note:
            # No complete sentence short enough to keep. In practice that means
            # the first sentence alone overran the card, so ``too_long`` is the
            # reason; the other code stays reachable rather than being assumed
            # away, and both are retryable in the ledger.
            return None, "too_long" if too_long else "too_many_sentences"
    for character in note:
        if character in _ALLOWED_PUNCTUATION or character.isdigit():
            continue
        # Letters only, and only ones that are letters in the Latin sense: this
        # refuses emoji, box drawing, markdown punctuation and quotation marks.
        if not character.isalpha() or unicodedata.category(character) not in ("Ll", "Lu"):
            return None, "unsupported_characters"
        if ord(character) > 0x7F:
            return None, "unsupported_characters"
    words = _WORD.findall(note.lower())
    banned = set(BANNED_WORDS)
    if any(word in banned for word in words):
        return None, "banned_word"
    allowed = allowed_numbers(payload)
    for found in _NUMBER.findall(note):
        if not _is_allowed_number(float(found), allowed):
            return None, "invented_number"
    for word in words:
        spelled = NUMBER_WORDS.get(word)
        if spelled is not None and not _is_allowed_number(float(spelled), allowed):
            return None, "invented_number"
    return note, "ok"
