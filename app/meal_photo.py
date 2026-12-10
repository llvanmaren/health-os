"""Provider-neutral meal-photo (plate) capture boundary.

Issue #25 ships the capture/context foundation with **every external vision
provider disabled**. There is deliberately no extractor, no upload route, no
client, and no network call anywhere in this module or behind it.

Two owner boundaries are encoded here rather than left to the UI:

1. *A credential alone must never enable transmission.* Nothing in this module
   reads an environment variable, secret, or setting, so no key, provider name,
   or feature flag can switch analysis on. Activation is a separate reviewed
   code change with its own privacy/cost/retention gate.
2. *The disabled verdict has exactly one source of truth.* The client renders
   the strings and flags returned here instead of asserting its own claim about
   what the server does, so the UI cannot drift from the real boundary.

When a provider is eventually activated, the future contract declared by
``requires_per_photo_confirmation`` / ``requires_component_review`` /
``estimates_are_measured`` still holds: explicit per-photo confirmation, no
background upload, mandatory editable component/portion review, and estimates
that are never presented as measured truth.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MealPhotoAnalysisCapabilities:
    """Static declaration of the plate-analysis boundary."""

    state: str = "disabled"
    provider: None = None
    accepts_upload: bool = False
    analysis: str = "disabled"
    reason: str = "owner_activation_required"
    estimates_are_measured: bool = False
    requires_per_photo_confirmation: bool = True
    requires_component_review: bool = True
    headline: str = "Photo analysis is off."
    detail: str = (
        "No provider is configured, no photo is uploaded, and nothing is saved from a "
        "plate photo. Use it as an on-device reference and log each item you can see."
    )
    alternatives: tuple[str, ...] = ("search", "barcode", "label_photo", "manual")
    vision: dict | None = None

    def as_dict(self) -> dict:
        return {
            "state": self.state,
            "provider": self.provider,
            "accepts_upload": self.accepts_upload,
            "analysis": self.analysis,
            "reason": self.reason,
            "estimates_are_measured": self.estimates_are_measured,
            "requires_per_photo_confirmation": self.requires_per_photo_confirmation,
            "requires_component_review": self.requires_component_review,
            "headline": self.headline,
            "detail": self.detail,
            "alternatives": list(self.alternatives),
            "vision": dict(self.vision) if self.vision else None,
        }


DISABLED_CAPABILITIES = MealPhotoAnalysisCapabilities()

ENABLED_HEADLINE = "Photo analysis is on, one confirmed photo at a time."
ENABLED_DETAIL = (
    "Nothing is sent until you confirm this photo. A confirmed photo is sent to "
    "OpenAI for one analysis, is not stored anywhere, and comes back as a rough "
    "estimate you must review and edit before anything is logged."
)


def analysis_capabilities(vision: dict | None = None) -> MealPhotoAnalysisCapabilities:
    """Report the *real* plate-analysis boundary, derived from the vision gate.

    Issue #25 hard-coded "off" because no reviewed provider existed. Issue #143
    added one, so the verdict now comes from the server-side vision gate. Both
    properties that mattered are kept: there is still exactly one server-owned
    source of truth that the client quotes rather than asserts, and the gate
    still cannot be flipped by a credential alone.

    Whatever the state, the contract declared by ``estimates_are_measured`` /
    ``requires_per_photo_confirmation`` / ``requires_component_review`` holds.
    """
    if not vision or vision.get("state") != "enabled":
        return MealPhotoAnalysisCapabilities(vision=vision)
    return MealPhotoAnalysisCapabilities(
        state="enabled",
        provider="openai",
        accepts_upload=True,
        analysis="enabled",
        reason="owner_activated",
        headline=ENABLED_HEADLINE,
        detail=ENABLED_DETAIL,
        vision=vision,
    )
