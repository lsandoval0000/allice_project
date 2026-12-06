/**
 * The persisted Allice settings document.
 *
 * Storage: `%APPDATA%\Allice\settings.json`, written through `tauri-plugin-store` (the
 * plugin owns the file write; the read side is described below). The document is a flat
 * object of sections — `models`, `voice`, `avatar`, `memory`, `skills`, `permissions`,
 * `opencode` — so key paths such as `models.chat` and `opencode.catalog.models` are literally
 * the paths later sub-plans (and the Python sidecar) will read. Do not nest the document
 * under a wrapper key.
 *
 * Loading is deliberately defensive:
 * - every missing or mistyped field falls back to its default, so a hand-edited or
 *   partially-written file can never crash the app;
 * - a file that cannot be parsed is never overwritten. `loadSettings()` moves it aside
 *   (`settings.json.<millis>.corrupt`) before a fresh default document is written, and it
 *   refuses to write at all when that move fails.
 *
 * `tauri-plugin-store` cannot detect a corrupt file: it ignores deserialization errors and
 * would silently rewrite the file on the next save (`store.rs`: `let _ = store_inner.load()`).
 * That is why the document is read through [`settings_snapshot`] (raw text, validated here)
 * while the plugin remains the writer.
 */

import type { EndpointStyle, ModelInfo, ModelModality } from "./catalog";

/** File name inside the data home. Exported for tests and for the Rust-side contract. */
export const SETTINGS_FILE_NAME = "settings.json";

/**
 * Defaults for the three per-modality model slots.
 *
 * All three name `mimo-v2.6-flash` — the model every live verification run uses (GR-003). The
 * vision slot naming a text-tagged model changes no request: `modality` is advisory and no
 * routing path reads it.
 */
export const MODEL_DEFAULTS = {
  chat: "mimo-v2.6-flash",
  vision: "mimo-v2.6-flash",
  utility: "mimo-v2.6-flash",
} as const;

/**
 * The trio this app shipped before 2026-10-27; kept only for the one-shot upgrade.
 *
 * Values exactly equal to these are treated as "never chosen by the user" — see
 * {@link migrateModelDefaults}.
 */
export const LEGACY_MODEL_DEFAULTS = {
  chat: "glm-5.3-flash",
  vision: "gemini-4-argon-contributor",
  utility: "glm-5.3-flash",
} as const;

/**
 * Rewrites the three slots when — and only when — the document still carries the exact trio this
 * app shipped before 2026-10-27, i.e. the pickers were never used.
 *
 * Whole-trio matching is what makes this one-shot without a marker key: after the rewrite the
 * trio can never match again, so a user who later re-picks an old id keeps it. A document with
 * any customised slot is left alone on purpose (its other slots keep the old values until the
 * user touches the pickers). The argument is never mutated.
 */
export function migrateModelDefaults(settings: Settings): { settings: Settings; changed: boolean } {
  const { chat, vision, utility } = settings.models;
  const legacy =
    chat === LEGACY_MODEL_DEFAULTS.chat &&
    vision === LEGACY_MODEL_DEFAULTS.vision &&
    utility === LEGACY_MODEL_DEFAULTS.utility;
  if (!legacy) {
    return { settings, changed: false };
  }
  return { settings: { ...settings, models: { ...MODEL_DEFAULTS } }, changed: true };
}

/** Default global push-to-talk binding; mirrors `VOICE_HOTKEY_DEFAULT` in `config.py`. */
export const VOICE_HOTKEY_DEFAULT = "Ctrl+Shift+Space";

/** Longest binding the tab may persist; mirrors `VOICE_HOTKEY_MAX_LENGTH` in `config.py`. */
export const VOICE_HOTKEY_MAX_LENGTH = 64;

/**
 * Longest monitor device name persisted; mirrors `AVATAR_MONITOR_MAX_LEN` in
 * `src-tauri/src/settings.rs`. Windows device names are short (`\\.\DISPLAY1`); the bound only
 * stops a hand-edited document from carrying a paragraph into the tray and the overlay.
 */
export const AVATAR_MONITOR_MAX_LENGTH = 260;

/** Default TTS voice; mirrors `DEFAULT_VOICE` in `allice_core/voice/tts.py`. */
export const VOICE_TTS_DEFAULT = "af_heart";

/** Model ids per modality slot; keys are plan-mandated (`models.chat`, …). */
export interface ModelSelection {
  chat: string;
  vision: string;
  utility: string;
}

export interface VoiceSettings {
  enabled: boolean;
  /** STT engine id; the voice sub-plan owns the vocabulary ("auto" = its default). */
  stt: string;
  /** TTS engine id; the voice sub-plan owns the vocabulary ("auto" = its default). */
  tts: string;
  /** Input device selector, `<host api>::<device name>`, or `null` for the system default. */
  inputDevice: string | null;
  /** Output device selector, or `null` for the system default (used by the TTS sub-plan). */
  outputDevice: string | null;
  /** Global push-to-talk binding in `Ctrl+Shift+Space` form; the Rust shell registers it. */
  hotkey: string;
  /**
   * The single trigger-mode switch: `true` = a turn starts only from the hotkey, the tray or
   * `POST /voice/listen`; `false` = open-mic, the VAD starts it by itself.
   */
  pushToTalk: boolean;
  /** Kokoro voice id used when no per-language override applies (`af_heart` by default). */
  ttsVoice: string;
  /** Voice for an English reply; blank inherits `ttsVoice`. */
  ttsVoiceEn: string;
  /** Voice for a Spanish reply; blank inherits `ttsVoice` (the tab suggests `ef_dora`). */
  ttsVoiceEs: string;
}

export interface AvatarSettings {
  enabled: boolean;
  modelFile: string | null;
  /** Uniform scale applied to the model, 0.1…10. */
  scale: number;
  /** Opacity of the whole overlay stage, 0…1. */
  opacity: number;
  /** Saved monitor device name (`Monitor.name`, e.g. `\\.\DISPLAY1`), or null for the primary. */
  monitor: string | null;
}

export interface MemorySettings {
  /**
   * Whether the sidecar stores, extracts and recalls anything.
   *
   * `true` by default (GR-011): a fresh document opts *in* to continuity, and the Memory tab's
   * switch is how a user opts out. It is read by the sidecar when it builds its memory
   * collaborator, so a change applies the next time Allice starts.
   */
  enabled: boolean;
}

export interface SkillSettings {
  allowTrustedSilent: boolean;
}

export interface PermissionSettings {
  /** The master switch: while it is off the gate refuses every control action. */
  computerControl: boolean;
  screenCapture: boolean;
  webcam: boolean;
  /** Plan-mandated: destructive actions always ask, regardless of the trust ladder. */
  destructiveAlwaysConfirm: boolean;
  /**
   * Whether the vision fallback may be used when a window's accessibility tree is unusable.
   *
   * Off by default, and read by the sidecar **per step**, so a change applies to the next task
   * without a restart. Turning it on costs one vision-model request for each step where the tree
   * cannot describe the controls; with it off such a step fails with a reason instead of guessing.
   */
  grounding: boolean;
  /**
   * Whether a chat turn's agent may call the `web_search` tool at all.
   *
   * **On** by default: the feature was asked for, so a fresh document may search. Mirrors
   * `PermissionSettings.web_search` in `allice_core/config.py`, which reads it **per turn**, so
   * switching it off applies to the next reply instead of the next launch. With it off no tool is
   * declared at all — the turn answers from the model's own knowledge, and the switch needs no
   * `EXA_API_KEY`, no provider and no network.
   */
  webSearch: boolean;
}

/**
 * Cached result of the last catalog sync.
 *
 * `models` is empty until a sync succeeds — {@link activeCatalog} then falls back to the
 * bundled list, which is never overwritten by a sync.
 */
export interface CatalogCache {
  models: ModelInfo[];
  /** ISO-8601 timestamp of the last successful sync, or `null` when never synced. */
  syncedAt: string | null;
  autoSync: boolean;
  autoSyncIntervalHours: number;
}

export interface OpenCodeSettings {
  /** Optional endpoint override; absent means the documented opencode-go default. */
  baseUrl?: string;
  catalog: CatalogCache;
}

export interface Settings {
  models: ModelSelection;
  voice: VoiceSettings;
  avatar: AvatarSettings;
  memory: MemorySettings;
  skills: SkillSettings;
  permissions: PermissionSettings;
  opencode: OpenCodeSettings;
}

/** Sections persisted as top-level keys, in document order. */
export const SETTINGS_SECTIONS = [
  "models",
  "voice",
  "avatar",
  "memory",
  "skills",
  "permissions",
  "opencode",
] as const;

export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];

/** A fresh default document. Always returns new objects so callers may mutate their copy. */
export function defaultSettings(): Settings {
  return {
    models: { ...MODEL_DEFAULTS },
    voice: {
      enabled: false,
      stt: "auto",
      tts: "auto",
      inputDevice: null,
      outputDevice: null,
      hotkey: VOICE_HOTKEY_DEFAULT,
      pushToTalk: false,
      ttsVoice: VOICE_TTS_DEFAULT,
      ttsVoiceEn: "",
      ttsVoiceEs: "",
    },
    avatar: { enabled: false, modelFile: null, scale: 1, opacity: 1, monitor: null },
    // On by default (GR-011): continuity is the product promise, so storage is opt-out, not
    // opt-in. An explicit `false` is honoured, with one recorded exception (SP-5 R-005 / GR-012):
    // a document whose `memory` section is exactly the old shipped `{"enabled": false}` is
    // migrated to `true` once, in Rust, before the sidecar starts — so it must not read here as a
    // choice the person made.
    memory: { enabled: true },
    skills: { allowTrustedSilent: false },
    // Four of the six permissions ship off. Two ship **on**: `destructiveAlwaysConfirm` (a
    // destructive but reversible action still asks until the person turns the prompt off) and
    // `webSearch` (S1 — the feature was asked for), so a fresh document searches until the person
    // turns it off. The block below stays literal values only — `tests/control/test_settings.py`
    // reads it as the mirror.
    permissions: {
      computerControl: false,
      screenCapture: false,
      webcam: false,
      destructiveAlwaysConfirm: true,
      grounding: false,
      webSearch: true,
    },
    opencode: {
      catalog: { models: [], syncedAt: null, autoSync: false, autoSyncIntervalHours: 24 },
    },
  };
}

const ENDPOINT_STYLES: readonly EndpointStyle[] = [
  "openai-completions",
  "anthropic-messages",
  "google",
];
const MODALITIES: readonly ModelModality[] = ["text", "vision"];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function record(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {};
}

function stringOr(value: unknown, fallback: string): string {
  return typeof value === "string" ? value : fallback;
}

function voiceOr(value: unknown, fallback: string): string {
  if (typeof value !== "string") {
    return fallback;
  }
  const trimmed = value.trim();
  return trimmed.length === 0 ? fallback : trimmed;
}

/** A blank override means "inherit `ttsVoice`", so `""` is a valid value (not a fallback). */
function optionalVoiceOr(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function stringOrNull(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function booleanOr(value: unknown, fallback: boolean): boolean {
  return typeof value === "boolean" ? value : fallback;
}

function numberOr(value: unknown, fallback: number, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return fallback;
  }
  return Math.min(max, Math.max(min, value));
}

function isoDateOrNull(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  return Number.isNaN(Date.parse(value)) ? null : value;
}

/**
 * A persisted hotkey binding: trimmed, blank (or mistyped) means the default, and never longer
 * than the backend accepts.
 */
function hotkeyOr(value: unknown): string {
  if (typeof value !== "string") {
    return VOICE_HOTKEY_DEFAULT;
  }
  const binding = value.trim();
  return binding.length === 0 ? VOICE_HOTKEY_DEFAULT : binding.slice(0, VOICE_HOTKEY_MAX_LENGTH);
}

/**
 * A persisted monitor device name.
 *
 * Blank, mistyped or absent all mean "the primary monitor" — the same explicit `null` the overlay's
 * resolver reads, so the fallback can never be a guess about an unnamed `""` monitor.
 */
function monitorOr(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const name = value.trim();
  return name.length === 0 ? null : name.slice(0, AVATAR_MONITOR_MAX_LENGTH);
}

/**
 * Validates a cached model list, dropping entries that could not be used to build a request.
 * The bundled list and the sync mapper both produce this shape, so this only guards against
 * hand-edited files.
 */
function modelListOr(value: unknown): ModelInfo[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const seen = new Set<string>();
  const models: ModelInfo[] = [];
  for (const entry of value) {
    if (!isRecord(entry)) {
      continue;
    }
    const id = entry.id;
    const modality = entry.modality;
    const endpointStyle = entry.endpointStyle;
    if (typeof id !== "string" || id.trim().length === 0 || seen.has(id)) {
      continue;
    }
    seen.add(id);
    models.push({
      id,
      modality: MODALITIES.includes(modality as ModelModality)
        ? (modality as ModelModality)
        : "text",
      endpointStyle: ENDPOINT_STYLES.includes(endpointStyle as EndpointStyle)
        ? (endpointStyle as EndpointStyle)
        : "openai-completions",
    });
  }
  return models;
}

/** Merges an arbitrary value with the defaults, field by field. Never throws. */
export function normaliseSettings(value: unknown): Settings {
  const settings = record(value);
  const models = record(settings.models);
  const voice = record(settings.voice);
  const avatar = record(settings.avatar);
  const memory = record(settings.memory);
  const skills = record(settings.skills);
  const permissions = record(settings.permissions);
  const opencode = record(settings.opencode);
  const catalog = record(opencode.catalog);
  const baseUrl = typeof opencode.baseUrl === "string" ? opencode.baseUrl.trim() : "";

  return {
    models: {
      chat: stringOr(models.chat, MODEL_DEFAULTS.chat),
      vision: stringOr(models.vision, MODEL_DEFAULTS.vision),
      utility: stringOr(models.utility, MODEL_DEFAULTS.utility),
    },
    voice: {
      enabled: booleanOr(voice.enabled, false),
      stt: stringOr(voice.stt, "auto"),
      tts: stringOr(voice.tts, "auto"),
      inputDevice: stringOrNull(voice.inputDevice),
      outputDevice: stringOrNull(voice.outputDevice),
      hotkey: hotkeyOr(voice.hotkey),
      pushToTalk: booleanOr(voice.pushToTalk, false),
      ttsVoice: voiceOr(voice.ttsVoice, VOICE_TTS_DEFAULT),
      ttsVoiceEn: optionalVoiceOr(voice.ttsVoiceEn),
      ttsVoiceEs: optionalVoiceOr(voice.ttsVoiceEs),
    },
    avatar: {
      enabled: booleanOr(avatar.enabled, false),
      modelFile: stringOrNull(avatar.modelFile),
      scale: numberOr(avatar.scale, 1, 0.1, 10),
      opacity: numberOr(avatar.opacity, 1, 0, 1),
      monitor: monitorOr(avatar.monitor),
    },
    memory: { enabled: booleanOr(memory.enabled, true) },
    skills: { allowTrustedSilent: booleanOr(skills.allowTrustedSilent, false) },
    permissions: {
      computerControl: booleanOr(permissions.computerControl, false),
      screenCapture: booleanOr(permissions.screenCapture, false),
      webcam: booleanOr(permissions.webcam, false),
      destructiveAlwaysConfirm: booleanOr(permissions.destructiveAlwaysConfirm, true),
      grounding: booleanOr(permissions.grounding, false),
      webSearch: booleanOr(permissions.webSearch, true),
    },
    opencode: {
      ...(baseUrl.length > 0 ? { baseUrl } : {}),
      catalog: {
        models: modelListOr(catalog.models),
        syncedAt: isoDateOrNull(catalog.syncedAt),
        autoSync: booleanOr(catalog.autoSync, false),
        autoSyncIntervalHours: numberOr(catalog.autoSyncIntervalHours, 24, 1, 720),
      },
    },
  };
}

/** The exact object written to `settings.json` (already JSON-safe: no `undefined` values). */
export function settingsDocument(settings: Settings): Record<SettingsSection, unknown> {
  return {
    models: { ...settings.models },
    voice: { ...settings.voice },
    avatar: { ...settings.avatar },
    memory: { ...settings.memory },
    skills: { ...settings.skills },
    permissions: { ...settings.permissions },
    opencode: {
      ...(settings.opencode.baseUrl ? { baseUrl: settings.opencode.baseUrl } : {}),
      catalog: {
        models: settings.opencode.catalog.models.map((model) => ({ ...model })),
        syncedAt: settings.opencode.catalog.syncedAt,
        autoSync: settings.opencode.catalog.autoSync,
        autoSyncIntervalHours: settings.opencode.catalog.autoSyncIntervalHours,
      },
    },
  };
}

export type SettingsDocumentParse =
  | { readonly kind: "ok"; readonly settings: Settings }
  | { readonly kind: "corrupt"; readonly reason: string };

/** Parses the raw file contents. A document that is not a JSON object is "corrupt". */
export function parseSettingsDocument(contents: string): SettingsDocumentParse {
  let parsed: unknown;
  try {
    parsed = JSON.parse(contents);
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    return { kind: "corrupt", reason: `not valid JSON (${detail})` };
  }
  if (!isRecord(parsed)) {
    return { kind: "corrupt", reason: "the document is not a JSON object" };
  }
  return { kind: "ok", settings: normaliseSettings(parsed) };
}

/** Raw file state reported by the Rust `settings_snapshot` command. */
export interface SettingsSnapshot {
  readonly path: string;
  readonly exists: boolean;
  /** `null` when the file is absent or not valid UTF-8. */
  readonly contents: string | null;
}

export type SettingsOrigin = "existing" | "created" | "recovered" | "unreadable";

export interface SettingsLoadResult {
  readonly settings: Settings;
  readonly path: string;
  readonly origin: SettingsOrigin;
  /** Absolute path of a preserved-but-unreadable document, when one was moved aside. */
  readonly quarantinedFile: string | null;
  /** Human-readable explanation shown in the Settings UI, when something went wrong. */
  readonly problem: string | null;
  /** `false` when nothing may be written (the existing file could not be preserved). */
  readonly writable: boolean;
}

async function readSnapshot(): Promise<SettingsSnapshot> {
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke<SettingsSnapshot>("settings_snapshot");
}

async function quarantineFile(): Promise<string | null> {
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke<string | null>("settings_quarantine");
}

/**
 * Writes the document in one `save()` call.
 *
 * `autoSave` is disabled so the file is written exactly once, only when the caller asks:
 * no half-applied documents, and no surprise writes from a pure read.
 */
export async function persistSettings(settings: Settings, path: string): Promise<void> {
  const { load } = await import("@tauri-apps/plugin-store");
  const store = await load(path, { autoSave: false });
  const document = settingsDocument(settings);
  for (const section of SETTINGS_SECTIONS) {
    await store.set(section, document[section]);
  }
  await store.save();
}

async function tryPersist(settings: Settings, path: string): Promise<string | null> {
  try {
    await persistSettings(settings, path);
    return null;
  } catch (error) {
    return error instanceof Error ? error.message : String(error);
  }
}

/**
 * Loads the settings document, creating it on first run and recovering it when unreadable.
 *
 * Throws only when the Tauri runtime itself is missing (the caller shows an error page);
 * every file-level problem is reported through the result instead.
 */
export async function loadSettings(): Promise<SettingsLoadResult> {
  const snapshot = await readSnapshot();
  const shared = { path: snapshot.path, quarantinedFile: null } as const;

  if (!snapshot.exists) {
    const settings = defaultSettings();
    const failure = await tryPersist(settings, snapshot.path);
    return {
      ...shared,
      settings,
      origin: failure === null ? "created" : "unreadable",
      writable: failure === null,
      problem: failure === null ? null : `The settings file could not be created (${failure}).`,
    };
  }

  const parsed =
    snapshot.contents === null
      ? ({ kind: "corrupt", reason: "the file is not valid UTF-8" } as const)
      : parseSettingsDocument(snapshot.contents);

  if (parsed.kind === "ok") {
    // The one-shot upgrade of the pre-2026-10-27 model trio. `migrateModelDefaults` is pure and
    // whole-trio-only, so this runs at most once per document: after the rewrite nothing matches,
    // and a document with any customised slot is returned unchanged and not written. The write is
    // non-fatal — a read-only file must not keep the settings window from opening.
    const migrated = migrateModelDefaults(parsed.settings);
    const failure = migrated.changed ? await tryPersist(migrated.settings, snapshot.path) : null;
    return {
      ...shared,
      settings: migrated.settings,
      origin: "existing",
      writable: true,
      problem: failure === null ? null : `The model defaults could not be saved (${failure}).`,
    };
  }

  // Never overwrite what could not be read: move it aside first, and stay read-only if even
  // that is impossible.
  let quarantinedFile: string | null;
  try {
    quarantinedFile = await quarantineFile();
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    return {
      ...shared,
      settings: defaultSettings(),
      origin: "unreadable",
      writable: false,
      problem: `settings.json is unreadable (${parsed.reason}) and could not be preserved (${detail}). Fix or move ${snapshot.path} by hand.`,
    };
  }

  const settings = defaultSettings();
  const failure = await tryPersist(settings, snapshot.path);
  const preserved =
    quarantinedFile === null ? "no copy was kept" : `preserved as ${quarantinedFile}`;
  return {
    ...shared,
    settings,
    origin: "recovered",
    quarantinedFile,
    writable: failure === null,
    problem:
      failure === null
        ? `settings.json was unreadable (${parsed.reason}); ${preserved} and defaults were written.`
        : `settings.json was unreadable (${parsed.reason}); ${preserved}, but the defaults could not be written (${failure}).`,
  };
}
