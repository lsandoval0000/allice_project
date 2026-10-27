"""Reads the settings document written by ``tauri-plugin-store``.

The sidecar and the frontend share one file — ``%APPDATA%\\Allice\\settings.json`` on Windows,
``~/Library/Application Support/Allice/settings.json`` on macOS (see :mod:`allice_core.paths`) —
with the schema in ``src/shared/settings.ts``. The document is a *flat* object of sections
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

from allice_core.llm.catalog import ModelInfo
from allice_core.llm.providers import DEFAULT_PROVIDER, ProviderId, is_provider_id
from allice_core.paths import app_base

__all__ = [
    "MODEL_DEFAULTS",
    "SETTINGS_FILE_NAME",
    "VOICE_HOTKEY_DEFAULT",
    "VOICE_HOTKEY_MAX_LENGTH",
    "VOICE_TTS_DEFAULT",
    "CatalogCache",
    "Modality",
    "ModelProviders",
    "ModelSelection",
    "OpenCodeSettings",
    "ProviderSettings",
    "ProvidersSettings",
    "Settings",
    "SettingsProvider",
    "VoiceSettings",
    "load_settings",
    "settings_path",
]

logger = logging.getLogger(__name__)

#: Per-modality defaults; the same literals as ``MODEL_DEFAULTS`` in ``src/shared/settings.ts``.
MODEL_DEFAULTS: dict[str, str] = {
    "chat": "glm-5.3-flash",
    "vision": "gemini-4-argon-contributor",
    "utility": "glm-5.3-flash",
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


def _section(value: object) -> object:
    """A mistyped section (``"providers": 5``) reads as empty instead of failing the document."""
    return value if isinstance(value, dict) else {}


class ModelProviders(BaseModel):
    """``models.providers`` — which provider serves each slot (GR-007).

    Absent in documents written before providers existed, so every slot defaults to opencode-go
    and those documents resolve exactly as they did.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    chat: ProviderId = DEFAULT_PROVIDER
    vision: ProviderId = DEFAULT_PROVIDER
    utility: ProviderId = DEFAULT_PROVIDER

    @field_validator("chat", "vision", "utility", mode="before")
    @classmethod
    def _known_or_default(cls, value: object, info: ValidationInfo) -> object:
        if is_provider_id(value):
            return value
        if value is not None:
            logger.warning(
                "unknown provider %r for models.providers.%s; using %s",
                value,
                info.field_name,
                DEFAULT_PROVIDER,
            )
        return DEFAULT_PROVIDER


class ModelSelection(BaseModel):
    """``models`` — the model id (and its provider) chosen for each of the three slots."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    chat: str = MODEL_DEFAULTS["chat"]
    vision: str = MODEL_DEFAULTS["vision"]
    utility: str = MODEL_DEFAULTS["utility"]
    providers: ModelProviders = ModelProviders()

    @field_validator("providers", mode="before")
    @classmethod
    def _providers_section(cls, value: object) -> object:
        return _section(value)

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


class ProviderSettings(BaseModel):
    """``providers.<id>`` — one non-opencode provider's switch, endpoint and model list.

    opencode-go keeps its own ``opencode`` section (unchanged since before GR-007).
    """

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    enabled: bool = False
    base_url: str | None = Field(default=None, alias="baseUrl")
    catalog: CatalogCache = CatalogCache()

    @field_validator("enabled", mode="before")
    @classmethod
    def _flag(cls, value: object) -> bool:
        return value if isinstance(value, bool) else False

    @field_validator("base_url", mode="before")
    @classmethod
    def _blank_is_absent(cls, value: object) -> str | None:
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    @field_validator("catalog", mode="before")
    @classmethod
    def _catalog_section(cls, value: object) -> object:
        return _section(value)


class ProvidersSettings(BaseModel):
    """``providers`` — every provider other than opencode-go."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    openrouter: ProviderSettings = ProviderSettings()
    openai: ProviderSettings = ProviderSettings()
    anthropic: ProviderSettings = ProviderSettings()
    gemini: ProviderSettings = ProviderSettings()
    ollama: ProviderSettings = ProviderSettings()
    lmstudio: ProviderSettings = ProviderSettings()

    @field_validator("*", mode="before")
    @classmethod
    def _provider_section(cls, value: object) -> object:
        return _section(value)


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


class Settings(BaseModel):
    """The parts of the settings document this sidecar consumes.

    ``extra="ignore"`` keeps the other tabs' sections (avatar, memory, …) out of the model
    without pretending we own their schema.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    models: ModelSelection = ModelSelection()
    voice: VoiceSettings = VoiceSettings()
    opencode: OpenCodeSettings = OpenCodeSettings()
    providers: ProvidersSettings = ProvidersSettings()

    @field_validator("providers", mode="before")
    @classmethod
    def _providers_section(cls, value: object) -> object:
        return _section(value)


def settings_path() -> Path:
    """Location of the settings document shared with the Tauri shell."""
    return app_base() / "Allice" / SETTINGS_FILE_NAME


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
