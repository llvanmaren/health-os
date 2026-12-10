"""The server re-encodes every photo before transmission (issue #143).

Browser sanitization is a convenience, not a trust boundary: the request body is
attacker-controlled, so whatever arrives is treated as hostile bytes. Nothing
that arrives may ever be handed to the provider unchanged.

Every fixture here is generated in-process from flat colour and a deterministic
gradient. There is no photograph, no camera output, and no real EXIF anywhere in
this file.
"""
import io

import pytest
from PIL import Image, JpegImagePlugin

from app import openai_vision

# --- synthetic fixtures ------------------------------------------------------


def make_image(width: int = 640, height: int = 480, mode: str = "RGB") -> Image.Image:
    """A deterministic gradient — enough entropy that JPEG cannot trivially crush it."""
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


def encode(image: Image.Image, *, fmt: str = "JPEG", **kwargs) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


def synthetic_jpeg(width: int = 640, height: int = 480, *, quality: int = 88) -> bytes:
    return encode(make_image(width, height), quality=quality)


def jpeg_with_exif() -> bytes:
    """A JPEG carrying EXIF, including a synthetic location-shaped string."""
    exif = Image.Exif()
    exif[0x010F] = "SyntheticCameraMake"          # Make
    exif[0x0110] = "SyntheticCameraModel"         # Model
    exif[0x0132] = "2026:08:31 12:00:00"          # DateTime
    exif[0x010E] = "SyntheticGPS 47.0000N 8.0000E"  # ImageDescription
    return encode(make_image(), exif=exif.tobytes())


def jpeg_with_icc() -> bytes:
    # A minimal well-formed-enough ICC blob; Pillow copies it verbatim into APP2.
    profile = b"\x00\x00\x02\x0cADBE" + b"\x00" * 500
    return encode(make_image(), icc_profile=profile)


def jpeg_with_comment() -> bytes:
    return encode(make_image(), comment=b"COM-SEGMENT-SECRET-MARKER")


# --- marker inspection -------------------------------------------------------

APP0_JFIF = 0xE0
METADATA_MARKERS = {
    0xE1: "APP1/EXIF",
    0xE2: "APP2/ICC",
    0xE3: "APP3",
    0xE4: "APP4",
    0xE5: "APP5",
    0xE6: "APP6",
    0xE7: "APP7",
    0xE8: "APP8",
    0xE9: "APP9",
    0xEA: "APP10",
    0xEB: "APP11",
    0xEC: "APP12",
    0xED: "APP13/IPTC",
    0xEE: "APP14",
    0xEF: "APP15",
    0xFE: "COM",
}


def markers(data: bytes) -> list[int]:
    """Every segment marker up to the start of scan."""
    found: list[int] = []
    index = 2
    while index + 3 < len(data):
        if data[index] != 0xFF:
            break
        marker = data[index + 1]
        index += 2
        if marker == 0xFF:
            index -= 1
            continue
        if marker in {0x01, *range(0xD0, 0xDA)}:
            continue
        if marker == 0xDA:
            found.append(marker)
            break
        length = int.from_bytes(data[index : index + 2], "big")
        found.append(marker)
        index += length
    return found


def assert_metadata_free(data: bytes) -> None:
    present = [METADATA_MARKERS[m] for m in markers(data) if m in METADATA_MARKERS]
    assert present == [], f"re-encoded derivative still carries {present}"


# --- the sanitizer exists and produces a fresh derivative -------------------


def test_a_clean_jpeg_is_still_decoded_and_re_encoded_not_passed_through():
    source = synthetic_jpeg()
    derivative = openai_vision.sanitize_source_image(source)

    assert derivative != source, "the source bytes must never be forwarded unchanged"
    assert derivative.startswith(b"\xff\xd8\xff")
    assert derivative.endswith(b"\xff\xd9")
    assert_metadata_free(derivative)

    with Image.open(io.BytesIO(derivative)) as reopened:
        assert reopened.format == "JPEG"
        assert reopened.mode == "RGB"
        assert reopened.size == (640, 480)


@pytest.mark.parametrize(
    "factory, banned",
    [
        (jpeg_with_exif, b"SyntheticCameraModel"),
        (jpeg_with_exif, b"SyntheticCameraMake"),
        (jpeg_with_exif, b"SyntheticGPS 47.0000N 8.0000E"),
        (jpeg_with_icc, b"ADBE"),
        (jpeg_with_comment, b"COM-SEGMENT-SECRET-MARKER"),
    ],
)
def test_exif_icc_and_comment_payloads_never_survive_into_the_derivative(factory, banned):
    source = factory()
    assert banned in source, "the fixture must actually carry the payload it is testing"

    derivative = openai_vision.sanitize_source_image(source)
    assert banned not in derivative, f"{banned!r} survived re-encoding"
    assert_metadata_free(derivative)

    with Image.open(io.BytesIO(derivative)) as reopened:
        assert not reopened.getexif(), "the derivative must carry no EXIF"
        assert reopened.info.get("icc_profile") is None
        assert reopened.info.get("comment") is None


def test_an_oversized_image_is_resized_down_to_the_transmission_bound():
    source = synthetic_jpeg(2048, 1600)
    derivative = openai_vision.sanitize_source_image(source)
    with Image.open(io.BytesIO(derivative)) as reopened:
        width, height = reopened.size
    assert max(width, height) <= openai_vision.MAX_TRANSMIT_EDGE
    assert width * height <= openai_vision.MAX_TRANSMIT_EDGE ** 2
    # Aspect ratio is preserved so the label stays readable.
    assert abs((width / height) - (2048 / 1600)) < 0.02
    assert len(derivative) <= openai_vision.MAX_IMAGE_BYTES


def test_a_greyscale_or_cmyk_source_is_converted_to_rgb():
    for mode, fmt_kwargs in (("L", {}), ("CMYK", {})):
        source = encode(make_image(320, 240, mode=mode), **fmt_kwargs)
        derivative = openai_vision.sanitize_source_image(source)
        with Image.open(io.BytesIO(derivative)) as reopened:
            assert reopened.mode == "RGB", mode


# --- hostile inputs are refused before any provider request -----------------


def test_trailing_bytes_after_the_end_of_image_are_refused():
    """A polyglot hides its payload after EOI; re-encoding is not enough on its own."""
    polyglot = synthetic_jpeg() + b"PK\x03\x04" + b"HIDDEN-ARCHIVE-PAYLOAD" * 20
    with pytest.raises(openai_vision.MediaRejected) as excinfo:
        openai_vision.sanitize_source_image(polyglot)
    assert excinfo.value.code == "malformed_image"


def test_a_truncated_scan_is_refused_rather_than_silently_half_decoded():
    source = synthetic_jpeg()
    truncated = source[: len(source) // 2]
    with pytest.raises(openai_vision.MediaRejected) as excinfo:
        openai_vision.sanitize_source_image(truncated)
    assert excinfo.value.code == "malformed_image"


def test_pillow_truncated_image_loading_stays_disabled():
    """A global toggle elsewhere must not turn truncated input into valid input."""
    from PIL import ImageFile

    assert ImageFile.LOAD_TRUNCATED_IMAGES is False


@pytest.mark.parametrize(
    "payload, code",
    [
        (b"", "malformed_image"),
        (b"\xff\xd8" + b"\x00" * 500, "malformed_image"),
        (b"\xff\xd8\xff\xd9" + b"\x00" * 500, "malformed_image"),
        (b"not an image at all" * 40, "unsupported_media_type"),
    ],
)
def test_structurally_invalid_sources_are_refused(payload, code):
    with pytest.raises(openai_vision.MediaRejected) as excinfo:
        openai_vision.sanitize_source_image(payload)
    assert excinfo.value.code == code


def test_a_png_or_webp_body_is_refused_even_when_it_decodes_fine():
    """The contract is JPEG-only; a decodable non-JPEG is still out of contract."""
    for fmt in ("PNG", "WEBP"):
        source = encode(make_image(320, 240), fmt=fmt)
        with Image.open(io.BytesIO(source)) as check:
            assert check.format == fmt
        with pytest.raises(openai_vision.MediaRejected) as excinfo:
            openai_vision.sanitize_source_image(source)
        assert excinfo.value.code == "unsupported_media_type", fmt


def test_a_jpeg_disguised_dimension_bomb_is_refused_before_the_decoder_runs():
    """Header preflight must fire first so no pixel buffer is ever allocated."""
    sof = b"\xff\xc0\x00\x11\x08" + (30000).to_bytes(2, "big") + (30000).to_bytes(2, "big")
    sof += b"\x03\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    bomb = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + sof
    bomb += b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\x5a" * 300 + b"\xff\xd9"

    assert len(bomb) < 1000
    with pytest.raises(openai_vision.MediaRejected) as excinfo:
        openai_vision.sanitize_source_image(bomb)
    assert excinfo.value.code == "image_dimensions_too_large"

    # Pillow's own bomb guard is armed too, at or below our own pixel ceiling.
    assert Image.MAX_IMAGE_PIXELS is not None
    assert Image.MAX_IMAGE_PIXELS <= 40_000_000


def test_a_multi_frame_source_is_refused():
    """An animated/multi-page container must not be analysed frame-one-only."""
    frames = [make_image(64, 48), make_image(64, 48)]
    buffer = io.BytesIO()
    frames[0].convert("P").save(buffer, format="GIF", save_all=True, append_images=[frames[1].convert("P")])
    with pytest.raises(openai_vision.MediaRejected) as excinfo:
        openai_vision.sanitize_source_image(buffer.getvalue())
    assert excinfo.value.code == "unsupported_media_type"

    multipage = io.BytesIO()
    frames[0].save(multipage, format="TIFF", save_all=True, append_images=[frames[1]])
    with pytest.raises(openai_vision.MediaRejected):
        openai_vision.sanitize_source_image(multipage.getvalue())


# --- what the transport actually receives -----------------------------------


def test_the_transport_receives_the_fresh_derivative_and_never_the_source():
    import json

    config = openai_vision.resolve_config(
        {
            openai_vision.ENV_API_KEY: "sk-synthetic-not-a-real-key",
            openai_vision.ENV_ENABLED: "true",
            openai_vision.ENV_MODEL: openai_vision.APPROVED_MODEL,
            openai_vision.ENV_MONTHLY_CAP_CENTS: "700",
        }
    )
    source = jpeg_with_exif()
    request = openai_vision.build_request(
        config=config, credential="sk-synthetic-not-a-real-key", purpose="label", image_bytes=source
    )

    body = json.loads(request.body)
    image_part = next(
        part
        for message in body["input"]
        for part in message["content"]
        if part["type"] == "input_image"
    )
    prefix = "data:image/jpeg;base64,"
    assert image_part["image_url"].startswith(prefix)

    import base64

    transmitted = base64.b64decode(image_part["image_url"][len(prefix):])
    assert transmitted != source, "the attacker-supplied bytes must never be transmitted"
    assert b"SyntheticCameraModel" not in transmitted
    assert_metadata_free(transmitted)
    assert len(transmitted) <= openai_vision.MAX_IMAGE_BYTES

    with Image.open(io.BytesIO(transmitted)) as reopened:
        assert reopened.format == "JPEG"
        assert reopened.mode == "RGB"
        assert max(reopened.size) <= openai_vision.MAX_TRANSMIT_EDGE

    # And a hostile body cannot reach the transport at all.
    with pytest.raises(openai_vision.MediaRejected):
        openai_vision.build_request(
            config=config,
            credential="sk-synthetic-not-a-real-key",
            purpose="label",
            image_bytes=synthetic_jpeg() + b"TRAILING",
        )


def test_the_derivative_is_deterministic_for_identical_input():
    """A stable derivative is what makes the keyed request fingerprint meaningful."""
    source = synthetic_jpeg(300, 200)
    assert openai_vision.sanitize_source_image(source) == openai_vision.sanitize_source_image(source)


def test_jpeg_plugin_is_the_only_decoder_reachable_for_this_path():
    """Guard against a future change that widens the accepted container set."""
    assert JpegImagePlugin.JpegImageFile.format == "JPEG"
    assert openai_vision.ACCEPTED_SOURCE_FORMATS == ("JPEG",)
