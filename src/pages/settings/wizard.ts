/**
 * First-run setup window (SP-8 5.1).
 *
 * A fresh profile is a usable chat but a silent, eyeless Allice: `voice.enabled` and
 * `avatar.enabled` are both `false`, the speech models are not installed, and nothing in the app
 * offers to change any of that at first run. This window is that offer, and it is its own window
 * rather than a settings tab because a first-run flow has to be the only thing on screen — the
 * shell hides the chat window until setup finishes.
 *
 * Two rules decide the shape of the flow:
 *
 * 1. **The document write is the last act.** The wizard never creates `settings.json`; the chat
 *    window's own bootstrap (`src/main.ts`) already does that on the very first launch, and setup
 *    is opened on the one launch whose *boot* snapshot (`settings_snapshot`, taken in `setup`
 *    before any page loads) found no document. Finishing is therefore what replaces those
 *    bootstrap defaults with the answers below — and a finished profile never sees setup again,
 *    because the file exists before the next boot check.
 * 2. **Every step is skippable, and skipping leaves a sane default.** Voice stays off until the
 *    speech files are ready, the camera stays off until the person says so, memory stays on (the
 *    product default), and the avatar stays off until it is ticked. Nothing is downloaded unless
 *    a button is pressed.
 *
 * The "Prepare speech" step reuses the sidecar's `POST /voice/prefetch` job (node 4.2) — there is
 * no second downloader here. It also owns the one ordering constraint this window cannot ignore:
 * enabling voice *while* that job runs has a measured failure mode (the STT load can find
 * half-written weights and record one `status:"failed"` turn before the runtime reloads itself).
 * So the voice switch is only offered once the job reports the speech pair as ready, and that is
 * a property of the document projection ({@link documentFor}), not a note in the UI.
 */

import { MODEL_LIBRARY } from "../../shared/avatar";
import {
  defaultSettings,
  parseSettingsDocument,
  persistSettings,
  type Settings,
  type SettingsSnapshot,
} from "../../shared/settings";
import { h, messageOf, paintStatus, statusClass } from "./dom";
import { type KeyStatusKind, keyStatusView, readKeyStatus } from "./keyStatus";
import { familySummary, PREFETCH_SPEECH_FAMILIES, prefetchLine } from "./tabs/voice";
import {
  type AudioDeviceList,
  loadAudioDevices,
  loadPrefetchStatus,
  type PrefetchFamily,
  type PrefetchStartResult,
  type PrefetchStatus,
  type PreviewResult,
  previewVoice,
  startPrefetch,
} from "./voiceApi";

// ---------------------------------------------------------------------------------------------
// Steps
// ---------------------------------------------------------------------------------------------

/** The flow, in order. The ids are also the DOM ids of the step list entries. */
export const WIZARD_STEPS = [
  "welcome",
  "key",
  "microphone",
  "camera",
  "speech",
  "avatar",
  "memory",
  "done",
] as const;

export type WizardStep = (typeof WIZARD_STEPS)[number];

/** Element id `wizard.html` carries. */
export const WIZARD_ROOT_ID = "wizard-root";

/** Short label for the step list. */
export const STEP_LABELS: Readonly<Record<WizardStep, string>> = {
  welcome: "Welcome",
  key: "Subscription key",
  microphone: "Microphone",
  camera: "Camera",
  speech: "Speech",
  avatar: "Avatar",
  memory: "Memory",
  done: "Finish",
};

/** The one-line heading of each step. */
export const STEP_TITLES: Readonly<Record<WizardStep, string>> = {
  welcome: "Welcome to Allice",
  key: "Subscription key",
  microphone: "Microphone",
  camera: "Camera",
  speech: "Prepare speech",
  avatar: "Show Allice",
  memory: "Memory",
  done: "All set",
};

/** The sentence under each heading: what the step is for, in the person's terms. */
export const STEP_SUBTITLES: Readonly<Record<WizardStep, string>> = {
  welcome:
    "Allice runs on this machine: the window, the voice and the memory are local. A few things need your answer before the chat window opens.",
  key: "Allice talks to your model provider with a key that lives in the environment, not in the settings file. This step only checks whether it is there.",
  microphone:
    "Allice listens on this machine and transcribes locally. This step lists what Windows reports and speaks one short sample so you know the speakers work.",
  camera:
    "The camera is off by default. This step asks it for one still so you know it works on this machine - nothing is saved.",
  speech:
    "The installer ships without the speech models. This step downloads them once, only when you ask, and can turn voice on when they are ready.",
  avatar:
    "Allice can live in her own little window over your desktop. It is optional, and the tray can hide her at any time.",
  memory:
    "Allice can remember facts about you between conversations. It is on by default and it is stored on this machine.",
  done: "One click writes the settings file. That is what tells Allice setup is finished - she will not ask again.",
};

/** Whether the step performs a sidecar call, i.e. whether "Skip this step" means anything. */
export function stepHasCall(step: WizardStep): boolean {
  return step === "key" || step === "microphone" || step === "camera" || step === "speech";
}

// ---------------------------------------------------------------------------------------------
// The choices -> document projection
// ---------------------------------------------------------------------------------------------

/** What the person decided, independent of any document. */
export interface WizardChoices {
  /** `null` until the key check has answered; never part of the document. */
  keyDetected: boolean | null;
  /** The webcam permission the wizard will grant at finish (default: whatever is on disk). */
  cameraAllowed: boolean;
  /** The speech pair is on disk, so enabling voice cannot collide with a running download. */
  speechReady: boolean;
  /** Whether voice is enabled by the finished document. */
  voiceEnabled: boolean;
  avatarEnabled: boolean;
  /** Bundled pack path from {@link MODEL_LIBRARY}. */
  avatarModel: string;
  memoryEnabled: boolean;
}

/** The choices a profile starts with: the document's own values, and no key answer yet. */
export function initialChoices(base: Settings): WizardChoices {
  return {
    keyDetected: null,
    cameraAllowed: base.permissions.webcam,
    speechReady: false,
    voiceEnabled: base.voice.enabled,
    avatarEnabled: base.avatar.enabled,
    avatarModel: base.avatar.modelFile ?? MODEL_LIBRARY[0].path,
    memoryEnabled: base.memory.enabled,
  };
}

/**
 * The document finishing writes: `base` with the wizard's four decisions applied.
 *
 * The voice switch is the only value that is *conditional*: it can be on only when the speech
 * files are ready, which is what makes "enabled mid-download" unrepresentable rather than merely
 * discouraged (see the module doc). Everything else is a plain copy of the person's answer, so a
 * skipped step automatically keeps the document's value.
 *
 * The bundled pack is stored as `null`, because that is exactly what `null` means in this
 * document (`avatar_config_from` reads it as "the renderer's default", which *is* that pack).
 * Writing the path out would make an untouched document differ on every setup re-run.
 */
export function documentFor(choices: WizardChoices, base: Settings): Settings {
  const voiceEnabled = choices.speechReady && choices.voiceEnabled;
  const bundled = MODEL_LIBRARY[0].path;
  const modelFile = choices.avatarEnabled
    ? choices.avatarModel === bundled
      ? null
      : choices.avatarModel
    : base.avatar.modelFile;
  return {
    ...base,
    voice: { ...base.voice, enabled: voiceEnabled },
    avatar: {
      ...base.avatar,
      enabled: choices.avatarEnabled,
      modelFile,
    },
    memory: { ...base.memory, enabled: choices.memoryEnabled },
    permissions: { ...base.permissions, webcam: choices.cameraAllowed },
  };
}

// ---------------------------------------------------------------------------------------------
// Copy that the steps derive from an answer
// ---------------------------------------------------------------------------------------------

/** The env variable the PowerShell lines set; mirrors `main.rs`'s `SUBSCRIPTION_KEY_ENV`. */
export const SUBSCRIPTION_KEY_ENV = "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY";

/**
 * The two PowerShell lines the key step shows.
 *
 * Two, because they answer two different questions: the first sets the variable for the shell
 * that launches Allice (gone when it closes), the second stores it for the signed-in user (every
 * later launch). Neither can change the process Allice is already running in, which is why the
 * step says the key takes effect at the next launch and why Re-check exists at all.
 */
export function keyPowerShellLines(): readonly string[] {
  return [
    `$env:${SUBSCRIPTION_KEY_ENV} = "<your key>"`,
    `[Environment]::SetEnvironmentVariable("${SUBSCRIPTION_KEY_ENV}", "<your key>", "User")`,
  ];
}

/** The key step's status line: the header's wording, plus what "detected" does not mean. */
export function keyStepLine(kind: KeyStatusKind): string {
  if (kind === "present") {
    return "The key is detected in this session. Model calls will work.";
  }
  if (kind === "missing") {
    return "No key is set for this session. Allice cannot reach the model until one is, so the chat will answer with an error.";
  }
  return keyStatusView("unknown").text;
}

/** Microphone step: what the device list came back with. */
export function microphoneLine(devices: AudioDeviceList): string {
  if (!devices.available) {
    return `The audio engine did not list any devices (${devices.detail ?? "no reason given"}). Voice will not work until it does.`;
  }
  if (devices.inputs.length === 0) {
    return "Windows reports no microphones. Plug one in (or enable it in Sound settings) and check again.";
  }
  const defaultInput = devices.inputs.find((device) => device.id === devices.defaultInput);
  const chosen = defaultInput?.name ?? devices.inputs[0].name;
  const outputs = devices.outputs.length;
  return `${devices.inputs.length} input and ${outputs} output devices found. Allice will listen on ${chosen}.`;
}

/** Microphone step: the answer to the one preview POST. */
export function previewLine(result: PreviewResult): string {
  if (result.ok) {
    const note = result.note === null ? "" : ` (${result.note})`;
    return `The sample played through ${result.voice}${note}. If you heard it, the speakers work.`;
  }
  return `The sample could not play: ${result.detail}. The speech models may not be installed yet - the next step installs them, and this check works afterwards.`;
}

/** One `POST /vision/capture` answer. Refusals are data (`available: false`), not errors. */
export interface VisionCapture {
  readonly available: boolean;
  readonly detail: string | null;
  readonly image: string | null;
  readonly width: number;
  readonly height: number;
  readonly capturedAt: string | null;
}

export type CaptureResult =
  | { readonly ok: true; readonly capture: VisionCapture }
  | { readonly ok: false; readonly detail: string };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Validates `POST /vision/capture`; `null` when the payload is unusable. */
export function parseCapture(value: unknown): VisionCapture | null {
  if (!isRecord(value) || typeof value.available !== "boolean") {
    return null;
  }
  return {
    available: value.available,
    detail: typeof value.detail === "string" ? value.detail : null,
    image: typeof value.image === "string" ? value.image : null,
    width: typeof value.width === "number" ? value.width : 0,
    height: typeof value.height === "number" ? value.height : 0,
    capturedAt: typeof value.capturedAt === "string" ? value.capturedAt : null,
  };
}

/** Camera step: the sentence under the answer. */
export function cameraLine(result: CaptureResult): string {
  if (!result.ok) {
    return `The camera check could not run: ${result.detail}. The audio engine may still be starting.`;
  }
  if (!result.capture.available) {
    const reason = result.capture.detail ?? "no reason given";
    return `The camera refused: ${reason}. That is the webcam switch, not a fault - turn it on here or in Settings > Permissions.`;
  }
  return `The camera works: one ${result.capture.width} x ${result.capture.height} still came back and was discarded.`;
}

/** Speech step: the job's state, reusing the Voice tab's wording so the two cannot drift. */
export function speechStatusLine(status: PrefetchStatus | null): string {
  return prefetchLine(status);
}

/** Whether the speech pair is on disk, so voice may be enabled without a mid-download turn. */
export function speechReady(status: PrefetchStatus | null): boolean {
  return status !== null && status.families.whisper === "done" && status.families.kokoro === "done";
}

/** Speech step: the second line, per family. */
export function speechFamiliesLine(status: PrefetchStatus | null): string {
  const summary = familySummary(status);
  return summary.length === 0 ? "" : summary;
}

/** Avatar step: what ticking the box does, in the words the tray uses. */
export function avatarLine(choices: WizardChoices): string {
  if (!choices.avatarEnabled) {
    return "Allice stays in the chat window. You can turn her on later in Settings > Avatar, or with Show avatar in the tray menu.";
  }
  const pack =
    MODEL_LIBRARY.find((entry) => entry.path === choices.avatarModel) ?? MODEL_LIBRARY[0];
  return `${pack.label} appears at the bottom right of your primary monitor. The tray can hide her, and Settings > Avatar moves or resizes her.`;
}

/** Memory step: what is stored, where, and when a change applies. */
export function memoryLine(enabled: boolean): string {
  if (!enabled) {
    return "Allice will not store or recall anything. Nothing about you is written to disk, and every conversation starts empty.";
  }
  return "Allice writes facts you tell her to a small database in the Allice folder under your user profile, and uses them in later conversations. Nothing is sent anywhere except the model calls you already make. The switch applies the next time Allice starts.";
}

/** The finish step's summary: one line per decision, so nothing is written invisibly. */
export function summaryLines(choices: WizardChoices): readonly string[] {
  const lines: string[] = [];
  lines.push(
    choices.keyDetected === true
      ? "Subscription key: detected."
      : "Subscription key: not detected - set it and restart Allice before chatting.",
  );
  lines.push(
    choices.speechReady
      ? choices.voiceEnabled
        ? "Speech: ready, and voice will be on."
        : "Speech: the model files are ready; voice stays off."
      : "Speech: the model files are not installed yet; voice stays off. Prepare speech can be run later from Settings > Voice.",
  );
  lines.push(
    choices.avatarEnabled
      ? "Avatar: she will appear over your desktop."
      : "Avatar: off; the tray can show her whenever you like.",
  );
  lines.push(choices.memoryEnabled ? "Memory: on." : "Memory: off.");
  lines.push(
    choices.cameraAllowed
      ? "Camera: allowed, so asking her what she sees will work."
      : "Camera: off; nothing can open it until the switch in Permissions is on.",
  );
  return lines;
}

/**
 * One summary line, split at its colon so the label can carry the weight.
 *
 * The two halves are drawn as two nodes but read as one sentence: `label` keeps the colon and
 * `value` keeps its leading space, so `textContent` is character-for-character the line above.
 */
export function summaryLineParts(line: string): {
  readonly label: string;
  readonly value: string;
} {
  const cut = line.indexOf(": ");
  if (cut < 0) {
    return { label: line, value: "" };
  }
  return { label: `${line.slice(0, cut)}:`, value: line.slice(cut + 1) };
}

// ---------------------------------------------------------------------------------------------
// The document, opened without creating it
// ---------------------------------------------------------------------------------------------

/** The document the wizard works against. */
export interface WizardDocument {
  readonly settings: Settings;
  /** Absolute path the store plugin will write to. */
  readonly path: string;
  /** `true` when no document exists yet: this run is what creates it. */
  readonly firstRun: boolean;
  /** `false` when a document exists but cannot be read - setup must never overwrite it. */
  readonly writable: boolean;
}

/** Why an existing document is not writable, in the words the banner shows. */
export const UNREADABLE_DOCUMENT =
  "settings.json could not be read, so setup will not overwrite it. Open Allice Settings to recover it (the file is preserved as settings.json.<time>.corrupt), then run setup again.";

// ---------------------------------------------------------------------------------------------
// Wiring
// ---------------------------------------------------------------------------------------------

/** Rust command that reports the sidecar port (`null` while it is starting). */
export const SIDECAR_PORT_COMMAND = "get_sidecar_port";

/** Rust commands the wizard calls: run setup again, and "close me, show the chat". */
export const SHOW_WIZARD_COMMAND = "show_wizard";
export const FINISH_WIZARD_COMMAND = "finish_wizard";

/** Everything the page needs from the outside world, so the DOM can be driven by a test. */
export interface WizardDeps {
  readonly snapshot: () => Promise<SettingsSnapshot>;
  readonly persist: (settings: Settings, path: string) => Promise<void>;
  /** Closes this window and reveals the chat window. */
  readonly finish: () => Promise<void>;
  readonly showOverlay: () => Promise<void>;
  readonly keyStatus: () => Promise<KeyStatusKind>;
  readonly devices: () => Promise<AudioDeviceList>;
  readonly preview: (voice: string) => Promise<PreviewResult>;
  readonly capture: () => Promise<CaptureResult>;
  readonly prefetchStatus: () => Promise<PrefetchStatus | null>;
  readonly startPrefetch: (families: readonly PrefetchFamily[]) => Promise<PrefetchStartResult>;
}

async function invoke<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  const api = await import("@tauri-apps/api/core");
  return await api.invoke<T>(command, args);
}

/**
 * `POST /vision/capture` against the running sidecar.
 *
 * The Voice tab's client (`voiceApi.ts`) is the audio engine's; the camera has no page of its own
 * besides the Permissions tab, so the wizard carries the one call it needs. The port comes from
 * the same Rust command, and every failure is data - a refused camera is a state to draw.
 */
export async function requestCapture(): Promise<CaptureResult> {
  let port: number | null = null;
  try {
    const value = await invoke<number | null>(SIDECAR_PORT_COMMAND);
    port = typeof value === "number" && Number.isInteger(value) && value > 0 ? value : null;
  } catch {
    port = null;
  }
  if (port === null) {
    return { ok: false, detail: "the audio engine is not running yet" };
  }
  try {
    const response = await globalThis.fetch(`http://127.0.0.1:${port}/vision/capture`, {
      method: "POST",
      headers: { accept: "application/json" },
    });
    if (!response.ok) {
      return { ok: false, detail: `the camera route answered HTTP ${response.status}` };
    }
    const capture = parseCapture(await response.json());
    if (capture === null) {
      return { ok: false, detail: "the camera answer was not understood" };
    }
    return { ok: true, capture };
  } catch (error) {
    return { ok: false, detail: `the camera service did not answer (${messageOf(error)})` };
  }
}

/** The Tauri-backed defaults; a test passes its own {@link WizardDeps}. */
export function defaultWizardDeps(): WizardDeps {
  return {
    snapshot: () => invoke<SettingsSnapshot>("settings_snapshot"),
    persist: persistSettings,
    finish: async () => {
      await invoke(FINISH_WIZARD_COMMAND);
    },
    showOverlay: async () => {
      await invoke("show_overlay");
    },
    keyStatus: readKeyStatus,
    devices: () => loadAudioDevices(),
    preview: (voice: string) => previewVoice(voice),
    capture: requestCapture,
    prefetchStatus: () => loadPrefetchStatus(),
    startPrefetch: (families: readonly PrefetchFamily[]) => startPrefetch(families),
  };
}

/** Reads the document without creating one, unlike `openSettingsSession`. */
export async function openWizardDocument(deps: WizardDeps): Promise<WizardDocument> {
  const snapshot = await deps.snapshot();
  if (!snapshot.exists) {
    return { settings: defaultSettings(), path: snapshot.path, firstRun: true, writable: true };
  }
  const parsed = snapshot.contents === null ? null : parseSettingsDocument(snapshot.contents);
  if (parsed === null || parsed.kind !== "ok") {
    return {
      settings: defaultSettings(),
      path: snapshot.path,
      firstRun: false,
      writable: false,
    };
  }
  return { settings: parsed.settings, path: snapshot.path, firstRun: false, writable: true };
}

// ---------------------------------------------------------------------------------------------
// The page
// ---------------------------------------------------------------------------------------------

/** How often the speech step re-reads the job while it runs (the job publishes no SSE event). */
export const PREFETCH_POLL_MS = 1_500;

/** Renders the flow into `root` and resolves once the first step is on screen. */
export async function renderWizard(root: HTMLElement, deps: WizardDeps): Promise<void> {
  let loaded: WizardDocument;
  try {
    loaded = await openWizardDocument(deps);
  } catch (error) {
    const detail = `The settings document could not be opened (${messageOf(error)}). Allice can still be configured from Settings.`;
    root.replaceChildren(
      h("div", { class: "fatal" }, [
        h("h1", { class: "fatal__title", text: "Setup unavailable" }),
        h("p", { class: statusClass(detail), text: detail }),
      ]),
    );
    return;
  }

  const base = loaded.settings;
  const choices: WizardChoices = initialChoices(base);
  /** The freshest observed job state; `null` until the speech step has asked. */
  let speech: PrefetchStatus | null = null;
  let index = 0;
  /** Set once the person touches the voice switch, so a poll can never override their answer. */
  let voiceTouched = false;

  const options: HTMLElement[] = [];
  const steps = h("ol", {
    class: "wizard__steps",
    attrs: { "aria-label": "Setup steps" },
  });
  const body = h("main", { class: "wizard__body", attrs: { id: "wizard-step" } });
  const status = h("p", {
    class: "hint wizard__status",
    attrs: { id: "wizard-status", role: "status", "aria-live": "polite" },
  });
  paintStatus(status, "", "hint wizard__status");

  const back = h("button", {
    class: "button",
    text: "Back",
    attrs: { type: "button", id: "wizard-back" },
  });
  const skip = h("button", {
    class: "button",
    text: "Skip this step",
    attrs: { type: "button", id: "wizard-skip" },
  });
  const next = h("button", {
    class: "button button--primary",
    text: "Continue",
    attrs: { type: "button", id: "wizard-next" },
  });

  const setStatus = (text: string): void => {
    paintStatus(status, text, "hint wizard__status");
  };

  const paint = (): void => {
    const step = WIZARD_STEPS[index];
    options.length = 0;
    for (const [position, entry] of WIZARD_STEPS.entries()) {
      const option = h("li", {
        class: position === index ? "wizard__step wizard__step--current" : "wizard__step",
        text: `${position + 1}. ${STEP_LABELS[entry]}`,
      });
      if (position === index) {
        option.setAttribute("aria-current", "step");
      }
      options.push(option);
    }
    steps.replaceChildren(...options);

    back.disabled = index === 0;
    skip.hidden = !stepHasCall(step);
    next.textContent = step === "done" ? "Finish setup" : "Continue";
    // An unreadable document is a dead end by design: setup must never overwrite it, and the
    // banner says what to do instead.
    next.disabled = step === "done" && !loaded.writable;

    body.replaceChildren(
      h("header", { class: "panel__header" }, [
        h("h1", { class: "panel__title", text: STEP_TITLES[step] }),
        h("p", { class: "panel__subtitle", text: STEP_SUBTITLES[step] }),
      ]),
      ...renderStep(step),
    );
  };

  /** Per-step content. Called on paint and again whenever an answer changes. */
  function renderStep(step: WizardStep): (Node | string)[] {
    if (step === "welcome") {
      return [
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "What happens here" }),
          h("p", {
            class: "hint",
            text: "Setup checks the microphone and the camera, can download the speech models, and asks about the avatar and memory. Every step can be skipped: nothing is turned on without your answer, and no download starts by itself.",
          }),
          h("p", {
            class: "hint",
            text: "When you finish, Allice writes settings.json into her folder under your user profile. That file is what she reads at every launch.",
          }),
        ]),
      ];
    }

    if (step === "key") {
      const keyLine = h("p", {
        class: "hint",
        text:
          choices.keyDetected === null
            ? "Checking..."
            : keyStepLine(choices.keyDetected ? "present" : "missing"),
        attrs: { id: "wizard-key-state", role: "status" },
      });
      paintStatus(keyLine);
      const lines = h("pre", { class: "wizard__code" });
      lines.textContent = keyPowerShellLines().join("\n");
      const recheck = h("button", {
        class: "button",
        text: "Re-check",
        attrs: { type: "button", id: "wizard-key-recheck" },
      });
      recheck.addEventListener("click", () => {
        recheck.disabled = true;
        paintStatus(keyLine, "Checking...");
        void deps.keyStatus().then((kind) => {
          choices.keyDetected = kind === "present";
          paintStatus(keyLine, keyStepLine(kind));
          recheck.disabled = false;
        });
      });
      if (choices.keyDetected === null) {
        void deps.keyStatus().then((kind) => {
          choices.keyDetected = kind === "present";
          if (keyLine.isConnected) {
            paintStatus(keyLine, keyStepLine(kind));
          }
        });
      }
      return [
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "Is a key set?" }),
          keyLine,
          h("p", {
            class: "hint",
            text: "Allice never stores the key in settings.json and never shows it. Set it in PowerShell - the first line for this session, the second for every later one - then restart Allice: a running process cannot see a variable that was set after it started.",
          }),
          lines,
          h("div", { class: "row" }, [recheck]),
        ]),
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "Why this step cannot set it" }),
          h("p", {
            class: "hint",
            text: "The key is read from the environment at launch (env-only by design), so the window has nothing to type into. Re-check only reads the process Allice was started in; after a restart this step reports the new value and the chat works.",
          }),
        ]),
      ];
    }

    if (step === "microphone") {
      const devicesLine = h("p", {
        class: "hint",
        text: "Asking the audio engine...",
        attrs: { id: "wizard-mic-devices", role: "status" },
      });
      paintStatus(devicesLine);
      const sampleLine = h("p", {
        class: "hint",
        text: "",
        attrs: { id: "wizard-mic-sample", role: "status" },
      });
      paintStatus(sampleLine);
      const play = h("button", {
        class: "button",
        text: "Play a test sound",
        attrs: { type: "button", id: "wizard-mic-play" },
      });
      const refresh = h("button", {
        class: "button",
        text: "Check again",
        attrs: { type: "button", id: "wizard-mic-refresh" },
      });
      const loadDevices = (): void => {
        paintStatus(devicesLine, "Asking the audio engine...");
        void deps.devices().then((devices) => {
          if (devicesLine.isConnected) {
            paintStatus(devicesLine, microphoneLine(devices));
          }
        });
      };
      play.addEventListener("click", () => {
        play.disabled = true;
        paintStatus(sampleLine, "Speaking a sample...");
        void deps.preview(base.voice.ttsVoice).then((result) => {
          paintStatus(sampleLine, previewLine(result));
          play.disabled = false;
        });
      });
      refresh.addEventListener("click", loadDevices);
      loadDevices();
      return [
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "What Windows reports" }),
          devicesLine,
          h("p", {
            class: "hint",
            text: "Allice captures audio on this machine and transcribes it locally. The device itself is chosen in Settings > Voice if the default is not the one you want.",
          }),
          h("div", { class: "row" }, [refresh]),
        ]),
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "Hear something" }),
          h("p", {
            class: "hint",
            text: "One short sample through the saved voice. If the speech models are not installed yet it will say so - the next step installs them.",
          }),
          h("div", { class: "row" }, [play]),
          sampleLine,
        ]),
      ];
    }

    if (step === "camera") {
      const cameraLineNode = h("p", {
        class: "hint",
        text: "Asking the camera...",
        attrs: { id: "wizard-camera-state", role: "status" },
      });
      paintStatus(cameraLineNode);
      const preview = h("figure", { class: "wizard__shot" });
      const allow = h("input", { attrs: { type: "checkbox", id: "wizard-camera-allow" } });
      allow.checked = choices.cameraAllowed;
      const allowHint = h("p", {
        class: "hint",
        text: cameraPermissionHint(choices.cameraAllowed),
        attrs: { id: "wizard-camera-allow-hint" },
      });
      allow.addEventListener("change", () => {
        choices.cameraAllowed = allow.checked;
        allowHint.textContent = cameraPermissionHint(choices.cameraAllowed);
      });
      const check = h("button", {
        class: "button",
        text: "Check again",
        attrs: { type: "button", id: "wizard-camera-check" },
      });
      const runCheck = (): void => {
        check.disabled = true;
        paintStatus(cameraLineNode, "Asking the camera...");
        preview.replaceChildren();
        void deps.capture().then((result) => {
          if (!cameraLineNode.isConnected) {
            return;
          }
          paintStatus(cameraLineNode, cameraLine(result));
          if (result.ok && result.capture.available && result.capture.image !== null) {
            preview.replaceChildren(
              h("img", {
                class: "wizard__shot-image",
                attrs: {
                  src: `data:image/jpeg;base64,${result.capture.image}`,
                  alt: "The still the camera returned",
                },
              }),
            );
          }
          check.disabled = false;
        });
      };
      check.addEventListener("click", runCheck);
      runCheck();
      return [
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "One still, then the camera is released" }),
          cameraLineNode,
          preview,
          h("div", { class: "row" }, [check]),
        ]),
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "The webcam switch" }),
          h("div", { class: "field field--inline" }, [
            h("label", {
              class: "field__label",
              text: "Allow the camera",
              attrs: { for: "wizard-camera-allow" },
            }),
            allow,
          ]),
          allowHint,
        ]),
      ];
    }

    if (step === "speech") {
      const stateLine = h("p", {
        class: "hint",
        text: speech === null ? "Checking the model files..." : speechStatusLine(speech),
        attrs: { id: "wizard-speech-state", role: "status" },
      });
      paintStatus(stateLine);
      const familiesLine = h("p", {
        class: "hint",
        text: speechFamiliesLine(speech),
        attrs: { id: "wizard-speech-families" },
      });
      paintStatus(familiesLine);
      const prepare = h("button", {
        class: "button",
        text: "Prepare speech",
        attrs: { type: "button", id: "wizard-speech-prepare" },
      });
      const voice = h("input", { attrs: { type: "checkbox", id: "wizard-voice-enabled" } });
      const voiceRow = h("div", { class: "field field--inline" });
      const voiceHint = h("p", { class: "hint", attrs: { id: "wizard-voice-hint" } });

      const paintSpeech = (): void => {
        const ready = speechReady(speech);
        paintStatus(stateLine, speechStatusLine(speech));
        paintStatus(familiesLine, speechFamiliesLine(speech));
        prepare.disabled = speech?.state === "running";
        // The switch exists only once the files are on disk: enabling voice while the download
        // runs makes the first STT load read half-written weights (measured in the 4.4 run).
        voiceRow.replaceChildren();
        if (ready) {
          voice.checked = choices.voiceEnabled;
          voiceRow.append(
            h("label", {
              class: "field__label",
              text: "Turn voice on",
              attrs: { for: "wizard-voice-enabled" },
            }),
            voice,
          );
          voiceHint.textContent =
            "The models are ready, so voice can be switched on now. It takes effect the next time the audio engine starts.";
        } else {
          voiceHint.textContent =
            "The switch appears when the speech files are ready. Turning voice on during the download makes the first spoken turn fail, so setup does not offer it.";
        }
      };

      /** Record one observation of the job, then redraw: the only writer of `speech`. */
      const applyStatus = (status: PrefetchStatus | null): void => {
        speech = status;
        const ready = speechReady(speech);
        // A first run that finds the files already on disk offers voice on (opt-out); a re-run
        // keeps the document's own answer, and a switch the person touched is never overridden.
        if (ready && !voiceTouched && loaded.firstRun) {
          choices.voiceEnabled = true;
        }
        choices.speechReady = ready;
        paintSpeech();
      };

      voice.addEventListener("change", () => {
        voiceTouched = true;
        choices.voiceEnabled = voice.checked;
      });
      prepare.addEventListener("click", () => {
        prepare.disabled = true;
        paintStatus(stateLine, "Starting the download...");
        void deps.startPrefetch(PREFETCH_SPEECH_FAMILIES).then((result) => {
          if (!result.ok) {
            paintStatus(stateLine, result.detail);
            prepare.disabled = false;
            return;
          }
          applyStatus(result.status);
          if (result.status.state === "running") {
            poll();
          }
        });
      });
      const poll = (): void => {
        window.setTimeout(() => {
          void deps.prefetchStatus().then((status) => {
            if (!stateLine.isConnected) {
              return;
            }
            applyStatus(status);
            if (status?.state === "running") {
              poll();
            }
          });
        }, PREFETCH_POLL_MS);
      };
      const refresh = h("button", {
        class: "button",
        text: "Check again",
        attrs: { type: "button", id: "wizard-speech-refresh" },
      });
      refresh.addEventListener("click", () => {
        void deps.prefetchStatus().then((status) => {
          if (stateLine.isConnected) {
            applyStatus(status);
          }
        });
      });

      if (speech === null) {
        // First visit: read the job (a pure state read - it never starts a download) and let the
        // switch be offered immediately when the models are already on disk.
        void deps.prefetchStatus().then((status) => {
          if (stateLine.isConnected) {
            applyStatus(status);
          }
        });
      } else {
        paintSpeech();
      }

      return [
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "Speech models" }),
          h("p", {
            class: "hint",
            text: "Allice ships without the whisper and Kokoro model files. They are downloaded once, only when you press the button, and they stay in her folder under your user profile - an uninstall leaves them alone.",
          }),
          h("div", { class: "row" }, [prepare, refresh]),
          stateLine,
          familiesLine,
        ]),
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "Voice" }),
          voiceRow,
          voiceHint,
        ]),
      ];
    }

    if (step === "avatar") {
      const enabled = h("input", { attrs: { type: "checkbox", id: "wizard-avatar-enabled" } });
      enabled.checked = choices.avatarEnabled;
      const pack = h("select", { class: "select", attrs: { id: "wizard-avatar-model" } });
      for (const entry of MODEL_LIBRARY) {
        pack.append(h("option", { text: entry.label, attrs: { value: entry.path } }));
      }
      pack.value = choices.avatarModel;
      const line = h("p", {
        class: "hint",
        text: avatarLine(choices),
        attrs: { id: "wizard-avatar-line", role: "status" },
      });
      paintStatus(line);
      const sync = (): void => {
        choices.avatarEnabled = enabled.checked;
        choices.avatarModel = pack.value.length > 0 ? pack.value : MODEL_LIBRARY[0].path;
        pack.disabled = !enabled.checked;
        paintStatus(line, avatarLine(choices));
      };
      enabled.addEventListener("change", sync);
      pack.addEventListener("change", sync);
      sync();
      return [
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "A companion on your desktop" }),
          h("div", { class: "field field--inline" }, [
            h("label", {
              class: "field__label",
              text: "Show Allice over my desktop",
              attrs: { for: "wizard-avatar-enabled" },
            }),
            enabled,
          ]),
          h("div", { class: "field" }, [
            h("label", {
              class: "field__label",
              text: "Model pack",
              attrs: { for: "wizard-avatar-model" },
            }),
            pack,
            h("p", {
              class: "hint",
              text: "The bundled pack is the one Allice ships with. It is drawn by this machine; nothing is downloaded.",
            }),
          ]),
          line,
        ]),
      ];
    }

    if (step === "memory") {
      const memory = h("input", { attrs: { type: "checkbox", id: "wizard-memory-enabled" } });
      memory.checked = choices.memoryEnabled;
      const line = h("p", {
        class: "hint",
        text: memoryLine(choices.memoryEnabled),
        attrs: { id: "wizard-memory-line", role: "status" },
      });
      paintStatus(line);
      memory.addEventListener("change", () => {
        choices.memoryEnabled = memory.checked;
        paintStatus(line, memoryLine(choices.memoryEnabled));
      });
      return [
        h("section", { class: "card" }, [
          h("h3", { class: "card__title", text: "Remember what we talk about" }),
          h("div", { class: "field field--inline" }, [
            h("label", {
              class: "field__label",
              text: "Let Allice remember",
              attrs: { for: "wizard-memory-enabled" },
            }),
            memory,
          ]),
          line,
          h("p", {
            class: "hint",
            text: "Everything is stored in a local database. Memory can be searched, edited and deleted in Settings > Memory, and the switch there turns it off for good.",
          }),
        ]),
      ];
    }

    // done
    return [
      h("section", { class: "card" }, [
        h("h3", { class: "card__title", text: "What setup will write" }),
        h(
          "ul",
          { class: "wizard__summary" },
          // One line per decision, each painted with the tone its answer carries and with its
          // label weighted, so the five answers can be scanned instead of read.
          summaryLines(choices).map((line) => {
            const parts = summaryLineParts(line);
            return h("li", { class: statusClass(line) }, [
              h("strong", { text: parts.label }),
              parts.value,
            ]);
          }),
        ),
        h("p", {
          class: "hint",
          text: "Everything here can be changed later in Settings, which is one click away in the tray menu.",
        }),
      ]),
    ];
  }

  const goTo = (target: number): void => {
    index = Math.max(0, Math.min(WIZARD_STEPS.length - 1, target));
    setStatus("");
    paint();
  };

  back.addEventListener("click", () => {
    goTo(index - 1);
  });
  skip.addEventListener("click", () => {
    goTo(index + 1);
  });
  next.addEventListener("click", () => {
    if (WIZARD_STEPS[index] !== "done") {
      goTo(index + 1);
      return;
    }
    void finish();
  });

  /**
   * The wizard's last act: write the document, then close this window and reveal the chat.
   *
   * The document is re-read first, so a Settings window that wrote one while setup was open is
   * merged with (not replaced by) these answers. Nothing is written when the file exists but is
   * unreadable - `loaded.writable` is `false` and the button stays disabled.
   */
  async function finish(): Promise<void> {
    next.disabled = true;
    back.disabled = true;
    skip.hidden = true;
    setStatus("Writing the settings file...");
    try {
      const fresh = await openWizardDocument(deps);
      await deps.persist(documentFor(choices, fresh.settings), fresh.path);
    } catch (error) {
      setStatus(
        `Setup could not save your settings (${messageOf(error)}). Nothing was written - you can try again, or close this window and use "Run setup again" in Settings.`,
      );
      next.disabled = false;
      back.disabled = false;
      return;
    }

    // The overlay is opened only after the write landed: `avatar.enabled` is now on disk, so a
    // later "Show avatar" and this first appearance agree.
    if (choices.avatarEnabled) {
      try {
        await deps.showOverlay();
      } catch (error) {
        console.warn("[allice] the avatar did not open after setup", error);
      }
    }
    try {
      await deps.finish();
    } catch (error) {
      // The document is written, so setup will not run again; the window stays open until the
      // person closes it, which is better than pretending it worked.
      setStatus(
        `Your settings were saved, but the chat window could not be opened (${messageOf(error)}). Close this window and open Allice from the tray.`,
      );
    }
  }

  const banner: (Node | string)[] = [];
  if (!loaded.writable) {
    banner.push(
      h("p", {
        class: "banner banner--warning",
        text: UNREADABLE_DOCUMENT,
        attrs: { role: "status" },
      }),
    );
  }

  root.replaceChildren(
    h("div", { class: "wizard" }, [
      h("header", { class: "wizard__head" }, [
        h("span", { class: "wizard__brand", text: "Allice" }),
        h("span", { class: "wizard__subtitle", text: "First-time setup" }),
      ]),
      ...banner,
      h("div", { class: "wizard__layout" }, [steps, body]),
      h("footer", { class: "wizard__footer" }, [back, status, skip, next]),
    ]),
  );
  paint();
}

/** The camera permission sentence: what the checkbox will write, and what off means. */
export function cameraPermissionHint(allowed: boolean): string {
  return allowed
    ? "Setup will save this as on in Permissions. With it on, asking Allice what she sees opens the camera for that one request."
    : "Setup will leave it off in Permissions. With it off, every camera request is refused with that reason - you can turn it on later in Settings > Permissions.";
}

/**
 * "Run setup again", from the Settings window: the flow is never a one-shot trap.
 *
 * Only the command: the wizard window does its own reading, writing and closing.
 */
export async function runSetupAgain(): Promise<{ ok: true } | { ok: false; detail: string }> {
  try {
    await invoke(SHOW_WIZARD_COMMAND);
    return { ok: true };
  } catch (error) {
    return { ok: false, detail: messageOf(error) };
  }
}

// The setup window is the only page with this root; the Settings window imports this module for
// `runSetupAgain` and must not start a flow it does not host.
const mount = typeof document === "undefined" ? null : document.getElementById(WIZARD_ROOT_ID);
if (mount !== null) {
  void renderWizard(mount, defaultWizardDeps());
}
