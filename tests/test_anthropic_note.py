"""The weekly note's provider adapter: off by default, bounded, mocked only.

No socket is opened anywhere in this file. Every transport is a function that
returns a synthetic envelope, and the real one is never constructed, so a
misconfigured test cannot spend money or reach api.anthropic.com.
"""

from __future__ import annotations

import json

import pytest

from app import anthropic_note as adapter
from app import coaching_note as note
from app import openai_vision as shared
from test_coaching_note import LAST_DECISION, SUGGESTION

PAYLOAD = note.note_input(suggestion=SUGGESTION, last_decision=LAST_DECISION)


def env(**overrides):
    values = {
        "ANTHROPIC_API_KEY": "synthetic-anthropic-key",
        "HEALTH_OS_ANTHROPIC_NOTE_ENABLED": "true",
        "HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS": "50",
    }
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not None}


def envelope(text="Solid week. Easing to 2900 kcal is the whole change.", **overrides):
    value = {
        "model": adapter.DEFAULT_MODEL,
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 412, "output_tokens": 31},
    }
    value.update(overrides)
    return shared.ProviderResponse(200, json.dumps(value).encode())


# --------------------------------------------------------------------------- #
# Off by default; every gate closes on its own
# --------------------------------------------------------------------------- #

def test_the_note_provider_is_off_when_nothing_is_configured():
    config = adapter.resolve_config({})
    assert config.enabled is False
    assert config.reason == "not_enabled"
    assert config.model is None


def test_a_credential_alone_never_enables_the_note():
    config = adapter.resolve_config({"ANTHROPIC_API_KEY": "synthetic-anthropic-key"})
    assert config.enabled is False
    assert config.reason == "not_enabled"
    assert config.api_key_present is True


@pytest.mark.parametrize("overrides,reason", [
    ({"HEALTH_OS_ANTHROPIC_NOTE_ENABLED": "false"}, "not_enabled"),
    # The shared flag helper accepts "true" in any case, padded; nothing else.
    ({"HEALTH_OS_ANTHROPIC_NOTE_ENABLED": "1"}, "not_enabled"),
    ({"HEALTH_OS_ANTHROPIC_NOTE_ENABLED": "yes"}, "not_enabled"),
    ({"HEALTH_OS_ANTHROPIC_NOTE_KILL_SWITCH": "true"}, "kill_switch_engaged"),
    ({"ANTHROPIC_API_KEY": ""}, "missing_api_key"),
    ({"HEALTH_OS_ANTHROPIC_NOTE_MODEL": "claude-other"}, "model_not_allowlisted"),
    ({"HEALTH_OS_ANTHROPIC_NOTE_MODEL": " claude-haiku-5-5"}, "model_not_allowlisted"),
    ({"HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS": None}, "cap_not_configured"),
    ({"HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS": "0"}, "cap_not_configured"),
    ({"HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS": "-5"}, "cap_not_configured"),
    ({"HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS": "abc"}, "cap_not_configured"),
    # Above the one shared application ceiling the vision gateway already keeps.
    ({"HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS": "701"}, "cap_not_configured"),
])
def test_every_gate_fails_closed_with_its_own_reason(overrides, reason):
    config = adapter.resolve_config(env(**overrides))
    assert config.enabled is False
    assert config.reason == reason


def test_the_kill_switch_beats_a_fully_configured_gate():
    config = adapter.resolve_config(env(HEALTH_OS_ANTHROPIC_NOTE_KILL_SWITCH="true"))
    assert config.reason == "kill_switch_engaged"


def test_the_enable_flag_matches_the_shared_vision_helper():
    assert adapter.resolve_config(env(HEALTH_OS_ANTHROPIC_NOTE_ENABLED="TRUE ")).enabled is True


def test_a_fully_configured_gate_defaults_to_the_cheap_model():
    config = adapter.resolve_config(env())
    assert config.enabled is True
    assert config.reason == ""
    assert config.model == "claude-haiku-5-5" == adapter.DEFAULT_MODEL
    assert config.monthly_cap_cents == 50
    assert config.reservation_cents == adapter.RESERVATION_CENTS


def test_the_approved_list_is_exactly_the_two_reviewed_models():
    assert set(adapter.APPROVED_MODELS) == {"claude-haiku-5-5", "claude-sonnet-5-5"}
    for model in adapter.APPROVED_MODELS:
        config = adapter.resolve_config(env(HEALTH_OS_ANTHROPIC_NOTE_MODEL=model))
        assert config.enabled is True and config.model == model


def test_the_reservation_covers_the_worst_case_cost_of_every_approved_model():
    for model in adapter.APPROVED_MODELS:
        assert adapter.worst_case_cents(model) <= adapter.RESERVATION_CENTS


def test_the_cap_may_never_exceed_the_shared_application_ceiling():
    assert adapter.HARD_MONTHLY_CAP_CENTS == shared.HARD_MONTHLY_CAP_CENTS
    assert adapter.resolve_config(
        env(HEALTH_OS_ANTHROPIC_NOTE_MONTHLY_CAP_CENTS=str(shared.HARD_MONTHLY_CAP_CENTS))
    ).enabled is True


def test_capabilities_report_the_gate_without_reporting_the_credential():
    reported = adapter.capabilities(adapter.resolve_config(env()))
    assert reported["state"] == "enabled"
    assert reported["provider"] == "anthropic"
    assert reported["model"] == adapter.DEFAULT_MODEL
    assert reported["writes_numbers"] is False
    assert "api_key_present" not in reported
    assert "synthetic-anthropic-key" not in json.dumps(reported)


# --------------------------------------------------------------------------- #
# The request: text only, bounded, and nothing the owner typed
# --------------------------------------------------------------------------- #

def test_the_request_sends_only_the_fixed_prompt_and_the_numbers_block():
    config = adapter.resolve_config(env())
    request = adapter.build_request(config=config, credential="k", payload=PAYLOAD)
    assert request.url == "https://api.anthropic.com/v1/messages"
    assert request.timeout_seconds == adapter.TIMEOUT_SECONDS <= 8
    body = json.loads(request.body)
    assert body["model"] == adapter.DEFAULT_MODEL
    # Generous for a 240-character note, but deliberately not tight: a reply
    # stopped at the ceiling is refused, while a merely wordy one is trimmed.
    assert body["max_tokens"] == adapter.MAX_OUTPUT_TOKENS == 200
    assert body["thinking"] == {"type": "disabled"}
    assert body["system"] == note.system_prompt()
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": note.canonical_input(PAYLOAD)}]}
    ]
    assert "tools" not in body and "tool_choice" not in body
    assert request.headers["x-api-key"] == "k"
    assert request.headers["anthropic-version"] == "2023-06-01"


@pytest.mark.parametrize("model,thinking", [
    ("claude-haiku-5-5", {"type": "disabled"}),
    ("claude-sonnet-5-5", {"type": "between_tools"}),
])
def test_every_approved_model_is_told_not_to_think_in_the_way_it_accepts(model, thinking):
    # The value is not the same for both: claude-sonnet-5-5 answers
    # {"type": "disabled"} with an HTTP 400 naming between_tools, and
    # claude-haiku-5-5 is the other way round. A wrong value is a dead request.
    config = adapter.resolve_config(env(HEALTH_OS_ANTHROPIC_NOTE_MODEL=model))
    body = json.loads(adapter.build_request(
        config=config, credential="k", payload=PAYLOAD).body)
    assert body["model"] == model
    assert body["thinking"] == thinking == adapter.THINKING_OFF[model]


def test_no_approved_model_may_be_sent_without_a_thinking_field():
    # Without this field the provider spent the whole output ceiling on adaptive
    # thinking and returned no text at all, which is the bug this fixes.
    assert set(adapter.THINKING_OFF) == set(adapter.APPROVED_MODELS)
    for model in adapter.APPROVED_MODELS:
        config = adapter.resolve_config(env(HEALTH_OS_ANTHROPIC_NOTE_MODEL=model))
        assert "thinking" in json.loads(adapter.build_request(
            config=config, credential="k", payload=PAYLOAD).body)


def test_a_model_with_no_known_thinking_field_builds_no_request(monkeypatch):
    config = adapter.resolve_config(env())
    monkeypatch.delitem(adapter.THINKING_OFF, "claude-haiku-5-5")
    with pytest.raises(shared.VisionDisabled) as raised:
        adapter.build_request(config=config, credential="k", payload=PAYLOAD)
    assert raised.value.reason == "model_not_allowlisted"


def test_a_disabled_gate_cannot_build_a_request_at_all():
    with pytest.raises(shared.VisionDisabled):
        adapter.build_request(config=adapter.resolve_config({}), credential="k", payload=PAYLOAD)
    with pytest.raises(shared.VisionDisabled):
        adapter.build_request(config=adapter.resolve_config(env()), credential="  ",
                              payload=PAYLOAD)


def test_an_oversized_input_block_is_refused_before_transmission():
    config = adapter.resolve_config(env())
    with pytest.raises(shared.VisionDisabled) as raised:
        adapter.build_request(config=config, credential="k",
                              payload={"filler": ["x" * 400] * 100})
    assert raised.value.reason == "input_budget_exceeded"


# --------------------------------------------------------------------------- #
# The answer: one text block, or no note
# --------------------------------------------------------------------------- #

def _generate(response, **overrides):
    config = adapter.resolve_config(env(**overrides))
    return adapter.generate(config=config, credential="k", payload=PAYLOAD,
                            transport=lambda request: response)


def test_one_text_block_is_returned_with_its_usage():
    result = _generate(envelope())
    assert result.text == "Solid week. Easing to 2900 kcal is the whole change."
    assert result.model == adapter.DEFAULT_MODEL
    assert (result.input_tokens, result.output_tokens) == (412, 31)


@pytest.mark.parametrize("response,outcome", [
    (shared.ProviderResponse(429, b"{}"), "provider_rate_limited"),
    (shared.ProviderResponse(408, b"{}"), "provider_timeout"),
    (shared.ProviderResponse(500, b"{}"), "provider_unavailable"),
    (shared.ProviderResponse(403, b"{}"), "provider_rejected"),
    (shared.ProviderResponse(200, b"not json"), "provider_output_invalid"),
    (shared.ProviderResponse(200, b"[]"), "provider_output_invalid"),
])
def test_every_provider_failure_becomes_a_controlled_outcome(response, outcome):
    with pytest.raises(shared.ProviderFailure) as raised:
        _generate(response)
    assert raised.value.outcome == outcome


@pytest.mark.parametrize("overrides,outcome", [
    ({"stop_reason": "max_tokens"}, "provider_output_incomplete"),
    ({"stop_reason": "refusal"}, "provider_refused"),
    ({"model": "claude-sonnet-5-5"}, "provider_model_mismatch"),
    ({"content": []}, "provider_output_invalid"),
    ({"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]},
     "provider_output_invalid"),
    ({"content": [{"type": "tool_use", "name": "x", "input": {}}]}, "provider_output_invalid"),
    ({"content": [{"type": "text", "text": 7}]}, "provider_output_invalid"),
])
def test_an_envelope_that_is_not_one_plain_text_block_is_refused(overrides, outcome):
    with pytest.raises(shared.ProviderFailure) as raised:
        _generate(envelope(**overrides))
    assert raised.value.outcome == outcome


@pytest.mark.parametrize("content", [
    [{"type": "thinking", "thinking": "weighing it up", "signature": "sig"},
     {"type": "text", "text": "Solid week. Easing to 2900 kcal is the whole change."}],
    [{"type": "redacted_thinking", "data": "opaque"},
     {"type": "text", "text": "Solid week. Easing to 2900 kcal is the whole change."}],
])
def test_a_reasoning_block_beside_the_text_is_ignored_rather_than_refused(content):
    result = _generate(envelope(content=content))
    assert result.text == "Solid week. Easing to 2900 kcal is the whole change."
    assert result.model == adapter.DEFAULT_MODEL


@pytest.mark.parametrize("overrides,outcome", [
    # The shape the live week actually failed on: the whole ceiling spent
    # thinking, nothing written, cut off at max_tokens.
    ({"stop_reason": "max_tokens",
      "content": [{"type": "thinking", "thinking": "", "signature": "sig"}],
      "usage": {"input_tokens": 412, "output_tokens": 400}}, "provider_output_incomplete"),
    # And the same answer that somehow ended its turn: still no text, no note.
    ({"content": [{"type": "thinking", "thinking": "", "signature": "sig"}]},
     "provider_output_invalid"),
    ({"content": [{"type": "redacted_thinking", "data": "opaque"}]},
     "provider_output_invalid"),
    ({"content": [{"type": "thinking", "thinking": "x", "signature": "s"},
                  {"type": "text", "text": "a"}, {"type": "text", "text": "b"}]},
     "provider_output_invalid"),
    ({"content": [{"type": "text", "text": ""}]}, "provider_output_invalid"),
])
def test_an_answer_that_is_only_thinking_is_never_a_note(overrides, outcome):
    with pytest.raises(shared.ProviderFailure) as raised:
        _generate(envelope(**overrides))
    assert raised.value.outcome == outcome


def test_a_refusal_content_block_is_reported_as_a_refusal():
    with pytest.raises(shared.ProviderFailure) as raised:
        _generate(envelope(content=[{"type": "refusal"}]))
    assert raised.value.outcome == "provider_refused"


def test_an_oversized_response_body_is_never_parsed():
    body = json.dumps({"content": [{"type": "text", "text": "x" * 300_000}]}).encode()
    with pytest.raises(shared.ProviderFailure) as raised:
        _generate(shared.ProviderResponse(200, body))
    assert raised.value.outcome == "provider_output_invalid"


@pytest.mark.parametrize("error,outcome", [
    (shared.ProviderTimeout("slow"), "provider_timeout"),
    (shared.ProviderUnreachable("down"), "provider_unreachable"),
    (RuntimeError("anything else"), "provider_unreachable"),
])
def test_a_transport_level_failure_never_escapes_as_itself(error, outcome):
    config = adapter.resolve_config(env())

    def transport(request):
        raise error

    with pytest.raises(shared.ProviderFailure) as raised:
        adapter.generate(config=config, credential="k", payload=PAYLOAD, transport=transport)
    assert raised.value.outcome == outcome


def test_the_adapter_never_names_the_real_transport_for_a_disabled_gate():
    calls = []
    config = adapter.resolve_config(env(HEALTH_OS_ANTHROPIC_NOTE_ENABLED="false"))
    with pytest.raises(shared.VisionDisabled):
        adapter.generate(config=config, credential="k", payload=PAYLOAD,
                         transport=lambda request: calls.append(request))
    assert calls == []
