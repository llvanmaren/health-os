"""Anthropic Messages adapter for the optional weekly note (S13 step 2).

The same owner boundary the vision gateway keeps (issue #143), with the same
four-part gate: a credential alone must never activate transmission. Enabling
the note requires the reviewed enable flag, the already-present
``ANTHROPIC_API_KEY``, a model that is exactly an approved allowlist entry, and
an explicitly configured monthly cap no higher than the one shared application
ceiling. A kill switch overrides all of it.

Differences from ``app/anthropic_vision.py``, and why:

- **Text only.** No image, no tool, no schema. The request body is the fixed
  prompt plus the small JSON block of numbers the review already published, so
  the bound on what may leave is a bound on one short string.
- **Thinking explicitly off.** Rephrasing numbers that are already decided
  needs no reasoning, and left unsaid an approved model spends the whole
  output ceiling thinking and answers nothing (see :data:`THINKING_OFF`).
- **One short timeout.** A note is decoration on a card the owner is already
  reading, so it gets :data:`TIMEOUT_SECONDS` and is never retried.
- **Its own cheap default.** ``claude-haiku-5-5`` unless the owner names the
  other approved model, because this job is a rephrasing.

Nothing here reads ``os.environ``, opens a connection, or writes: the caller
passes the environment mapping and the transport in, exactly as the vision
modules do, so a test cannot accidentally reach the provider.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass

from . import coaching_note
from . import openai_vision as shared
from .openai_vision import (  # noqa: F401  (re-exported for callers)
    ProviderFailure, ProviderRequest, ProviderTimeout, ProviderUnreachable,
    VisionDisabled, urllib_transport,
)
from .openai_vision import HARD_MONTHLY_CAP_CENTS

ENV_API_KEY = "ANTHROPIC_API_KEY"
ENV_ENABLED = "HEALTH_OS_ANTHROPIC_NOTE_ENABLED"
ENV_MODEL = "HEALTH_OS_ANTHROPIC_NOTE_MODEL"
ENV_MONTHLY_CAP_CENTS = "HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS"
ENV_KILL_SWITCH = "HEALTH_OS_ANTHROPIC_NOTE_KILL_SWITCH"

PROVIDER_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"

# Owner-supplied planning rates in dollars per million tokens, not a live
# pricing lookup — the same table the vision adapter is sized against.
APPROVED_MODELS = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2, 10)}
DEFAULT_MODEL = "claude-haiku-5-5"
"""The cheap model. Rephrasing six numbers does not need the expensive one."""

MAX_INPUT_TOKENS = 2_000

# How each approved model is told not to think. The field is mandatory and
# model-specific: a request without it spends the whole output ceiling on
# adaptive thinking and comes back as one empty thinking block with
# ``stop_reason: "max_tokens"`` — the live failure this table exists to stop.
# ``{"type": "disabled"}`` is what ``claude-haiku-5-5`` accepts and what
# ``claude-sonnet-5-5`` rejects with an HTTP 400 naming ``between_tools``, so
# there is no single value to send and no value may be guessed for a model
# that is not listed here.
THINKING_OFF = {
    "claude-haiku-5-5": {"type": "disabled"},
    "claude-sonnet-5-5": {"type": "between_tools"},
}

# Content blocks that are reasoning, not an answer. They are dropped before the
# answer is counted: with thinking off they should never arrive, and if one
# does it must not be mistaken for the note or make a real note unreadable.
THINKING_BLOCK_TYPES = ("thinking", "redacted_thinking")

MAX_OUTPUT_TOKENS = 200
"""Sized to the note the prompt asks for, with room to be trimmed back to it.

A note that fits the card is at most :data:`coaching_note.MAX_NOTE_CHARS`
characters, which is well under 100 tokens, so 200 is already generous and
halves the old ceiling. It is deliberately *not* cut to the note's own length:
an answer stopped at the ceiling comes back with ``stop_reason: "max_tokens"``
and is refused outright (see :func:`generate`), whereas an answer that merely
rambles arrives complete and :func:`coaching_note.trim_to_card` can still keep
the sentences that fit. The live rejection this sizing is drawn from spent 174
output tokens, so the headroom is what lets that week yield a note at all.
"""
TIMEOUT_SECONDS = 8.0
RESERVATION_CENTS = 1
"""One cent per note, booked before transmission and never refunded after it.

This is a *reservation*, not a measured cost: it is the ceiling the worst case
of every approved model fits inside (see
:func:`worst_case_cents`), so the monthly cap is enforced against money that
might have been spent rather than money proven to have been.
"""

MAX_RESPONSE_BYTES = 16 * 1024
"""A note is two sentences. Anything of this size is already not a note."""


def worst_case_cents(model: str) -> int:
    """The most one request to ``model`` could cost, in whole cents, rounded up."""
    input_rate, output_rate = APPROVED_MODELS[model]
    return math.ceil((MAX_INPUT_TOKENS * input_rate + MAX_OUTPUT_TOKENS * output_rate) / 10_000)


@dataclass(frozen=True)
class NoteConfig:
    """Resolved note configuration. Never carries the credential itself."""

    state: str = "disabled"
    reason: str = "not_enabled"
    model: str | None = None
    monthly_cap_cents: int | None = None
    reservation_cents: int | None = None
    api_key_present: bool = False

    @property
    def enabled(self) -> bool:
        return self.state == "enabled"


@dataclass(frozen=True)
class NoteResult:
    """One provider answer, still unvalidated text."""

    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


def resolve_config(env: Mapping[str, str]) -> NoteConfig:
    """Fail closed to a machine-readable disabled reason unless every gate passes."""
    present = bool(str(env.get(ENV_API_KEY, "")).strip())

    def disabled(reason: str) -> NoteConfig:
        return NoteConfig(reason=reason, api_key_present=present)

    if shared._flag(env, ENV_KILL_SWITCH):
        return disabled("kill_switch_engaged")
    if not shared._flag(env, ENV_ENABLED):
        return disabled("not_enabled")
    if not present:
        return disabled("missing_api_key")
    # Unset means the default model; anything else is compared byte-exactly, so
    # a padded or differently-cased value is a misconfiguration, not a near miss.
    raw_model = env.get(ENV_MODEL)
    model = DEFAULT_MODEL if raw_model in (None, "") else raw_model
    if model not in APPROVED_MODELS:
        return disabled("model_not_allowlisted")
    if worst_case_cents(model) > RESERVATION_CENTS:
        return disabled("model_not_allowlisted")
    cap = shared._positive_int(env.get(ENV_MONTHLY_CAP_CENTS))
    if cap is None or cap > HARD_MONTHLY_CAP_CENTS or cap < RESERVATION_CENTS:
        return disabled("cap_not_configured")
    return NoteConfig(state="enabled", reason="", model=model, monthly_cap_cents=cap,
                      reservation_cents=RESERVATION_CENTS, api_key_present=True)


def capabilities(config: NoteConfig) -> dict:
    """Public capability view: truthful about the gate, silent about the key."""
    return {
        "state": config.state,
        "reason": config.reason,
        "provider": "anthropic",
        "model": config.model,
        "monthly_cap_cents": config.monthly_cap_cents,
        "reservation_cents": config.reservation_cents,
        # The note is written after every number is already fixed, so it cannot
        # change a target, a suggestion, or a verdict. Said out loud in the
        # payload so the UI never has to assume it.
        "writes_numbers": False,
        "prompt_version": coaching_note.PROMPT_VERSION,
        "max_note_chars": coaching_note.MAX_NOTE_CHARS,
        "retention": {
            "health_os_persists_prompt": False,
            "health_os_persists_accepted_note": True,
            "provider_application_state_storage": "provider_terms_apply",
            "zero_data_retention_verified": False,
            "summary": "Health OS stores the accepted note so it is written once "
                       "per week, and never stores the prompt or a rejected answer. "
                       "Anthropic retention terms apply and have not been verified "
                       "for this project.",
        },
    }


def build_request(*, config: NoteConfig, credential: str, payload: dict) -> ProviderRequest:
    """One outbound request, or a refusal. Builds nothing for a closed gate."""
    if not config.enabled or config.model not in APPROVED_MODELS:
        raise VisionDisabled(config.reason or "not_enabled")
    if config.model not in THINKING_OFF:
        # No thinking-off field for this model is known, so nothing is sent.
        raise VisionDisabled("model_not_allowlisted")
    if not str(credential).strip():
        raise VisionDisabled("missing_api_key")
    block = coaching_note.canonical_input(payload)
    system = coaching_note.system_prompt()
    # Conservative planning bound: one token per UTF-8 byte of the fixed prompt
    # and the numbers block, plus 256 tokens of provider framing.
    if len((system + block).encode()) + 256 > MAX_INPUT_TOKENS:
        raise VisionDisabled("input_budget_exceeded")
    body = {
        "model": config.model,
        "max_tokens": MAX_OUTPUT_TOKENS,
        "thinking": THINKING_OFF[config.model],
        "system": system,
        "messages": [{"role": "user", "content": [{"type": "text", "text": block}]}],
    }
    return ProviderRequest(
        url=PROVIDER_URL, timeout_seconds=TIMEOUT_SECONDS,
        headers={"x-api-key": credential, "anthropic-version": ANTHROPIC_VERSION,
                 "content-type": "application/json"},
        body=json.dumps(body, separators=(",", ":")).encode(),
    )


def generate(*, config: NoteConfig, credential: str, payload: dict,
             transport: shared.Transport) -> NoteResult:
    """Ask once for one note. Never retries, and never returns partial text."""
    request = build_request(config=config, credential=credential, payload=payload)
    try:
        response = transport(request)
    except ProviderTimeout:
        raise ProviderFailure("provider_timeout") from None
    except ProviderUnreachable:
        raise ProviderFailure("provider_unreachable") from None
    except ProviderFailure:
        raise
    except Exception:
        raise ProviderFailure("provider_unreachable") from None
    status = getattr(response, "status", 0)
    body = getattr(response, "body", b"") or b""
    if len(body) > MAX_RESPONSE_BYTES:
        raise ProviderFailure("provider_output_invalid", status)
    if status == 429:
        raise ProviderFailure("provider_rate_limited", status)
    if status in (408, 504):
        raise ProviderFailure("provider_timeout", status)
    if 500 <= status <= 599:
        raise ProviderFailure("provider_unavailable", status)
    if status != 200:
        raise ProviderFailure("provider_rejected", status)
    envelope = shared._loads(body)
    if not isinstance(envelope, dict):
        raise ProviderFailure("provider_output_invalid")
    content = envelope.get("content")
    if envelope.get("stop_reason") == "refusal" or (isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "refusal" for part in content
    )):
        raise ProviderFailure("provider_refused")
    # A note cut off at the token ceiling is half a sentence, which is worse
    # than no note: it is refused rather than shown or trimmed.
    if envelope.get("stop_reason") != "end_turn":
        raise ProviderFailure("provider_output_incomplete")
    if envelope.get("model") != config.model:
        raise ProviderFailure("provider_model_mismatch")
    if not isinstance(content, list):
        raise ProviderFailure("provider_output_invalid")
    # A reasoning block is not an answer: drop it, then require that exactly one
    # block is left and that it is one non-empty piece of text. A response that
    # is nothing but thinking therefore yields no note, as does a response that
    # smuggles a second block alongside the text.
    parts = [block for block in content
             if not (isinstance(block, dict) and block.get("type") in THINKING_BLOCK_TYPES)]
    if len(parts) != 1 or not isinstance(parts[0], dict):
        raise ProviderFailure("provider_output_invalid")
    part = parts[0]
    if part.get("type") != "text" or not isinstance(part.get("text"), str):
        raise ProviderFailure("provider_output_invalid")
    # Empty text is no answer at all. Whitespace is left to the guard, which
    # already reports it as "empty" and is the one place that judges text.
    if not part["text"]:
        raise ProviderFailure("provider_output_invalid")
    usage = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    return NoteResult(
        text=part["text"], model=config.model,
        input_tokens=shared._usage_int(usage.get("input_tokens")),
        output_tokens=shared._usage_int(usage.get("output_tokens")),
    )
