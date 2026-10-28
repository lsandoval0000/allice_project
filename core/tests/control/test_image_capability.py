"""GR-009 - does the vision slot actually accept an image part? One real request, one verdict.

The whole grounding branch (4) is conditional on this answer, and the catalog cannot give it:
``mimo-v2.6-flash`` is published as ``modality: "text"`` with the capability simply *unasserted*
(``catalog.py``), so a claim in either direction would be a guess. This module is the evidence.

Two rules shape the design.

**The digit cannot be guessed.** A 5x7 bitmap of ``7`` scaled x8 into a 64x64 white PNG is drawn
with ``zlib``/``struct`` only - no Pillow, no screenshot, no file on disk (a PNG in the data home
would be a privacy leak, and the probe must not depend on a UI being on screen). ``7`` is used
because it is the one digit that stays unambiguous at this resolution.

**Only three outcomes exist, and silence is not one of them.** ``true`` requires the reply to name
the digit 7; ``false`` requires the gateway to answer 400/422/415 *and* say the problem is the
image; everything else - a different digit, a refusal, a timeout, a 500, an unrelated 4xx - is
``unknown`` and **fails**, because an ambiguous run recorded as a pass would unlock branch 4 on
nothing. The verdict is a printed line, not an assertion message: node 1.7(a) has the tester read
``IMAGE_SUPPORTED=<...>`` out of the transcript and carry it into the branch-4 gate.

The test is deselected by the default ``addopts`` and skips without a subscription key, so it is
collectible from the branch that creates it (a marker registered only later would make ``-m live``
a collection error).
"""

from __future__ import annotations

import re
import struct
import zlib
from collections.abc import Iterator
from typing import Final, Literal, TypeAlias

import pytest
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import BinaryImage
from pydantic_ai.models import override_allow_model_requests

from allice_core.config import load_settings
from allice_core.llm.opencode import build_model, has_subscription_key
from allice_core.llm.resolver import ModelResolver

#: The digit, as the 5x7 bitmap every 7-segment display agrees on.
SEVEN: Final = ("11111", "00001", "00010", "00100", "00100", "00100", "00100")

#: Edge of the square PNG, and the glyph scale that gives a 40x56 digit inside it.
_SIZE: Final = 64
_SCALE: Final = 8

#: The question. It names the expected content but not the digit, so the answer has to be read.
_PROMPT: Final = "This image contains one large black digit on white. Reply with the digit only."

#: A ceiling so a hung connection is a recorded ``unknown`` instead of a parked test run.
_TIMEOUT_SECONDS: Final = 120.0

#: The statuses an image-blind gateway uses, and the words that make a 4xx *about the image*.
#: A 400 that says "invalid api key" is not a verdict on image support, so it stays ``unknown``.
_IMAGE_REJECTION_STATUSES: Final = frozenset({400, 415, 422})
_IMAGE_KEYWORDS: Final = (
    "image",
    "vision",
    "multimodal",
    "modality",
    "media type",
    "media_type",
    "content type",
    "content-type",
    "content part",
    "base64",
    "unsupported content",
)

#: A standalone 7, not the 7 inside ``0.7``, ``17`` or ``7.5``; the word is accepted because the
#: prompt asks for the digit, not for a numeral.
_SEVEN: Final = re.compile(r"(?<![\d.])7(?!\d)(?!\.\d)|\bseven\b", re.IGNORECASE)

#: The only three things a run can print. ``unknown`` is never a pass.
Verdict: TypeAlias = Literal["true", "false", "unknown"]

_PNG_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"


def _chunk(kind: bytes, data: bytes) -> bytes:
    """One PNG chunk: length, type, payload, CRC32 over type+payload."""
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def png_of_digit(rows: tuple[str, ...], *, scale: int = _SCALE, size: int = _SIZE) -> bytes:
    """Render a ``0``/``1`` bitmap as a ``size``-square 8-bit RGB PNG, black on white, centred.

    Args:
        rows: The glyph, one string per row, all the same length, ``1`` meaning black.
        scale: Pixels per bitmap cell.
        size: Width and height of the square canvas.

    Returns:
        The complete PNG file as bytes.

    Raises:
        ValueError: The bitmap is ragged, contains anything but ``0``/``1``, or does not fit.
    """
    if not rows or len({len(row) for row in rows}) != 1:
        raise ValueError("rows must be a non-empty rectangle")
    if any(cell not in "01" for row in rows for cell in row):
        raise ValueError("rows may only contain 0 and 1")

    glyph_width = len(rows[0]) * scale
    glyph_height = len(rows) * scale
    if glyph_width > size or glyph_height > size:
        raise ValueError(f"{glyph_width}x{glyph_height} does not fit in {size}x{size}")

    black = b"\x00\x00\x00"
    white = b"\xff\xff\xff"
    canvas: list[list[bytes]] = [[white] * size for _ in range(size)]
    left = (size - glyph_width) // 2
    top = (size - glyph_height) // 2

    for row_index, row in enumerate(rows):
        for column_index, cell in enumerate(row):
            if cell != "1":
                continue
            for y in range(top + row_index * scale, top + (row_index + 1) * scale):
                for x in range(left + column_index * scale, left + (column_index + 1) * scale):
                    canvas[y][x] = black

    # Filter type 0 ("None") on every scanline: the bytes go straight into IDAT.
    raw = b"".join(b"\x00" + b"".join(line) for line in canvas)
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        _PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def _chunks(png: bytes) -> Iterator[tuple[bytes, bytes]]:
    """Walk the chunk list of a PNG (enough of the format to read it back)."""
    offset = len(_PNG_SIGNATURE)
    while offset < len(png):
        (length,) = struct.unpack(">I", png[offset : offset + 4])
        kind = png[offset + 4 : offset + 8]
        yield kind, png[offset + 8 : offset + 8 + length]
        offset += 12 + length


def _rejection_evidence(exc: BaseException) -> tuple[int, str] | None:
    """The ``(status, text)`` of the first image-ish 4xx/422 in the chain, if there is one.

    The status may live on pydantic-ai's ``ModelHTTPError`` or on the SDK's own error (``openai``
    exposes ``status_code`` too), and pydantic-ai may wrap either - so the walk is by attribute,
    not by type.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        if isinstance(status, int) and status in _IMAGE_REJECTION_STATUSES:
            # ``str()`` carries the body for both error types, which is where a gateway puts its
            # "image input is not supported" style message.
            text = f"{current} {getattr(current, 'body', '')!s}"
            return status, text
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return None


def _is_image_rejection(exc: BaseException) -> bool:
    """True when the gateway refused the *image part* - the only honest route to ``false``."""
    evidence = _rejection_evidence(exc)
    if evidence is None:
        return False
    status, text = evidence
    return status in _IMAGE_REJECTION_STATUSES and any(
        keyword in text.lower() for keyword in _IMAGE_KEYWORDS
    )


def _names_seven(answer: str) -> bool:
    """True when the reply names the digit 7 (and nothing else is needed to decide)."""
    return _SEVEN.search(answer) is not None


def _emit(verdict: Verdict, detail: str) -> None:
    """Print the one machine-read line, then the evidence behind it."""
    print(f"IMAGE_SUPPORTED={verdict}")
    print(f"  {detail}")


def test_the_probe_image_is_a_well_formed_64x64_png_of_a_seven() -> None:
    """The verdict is only worth reading if the image it was asked about is what it claims.

    Offline and part of the default run: it keeps a malformed or blank PNG from being reported as
    a vision failure later.
    """
    png = png_of_digit(SEVEN)

    assert png.startswith(_PNG_SIGNATURE)
    chunks = dict(_chunks(png))
    assert [kind for kind, _ in _chunks(png)] == [b"IHDR", b"IDAT", b"IEND"]
    assert chunks[b"IHDR"] == struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0)

    raw = zlib.decompress(chunks[b"IDAT"])
    stride = 1 + _SIZE * 3
    assert len(raw) == _SIZE * stride
    assert {raw[row * stride] for row in range(_SIZE)} == {0}  # filter 0 on every scanline

    # The glyph is the only black in the image, and it is not clipped: 11 set cells x 64 pixels.
    black = sum(
        raw[row * stride + 1 : (row + 1) * stride].count(b"\x00\x00\x00") for row in range(_SIZE)
    )
    assert black == sum(row.count("1") for row in SEVEN) * _SCALE * _SCALE
    assert raw[1:4] == b"\xff\xff\xff"  # top-left is background
    assert raw[-3:] == b"\xff\xff\xff"  # bottom-right too


@pytest.mark.parametrize(
    ("status", "message", "expected"),
    [
        (400, "image input is not supported", True),
        (422, "unsupported content part: image", True),
        (415, "unsupported media type image/png", True),
        (400, "invalid api key", False),  # a 4xx, but it says nothing about the image
        (500, "image pipeline exploded", False),  # the status is not a rejection
        (429, "too many requests", False),
    ],
)
def test_only_an_image_related_rejection_reads_as_false(
    status: int, message: str, expected: bool
) -> None:
    """``false`` is an expensive claim: status and message both have to point at the image."""
    error = ModelHTTPError(status, "mimo-v2.6-flash", {"error": {"message": message}})
    assert _is_image_rejection(error) is expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("7", True),
        (" 7\n", True),
        ("The digit is 7.", True),
        ("seven", True),
        ("17", False),
        ("0.7", False),
        ("1", False),
        ("I cannot see any image.", False),
        ("", False),
    ],
)
def test_the_verdict_reads_a_seven_and_nothing_else(answer: str, expected: bool) -> None:
    """``true`` is only ever a reply that names 7 - not a digit-shaped coincidence."""
    assert _names_seven(answer) is expected


@pytest.mark.live
@pytest.mark.skipif(
    not has_subscription_key(),
    reason="ALLICE_OPEN_CODE_SUBSCRIPTION_KEY is unset: the probe needs one real request",
)
def test_the_vision_slot_accepts_an_image_part() -> None:
    """Send the digit to the grounding model and print ``IMAGE_SUPPORTED=<true|false|unknown>``."""
    image = BinaryImage(data=png_of_digit(SEVEN), media_type="image/png")
    # The same factory and the same slot branch 4 will use: a model built any other way would
    # answer a question nobody asked.
    model = build_model(ModelResolver().resolve("vision", load_settings())).model
    agent = Agent(model, output_type=str)

    try:
        # ``tests/conftest.py`` closes pydantic-ai's request gate for the whole suite (no test may
        # call out by accident). This is the one test whose purpose *is* the call.
        with override_allow_model_requests(True):
            result = agent.run_sync([_PROMPT, image], timeout=_TIMEOUT_SECONDS)
    except Exception as exc:  # every failure mode is a verdict here, never a crash
        if _is_image_rejection(exc):
            _emit("false", f"the gateway rejected the image part: {exc}")
            return
        _emit("unknown", f"the probe produced no usable answer: {exc!r}")
        pytest.fail(
            "the vision slot neither answered nor rejected the image, so GR-009 is unresolved: "
            f"{exc!r}",
            pytrace=False,
        )

    answer = result.output.strip()
    if _names_seven(answer):
        _emit("true", f"the model read the digit: {answer!r}")
        return

    _emit("unknown", f"the model did not name the digit 7: {answer!r}")
    pytest.fail(
        "the reply names no 7, so image support is unproven; GR-009 stays unknown",
        pytrace=False,
    )
