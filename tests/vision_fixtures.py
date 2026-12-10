"""Synthetic image fixtures shared by the vision tests (issue #143).

Everything here is generated in-process from a deterministic gradient. There is
no photograph, no camera output, and no real EXIF in the test suite.
"""
from __future__ import annotations

import io

from PIL import Image


def make_image(width: int = 640, height: int = 480, mode: str = "RGB") -> Image.Image:
    image = Image.new(mode, (width, height))
    pixels = image.load()
    for y in range(height):
        for x in range(0, width, 4):
            value = (x * 7 + y * 13) % 256
            for offset in range(min(4, width - x)):
                pixels[x + offset, y] = (
                    (value, (value * 3) % 256, (value * 5) % 256) if mode == "RGB" else value
                )
    return image


def real_jpeg(width: int = 640, height: int = 480, *, quality: int = 88) -> bytes:
    """A genuinely decodable synthetic JPEG."""
    buffer = io.BytesIO()
    make_image(width, height).save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def header_only_jpeg(width: int, height: int, *, padding: int = 0, marker: bytes = b"\xc0") -> bytes:
    """Marker structure only — enough to exercise the header preflight parser.

    This deliberately does NOT decode: it exists to test ``inspect_jpeg`` in
    isolation, and the sanitizer must refuse it.
    """
    sof = b"\xff" + marker + b"\x00\x11\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big")
    sof += b"\x03\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        + sof
        + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
        + b"\x5a" * padding
        + b"\xff\xd9"
    )


LABEL_OUTPUT = {
    "product_name": "Synthetic Swiss bar",
    "brand": "Fixture",
    "basis": "per_100g",
    "serving_amount": 40.0,
    "serving_unit": "g",
    "energy_kcal": 500.0,
    "energy_kj": None,
    "protein_g": 10.0,
    "carbs_g": 60.0,
    "fat_g": 20.0,
    "fibre_g": 5.0,
    "sugar_g": 30.0,
    "saturated_fat_g": 8.0,
    "sodium_mg": 200.0,
    "salt_g": None,
    "warnings": [],
    "confidence": {"product_name": "high"},
}


def label_envelope(structured: dict | None = None, *, status: int = 200):
    """A synthetic Responses API envelope. No network call is ever made."""
    import json

    from app import openai_vision

    payload = {
        "id": "resp_synthetic_1",
        "model": openai_vision.APPROVED_MODEL,
        "status": "completed",
        "output": [
            {
                "type": "message",
                "content": [
                    {"type": "output_text", "text": json.dumps(structured or LABEL_OUTPUT)}
                ],
            }
        ],
        "usage": {"input_tokens": 811, "output_tokens": 133},
    }
    return openai_vision.ProviderResponse(status=status, body=json.dumps(payload).encode())
