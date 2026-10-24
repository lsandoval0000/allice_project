"""Mood tag parsing and the streaming hold-back filter (table-driven)."""

from __future__ import annotations

import pytest

from allice_core.llm.mood import MoodStreamFilter, parse_mood


@pytest.mark.parametrize(
    ("raw", "text", "mood", "intensity"),
    [
        ("[mood:happy:0.8]", "", "happy", 0.8),
        ("Hola, soy Allice. [mood:happy:0.8]", "Hola, soy Allice.", "happy", 0.8),
        ("Hola! [MOOD:SAD:0.4]", "Hola!", "sad", 0.4),
        ("Hola! [ mood : angry : 1 ]", "Hola!", "angry", 1.0),
        ("Hola! [mood:surprised:0.35]\n", "Hola!", "surprised", 0.35),
        ("Hola! [mood:anxious:.5]", "Hola!", "anxious", 0.5),
        ("Hola! [mood:excited:2.4]", "Hola!", "excited", 1.0),
        ("Hola! [mood:excited:-1]", "Hola! [mood:excited:-1]", "neutral", 0.0),
        ("Sin etiqueta", "Sin etiqueta", "neutral", 0.0),
        ("Correo [raro] pero texto", "Correo [raro] pero texto", "neutral", 0.0),
        ("", "", "neutral", 0.0),
        # A hallucinated mood is stripped, but it must not reach the avatar.
        ("Hola! [mood:ecstatic:0.9]", "Hola!", "neutral", 0.0),
        # The tag only counts at the end of the reply.
        ("[mood:happy:0.8] y luego sigo", "[mood:happy:0.8] y luego sigo", "neutral", 0.0),
    ],
)
def test_parse_mood(raw: str, text: str, mood: str, intensity: float) -> None:
    parsed = parse_mood(raw)

    assert parsed.text == text
    assert parsed.mood == mood
    assert parsed.intensity == intensity


@pytest.mark.parametrize(
    ("chunks", "expected", "mood_text", "leaks_tag"),
    [
        (
            ["Hola", ", soy Allice. ", "[mood:happy:0.8]"],
            "Hola, soy Allice. ",
            "Hola, soy Allice.",
            False,
        ),
        # The tag split at every possible boundary: never a leaked fragment.
        (["Hola.", " [mo", "od:ha", "ppy:0.", "8]"], "Hola. ", "Hola.", False),
        (
            ["Hola.", " [", "m", "o", "o", "d", ":", "s", "a", "d", ":", "0", ".", "2", "]"],
            "Hola. ",
            "Hola.",
            False,
        ),
        # No tag at all: the whole reply is streamed.
        (["Hola", " mundo"], "Hola mundo", "Hola mundo", False),
        # A bracket that is not a mood tag streams immediately.
        (["Nota [", "1] fin"], "Nota [1] fin", "Nota [1] fin", False),
        # A hallucinated mood is stripped from the stream too.
        (["Hola ", "[mood:ecstatic:0.9]"], "Hola ", "Hola", False),
        # An unterminated tag that never completes is prose: it must be released at the end.
        (["Hola ", "[mood:hap"], "Hola [mood:hap", "Hola [mood:hap", True),
    ],
)
def test_stream_filter_never_leaks_a_tag(
    chunks: list[str], expected: str, mood_text: str, leaks_tag: bool
) -> None:
    stream = MoodStreamFilter()
    visible = [stream.feed(chunk) for chunk in chunks]
    visible.append(stream.finalize())
    joined = "".join(visible)

    assert joined == expected
    assert ("[mood:" in joined) is leaks_tag
    assert parse_mood(stream.raw).text == mood_text
    assert stream.held == ""


def test_stream_filter_withholds_a_complete_tag_until_the_end() -> None:
    stream = MoodStreamFilter()

    assert stream.feed("Hola") == "Hola"
    assert stream.feed(" [mood:happy:0.7]") == " "
    assert stream.held == "[mood:happy:0.7]"
    assert stream.finalize() == ""
    assert stream.held == ""


def test_stream_filter_resumes_when_text_follows_a_tag() -> None:
    stream = MoodStreamFilter()

    assert stream.feed("Hola [mood:happy:0.7]") == "Hola "
    assert stream.feed(" y adiós") == "[mood:happy:0.7] y adiós"


def test_stream_filter_keeps_the_raw_reply_for_mood_parsing() -> None:
    stream = MoodStreamFilter()
    for chunk in ["Hola", "[mood:sad:0.3]"]:
        stream.feed(chunk)
    stream.finalize()

    parsed = parse_mood(stream.raw)

    assert (parsed.mood, parsed.intensity) == ("sad", 0.3)
