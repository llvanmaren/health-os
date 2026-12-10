"""Provider-neutral nutrition-label capture boundaries and normalization.

V1 intentionally has no enabled extractor. Images stay in the browser; this
module accepts structured, user-reviewed transcription only.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass



NUTRIENT_FIELDS = (
    "calories_kcal",
    "protein_g",
    "carbs_g",
    "fat_g",
    "fiber_g",
    "sugar_g",
    "saturated_fat_g",
    "sodium_mg",
)


@dataclass(frozen=True)
class LabelExtractionCapabilities:
    state: str = "disabled"
    provider: None | str = None
    accepts_upload: bool = False
    reason: str = "owner_configuration_required"
    alternatives: tuple[str, ...] = ("barcode", "search", "manual")
    vision: dict | None = None

    def as_dict(self) -> dict:
        return {
            "state": self.state,
            "provider": self.provider,
            "accepts_upload": self.accepts_upload,
            "reason": self.reason,
            "alternatives": list(self.alternatives),
            "vision": dict(self.vision) if self.vision else None,
        }


DISABLED_CAPABILITIES = LabelExtractionCapabilities()


def extraction_capabilities(vision: dict | None = None) -> LabelExtractionCapabilities:
    """Report the *real* extractor boundary, quoting the shared vision gate.

    Issue #143 activated a reviewed OpenAI extractor, so this is no longer a
    constant. It is still derived from one place — the server-side vision gate —
    rather than from any client claim, and it never repeats a credential.
    """
    if not vision or vision.get("state") != "enabled":
        return LabelExtractionCapabilities(vision=vision)
    return LabelExtractionCapabilities(
        state="enabled",
        provider="openai",
        accepts_upload=True,
        reason="",
        vision=vision,
    )


def parse_label_number(value: object) -> float | None:
    """Parse common Swiss/EU label numbers while preserving missing as None."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("invalid numeric value")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = (
            str(value)
            .strip()
            .replace("\u202f", "")
            .replace("\u00a0", "")
            .replace(" ", "")
            .replace("'", "")
            .replace("\u2019", "")
        )
        if not text:
            return None
        if "," in text and "." in text:
            # Last punctuation is decimal; the other is grouping.
            if text.rfind(",") > text.rfind("."):
                text = text.replace(".", "").replace(",", ".")
            else:
                text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text):
            raise ValueError("invalid numeric value")
        number = float(text)
    if not math.isfinite(number) or number < 0:
        raise ValueError("numeric values must be finite and nonnegative")
    return number


def _close(a: float, b: float, *, absolute: float = 0.6, relative: float = 0.03) -> bool:
    return abs(a - b) <= max(absolute, relative * max(abs(a), abs(b)))


NUTRIENT_ALIASES = {
    "protein_g": ("protein_g", "eiweiss_g", "proteines_g", "proteine_g"),
    "carbs_g": ("carbs_g", "kohlenhydrate_g", "glucides_g", "carboidrati_g"),
    "fat_g": ("fat_g", "fett_g", "matieres_grasses_g", "grassi_g"),
    "fiber_g": ("fiber_g", "fibre_g", "nahrungsfasern_g", "fibres_g", "fibre_alimentari_g"),
    "sugar_g": ("sugar_g", "davon_zucker_g", "dont_sucres_g", "di_cui_zuccheri_g"),
    "saturated_fat_g": (
        "saturated_fat_g", "gesaettigte_fettsaeuren_g", "acides_gras_satures_g", "grassi_saturi_g",
    ),
    "sodium_mg": ("sodium_mg", "natrium_mg", "sodio_mg"),
}

ENERGY_KCAL_ALIASES = ("energy_kcal", "calories_kcal", "energie_kcal", "energia_kcal")
ENERGY_KJ_ALIASES = ("energy_kj", "energie_kj", "energia_kj")
SALT_ALIASES = ("salt_g", "salz_g", "sel_g", "sale_g")


def _mapping(value: object, field: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return value


def _first(raw: dict, aliases: tuple[str, ...]) -> object:
    for alias in aliases:
        if alias in raw:
            return raw[alias]
    return None


def _bounded_text(data: dict, field: str, maximum: int) -> str:
    value = data.get(field)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    cleaned = value.strip()
    if len(cleaned) > maximum:
        raise ValueError(f"{field} must be no more than {maximum} characters")
    return cleaned


def _normalize_column(raw: dict, *, column_name: str) -> dict[str, float | None]:
    values: dict[str, float | None] = {
        "calories_kcal": None,
        **{
            field: parse_label_number(_first(raw, NUTRIENT_ALIASES[field]))
            for field in NUTRIENT_FIELDS
            if field != "calories_kcal"
        },
    }
    kcal = parse_label_number(_first(raw, ENERGY_KCAL_ALIASES))
    kj = parse_label_number(_first(raw, ENERGY_KJ_ALIASES))
    if kcal is not None and kj is not None and not _close(kcal, kj / 4.184):
        raise ValueError(f"{column_name} kcal and kJ values disagree")
    values["calories_kcal"] = kcal if kcal is not None else (kj / 4.184 if kj is not None else None)

    salt = parse_label_number(_first(raw, SALT_ALIASES))
    sodium_from_salt = None if salt is None else salt * 400
    if values["sodium_mg"] is not None and sodium_from_salt is not None and not _close(
        values["sodium_mg"], sodium_from_salt, absolute=5
    ):
        raise ValueError(f"{column_name} sodium and salt values disagree")
    if values["sodium_mg"] is None:
        values["sodium_mg"] = sodium_from_salt
    return values


def normalize_label(data: dict, *, require_complete: bool = False) -> dict:
    """Normalize reviewed Swiss/EU structured columns to canonical per-100-g values."""
    if not isinstance(data, dict):
        raise ValueError("label must be an object")
    name = _bounded_text(data, "name", 120)
    brand = _bounded_text(data, "brand", 120)
    barcode = _bounded_text(data, "barcode", 14)
    serving_label = _bounded_text(data, "serving_label", 80)
    if barcode and not re.fullmatch(r"\d{8,14}", barcode):
        raise ValueError("barcode must be blank or 8–14 digits")

    serving_g = parse_label_number(data.get("serving_quantity_g"))
    if serving_g is not None and not (0 < serving_g <= 10000):
        raise ValueError("serving grams must be positive and no more than 10000")
    per100_raw = _mapping(data.get("per_100g"), "per_100g")
    serving_raw = _mapping(data.get("per_serving"), "per_serving")
    per100 = _normalize_column(per100_raw, column_name="per-100g")
    per_serving = _normalize_column(serving_raw, column_name="per-serving")

    if any(value is not None for value in per_serving.values()) and serving_g is None:
        raise ValueError("serving grams are required for per-serving values")
    if serving_g is not None:
        for field in NUTRIENT_FIELDS:
            derived = None if per_serving[field] is None else per_serving[field] * 100 / serving_g
            if per100[field] is not None and derived is not None and not _close(per100[field], derived):
                raise ValueError(f"per-serving and per-100g {field} values disagree")
            if per100[field] is None:
                per100[field] = derived

    limits = {field: 100.0 for field in NUTRIENT_FIELDS if field.endswith("_g")}
    limits.update({"calories_kcal": 1000.0, "sodium_mg": 100000.0})
    for field, value in per100.items():
        if value is not None and value > limits[field]:
            raise ValueError(f"{field} is implausible per 100 g")
    if per100["sugar_g"] is not None and per100["carbs_g"] is not None and per100["sugar_g"] > per100["carbs_g"]:
        raise ValueError("sugar cannot exceed carbohydrate")
    if per100["saturated_fat_g"] is not None and per100["fat_g"] is not None and per100["saturated_fat_g"] > per100["fat_g"]:
        raise ValueError("saturated fat cannot exceed fat")
    if require_complete and any(per100[field] is None for field in NUTRIENT_FIELDS):
        raise ValueError("All eight nutrients must be reviewed before adding a label food")

    return {
        "name": name,
        "brand": brand,
        "barcode": barcode,
        "serving_quantity_g": serving_g,
        "serving_label": serving_label,
        "per_100g": {field: (None if value is None else round(value, 6)) for field, value in per100.items()},
    }


def operation_fingerprint(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
