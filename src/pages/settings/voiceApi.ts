/**
 * Sidecar client for the Voice tab: audio devices, voice pipeline status, and the one shell
 * command the tab needs (registering the global push-to-talk binding).
 *
 * Transport is the browser `fetch` against the loopback sidecar, exactly like the chat window
 * (`src/shared/api.ts`) — the origin allow-list in `allice_core/app.py` admits the app's own
 * documents, so no Tauri HTTP-plugin capability is needed for `127.0.0.1`.
 *
 * Everything here is best-effort and never throws: the Voice tab must stay usable (and every
 * saved setting must keep working) when the sidecar is still starting, crashed, or has voice
 * disabled. A failure is reported as data — `{ available: false, detail: "..." }` — because that
 * is a state the UI has to draw, not an exception the UI should crash on.
 */

import { VOICE_HOTKEY_DEFAULT } from "../../shared/settings";
import { messageOf } from "./dom";

/** Rust command that reports the sidecar port (`null` while it is starting). */
export const SIDECAR_PORT_COMMAND = "get_sidecar_port";

/** Rust command that (re)registers the global shortcut; Rust-side only, no npm plugin. */
export const APPLY_HOTKEY_COMMAND = "apply_voice_hotkey";

/** One enumerable audio device, as `GET /audio/devices` reports it. */
export interface AudioDevice {
  readonly id: string;
  readonly name: string;
  readonly hostApi: string;
  readonly isDefault: boolean;
}

/** `GET /audio/devices`: picker options, or why there are none. */
export interface AudioDeviceList {
  readonly inputs: readonly AudioDevice[];
  readonly outputs: readonly AudioDevice[];
  readonly defaultInput: string | null;
  readonly defaultOutput: string | null;
  readonly available: boolean;
  readonly detail: string | null;
}

/** How a turn starts, as `GET /voice/status` reports it. */
export type TriggerMode = "push-to-talk" | "open-mic";

/** `GET /voice/status`: what the pipeline is doing (mirrors the Pydantic model). */
export interface VoiceStatus {
  readonly enabled: boolean;
  readonly mode: string;
  readonly state: string;
  readonly detail: string | null;
  /** `true` = turns start from the hotkey/tray only; `false` = open-mic VAD. */
  readonly pushToTalk: boolean;
  /** The binding the shell was told to register, in `Ctrl+Shift+Space` form. */
  readonly hotkey: string;
  readonly triggerMode: TriggerMode;
  readonly vadReady: boolean;
  readonly captureRunning: boolean;
  readonly captureDevice: string | null;
  readonly assetsComplete: boolean;
  /** Kokoro is loaded: a reply can be spoken. */
  readonly ttsReady: boolean;
  readonly ttsModel: string;
  readonly ttsVoices: number;
  /** The voice the next turn will use, with the settings' fallback chain applied. */
  readonly ttsVoice: string;
  readonly ttsDetail: string | null;
  readonly ttsPlaying: boolean;
}

/** One language's voices, as the picker's `<optgroup>`. */
export interface VoiceGroup {
  readonly language: string;
  readonly label: string;
  readonly voices: readonly string[];
}

/** `GET /voice/voices`: the loaded model's voices grouped by language. */
export interface VoiceCatalog {
  readonly available: boolean;
  readonly groups: readonly VoiceGroup[];
  /** Effective ids for the current settings (blank overrides already resolved). */
  readonly default: string;
  readonly english: string;
  readonly spanish: string;
  readonly detail: string | null;
}

/** The subset of `Response` the client needs, so tests can supply a stub. */
export interface VoiceFetchResponse {
  readonly ok: boolean;
  readonly status: number;
  json(): Promise<unknown>;
}

/** The subset of `RequestInit` the client needs. */
export interface VoiceFetchInit {
  readonly headers?: Readonly<Record<string, string>>;
  readonly cache?: RequestCache;
}

export type VoiceFetchLike = (input: string, init?: VoiceFetchInit) => Promise<VoiceFetchResponse>;

export interface VoiceApiDeps {
  /** Resolves the sidecar port, or `null` while it is not up. */
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: VoiceFetchLike;
}

/** Empty result used whenever the sidecar cannot answer. */
export function unavailableDevices(detail: string): AudioDeviceList {
  return {
    inputs: [],
    outputs: [],
    defaultInput: null,
    defaultOutput: null,
    available: false,
    detail,
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseDevice(value: unknown): AudioDevice | null {
  if (!isRecord(value)) {
    return null;
  }
  const { id, name, hostApi, isDefault } = value;
  if (typeof id !== "string" || id.length === 0 || typeof name !== "string") {
    return null;
  }
  return {
    id,
    name,
    hostApi: typeof hostApi === "string" ? hostApi : "",
    isDefault: isDefault === true,
  };
}

function parseDevices(value: unknown): AudioDevice[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const devices: AudioDevice[] = [];
  for (const entry of value) {
    const device = parseDevice(entry);
    if (device !== null) {
      devices.push(device);
    }
  }
  return devices;
}

/** Validates `GET /audio/devices`. Never throws; malformed entries are dropped. */
export function parseDeviceList(value: unknown): AudioDeviceList {
  if (!isRecord(value)) {
    return unavailableDevices("the audio devices response was not an object");
  }
  return {
    inputs: parseDevices(value.inputs),
    outputs: parseDevices(value.outputs),
    defaultInput: typeof value.defaultInput === "string" ? value.defaultInput : null,
    defaultOutput: typeof value.defaultOutput === "string" ? value.defaultOutput : null,
    available: value.available === true,
    detail: typeof value.detail === "string" ? value.detail : null,
  };
}

function triggerModeOf(value: Record<string, unknown>): TriggerMode {
  if (value.triggerMode === "push-to-talk" || value.triggerMode === "open-mic") {
    return value.triggerMode;
  }
  // An older payload without the field: derive the mode from the switch it mirrors.
  return value.pushToTalk === true ? "push-to-talk" : "open-mic";
}

/** Validates `GET /voice/status`; `null` when the payload is unusable. */
export function parseVoiceStatus(value: unknown): VoiceStatus | null {
  if (!isRecord(value)) {
    return null;
  }
  if (typeof value.enabled !== "boolean" || typeof value.state !== "string") {
    return null;
  }
  const hotkey = typeof value.hotkey === "string" ? value.hotkey.trim() : "";
  return {
    enabled: value.enabled,
    mode: typeof value.mode === "string" ? value.mode : "disabled",
    state: value.state,
    detail: typeof value.detail === "string" ? value.detail : null,
    pushToTalk: value.pushToTalk === true,
    hotkey: hotkey.length > 0 ? hotkey : VOICE_HOTKEY_DEFAULT,
    triggerMode: triggerModeOf(value),
    vadReady: value.vadReady === true,
    captureRunning: value.captureRunning === true,
    captureDevice: typeof value.captureDevice === "string" ? value.captureDevice : null,
    assetsComplete: value.assetsComplete === true,
    ttsReady: value.ttsReady === true,
    ttsModel: typeof value.ttsModel === "string" ? value.ttsModel : "",
    ttsVoices: typeof value.ttsVoices === "number" ? value.ttsVoices : 0,
    ttsVoice: typeof value.ttsVoice === "string" ? value.ttsVoice : "",
    ttsDetail: typeof value.ttsDetail === "string" ? value.ttsDetail : null,
    ttsPlaying: value.ttsPlaying === true,
  };
}

/** An empty catalogue used whenever the sidecar cannot answer. */
export function unavailableVoices(detail: string): VoiceCatalog {
  return {
    available: false,
    groups: [],
    default: "",
    english: "",
    spanish: "",
    detail,
  };
}

/** Validates `GET /voice/voices`; unknown languages and blank ids are dropped, never thrown. */
export function parseVoiceCatalog(value: unknown): VoiceCatalog {
  if (!isRecord(value)) {
    return unavailableVoices("the voice catalogue response was not an object");
  }
  const groups: VoiceGroup[] = [];
  if (Array.isArray(value.groups)) {
    for (const entry of value.groups) {
      if (!isRecord(entry) || typeof entry.language !== "string") {
        continue;
      }
      const voices = Array.isArray(entry.voices)
        ? entry.voices.filter((id): id is string => typeof id === "string" && id.length > 0)
        : [];
      if (voices.length === 0) {
        continue;
      }
      groups.push({
        language: entry.language,
        label: typeof entry.label === "string" ? entry.label : entry.language,
        voices,
      });
    }
  }
  const text = (field: unknown): string => (typeof field === "string" ? field : "");
  return {
    available: value.available === true && groups.length > 0,
    groups,
    default: text(value.default),
    english: text(value.english),
    spanish: text(value.spanish),
    detail: typeof value.detail === "string" ? value.detail : null,
  };
}

async function defaultDiscoverPort(): Promise<number | null> {
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    const port = await invoke<number | null>(SIDECAR_PORT_COMMAND);
    return typeof port === "number" && Number.isInteger(port) && port > 0 ? port : null;
  } catch {
    return null;
  }
}

async function defaultFetch(input: string, init?: VoiceFetchInit): Promise<VoiceFetchResponse> {
  return await globalThis.fetch(input, init);
}

async function getJson(
  path: string,
  deps: VoiceApiDeps,
): Promise<
  { readonly ok: true; readonly value: unknown } | { readonly ok: false; readonly detail: string }
> {
  const discover = deps.discoverPort ?? defaultDiscoverPort;
  const fetchImpl = deps.fetch ?? defaultFetch;
  const port = await discover();
  if (port === null) {
    return { ok: false, detail: "the audio engine is not running yet" };
  }
  try {
    const response = await fetchImpl(`http://127.0.0.1:${port}${path}`, {
      headers: { accept: "application/json" },
      cache: "no-store",
    });
    if (!response.ok) {
      return { ok: false, detail: `${path} answered HTTP ${response.status}` };
    }
    return { ok: true, value: await response.json() };
  } catch (error) {
    return { ok: false, detail: `the audio engine did not answer (${messageOf(error)})` };
  }
}

/** Loads the device list; never rejects. */
export async function loadAudioDevices(deps: VoiceApiDeps = {}): Promise<AudioDeviceList> {
  const result = await getJson("/audio/devices", deps);
  if (!result.ok) {
    return unavailableDevices(result.detail);
  }
  return parseDeviceList(result.value);
}

/** Loads the pipeline status; never rejects (`null` when it cannot be read). */
export async function loadVoiceStatus(deps: VoiceApiDeps = {}): Promise<VoiceStatus | null> {
  const result = await getJson("/voice/status", deps);
  return result.ok ? parseVoiceStatus(result.value) : null;
}

/** Loads the voice catalogue; never rejects (an unavailable catalogue carries the reason). */
export async function loadVoiceCatalog(deps: VoiceApiDeps = {}): Promise<VoiceCatalog> {
  const result = await getJson("/voice/voices", deps);
  if (!result.ok) {
    return unavailableVoices(result.detail);
  }
  return parseVoiceCatalog(result.value);
}

/** What the sidecar reports after speaking a preview sample. */
export type PreviewResult =
  | {
      readonly ok: true;
      readonly voice: string;
      readonly language: string;
      readonly note: string | null;
    }
  | { readonly ok: false; readonly detail: string };

export interface PreviewDeps {
  readonly discoverPort?: () => Promise<number | null>;
  readonly post?: (url: string, body: unknown) => Promise<VoiceFetchResponse>;
}

/**
 * Asks the sidecar to speak a short sample through `voice`.
 *
 * The tab persists the choice *before* calling this, so what is heard is what the next utterance
 * will use. A refused preview (voice disabled, Kokoro missing) is reported as data: the tab shows
 * the reason and leaves the saved setting alone.
 */
export async function previewVoice(voice: string, deps: PreviewDeps = {}): Promise<PreviewResult> {
  const discover = deps.discoverPort ?? defaultDiscoverPort;
  const post =
    deps.post ??
    (async (url: string, body: unknown) =>
      await globalThis.fetch(url, {
        method: "POST",
        headers: { accept: "application/json", "content-type": "application/json" },
        body: JSON.stringify(body),
      }));
  const port = await discover();
  if (port === null) {
    return { ok: false, detail: "the audio engine is not running yet" };
  }
  try {
    const response = await post(`http://127.0.0.1:${port}/voice/preview`, { voice });
    if (!response.ok) {
      return { ok: false, detail: `the preview was refused (HTTP ${response.status})` };
    }
    const payload: unknown = await response.json();
    if (!isRecord(payload) || typeof payload.voice !== "string") {
      return { ok: false, detail: "the preview answer was not understood" };
    }
    return {
      ok: true,
      voice: payload.voice,
      language: typeof payload.language === "string" ? payload.language : "",
      note: typeof payload.note === "string" ? payload.note : null,
    };
  } catch (error) {
    return { ok: false, detail: `the preview failed (${messageOf(error)})` };
  }
}

/** Rust-side state of the global shortcut after a rebind. */
export type HotkeyApplyResult =
  | { readonly ok: true; readonly binding: string }
  | { readonly ok: false; readonly detail: string };

export interface HotkeyApplyDeps {
  /** The Tauri `invoke` seam (tests replace it). */
  readonly invoke?: (command: string, args: Record<string, unknown>) => Promise<unknown>;
}

/**
 * Registers `hotkey` as the global binding, replacing the current one.
 *
 * The shell owns the shortcut (it exists before, and without, the WebView), so this is the only
 * place the tab talks to Rust. An invalid or already-taken binding is reported as data: the
 * command resolves with `ok: false` and the shell has already re-registered the previous one.
 */
export async function applyVoiceHotkey(
  hotkey: string,
  deps: HotkeyApplyDeps = {},
): Promise<HotkeyApplyResult> {
  const invoke =
    deps.invoke ??
    (async (command: string, args: Record<string, unknown>) => {
      const api = await import("@tauri-apps/api/core");
      return await api.invoke(command, args);
    });
  try {
    const binding = await invoke(APPLY_HOTKEY_COMMAND, { hotkey });
    return { ok: true, binding: typeof binding === "string" ? binding : hotkey };
  } catch (error) {
    return { ok: false, detail: messageOf(error) };
  }
}

// --------------------------------------------------------------------------- model acquisition

/**
 * The size the GPU control names before it starts (SP-8 4.2, R-020): the `totalBytes` of the
 * payload manifest `scripts/build-payload.ps1` writes — 2 474 120 478 B, i.e. 2 474 MB decimal.
 * Mirrors `CUDA_PAYLOAD_MB` in `allice_core/voice/payload.py`; the manifest is authoritative once
 * a job runs, and its progress line reports the same figure, so the button cannot disagree with it.
 * (The 2 456 MB the plan quotes is the `nvidia/` tree as measured inside the 3.1 GB bundle; the
 * staged six-tree payload that is actually downloaded is 2 474 MB.)
 */
export const CUDA_PAYLOAD_MB = 2474;

/** One acquisition family, exactly as `POST /voice/prefetch` accepts them. */
export type PrefetchFamily = "whisper" | "kokoro" | "cuda";

/**
 * One family's state; `idle`/`done` are also reported from disk, not only from this process.
 * `queued` is a family the job will download after the one in front of it — not "not installed".
 */
export type PrefetchState = "idle" | "queued" | "running" | "done" | "error";

/** `GET /voice/prefetch`: the one job's state, per family, with a bounded detail. */
export interface PrefetchStatus {
  readonly state: PrefetchState;
  readonly families: Readonly<Record<PrefetchFamily, PrefetchState>>;
  readonly detail: string | null;
  /** The CUDA payload landed: its DLLs are registered at model load, so a relaunch is needed. */
  readonly restartRequired: boolean;
  /** The same id for every POST while a job runs; `null` before the first one. */
  readonly jobId: string | null;
}

/** `2456` -> `2 456`: the plan's own grouping, used in the control's label. */
export function spacedNumber(value: number): string {
  return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

/** The GPU control's label, with the size it will download. */
export function gpuControlLabel(): string {
  return `Add GPU acceleration (${spacedNumber(CUDA_PAYLOAD_MB)} MB)`;
}

function prefetchStateOf(value: unknown): PrefetchState {
  return value === "queued" || value === "running" || value === "done" || value === "error"
    ? value
    : "idle";
}

/** Validates `GET /voice/prefetch`; `null` when the payload is unusable. */
export function parsePrefetchStatus(value: unknown): PrefetchStatus | null {
  if (!isRecord(value) || typeof value.state !== "string") {
    return null;
  }
  const families = isRecord(value.families) ? value.families : {};
  return {
    state: prefetchStateOf(value.state),
    families: {
      whisper: prefetchStateOf(families.whisper),
      kokoro: prefetchStateOf(families.kokoro),
      cuda: prefetchStateOf(families.cuda),
    },
    detail: typeof value.detail === "string" ? value.detail : null,
    restartRequired: value.restartRequired === true,
    jobId: typeof value.jobId === "string" ? value.jobId : null,
  };
}

/** Loads the acquisition job's state; never rejects (`null` when it cannot be read). */
export async function loadPrefetchStatus(deps: VoiceApiDeps = {}): Promise<PrefetchStatus | null> {
  const result = await getJson("/voice/prefetch", deps);
  return result.ok ? parsePrefetchStatus(result.value) : null;
}

export interface PrefetchStartDeps {
  readonly discoverPort?: () => Promise<number | null>;
  readonly post?: (url: string, body: unknown) => Promise<VoiceFetchResponse>;
}

/** What the sidecar reports after a POST: the job (running, or the one already running). */
export type PrefetchStartResult =
  | { readonly ok: true; readonly status: PrefetchStatus }
  | { readonly ok: false; readonly detail: string };

/**
 * Asks the sidecar to start one acquisition job for `families`.
 *
 * This is the only thing in the app that starts a download: nothing calls it at boot, on a
 * settings change or after a voice failure. A second POST while a job runs is not an error — the
 * sidecar answers with the same job (`jobId`), which is what makes the button safe to click twice.
 *
 * With `force`, the speech families are re-downloaded even when they already read as ready — an
 * installed app has no CLI, so this is the only repair switch it has.
 */
export async function startPrefetch(
  families: readonly PrefetchFamily[],
  deps: PrefetchStartDeps = {},
  force = false,
): Promise<PrefetchStartResult> {
  const discover = deps.discoverPort ?? defaultDiscoverPort;
  const post =
    deps.post ??
    (async (url: string, body: unknown) =>
      await globalThis.fetch(url, {
        method: "POST",
        headers: { accept: "application/json", "content-type": "application/json" },
        body: JSON.stringify(body),
      }));
  const port = await discover();
  if (port === null) {
    return { ok: false, detail: "the audio engine is not running yet" };
  }
  try {
    const response = await post(`http://127.0.0.1:${port}/voice/prefetch`, { families, force });
    if (!response.ok) {
      return { ok: false, detail: `the download was refused (HTTP ${response.status})` };
    }
    const status = parsePrefetchStatus(await response.json());
    if (status === null) {
      return { ok: false, detail: "the download answer was not understood" };
    }
    return { ok: true, status };
  } catch (error) {
    return { ok: false, detail: `the download could not start (${messageOf(error)})` };
  }
}
