"""``voice`` settings: the document contract the Voice tab writes and the backend re-reads.

Same rules as the rest of :mod:`allice_core.config`: flat camelCase keys, every field with a
default, bad values repaired per field (never a whole-document reset), and no caching — which is
what makes "change the device in Settings and it takes effect" true.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from allice_core.config import (
    VOICE_HOTKEY_DEFAULT,
    VOICE_HOTKEY_MAX_LENGTH,
    VOICE_TTS_DEFAULT,
    Settings,
    load_settings,
)

BASE_DOCUMENT: dict[str, object] = {
    "models": {
        "chat": "glm-5.3-flash",
        "vision": "gemini-4-argon-contributor",
        "utility": "glm-5.3-flash",
    },
    "voice": {
        "enabled": False,
        "stt": "auto",
        "tts": "auto",
        "inputDevice": None,
        "hotkey": VOICE_HOTKEY_DEFAULT,
        "pushToTalk": False,
    },
}


def _write(tmp_path: Path, document: dict[str, object] | None = None) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(document or BASE_DOCUMENT), encoding="utf-8")
    return path


def test_voice_defaults_match_the_typescript_schema() -> None:
    voice = Settings().voice

    assert voice.enabled is False
    assert voice.stt == "auto"
    assert voice.tts == "auto"
    assert voice.input_device is None
    assert voice.output_device is None
    assert voice.hotkey == "Ctrl+Shift+Space"
    assert voice.push_to_talk is False
    assert voice.tts_voice == VOICE_TTS_DEFAULT == "af_heart"
    assert voice.tts_voice_en == ""
    assert voice.tts_voice_es == ""


def test_reads_the_camel_case_document(tmp_path: Path) -> None:
    document = json.loads(json.dumps(BASE_DOCUMENT))
    document["voice"] = {
        "enabled": True,
        "stt": "faster-whisper",
        "tts": "kokoro",
        "inputDevice": "Windows WASAPI::Microphone (USB)",
        "outputDevice": "Windows WASAPI::Speakers (USB)",
        "hotkey": "Alt+F9",
        "pushToTalk": True,
        "ttsVoice": "am_adam",
        "ttsVoiceEn": "bf_emma",
        "ttsVoiceEs": "em_alex",
    }

    voice = load_settings(_write(tmp_path, document)).voice

    assert voice.enabled is True
    assert voice.stt == "faster-whisper"
    assert voice.tts == "kokoro"
    assert voice.input_device == "Windows WASAPI::Microphone (USB)"
    assert voice.output_device == "Windows WASAPI::Speakers (USB)"
    assert voice.hotkey == "Alt+F9"
    assert voice.push_to_talk is True
    assert voice.tts_voice == "am_adam"
    assert voice.tts_voice_en == "bf_emma"
    assert voice.tts_voice_es == "em_alex"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Ctrl+Shift+Space", "Ctrl+Shift+Space"),
        ("  Alt+F9  ", "Alt+F9"),
        ("", VOICE_HOTKEY_DEFAULT),
        ("   ", VOICE_HOTKEY_DEFAULT),
        (None, VOICE_HOTKEY_DEFAULT),
        (42, VOICE_HOTKEY_DEFAULT),
        (True, VOICE_HOTKEY_DEFAULT),
        # An unknown-but-string binding is kept: validation is the shell's job, and the field
        # must never swallow the user's text.
        ("Ctrl+Shift+NotAKey", "Ctrl+Shift+NotAKey"),
    ],
)
def test_the_hotkey_is_trimmed_blank_to_default_and_mistypes_repaired(
    tmp_path: Path, value: object, expected: str
) -> None:
    """Node 2.2.2: default, blank, over-long and unknown values all round-trip predictably."""
    document = json.loads(json.dumps(BASE_DOCUMENT))
    document["voice"]["hotkey"] = value
    document["models"]["chat"] = "kimi-k3.1-pro"

    settings = load_settings(_write(tmp_path, document))

    assert settings.voice.hotkey == expected
    # A hand-edited binding must not reset the rest of the document.
    assert settings.models.chat == "kimi-k3.1-pro"


def test_an_over_long_hotkey_is_cut_to_the_limit(tmp_path: Path) -> None:
    document = json.loads(json.dumps(BASE_DOCUMENT))
    document["voice"]["hotkey"] = "Ctrl+" + "Shift+" * 40 + "Space"

    voice = load_settings(_write(tmp_path, document)).voice

    assert len(voice.hotkey) == VOICE_HOTKEY_MAX_LENGTH
    assert voice.hotkey.startswith("Ctrl+Shift+")


def test_blank_devices_mean_the_system_default(tmp_path: Path) -> None:
    document = json.loads(json.dumps(BASE_DOCUMENT))
    document["voice"]["inputDevice"] = "   "
    document["voice"]["outputDevice"] = ""

    voice = load_settings(_write(tmp_path, document)).voice

    assert voice.input_device is None
    assert voice.output_device is None


def test_the_document_is_reread_every_time(tmp_path: Path) -> None:
    """The no-cache rule, which is what makes a Settings change take effect immediately."""
    path = _write(tmp_path)
    assert load_settings(path).voice.enabled is False

    document = json.loads(json.dumps(BASE_DOCUMENT))
    document["voice"]["enabled"] = True
    document["voice"]["inputDevice"] = "Mic B"
    document["voice"]["hotkey"] = "Ctrl+Alt+L"
    path.write_text(json.dumps(document), encoding="utf-8")

    voice = load_settings(path).voice
    assert voice.enabled is True
    assert voice.input_device == "Mic B"
    assert voice.hotkey == "Ctrl+Alt+L"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("af_bella", "af_bella"),
        ("  ef_dora  ", "ef_dora"),
        ("", VOICE_TTS_DEFAULT),
        ("   ", VOICE_TTS_DEFAULT),
        (None, VOICE_TTS_DEFAULT),
        (7, VOICE_TTS_DEFAULT),
    ],
)
def test_the_default_voice_is_trimmed_and_blank_means_the_builtin(
    tmp_path: Path, value: object, expected: str
) -> None:
    """Node 4.1: a blank or mistyped `ttsVoice` must never leave an empty voice id."""
    document = json.loads(json.dumps(BASE_DOCUMENT))
    document["voice"]["ttsVoice"] = value

    settings = load_settings(_write(tmp_path, document))

    assert settings.voice.tts_voice == expected
    assert settings.models.chat == "glm-5.3-flash", "the rest of the document survives"


@pytest.mark.parametrize("field", ["ttsVoiceEn", "ttsVoiceEs"])
def test_a_blank_per_language_override_means_inherit(tmp_path: Path, field: str) -> None:
    """An empty override is a real value ("follow ttsVoice"), not a missing one."""
    document = json.loads(json.dumps(BASE_DOCUMENT))
    document["voice"][field] = "   "
    document["voice"]["ttsVoice"] = "af_bella"

    voice = load_settings(_write(tmp_path, document)).voice

    assert getattr(voice, "tts_voice_en" if field == "ttsVoiceEn" else "tts_voice_es") == ""
    assert voice.tts_voice == "af_bella"


@pytest.mark.parametrize(("field", "stored"), [("ttsVoiceEn", 1), ("ttsVoiceEs", [])])
def test_a_mistyped_override_degrades_to_inherit(
    tmp_path: Path, field: str, stored: object
) -> None:
    document = json.loads(json.dumps(BASE_DOCUMENT))
    document["voice"][field] = stored

    voice = load_settings(_write(tmp_path, document)).voice

    assert getattr(voice, "tts_voice_en" if field == "ttsVoiceEn" else "tts_voice_es") == ""
