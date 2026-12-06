"""Reads the settings document written by ``tauri-plugin-store``.

The sidecar and the frontend share one file — ``%APPDATA%\\Allice\\settings.json`` — with the
schema in ``src/shared/settings.ts``. The document is a *flat* object of sections
(``models``, ``voice``, ``avatar``, ``memory``, ``skills``, ``permissions``, ``opencode``),
never nested under a wrapper key, and the keys are camelCased.

Two rules shape this module:

* **Read-only.** ``tauri-plugin-store`` owns the write path; the sidecar only ever reads.
* **Never cached, never fatal.** :func:`load_settings` runs on every turn so a picker change
  takes effect immediately, and a missing, corrupt or hand-edited file always degrades to
  defaults instead of raising into a request handler.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator

from allice_core import paths
from allice_core.llm.catalog import ModelInfo

__all__ = [
    "MODEL_DEFAULTS",
    "SETTINGS_FILE_NAME",
    "VOICE_HOTKEY_DEFAULT",
    "VOICE_HOTKEY_MAX_LENGTH",
    "VOICE_TTS_DEFAULT",
    "CatalogCache",
    "MemorySettings",
    "Modality",
    "ModelSelection",
    "OpenCodeSettings",
    "PermissionSettings",
    "Settings",
    "SettingsProvider",
    "SkillSettings",
    "VoiceSettings",
    "load_settings",
    "settings_path",
]

logger = logging.getLogger(__name__)

#: Per-modality defaults; the same literals as ``MODEL_DEFAULTS`` in ``src/shared/settings.ts``.
#: All three name ``mimo-v2.6-flash`` (the model every live verification run uses, GR-003).
MODEL_DEFAULTS: dict[str, str] = {
    "chat": "mimo-v2.6-flash",
    "vision": "mimo-v2.6-flash",
    "utility": "mimo-v2.6-flash",
}

#: The three per-modality model slots the resolver routes.
Modality: TypeAlias = Literal["chat", "vision", "utility"]

#: Anything the sidecar can call to obtain the *current* settings (never a cache).
SettingsProvider: TypeAlias = Callable[[], "Settings"]

SETTINGS_FILE_NAME = "settings.json"

#: Default push-to-talk binding. The same literal as ``VOICE_HOTKEY_DEFAULT`` in
#: ``src/shared/settings.ts`` and ``DEFAULT_HOTKEY`` in ``src-tauri/src/triggers.rs``.
VOICE_HOTKEY_DEFAULT: Final = "Ctrl+Shift+Space"

#: Longest binding the Voice tab may persist (an accelerator string, never a paragraph).
VOICE_HOTKEY_MAX_LENGTH: Final = 64

#: Default TTS voice (Kokoro's American-English female). The same literal as ``DEFAULT_VOICE`` in
#: ``voice/tts.py`` and ``VOICE_TTS_DEFAULT`` in ``src/shared/settings.ts``.
VOICE_TTS_DEFAULT: Final = "af_heart"


class ModelSelection(BaseModel):
    """``models`` — the model id chosen for each of the three modality slots."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    chat: str = MODEL_DEFAULTS["chat"]
    vision: str = MODEL_DEFAULTS["vision"]
    utility: str = MODEL_DEFAULTS["utility"]

    @field_validator("chat", "vision", "utility", mode="before")
    @classmethod
    def _non_empty_or_default(cls, value: object, info: ValidationInfo) -> str:
        if isinstance(value, str) and value.strip():
            return value.strip()
        return MODEL_DEFAULTS[info.field_name or "chat"]


class CatalogCache(BaseModel):
    """``opencode.catalog`` — the cached result of the last catalog sync."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    models: tuple[ModelInfo, ...] = ()
    synced_at: str | None = Field(default=None, alias="syncedAt")
    auto_sync: bool = Field(default=False, alias="autoSync")
    auto_sync_interval_hours: int = Field(default=24, alias="autoSyncIntervalHours")

    @field_validator("models", mode="before")
    @classmethod
    def _usable_entries(cls, value: object) -> object:
        """Drop entries that could not be used to build a request (mirrors ``modelListOr``)."""
        if not isinstance(value, Sequence) or isinstance(value, str | bytes):
            return ()
        seen: set[str] = set()
        entries: list[object] = []
        for entry in value:
            if not isinstance(entry, dict):
                continue
            model_id = entry.get("id")
            if not isinstance(model_id, str) or not model_id.strip() or model_id in seen:
                continue
            seen.add(model_id)
            entries.append(entry)
        return entries


class OpenCodeSettings(BaseModel):
    """``opencode`` — optional gateway override plus the synced catalog cache."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    base_url: str | None = Field(default=None, alias="baseUrl")
    catalog: CatalogCache = CatalogCache()

    @field_validator("base_url", mode="before")
    @classmethod
    def _blank_is_absent(cls, value: object) -> str | None:
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None


class VoiceSettings(BaseModel):
    """``voice`` — the Voice tab's section, read fresh on every voice transition.

    Mistyped values are *repaired*, never rejected: a hand-edited ``hotkey: 42`` must not
    invalidate the whole document (which would silently reset the model pickers to their
    defaults). ``push_to_talk`` is the single mode switch — ``true`` = turns start from the
    shell's trigger only, ``false`` = open-mic (the VAD starts them).

    The three voice fields are the TTS selection: ``ttsVoice`` is the default, and the
    per-language overrides win for a turn in that language (blank ⇒ fall back to ``ttsVoice``).
    Ids are validated against ``kokoro.get_voices()`` at synthesis time, not here: the model may
    be absent, and a stale id must degrade with a note instead of invalidating the document.
    """

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    enabled: bool = False
    stt: str = "auto"
    tts: str = "auto"
    input_device: str | None = Field(default=None, alias="inputDevice")
    output_device: str | None = Field(default=None, alias="outputDevice")
    hotkey: str = Field(default=VOICE_HOTKEY_DEFAULT, alias="hotkey")
    push_to_talk: bool = Field(default=False, alias="pushToTalk")
    tts_voice: str = Field(default=VOICE_TTS_DEFAULT, alias="ttsVoice")
    tts_voice_en: str = Field(default="", alias="ttsVoiceEn")
    tts_voice_es: str = Field(default="", alias="ttsVoiceEs")

    @field_validator("stt", "tts", mode="before")
    @classmethod
    def _engine_or_auto(cls, value: object) -> str:
        if isinstance(value, str) and value.strip():
            return value.strip()
        return "auto"

    @field_validator("input_device", "output_device", mode="before")
    @classmethod
    def _blank_device_is_default(cls, value: object) -> str | None:
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    @field_validator("hotkey", mode="before")
    @classmethod
    def _binding_or_default(cls, value: object) -> str:
        """Trim, fall back to the default when blank, and never store more than 64 chars."""
        if not isinstance(value, str):
            return VOICE_HOTKEY_DEFAULT
        binding = value.strip()
        if not binding:
            return VOICE_HOTKEY_DEFAULT
        return binding[:VOICE_HOTKEY_MAX_LENGTH]

    @field_validator("tts_voice", mode="before")
    @classmethod
    def _voice_or_default(cls, value: object) -> str:
        """Trim; blank or mistyped means the built-in default voice, never an empty id."""
        if isinstance(value, str) and value.strip():
            return value.strip()
        return VOICE_TTS_DEFAULT

    @field_validator("tts_voice_en", "tts_voice_es", mode="before")
    @classmethod
    def _optional_voice(cls, value: object) -> str:
        """Blank means "inherit ``ttsVoice``", which is how the overrides default."""
        return value.strip() if isinstance(value, str) else ""


class MemorySettings(BaseModel):
    """``memory`` — the Memory tab's section, matching ``MemorySettings`` in ``settings.ts``.

    ``enabled`` is the single switch. With it **off** the sidecar builds no memory collaborator at
    all: no turn is recorded, nothing is extracted and nothing is retrieved. It ships **on**
    (GR-011) because continuity is the product promise — storage is opt-out, not opt-in — while a
    document that already carries an explicit ``false`` keeps it.
    """

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    enabled: bool = True


class SkillSettings(BaseModel):
    """``skills`` — the Skills tab's section, matching ``SkillSettings`` in ``settings.ts``.

    ``allow_trusted_silent`` is the one switch the trust ladder reads (D1), and it only ever
    affects ``reviewed``:

    ==============  ==============================================================
    ``draft``       asks on **every** run, whatever this flag says
    ``reviewed``    asks unless this is true
    ``trusted``     runs silently, whatever this flag says
    ``quarantined`` refuses to run; this flag cannot unlock it
    ==============  ==============================================================

    It ships **off** — promoting a skill to ``reviewed`` must not quietly turn every run into a
    silent one — and it is read per decision, so a change applies to the next run rather than to
    the next launch. The field was invisible to this sidecar until D1: the shell wrote
    ``allowTrustedSilent`` into the document and ``extra="ignore"`` dropped it, which is exactly
    the silent-pairing failure the parity test in ``tests/skills/test_settings.py`` now pins.
    """

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    allow_trusted_silent: bool = Field(default=False, alias="allowTrustedSilent")


class PermissionSettings(BaseModel):
    """``permissions`` — the Permissions tab's section, matching ``PermissionSettings`` in
    ``settings.ts``.

    Six switches, each one read **per request or per decision**, never at boot: a change applies
    to the next control action instead of the next launch, which is why this section is read from
    the provider rather than captured when the sidecar starts.

    ``computer_control`` is the master switch — with it off the gate denies every capability,
    including a tool that would otherwise be allowed. ``screen_capture`` gates the screenshot
    capability on its own, because a screenshot is the one capability that can leave the machine.
    ``grounding`` turns the vision fallback on; it is off by default and costs one vision-model
    request per step where the accessibility tree is unusable. ``destructive_always_confirm``
    covers destructive-but-reversible actions only: ``irreversible`` ones (delete, process kill,
    registry write) always confirm and cannot be switched off.

    Two of these six switches ship **on**: ``destructive_always_confirm``, so a reversible but
    destructive action still asks until the person says otherwise, and ``web_search`` (S1: the
    feature was asked for). The other four ship off. ``web_search`` decides whether a chat turn's
    agent is given the ``web_search`` tool at all, and it is read on every turn, so switching it
    off applies to the next reply instead of the next launch. With it off no tool is declared,
    which is exactly the agent that existed before the tool did — so no query can reach the
    provider, and an "off" turn needs no ``EXA_API_KEY``, no provider and no network (S3).
    """

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    computer_control: bool = Field(default=False, alias="computerControl")
    screen_capture: bool = Field(default=False, alias="screenCapture")
    webcam: bool = False
    destructive_always_confirm: bool = Field(default=True, alias="destructiveAlwaysConfirm")
    grounding: bool = False
    web_search: bool = Field(default=True, alias="webSearch")


class Settings(BaseModel):
    """The parts of the settings document this sidecar consumes.

    ``extra="ignore"`` keeps the sections this sidecar does not read (``avatar``, and whatever a
    later tab adds) out of the model without pretending we own their schema. A section the sidecar
    *does* consume gets a model here: a key missing from the Python side is dropped on every read
    and its default is what the feature silently uses forever — ``skills`` was exactly that gap
    until D1, where the shell had persisted ``allowTrustedSilent`` since SP-1 and nothing in
    Python could see it.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    models: ModelSelection = ModelSelection()
    voice: VoiceSettings = VoiceSettings()
    memory: MemorySettings = MemorySettings()
    skills: SkillSettings = SkillSettings()
    permissions: PermissionSettings = PermissionSettings()
    opencode: OpenCodeSettings = OpenCodeSettings()


def settings_path() -> Path:
    """Location of the settings document shared with the Tauri shell."""
    return paths.data_dir() / SETTINGS_FILE_NAME


def load_settings(path: Path | None = None) -> Settings:
    """Read and validate the settings document. Never raises; falls back to defaults.

    Args:
        path: Explicit document path (tests, tooling). Defaults to :func:`settings_path`.
    """
    target = path or settings_path()
    try:
        # utf-8-sig: a BOM in a hand-edited file must not make the document unreadable.
        raw = target.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        logger.info("settings document %s not found; using defaults", target)
        return Settings()
    except OSError as exc:
        logger.warning("settings document %s could not be read (%s); using defaults", target, exc)
        return Settings()

    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("settings document %s is not valid JSON (%s); using defaults", target, exc)
        return Settings()

    if not isinstance(document, dict):
        logger.warning("settings document %s is not a JSON object; using defaults", target)
        return Settings()

    try:
        return Settings.model_validate(document)
    except ValidationError as exc:
        logger.warning("settings document %s did not validate (%s); using defaults", target, exc)
        return Settings()
