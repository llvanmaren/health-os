"""Open Food Facts (OFF) API v3 adapter.

Kept deliberately small and dependency-free (stdlib ``urllib``): a network fetch
with an explicit timeout and identifying User-Agent, plus a defensive normalizer
that turns an untrusted OFF product into our canonical per-100 g food shape.

The network fetch and the normalizer are separate functions so tests inject a
fake fetcher and never touch the live API. No API key is required or used; OFF is
open data, so nothing secret is involved.
"""
from __future__ import annotations

import json
import os
import socket
from typing import Callable, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .nutrition_math import _finite_number

OFF_PRODUCT_URL = "https://world.openfoodfacts.org/api/v3/product/{barcode}.json"
DEFAULT_TIMEOUT = 6.0
# OFF asks apps to identify themselves. No personal data here; overridable via env.
DEFAULT_USER_AGENT = "PersonalHealthOS/0.1 (personal-health-os; barcode lookup)"
# Only request the fields we normalize, to keep the payload small.
OFF_FIELDS = (
    "code,product_name,product_name_en,generic_name,brands,quantity,"
    "serving_size,serving_quantity,nutriments"
)

Fetcher = Callable[[str], Mapping]


class OffError(Exception):
    """Base class for Open Food Facts lookup problems."""


class OffNotFound(OffError):
    """The barcode is not present in Open Food Facts."""

    def __init__(self, barcode: str) -> None:
        super().__init__(f"Barcode {barcode} not found in Open Food Facts")
        self.barcode = barcode


class OffUnavailable(OffError):
    """OFF could not be reached or returned an unusable response."""


def _user_agent() -> str:
    return os.environ.get("HEALTH_OS_OFF_USER_AGENT", DEFAULT_USER_AGENT)


def is_valid_barcode(barcode: str) -> bool:
    """A usable EAN/UPC: 8-14 digits. Guards against junk before any network call."""
    return barcode.isdigit() and 8 <= len(barcode) <= 14


def fetch_off_product(barcode: str, *, timeout: float = DEFAULT_TIMEOUT) -> Mapping:
    """Fetch a raw product document from OFF. Raises :class:`OffError` subclasses.

    This is the only function that performs network I/O and is the seam tests
    replace with a fake fetcher.
    """
    query = urlencode({"fields": OFF_FIELDS})
    url = OFF_PRODUCT_URL.format(barcode=quote(barcode, safe="")) + "?" + query
    request = Request(url, headers={"User-Agent": _user_agent(), "Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
            charset = response.headers.get_content_charset() or "utf-8"
            raw = response.read().decode(charset, errors="replace")
    except HTTPError as exc:
        if exc.code == 404:
            raise OffNotFound(barcode) from exc
        raise OffUnavailable(f"Open Food Facts returned HTTP {exc.code}") from exc
    except (URLError, TimeoutError, socket.timeout) as exc:  # network / DNS / timeout
        raise OffUnavailable("Open Food Facts request failed") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OffUnavailable("Open Food Facts returned invalid JSON") from exc


def _positive(value: object) -> Optional[float]:
    number = _finite_number(value)
    if number is None or number < 0:
        return None
    return number


def _energy_kcal_100g(nutriments: Mapping, serving_g: Optional[float]) -> Optional[float]:
    """Resolve kcal per 100 g, tolerating missing/kJ-only/per-serving data."""
    direct = _positive(nutriments.get("energy-kcal_100g"))
    if direct is not None:
        return direct
    # Per-serving kcal scaled back to 100 g when the serving weight is known.
    per_serving = _positive(nutriments.get("energy-kcal_serving"))
    if per_serving is not None and serving_g:
        return per_serving / serving_g * 100.0
    # Fall back to kJ per 100 g converted to kcal.
    kj = _positive(nutriments.get("energy_100g"))
    if kj is not None:
        return kj / 4.184
    return None


def _per_100g(nutriments: Mapping, key: str, serving_g: Optional[float]) -> Optional[float]:
    """Prefer the per-100 g figure; derive it from per-serving when necessary."""
    direct = _positive(nutriments.get(f"{key}_100g"))
    if direct is not None:
        return direct
    per_serving = _positive(nutriments.get(f"{key}_serving"))
    if per_serving is not None and serving_g:
        return per_serving / serving_g * 100.0
    return None


def _sodium_mg_100g(nutriments: Mapping, serving_g: Optional[float]) -> Optional[float]:
    """Sodium in mg/100 g. Prefer sodium (g), else derive from salt (g)."""
    sodium_g = _per_100g(nutriments, "sodium", serving_g)
    if sodium_g is not None:
        return round(sodium_g * 1000.0, 1)
    salt_g = _per_100g(nutriments, "salt", serving_g)
    if salt_g is not None:
        # Standard conversion: sodium = salt / 2.5.
        return round(salt_g / 2.5 * 1000.0, 1)
    return None


def _product_name(product: Mapping, barcode: str) -> str:
    for key in ("product_name", "product_name_en", "generic_name"):
        value = product.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    brand = product.get("brands")
    quantity = product.get("quantity")
    parts = [part.strip() for part in (brand, quantity) if isinstance(part, str) and part.strip()]
    if parts:
        return " ".join(parts)
    return f"Barcode {barcode}"


def _first_brand(product: Mapping) -> str:
    brands = product.get("brands")
    if isinstance(brands, str) and brands.strip():
        return brands.split(",")[0].strip()
    return ""


def normalize_off_product(raw: Mapping, barcode: str) -> dict:
    """Turn an OFF response into our canonical per-100 g food dict.

    Raises :class:`OffNotFound` when the response has no usable product. All
    nutrient parsing is defensive: anything missing or malformed becomes ``None``
    (unknown) rather than a fabricated value.
    """
    product = raw.get("product") if isinstance(raw, Mapping) else None
    status = str(raw.get("status", "")) if isinstance(raw, Mapping) else ""
    if not isinstance(product, Mapping) or not product or status == "failure":
        raise OffNotFound(barcode)

    nutriments = product.get("nutriments")
    if not isinstance(nutriments, Mapping):
        nutriments = {}

    serving_g = _positive(product.get("serving_quantity"))
    serving_label = product.get("serving_size")
    if not isinstance(serving_label, str):
        serving_label = ""

    code = product.get("code")
    resolved_barcode = code.strip() if isinstance(code, str) and code.strip() else barcode

    return {
        "source": "off",
        "source_id": resolved_barcode,
        "barcode": resolved_barcode,
        "name": _product_name(product, resolved_barcode),
        "brand": _first_brand(product),
        "calories_kcal": _round_or_none(_energy_kcal_100g(nutriments, serving_g)),
        "protein_g": _round_or_none(_per_100g(nutriments, "proteins", serving_g)),
        "carbs_g": _round_or_none(_per_100g(nutriments, "carbohydrates", serving_g)),
        "fat_g": _round_or_none(_per_100g(nutriments, "fat", serving_g)),
        "fiber_g": _round_or_none(_per_100g(nutriments, "fiber", serving_g)),
        "sugar_g": _round_or_none(_per_100g(nutriments, "sugars", serving_g)),
        "saturated_fat_g": _round_or_none(_per_100g(nutriments, "saturated-fat", serving_g)),
        "sodium_mg": _sodium_mg_100g(nutriments, serving_g),
        "serving_quantity_g": _round_or_none(serving_g),
        "serving_label": serving_label.strip(),
        "verified": 0,
    }


def _round_or_none(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, 1)


def lookup_off_food(barcode: str, *, fetcher: Optional[Fetcher] = None) -> dict:
    """Fetch and normalize a food from OFF. ``fetcher`` is injectable for tests.

    Resolving the default at call time keeps ``fetch_off_product`` monkeypatchable.
    """
    raw = (fetcher or fetch_off_product)(barcode)
    return normalize_off_product(raw, barcode)
