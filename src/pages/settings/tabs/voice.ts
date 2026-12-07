/**
 * Voice tab: enable/disable, the trigger mode, the push-to-talk binding, the device pickers and
 * the Kokoro voice selection.
 *
 * Every control writes immediately (there is no Save button) and rolls back to the persisted
 * value when the write fails, so what the tab shows is always what is on disk. The Python
 * sidecar re-reads the document on every voice state transition, which is what makes these
 * controls take effect without restarting the app.
 *
 * The hotkey is the one control with a second half: the binding is persisted *and* handed to the
 * Rust shell (`apply_voice_hotkey`), which owns the global shortcut because it exists before (and
 * without) the WebView. If the shell refuses the binding — unparsable, or already taken by
 * another application — it re-registers the previous one, and this tab puts the document back in
 * step with it so a restart cannot resurrect the broken value.
 *
 * Devices come from the running sidecar (`GET /audio/devices`); the persisted value is a stable
 * string id (`"<host api>::<device name>"`), never a PortAudio index. When the sidecar is not up
 * yet the pickers keep working with "System default" and a retry button — a starting engine must
 * not block the rest of Settings.
 *
 * The voice pickers come from `GET /voice/voices`, which the sidecar builds from
 * `kokoro.get_voices()`: the tab never ships a hardcoded list, so a model update changes the
 * options. Each language row has a Preview button that persists the choice and asks the sidecar
 * to speak a short sample with it.
 */

import { type Settings, VOICE_HOTKEY_DEFAULT, VOICE_TTS_DEFAULT } from "../../../shared/settings";
import { h, messageOf, paintStatus, toast } from "../dom";
import type { SettingsSession } from "../session";
import {
  type AudioDevice,
  type AudioDeviceList,
  applyVoiceHotkey,
  gpuControlLabel,
  loadAudioDevices,
  loadPrefetchStatus,
  loadVoiceCatalog,
  loadVoiceStatus,
  type PrefetchFamily,
  type PrefetchStatus,
  previewVoice,
  startPrefetch,
  type VoiceCatalog,
  type VoiceStatus,
} from "../voiceApi";

/** Device picker option; `""` means "whatever the system default is right now". */
export interface DeviceOption {
  readonly value: string;
  readonly label: string;
}

/** One `<optgroup>` of a picker. */
export interface OptionGroup {
  readonly label: string;
  readonly options: readonly DeviceOption[];
}

/** The part of a `KeyboardEvent` the binding recorder reads (tests supply a plain object). */
export interface KeyStroke {
  readonly code: string;
  readonly key: string;
  readonly ctrlKey: boolean;
  readonly altKey: boolean;
  readonly shiftKey: boolean;
  readonly metaKey: boolean;
}

/** Keys whose `KeyboardEvent.code` needs no arithmetic: it already is the name we want. */
const NAMED_KEYS: Readonly<Record<string, string>> = {
  Space: "Space",
  Enter: "Enter",
  NumpadEnter: "Enter",
  Tab: "Tab",
  Escape: "Esc",
  Backspace: "Backspace",
  Delete: "Delete",
  Insert: "Insert",
  Home: "Home",
  End: "End",
  PageUp: "PageUp",
  PageDown: "PageDown",
  ArrowUp: "Up",
  ArrowDown: "Down",
  ArrowLeft: "Left",
  ArrowRight: "Right",
  Pause: "Pause",
  PrintScreen: "PrintScreen",
  CapsLock: "CapsLock",
  NumLock: "NumLock",
  ScrollLock: "ScrollLock",
};

/** The accelerator name of the non-modifier key, or `null` when Allice cannot bind it. */
function keyNameOf(stroke: KeyStroke): string | null {
  const code = stroke.code ?? "";
  if (/^Key[A-Z]$/.test(code)) {
    return code.slice(3);
  }
  if (/^Digit[0-9]$/.test(code)) {
    return code.slice(5);
  }
  if (/^Numpad[0-9]$/.test(code)) {
    return `Num${code.slice(6)}`;
  }
  if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) {
    return code;
  }
  const named = NAMED_KEYS[code];
  if (named !== undefined) {
    return named;
  }
  // Fallback for a browser (or a test) that only reports `key`.
  const key = stroke.key ?? "";
  if (/^[a-zA-Z]$/.test(key)) {
    return key.toUpperCase();
  }
  if (/^[0-9]$/.test(key)) {
    return key;
  }
  if (/^F([1-9]|1[0-9]|2[0-4])$/.test(key)) {
    return key.toUpperCase();
  }
  return null;
}

/**
 * Turns a key stroke into the binding the backend and the shell both accept.
 *
 * Returns `null` when the stroke is not bindable: a lone modifier, or a bare key that is not a
 * function key — a global shortcut on "A" would fire while the user types anywhere. The
 * recorded form is `<Modifiers>+<Key>` with modifiers in a stable order, e.g. `Ctrl+Shift+Space`.
 */
export function bindingFromKeyboard(stroke: KeyStroke): string | null {
  const key = keyNameOf(stroke);
  if (key === null) {
    return null;
  }
  const modifiers: string[] = [];
  if (stroke.ctrlKey) {
    modifiers.push("Ctrl");
  }
  if (stroke.altKey) {
    modifiers.push("Alt");
  }
  if (stroke.shiftKey) {
    modifiers.push("Shift");
  }
  if (stroke.metaKey) {
    modifiers.push("Win");
  }
  if (modifiers.length === 0 && !/^F([1-9]|1[0-9]|2[0-4])$/.test(key)) {
    return null;
  }
  return [...modifiers, key].join("+");
}

/** Systems default first, then devices, keeping a persisted id visible even when unplugged. */
export function deviceOptions(
  devices: readonly AudioDevice[],
  selected: string | null,
): DeviceOption[] {
  const options: DeviceOption[] = [{ value: "", label: "System default" }];
  for (const device of devices) {
    options.push({
      value: device.id,
      label: device.isDefault ? `${device.name} · default` : device.name,
    });
  }
  if (selected !== null && selected.length > 0 && !options.some((o) => o.value === selected)) {
    options.push({ value: selected, label: `${selected} (not connected)` });
  }
  return options;
}

/** One-line description of the engine state, for the status card. */
export function statusLine(status: VoiceStatus | null): string {
  if (status === null) {
    return "Audio engine unavailable — it may still be starting. Devices can be picked again once it answers.";
  }
  if (!status.enabled) {
    return "Voice is off. Turn it on to talk to Allice.";
  }
  if (status.mode === "error") {
    return `Voice could not start (${status.detail ?? "unknown error"}). Fix the problem and the engine retries without a restart.`;
  }
  if (status.mode === "loading") {
    return "Voice is starting: loading the speech-detection model in the background.";
  }
  const device = status.captureDevice ?? "the system default microphone";
  const state = status.captureRunning
    ? `listening on ${device}`
    : "models ready, microphone not open";
  return `Voice is ready — ${state}.`;
}

/** Whether a reply can be read out, and with which voice (the speech card's status line). */
export function speechLine(status: VoiceStatus | null, catalog: VoiceCatalog | null): string {
  if (status === null) {
    return "Speech synthesis unknown — the audio engine is not answering yet.";
  }
  if (!status.ttsReady) {
    return catalog?.detail ?? status.ttsDetail ?? "Speech synthesis is not loaded.";
  }
  const voice = status.ttsVoice.length > 0 ? status.ttsVoice : VOICE_TTS_DEFAULT;
  const count = status.ttsVoices > 0 ? `${status.ttsVoices} voices` : "voices";
  const playing = status.ttsPlaying ? " Speaking now." : "";
  return `Kokoro is ready (${count}); the next reply uses ${voice}.${playing}`;
}

/** Friendly label for a voice id: `af_heart` → `Heart`, `em_santa` → `Santa`. */
export function voiceLabel(voice: string): string {
  const name = voice.includes("_") ? voice.slice(voice.indexOf("_") + 1) : voice;
  if (name.length === 0) {
    return voice;
  }
  return name.charAt(0).toUpperCase() + name.slice(1);
}

/**
 * The `<optgroup>` list for a voice picker.
 *
 * Options come from the sidecar's catalogue (already grouped by language). A persisted id the
 * loaded model does not ship is kept visible as its own group, marked "not installed", so a
 * missing model or a stale setting is obvious instead of silently selecting the first voice.
 */
export function voicePickerGroups(catalog: VoiceCatalog, selected: string | null): OptionGroup[] {
  const groups: OptionGroup[] = catalog.groups.map((group) => ({
    label: group.label,
    options: group.voices.map((voice) => ({ value: voice, label: voiceLabel(voice) })),
  }));
  if (
    selected !== null &&
    selected.length > 0 &&
    !catalog.groups.some((group) => group.voices.includes(selected))
  ) {
    groups.push({
      label: "Saved",
      options: [{ value: selected, label: `${selected} (not installed)` }],
    });
  }
  return groups;
}

/** Which trigger is live, in the words the user needs to act on it. */
export function triggerLine(status: VoiceStatus | null): string {
  if (status === null) {
    return "Trigger unknown — the audio engine is not answering yet.";
  }
  const binding = status.hotkey.length > 0 ? status.hotkey : VOICE_HOTKEY_DEFAULT;
  if (status.triggerMode === "push-to-talk") {
    return `Push-to-talk: press ${binding}, or click Listening in the tray, to start a turn. Speech on its own does nothing.`;
  }
  return `Open microphone: just speak and the turn starts by itself; there is no wake word to say. ${binding} and the tray toggle work too.`;
}

/** The words the restart line uses (clause (e)): the DLLs are registered at model load. */
export const GPU_RESTART_COPY = "Quit and reopen Allice to use GPU speech";

/** What the GPU control downloads, and what "Prepare speech" does — the card's own sentence. */
export const PREFETCH_HINT =
  "Allice ships without the speech models and without the CUDA runtime. Both are downloaded once, only when you ask: nothing is fetched at startup.";

/** How often the tab re-reads the job while it runs (the job publishes no SSE event). */
export const PREFETCH_POLL_MS = 1_500;

/** What "Prepare speech" asks for: the speech pair, never the 2 474 MB CUDA payload. */
export const PREFETCH_SPEECH_FAMILIES: readonly PrefetchFamily[] = ["whisper", "kokoro"];

/** The GPU control's families. */
export const PREFETCH_GPU_FAMILIES: readonly PrefetchFamily[] = ["cuda"];

const FAMILY_LABELS: Readonly<Record<PrefetchFamily, string>> = {
  whisper: "Speech weights",
  kokoro: "Voices",
  cuda: "GPU runtime",
};

const STATE_WORDS: Readonly<Record<PrefetchStatus["state"], string>> = {
  idle: "not installed",
  queued: "waiting",
  running: "downloading",
  done: "ready",
  error: "failed",
};

/**
 * One sentence describing the acquisition job, for the Model files card.
 *
 * The states are the sidecar's own (`idle|queued|running|done|error`) and the restart line comes
 * before "done" because a finished GPU download still needs a relaunch — saying "ready" there
 * would be the one lie the card must not tell. After the restart line, the disk wins over the
 * job's own memory: a reinstall reads `idle` (the job never ran in this process) while the
 * weights are already on disk, so the headline follows the speech families, not the job state.
 */
export function prefetchLine(status: PrefetchStatus | null): string {
  if (status === null) {
    return "The model download service is not answering yet; it may still be starting.";
  }
  if (status.state === "running") {
    return status.detail === null
      ? "Preparing the model files…"
      : `Preparing the model files… ${status.detail}`;
  }
  if (status.state === "error") {
    return `The download did not finish: ${status.detail ?? "unknown error"}. Fix the problem and try again.`;
  }
  if (status.restartRequired) {
    return `GPU acceleration is installed. ${GPU_RESTART_COPY}`;
  }
  const speechReady = status.families.whisper === "done" && status.families.kokoro === "done";
  if (status.state === "done" || speechReady) {
    return "The model files are ready; voice needs no further download.";
  }
  return status.detail === null
    ? "The speech models are not installed yet. “Prepare speech” downloads them once."
    : `Nothing has been downloaded yet. ${status.detail}`;
}

/** Per-family words for the card's second line: what is installed and what is not. */
export function familySummary(status: PrefetchStatus | null): string {
  if (status === null) {
    return "";
  }
  const families: readonly PrefetchFamily[] = ["whisper", "kokoro", "cuda"];
  return families
    .map((name) => `${FAMILY_LABELS[name]}: ${STATE_WORDS[status.families[name]]}`)
    .join(" · ");
}

function voicePatch(
  session: SettingsSession,
  patch: Partial<Settings["voice"]>,
): Settings["voice"] {
  return { ...session.settings.voice, ...patch };
}

/** Writes one voice field and reverts the widget when the write fails. */
async function persistVoice(
  session: SettingsSession,
  patch: Partial<Settings["voice"]>,
  revert: () => void,
  label: string,
): Promise<void> {
  const next: Settings = { ...session.settings, voice: voicePatch(session, patch) };
  try {
    await session.persist(next);
    toast(`Saved ${label}.`, "success");
  } catch (error) {
    revert();
    toast(`Could not save the ${label} (${messageOf(error)}).`, "error");
  }
}

/** Writes the whole voice section (used by the hotkey path, which needs a rollback write). */
async function persistVoiceSection(
  session: SettingsSession,
  patch: Partial<Settings["voice"]>,
): Promise<void> {
  await session.persist({ ...session.settings, voice: voicePatch(session, patch) });
}

export function renderVoiceTab(panel: HTMLElement, session: SettingsSession): void {
  const voice = session.settings.voice;

  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Voice" }),
    h("p", {
      class: "panel__subtitle",
      text: "Local speech only: audio is captured, gated and (later) transcribed on this machine. Changes apply without restarting Allice.",
    }),
  ]);

  const enabled = h("input", { attrs: { type: "checkbox", id: "voice-enabled" } });
  enabled.checked = voice.enabled;
  enabled.addEventListener("change", () => {
    void persistVoice(
      session,
      { enabled: enabled.checked },
      () => {
        enabled.checked = session.settings.voice.enabled;
      },
      "voice",
    );
  });

  const pushToTalk = h("input", {
    attrs: { type: "checkbox", id: "voice-push-to-talk" },
  });
  pushToTalk.checked = voice.pushToTalk;
  pushToTalk.addEventListener("change", () => {
    void persistVoice(
      session,
      { pushToTalk: pushToTalk.checked },
      () => {
        pushToTalk.checked = session.settings.voice.pushToTalk;
      },
      "trigger mode",
    );
  });

  const hotkey = h("input", {
    class: "input",
    attrs: {
      type: "text",
      id: "voice-hotkey",
      readonly: "",
      "aria-describedby": "voice-hotkey-hint",
      spellcheck: "false",
    },
  });
  hotkey.value = voice.hotkey;
  const hotkeyHint = h("p", {
    class: "hint",
    text: "Click the field, then press the combination: at least one of Ctrl, Alt, Shift or Win, or a function key.",
    attrs: { id: "voice-hotkey-hint" },
  });

  let writingHotkey = false;
  /** Persist a new binding, ask the shell to register it, and undo both when either refuses. */
  const commitHotkey = async (binding: string): Promise<void> => {
    if (writingHotkey) {
      return;
    }
    writingHotkey = true;
    const previous = session.settings.voice.hotkey;
    hotkey.value = binding;
    try {
      try {
        await persistVoiceSection(session, { hotkey: binding });
      } catch (error) {
        hotkey.value = previous;
        toast(`Could not save the push-to-talk key (${messageOf(error)}).`, "error");
        return;
      }

      const applied = await applyVoiceHotkey(binding);
      if (!applied.ok) {
        // The shell kept the previous binding: put the document back in step with it.
        hotkey.value = previous;
        try {
          await persistVoiceSection(session, { hotkey: previous });
        } catch {
          // The rejection below is the message worth showing; the document is re-read on boot.
        }
        hotkeyHint.textContent = `${binding} is not available: ${applied.detail}. ${previous} is still active.`;
        toast(`Could not use ${binding} (${applied.detail}).`, "error");
        return;
      }
      hotkeyHint.textContent = `${applied.binding} starts a turn from anywhere.`;
      toast(`Push-to-talk key: ${applied.binding}.`, "success");
    } finally {
      writingHotkey = false;
    }
  };

  hotkey.addEventListener("focus", () => {
    hotkey.select();
    hotkeyHint.textContent = "Press the combination you want…";
  });
  hotkey.addEventListener("keydown", (event) => {
    event.preventDefault();
    const binding = bindingFromKeyboard(event);
    if (binding === null) {
      hotkeyHint.textContent =
        "Not bindable: keep at least one of Ctrl, Alt, Shift or Win, plus another key (or use an F-key).";
      return;
    }
    void commitHotkey(binding);
  });

  const resetHotkey = h("button", {
    class: "button",
    text: "Default",
    attrs: { type: "button", id: "voice-hotkey-reset" },
  });
  resetHotkey.addEventListener("click", () => {
    void commitHotkey(VOICE_HOTKEY_DEFAULT);
  });

  const inputDevice = deviceSelect("voice-input-device", voice.inputDevice);
  const outputDevice = deviceSelect("voice-output-device", voice.outputDevice);
  const deviceNote = h("p", {
    class: "hint",
    text: "Loading the device list from the audio engine…",
    attrs: { id: "voice-device-note", role: "status" },
  });
  paintStatus(deviceNote);

  inputDevice.addEventListener("change", () => {
    const value = inputDevice.value.length > 0 ? inputDevice.value : null;
    void persistVoice(
      session,
      { inputDevice: value },
      () => {
        inputDevice.value = session.settings.voice.inputDevice ?? "";
      },
      "input device",
    );
  });
  outputDevice.addEventListener("change", () => {
    const value = outputDevice.value.length > 0 ? outputDevice.value : null;
    void persistVoice(
      session,
      { outputDevice: value },
      () => {
        outputDevice.value = session.settings.voice.outputDevice ?? "";
      },
      "output device",
    );
  });

  const refresh = h("button", {
    class: "button",
    text: "Refresh devices",
    attrs: { type: "button", id: "voice-refresh-devices" },
  });

  const fillDevices = (devices: AudioDeviceList): void => {
    fillSelect(inputDevice, deviceOptions(devices.inputs, session.settings.voice.inputDevice));
    fillSelect(outputDevice, deviceOptions(devices.outputs, session.settings.voice.outputDevice));
    paintStatus(
      deviceNote,
      devices.available
        ? `${devices.inputs.length} input and ${devices.outputs.length} output devices found. Audio stays on this machine.`
        : (devices.detail ?? "No audio devices were reported."),
    );
  };
  refresh.addEventListener("click", () => {
    paintStatus(deviceNote, "Asking the audio engine…");
    void loadAudioDevices().then(fillDevices);
  });

  const statusNote = h("p", {
    class: "hint",
    text: "Checking the audio engine…",
    attrs: { id: "voice-engine-status", role: "status" },
  });
  paintStatus(statusNote);
  const triggerNote = h("p", {
    class: "hint",
    text: "",
    attrs: { id: "voice-trigger", role: "status" },
  });
  paintStatus(triggerNote);

  // ---------------------------------------------------------------- voice selection

  const defaultVoice = voiceSelect("voice-tts-default", voice.ttsVoice, false);
  const englishVoice = voiceSelect("voice-tts-en", voice.ttsVoiceEn, true);
  const spanishVoice = voiceSelect("voice-tts-es", voice.ttsVoiceEs, true);
  const speechNote = h("p", {
    class: "hint",
    text: "Loading the voice list from the audio engine…",
    attrs: { id: "voice-tts-note", role: "status" },
  });
  paintStatus(speechNote);

  let catalog: VoiceCatalog | null = null;
  const fillVoices = (loaded: VoiceCatalog): void => {
    catalog = loaded;
    fillGroups(defaultVoice, voicePickerGroups(loaded, session.settings.voice.ttsVoice));
    fillGroups(englishVoice, voicePickerGroups(loaded, session.settings.voice.ttsVoiceEn));
    fillGroups(spanishVoice, voicePickerGroups(loaded, session.settings.voice.ttsVoiceEs));
    paintStatus(
      speechNote,
      loaded.available
        ? `${loaded.groups.reduce((total, group) => total + group.voices.length, 0)} voices in ${loaded.groups.length} languages. Changing a voice applies to the next reply; Preview speaks the sample through it.`
        : (loaded.detail ?? "No voices were reported by the audio engine."),
    );
  };

  const wireVoice = (
    select: HTMLSelectElement,
    field: "ttsVoice" | "ttsVoiceEn" | "ttsVoiceEs",
    label: string,
  ): void => {
    select.addEventListener("change", () => {
      void persistVoice(
        session,
        { [field]: select.value },
        () => {
          select.value = session.settings.voice[field];
        },
        label,
      );
    });
  };
  wireVoice(defaultVoice, "ttsVoice", "voice");
  wireVoice(englishVoice, "ttsVoiceEn", "English voice");
  wireVoice(spanishVoice, "ttsVoiceEs", "Spanish voice");

  /** Persist first, then ask the sidecar to speak: what is heard is what is saved. */
  const preview = async (
    select: HTMLSelectElement,
    field: "ttsVoice" | "ttsVoiceEn" | "ttsVoiceEs",
    fallback: () => string,
  ): Promise<void> => {
    const value = select.value.length > 0 ? select.value : fallback();
    if (value.length === 0) {
      toast("Pick a voice first.", "error");
      return;
    }
    if (select.value.length > 0) {
      try {
        await persistVoiceSection(session, { [field]: select.value });
      } catch (error) {
        toast(`Could not save the voice (${messageOf(error)}).`, "error");
        return;
      }
    }
    const result = await previewVoice(value);
    if (!result.ok) {
      toast(`Could not preview ${value}: ${result.detail}`, "error");
      return;
    }
    const note = result.note === null ? "" : ` — ${result.note}`;
    paintStatus(speechNote, `Previewing ${result.voice}${note}.`);
  };

  const previewDefault = previewButton("voice-preview", () => {
    void preview(defaultVoice, "ttsVoice", () => VOICE_TTS_DEFAULT);
  });
  const previewEnglish = previewButton("voice-preview-en", () => {
    void preview(englishVoice, "ttsVoiceEn", () => catalog?.english ?? VOICE_TTS_DEFAULT);
  });
  const previewSpanish = previewButton("voice-preview-es", () => {
    void preview(spanishVoice, "ttsVoiceEs", () => catalog?.spanish ?? "ef_dora");
  });

  const settingsCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Listening" }),
    h("div", { class: "field field--inline" }, [
      h("label", { class: "field__label", text: "Enable voice", attrs: { for: "voice-enabled" } }),
      enabled,
    ]),
    h("div", { class: "field" }, [
      h("label", {
        class: "field__label",
        text: "Push-to-talk key",
        attrs: { for: "voice-hotkey" },
      }),
      h("div", { class: "row" }, [hotkey, resetHotkey]),
      hotkeyHint,
    ]),
    h("div", { class: "field field--inline" }, [
      h("label", {
        class: "field__label",
        text: "Push-to-talk only (ignore speech until triggered)",
        attrs: { for: "voice-push-to-talk" },
      }),
      pushToTalk,
    ]),
  ]);

  const devicesCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Devices" }),
    h("div", { class: "field" }, [
      h("label", {
        class: "field__label",
        text: "Microphone",
        attrs: { for: "voice-input-device" },
      }),
      inputDevice,
    ]),
    h("div", { class: "field" }, [
      h("label", {
        class: "field__label",
        text: "Speakers",
        attrs: { for: "voice-output-device" },
      }),
      outputDevice,
    ]),
    h("p", {
      class: "hint",
      text: "Headphones are recommended: with speakers, Allice can hear her own voice — the microphone is echo-guarded, but headphones remove the problem entirely.",
    }),
    h("div", { class: "row" }, [refresh]),
    deviceNote,
  ]);

  const voiceCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Speech" }),
    h("div", { class: "field" }, [
      h("label", { class: "field__label", text: "Voice", attrs: { for: "voice-tts-default" } }),
      h("div", { class: "row" }, [defaultVoice, previewDefault]),
    ]),
    h("div", { class: "field" }, [
      h("label", {
        class: "field__label",
        text: "English replies",
        attrs: { for: "voice-tts-en" },
      }),
      h("div", { class: "row" }, [englishVoice, previewEnglish]),
    ]),
    h("div", { class: "field" }, [
      h("label", {
        class: "field__label",
        text: "Spanish replies",
        attrs: { for: "voice-tts-es" },
      }),
      h("div", { class: "row" }, [spanishVoice, previewSpanish]),
    ]),
    h("p", {
      class: "hint",
      text: "A per-language row that says “Same as the default” follows the voice above. Allice answers in the language you spoke, so a Spanish question uses the Spanish voice.",
    }),
    speechNote,
  ]);

  const statusCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Engine" }),
    statusNote,
    triggerNote,
  ]);

  // ---------------------------------------------------------------- model files (SP-8 4.2)
  //
  // The installer ships neither the speech weights nor the CUDA runtime, so these two controls are
  // the only way an installed Allice obtains them. Neither starts by itself: the card reads
  // `GET /voice/prefetch` (a pure state read) and only a click POSTs. The job publishes no SSE
  // event, so the tab polls while it runs and stops as soon as the panel goes away.

  const prepareSpeech = h("button", {
    class: "button",
    text: "Prepare speech",
    attrs: { type: "button", id: "voice-prefetch" },
  });
  const addGpu = h("button", {
    class: "button",
    text: gpuControlLabel(),
    attrs: { type: "button", id: "voice-prefetch-cuda" },
  });
  const redownloadSpeech = h("button", {
    class: "button",
    text: "Redownload speech",
    attrs: { type: "button", id: "voice-prefetch-force" },
  });
  const prefetchNote = h("p", {
    class: "hint",
    text: "Checking the model files…",
    attrs: { id: "voice-prefetch-note", role: "status" },
  });
  const prefetchFamilies = h("p", {
    class: "hint",
    text: "",
    attrs: { id: "voice-prefetch-families" },
  });
  paintStatus(prefetchNote);
  paintStatus(prefetchFamilies);

  const paintPrefetch = (status: PrefetchStatus | null): void => {
    paintStatus(prefetchNote, prefetchLine(status));
    paintStatus(prefetchFamilies, familySummary(status));
    const running = status?.state === "running";
    prepareSpeech.disabled = running;
    addGpu.disabled = running;
    redownloadSpeech.disabled = running;
  };
  const pollPrefetch = (): void => {
    window.setTimeout(() => {
      void loadPrefetchStatus().then((status) => {
        if (!panel.isConnected) {
          return;
        }
        paintPrefetch(status);
        if (status?.state === "running") {
          pollPrefetch();
        }
      });
    }, PREFETCH_POLL_MS);
  };
  const beginPrefetch = async (
    families: readonly PrefetchFamily[],
    force = false,
  ): Promise<void> => {
    paintStatus(prefetchNote, "Starting the download…");
    const result = await startPrefetch(families, {}, force);
    if (!result.ok) {
      paintStatus(prefetchNote, result.detail);
      return;
    }
    paintPrefetch(result.status);
    if (result.status.state === "running") {
      pollPrefetch();
    }
  };
  prepareSpeech.addEventListener("click", () => {
    void beginPrefetch(PREFETCH_SPEECH_FAMILIES);
  });
  addGpu.addEventListener("click", () => {
    void beginPrefetch(PREFETCH_GPU_FAMILIES);
  });
  redownloadSpeech.addEventListener("click", () => {
    void beginPrefetch(PREFETCH_SPEECH_FAMILIES, true);
  });

  const modelsCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Model files" }),
    h("p", { class: "hint", text: PREFETCH_HINT }),
    h("div", { class: "row" }, [prepareSpeech, addGpu, redownloadSpeech]),
    prefetchNote,
    prefetchFamilies,
    h("p", {
      class: "hint",
      text: "GPU acceleration takes effect after a restart: quit Allice from the tray and reopen it. Speech works on the CPU in the meantime.",
    }),
  ]);

  panel.replaceChildren(header, settingsCard, devicesCard, voiceCard, modelsCard, statusCard);

  void loadAudioDevices().then(fillDevices);
  void loadVoiceCatalog().then((loaded) => {
    if (panel.isConnected) {
      fillVoices(loaded);
    }
  });
  void loadVoiceStatus().then((status) => {
    if (!panel.isConnected) {
      return;
    }
    paintStatus(statusNote, statusLine(status));
    paintStatus(triggerNote, triggerLine(status));
    if (catalog === null) {
      paintStatus(speechNote, speechLine(status, null));
    }
  });
  void loadPrefetchStatus().then((status) => {
    if (panel.isConnected) {
      paintPrefetch(status);
    }
  });
}

/** A Preview button for one voice row. */
function previewButton(id: string, onClick: () => void): HTMLButtonElement {
  const button = h("button", {
    class: "button",
    text: "Preview",
    attrs: { type: "button", id },
  });
  button.addEventListener("click", onClick);
  return button;
}

function voiceSelect(id: string, selected: string, allowInherit: boolean): HTMLSelectElement {
  const select = h("select", { class: "select", attrs: { id } });
  if (allowInherit) {
    select.append(h("option", { text: "Same as the default voice", attrs: { value: "" } }));
  }
  select.append(h("option", { text: selected, attrs: { value: selected } }));
  select.value = selected;
  return select;
}

/** Replace a select's options with language groups, keeping the persisted value selected. */
function fillGroups(select: HTMLSelectElement, groups: readonly OptionGroup[]): void {
  const previous = select.value;
  const inherit = select.querySelector('option[value=""]');
  const keepInherit = inherit !== null;
  select.replaceChildren();
  if (keepInherit) {
    select.append(h("option", { text: "Same as the default voice", attrs: { value: "" } }));
  }
  for (const group of groups) {
    const optgroup = h("optgroup", { attrs: { label: group.label } });
    for (const option of group.options) {
      optgroup.append(h("option", { text: option.label, attrs: { value: option.value } }));
    }
    select.append(optgroup);
  }
  const values = new Set(
    Array.from(select.querySelectorAll("option")).map((option) => option.value),
  );
  const wanted = values.has(previous)
    ? previous
    : keepInherit
      ? ""
      : (groups[0]?.options[0]?.value ?? "");
  if (wanted.length > 0 && !values.has(wanted)) {
    select.append(h("option", { text: `${wanted} (not installed)`, attrs: { value: wanted } }));
  }
  select.value = wanted;
}

function deviceSelect(id: string, selected: string | null): HTMLSelectElement {
  const select = h("select", { class: "select", attrs: { id } });
  fillSelect(select, deviceOptions([], selected));
  select.value = selected ?? "";
  return select;
}

function fillSelect(select: HTMLSelectElement, options: readonly DeviceOption[]): void {
  const previous = select.value;
  select.replaceChildren(
    ...options.map((option) => h("option", { text: option.label, attrs: { value: option.value } })),
  );
  select.value = options.some((option) => option.value === previous)
    ? previous
    : (options[0]?.value ?? "");
}
