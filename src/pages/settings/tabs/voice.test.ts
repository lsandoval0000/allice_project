/**
 * Voice tab logic, without a DOM: device options, the binding recorder, the status sentences and
 * the defensive parsing of what the sidecar reports.
 *
 * These are the parts where a bug is silent (a picker that drops the saved device, a recorder
 * that emits a binding the shell rejects, a status line that claims a trigger which is not
 * live), so they are pure functions with no I/O.
 */

import { describe, expect, it } from "vitest";

import { VOICE_HOTKEY_DEFAULT, VOICE_TTS_DEFAULT } from "../../../shared/settings";
import {
  type AudioDevice,
  applyVoiceHotkey,
  loadAudioDevices,
  loadVoiceCatalog,
  loadVoiceStatus,
  parseDeviceList,
  parseVoiceCatalog,
  parseVoiceStatus,
  previewVoice,
  unavailableDevices,
  type VoiceCatalog,
  type VoiceFetchLike,
  type VoiceStatus,
} from "../voiceApi";
import {
  bindingFromKeyboard,
  deviceOptions,
  type KeyStroke,
  speechLine,
  statusLine,
  sttNote,
  sttOptions,
  triggerLine,
  voiceLabel,
  voicePickerGroups,
} from "./voice";

const MICROPHONE: AudioDevice = {
  id: "Windows WASAPI::Microphone (USB)",
  name: "Microphone (USB)",
  hostApi: "Windows WASAPI",
  isDefault: true,
};
const WEBCAM: AudioDevice = {
  id: "MME::Microphone (Webcam)",
  name: "Microphone (Webcam)",
  hostApi: "MME",
  isDefault: false,
};

/** A key stroke with every modifier off; override what the test needs. */
function stroke(partial: Partial<KeyStroke>): KeyStroke {
  return {
    code: "",
    key: "",
    ctrlKey: false,
    altKey: false,
    shiftKey: false,
    metaKey: false,
    ...partial,
  };
}

describe("deviceOptions", () => {
  it("offers the system default first, then the devices", () => {
    const options = deviceOptions([MICROPHONE, WEBCAM], null);

    expect(options.map((option) => option.value)).toEqual([
      "",
      "Windows WASAPI::Microphone (USB)",
      "MME::Microphone (Webcam)",
    ]);
    expect(options[0]?.label).toBe("System default");
    expect(options[1]?.label).toBe("Microphone (USB) · default");
    expect(options[2]?.label).toBe("Microphone (Webcam)");
  });

  it("keeps a persisted device visible when it is not connected", () => {
    const options = deviceOptions([MICROPHONE], "USB Headset::Old Mic");

    const stale = options.filter((option) => option.value === "USB Headset::Old Mic");
    expect(stale).toHaveLength(1);
    expect(stale[0]?.label).toContain("not connected");
  });

  it("does not duplicate a device that is present", () => {
    const options = deviceOptions([MICROPHONE], MICROPHONE.id);

    expect(options.filter((option) => option.value === MICROPHONE.id)).toHaveLength(1);
  });
});

describe("bindingFromKeyboard", () => {
  it("records the default combination in the documented order", () => {
    expect(
      bindingFromKeyboard(stroke({ code: "Space", key: " ", ctrlKey: true, shiftKey: true })),
    ).toBe("Ctrl+Shift+Space");
  });

  it("always emits modifiers in Ctrl, Alt, Shift, Win order", () => {
    expect(
      bindingFromKeyboard(
        stroke({ code: "KeyK", key: "K", metaKey: true, shiftKey: true, ctrlKey: true }),
      ),
    ).toBe("Ctrl+Shift+Win+K");
    expect(bindingFromKeyboard(stroke({ code: "KeyJ", key: "j", altKey: true }))).toBe("Alt+J");
  });

  it("uses the physical key, so Shift does not change the recorded letter", () => {
    // With Shift held the browser reports key "!" for Digit1; the code is layout independent.
    expect(bindingFromKeyboard(stroke({ code: "Digit1", key: "!", ctrlKey: true }))).toBe("Ctrl+1");
  });

  it("maps arrow and editing keys to the names the shell parses", () => {
    expect(bindingFromKeyboard(stroke({ code: "ArrowUp", key: "ArrowUp", altKey: true }))).toBe(
      "Alt+Up",
    );
    expect(bindingFromKeyboard(stroke({ code: "Escape", key: "Escape", ctrlKey: true }))).toBe(
      "Ctrl+Esc",
    );
    expect(bindingFromKeyboard(stroke({ code: "Numpad5", key: "5", altKey: true }))).toBe(
      "Alt+Num5",
    );
  });

  it("accepts a function key on its own, and nothing else without a modifier", () => {
    expect(bindingFromKeyboard(stroke({ code: "F9", key: "F9" }))).toBe("F9");
    expect(bindingFromKeyboard(stroke({ code: "KeyA", key: "a" }))).toBeNull();
    expect(bindingFromKeyboard(stroke({ code: "Space", key: " " }))).toBeNull();
  });

  it("refuses a lone modifier and keys Allice cannot bind", () => {
    expect(bindingFromKeyboard(stroke({ code: "ControlLeft", key: "Control" }))).toBeNull();
    expect(bindingFromKeyboard(stroke({ code: "IntlRo", key: "ろ", ctrlKey: true }))).toBeNull();
  });
});

describe("statusLine", () => {
  const base: VoiceStatus = {
    enabled: true,
    mode: "ready",
    state: "idle",
    detail: null,
    pushToTalk: true,
    hotkey: VOICE_HOTKEY_DEFAULT,
    triggerMode: "push-to-talk",
    vadReady: true,
    captureRunning: true,
    captureDevice: null,
    microphoneHint: null,
    sttModel: "small",
    sttDefault: "small",
    sttDownloaded: ["small"],
    assetsComplete: true,
    ttsReady: true,
    ttsModel: "82m",
    ttsVoices: 54,
    ttsVoice: "af_heart",
    ttsDetail: "kokoro 82m (54 voices, CPUExecutionProvider)",
    ttsPlaying: false,
  };

  it("explains an unreachable engine", () => {
    expect(statusLine(null)).toContain("unavailable");
  });

  it("explains the disabled, loading, error and ready states", () => {
    expect(statusLine({ ...base, enabled: false })).toContain("Voice is off");
    expect(statusLine({ ...base, mode: "loading" })).toContain("speech-detection model");
    expect(
      statusLine({ ...base, mode: "error", detail: "vad/silero_vad.onnx is missing" }),
    ).toContain("vad/silero_vad.onnx is missing");
    expect(statusLine(base)).toContain("listening on the system default microphone");
    expect(statusLine({ ...base, captureDevice: "USB Mic" })).toContain("listening on USB Mic");
    expect(statusLine({ ...base, captureRunning: false })).toContain("microphone not open");
  });

  it("puts a blocked-microphone hint ahead of the listening line", () => {
    const line = statusLine({
      ...base,
      microphoneHint: "voice: no audio arrives from the microphone — allow it in Privacy.",
    });

    expect(line).toBe(
      "Voice is ready, but no audio arrives from the microphone — allow it in Privacy.",
    );
    expect(line).not.toContain("listening on");
  });
});

describe("sttOptions / sttNote", () => {
  const status = {
    sttModel: "small",
    sttDefault: "small",
    sttDownloaded: ["small", "medium"],
  } as unknown as VoiceStatus;

  it("offers automatic plus every size, marking the ones not on disk", () => {
    const options = sttOptions(status);

    expect(options.map((option) => option.value)).toEqual([
      "auto",
      "base",
      "small",
      "medium",
      "large-v3",
    ]);
    expect(options[0]?.label).toBe("Automatic (small on this computer)");
    expect(options.find((o) => o.value === "base")?.label).toContain("(not downloaded)");
    expect(options.find((o) => o.value === "small")?.label).not.toContain("not downloaded");
  });

  it("marks nothing while the engine has not answered", () => {
    expect(sttOptions(null).some((option) => option.label.includes("not downloaded"))).toBe(false);
  });

  it("gives the prefetch command for a size that is missing", () => {
    expect(sttNote(status, "base")).toContain("--kind stt --model base");
    expect(sttNote(status, "medium")).not.toContain("prefetch");
    expect(sttNote(status, "auto")).not.toContain("prefetch");
  });
});

describe("triggerLine", () => {
  const base: VoiceStatus = {
    enabled: true,
    mode: "ready",
    state: "idle",
    detail: null,
    pushToTalk: true,
    hotkey: "Ctrl+Shift+Space",
    triggerMode: "push-to-talk",
    vadReady: true,
    captureRunning: true,
    captureDevice: null,
    microphoneHint: null,
    sttModel: "small",
    sttDefault: "small",
    sttDownloaded: ["small"],
    assetsComplete: true,
    ttsReady: true,
    ttsModel: "82m",
    ttsVoices: 54,
    ttsVoice: "af_heart",
    ttsDetail: "kokoro 82m (54 voices, CPUExecutionProvider)",
    ttsPlaying: false,
  };

  it("names the binding and the tray in push-to-talk mode", () => {
    const line = triggerLine(base);

    expect(line).toContain("Ctrl+Shift+Space");
    expect(line).toContain("tray");
    expect(line).toContain("Speech on its own does nothing");
  });

  it("explains hands-free entry in open-mic mode", () => {
    const line = triggerLine({ ...base, pushToTalk: false, triggerMode: "open-mic" });

    expect(line).toContain("just speak");
    expect(line).toContain("Ctrl+Shift+Space");
  });

  it("says the trigger is unknown while the engine is silent", () => {
    expect(triggerLine(null)).toContain("Trigger unknown");
  });
});

describe("sidecar payload parsing", () => {
  it("reads a well-formed device list", () => {
    const list = parseDeviceList({
      inputs: [MICROPHONE],
      outputs: [{ ...MICROPHONE, id: "Windows WASAPI::Speakers (USB)", name: "Speakers (USB)" }],
      defaultInput: MICROPHONE.id,
      defaultOutput: "Windows WASAPI::Speakers (USB)",
      available: true,
      detail: null,
    });

    expect(list.inputs).toHaveLength(1);
    expect(list.inputs[0]?.isDefault).toBe(true);
    expect(list.outputs[0]?.name).toBe("Speakers (USB)");
    expect(list.available).toBe(true);
  });

  it("degrades instead of throwing on junk", () => {
    expect(parseDeviceList(null)).toEqual(unavailableDevices(parseDeviceList(null).detail ?? ""));
    expect(parseDeviceList({ inputs: [null, 7, { id: "" }] }).inputs).toEqual([]);
    expect(parseDeviceList({ inputs: [MICROPHONE], available: "yes" }).available).toBe(false);
  });

  it("validates the status payload and keeps the trigger contract", () => {
    expect(parseVoiceStatus(null)).toBeNull();
    expect(parseVoiceStatus({ enabled: true })).toBeNull();
    const status = parseVoiceStatus({
      enabled: true,
      mode: "ready",
      state: "listening",
      pushToTalk: true,
      hotkey: "Alt+F9",
      triggerMode: "push-to-talk",
      captureRunning: true,
    });
    expect(status?.state).toBe("listening");
    expect(status?.hotkey).toBe("Alt+F9");
    expect(status?.triggerMode).toBe("push-to-talk");
    expect(status?.captureRunning).toBe(true);
    // Missing booleans default to safe values rather than undefined.
    expect(status?.vadReady).toBe(false);
    expect(status?.assetsComplete).toBe(false);
  });

  it("derives the trigger mode and the default binding when they are absent", () => {
    const derived = parseVoiceStatus({ enabled: true, state: "idle" });
    expect(derived?.pushToTalk).toBe(false);
    expect(derived?.triggerMode).toBe("open-mic");
    expect(derived?.hotkey).toBe(VOICE_HOTKEY_DEFAULT);

    const legacy = parseVoiceStatus({ enabled: true, state: "idle", pushToTalk: true });
    expect(legacy?.triggerMode).toBe("push-to-talk");
  });

  it("ignores an unknown trigger mode instead of trusting it", () => {
    const status = parseVoiceStatus({
      enabled: true,
      state: "idle",
      pushToTalk: true,
      triggerMode: "keyword-spotting",
    });

    expect(status?.triggerMode).toBe("push-to-talk");
  });
});

describe("hotkey registration", () => {
  it("asks the shell to register the binding and reports what it applied", async () => {
    const calls: { command: string; args: Record<string, unknown> }[] = [];

    const result = await applyVoiceHotkey("Ctrl+Shift+Space", {
      invoke: async (command, args) => {
        calls.push({ command, args });
        return "Ctrl+Shift+Space";
      },
    });

    expect(calls).toEqual([
      { command: "apply_voice_hotkey", args: { hotkey: "Ctrl+Shift+Space" } },
    ]);
    expect(result).toEqual({ ok: true, binding: "Ctrl+Shift+Space" });
  });

  it("reports a refused binding as data instead of throwing", async () => {
    const result = await applyVoiceHotkey("Ctrl+Shift+Space", {
      invoke: async () => {
        throw "Ctrl+Shift+Space is already registered by another application";
      },
    });

    expect(result).toEqual({
      ok: false,
      detail: "Ctrl+Shift+Space is already registered by another application",
    });
  });
});

describe("loopback client", () => {
  it("asks the sidecar on the discovered port", async () => {
    const urls: string[] = [];
    const fetchImpl: VoiceFetchLike = async (url) => {
      urls.push(url);
      return {
        ok: true,
        status: 200,
        json: async () => ({ inputs: [MICROPHONE], available: true }),
      };
    };

    const devices = await loadAudioDevices({ discoverPort: async () => 4321, fetch: fetchImpl });

    expect(urls).toEqual(["http://127.0.0.1:4321/audio/devices"]);
    expect(devices.inputs[0]?.name).toBe("Microphone (USB)");
  });

  it("reports a starting engine instead of throwing", async () => {
    const devices = await loadAudioDevices({
      discoverPort: async () => null,
      fetch: async () => {
        throw new Error("should not be called");
      },
    });

    expect(devices.available).toBe(false);
    expect(devices.detail).toContain("not running yet");
  });

  it("reports HTTP failures and network errors", async () => {
    const http = await loadAudioDevices({
      discoverPort: async () => 1,
      fetch: async () => ({ ok: false, status: 503, json: async () => ({}) }),
    });
    expect(http.detail).toContain("HTTP 503");

    const offline = await loadVoiceStatus({
      discoverPort: async () => 1,
      fetch: async () => {
        throw new Error("ECONNREFUSED");
      },
    });
    expect(offline).toBeNull();
  });
});

const CATALOGUE: VoiceCatalog = {
  available: true,
  groups: [
    { language: "en-us", label: "English (American)", voices: ["af_bella", "af_heart"] },
    { language: "es", label: "Spanish", voices: ["ef_dora", "em_alex"] },
  ],
  default: "af_heart",
  english: "af_heart",
  spanish: "ef_dora",
  detail: null,
};

describe("voice picker", () => {
  it("labels a voice id by its human-readable name", () => {
    expect(voiceLabel("af_heart")).toBe("Heart");
    expect(voiceLabel("em_alex")).toBe("Alex");
    expect(voiceLabel("plainid")).toBe("Plainid");
  });

  it("groups the catalogue's voices by language, in the order the sidecar sent", () => {
    const groups = voicePickerGroups(CATALOGUE, "af_heart");

    expect(groups.map((group) => group.label)).toEqual(["English (American)", "Spanish"]);
    expect(groups[1]?.options).toEqual([
      { value: "ef_dora", label: "Dora" },
      { value: "em_alex", label: "Alex" },
    ]);
  });

  it("keeps a saved voice visible even when the loaded model does not ship it", () => {
    const groups = voicePickerGroups(CATALOGUE, "af_gone");

    expect(groups.at(-1)?.label).toBe("Saved");
    expect(groups.at(-1)?.options[0]).toEqual({
      value: "af_gone",
      label: "af_gone (not installed)",
    });
  });

  it("does not duplicate a saved voice that is present", () => {
    const groups = voicePickerGroups(CATALOGUE, "ef_dora");

    expect(
      groups.flatMap((group) => group.options).filter((o) => o.value === "ef_dora"),
    ).toHaveLength(1);
  });

  it("explains the speech state in the words the user needs", () => {
    const status: VoiceStatus = {
      enabled: true,
      mode: "ready",
      state: "idle",
      detail: null,
      pushToTalk: true,
      hotkey: VOICE_HOTKEY_DEFAULT,
      triggerMode: "push-to-talk",
      vadReady: true,
      captureRunning: true,
      captureDevice: null,
      microphoneHint: null,
      sttModel: "small",
      sttDefault: "small",
      sttDownloaded: ["small"],
      assetsComplete: true,
      ttsReady: true,
      ttsModel: "82m",
      ttsVoices: 54,
      ttsVoice: "af_heart",
      ttsDetail: null,
      ttsPlaying: false,
    };

    expect(speechLine(status, CATALOGUE)).toContain("Kokoro is ready (54 voices)");
    expect(speechLine(status, CATALOGUE)).toContain("af_heart");
    expect(speechLine({ ...status, ttsPlaying: true }, CATALOGUE)).toContain("Speaking now");
    expect(
      speechLine({ ...status, ttsReady: false, ttsDetail: "kokoro is missing" }, CATALOGUE),
    ).toBe("kokoro is missing");
    expect(
      speechLine(
        { ...status, ttsReady: false, ttsDetail: null },
        { ...CATALOGUE, detail: "no graph" },
      ),
    ).toBe("no graph");
    expect(speechLine(null, null)).toContain("unknown");
    expect(VOICE_TTS_DEFAULT).toBe("af_heart");
  });
});

describe("voice catalogue parsing", () => {
  it("reads a well-formed catalogue", () => {
    const catalog = parseVoiceCatalog({
      available: true,
      groups: [{ language: "es", label: "Spanish", voices: ["ef_dora", 7, ""] }],
      default: "af_heart",
      english: "af_heart",
      spanish: "ef_dora",
      detail: null,
    });

    expect(catalog.available).toBe(true);
    expect(catalog.groups[0]?.voices).toEqual(["ef_dora"]);
    expect(catalog.spanish).toBe("ef_dora");
  });

  it("degrades instead of throwing on junk", () => {
    expect(parseVoiceCatalog(null).available).toBe(false);
    expect(parseVoiceCatalog({ available: true, groups: [] }).available).toBe(false);
    expect(parseVoiceCatalog({ available: true, groups: [{ language: 3 }] }).available).toBe(false);
    expect(parseVoiceCatalog({ available: "yes" }).available).toBe(false);
  });
});

describe("voice catalogue client", () => {
  it("asks the sidecar on the discovered port", async () => {
    const urls: string[] = [];
    const fetchImpl: VoiceFetchLike = async (url) => {
      urls.push(url);
      return { ok: true, status: 200, json: async () => ({ groups: [], available: false }) };
    };

    const catalog = await loadVoiceCatalog({ discoverPort: async () => 4321, fetch: fetchImpl });

    expect(urls).toEqual(["http://127.0.0.1:4321/voice/voices"]);
    expect(catalog.available).toBe(false);
  });

  it("reports a starting engine instead of throwing", async () => {
    const catalog = await loadVoiceCatalog({ discoverPort: async () => null });

    expect(catalog.available).toBe(false);
    expect(catalog.detail).toContain("not running yet");
  });
});

describe("voice preview", () => {
  it("posts the voice and reports what was spoken", async () => {
    const requests: { url: string; body: unknown }[] = [];

    const result = await previewVoice("em_alex", {
      discoverPort: async () => 8080,
      post: async (url, body) => {
        requests.push({ url, body });
        return {
          ok: true,
          status: 200,
          json: async () => ({ voice: "em_alex", language: "es", note: null }),
        };
      },
    });

    expect(requests).toEqual([
      { url: "http://127.0.0.1:8080/voice/preview", body: { voice: "em_alex" } },
    ]);
    expect(result).toEqual({ ok: true, voice: "em_alex", language: "es", note: null });
  });

  it("reports a refusal as data, with the reason", async () => {
    const refused = await previewVoice("ef_dora", {
      discoverPort: async () => 8080,
      post: async () => ({ ok: false, status: 409, json: async () => ({}) }),
    });
    expect(refused).toEqual({
      ok: false,
      detail: "the preview was refused (HTTP 409)",
    });

    const offline = await previewVoice("ef_dora", { discoverPort: async () => null });
    expect(offline.ok).toBe(false);

    const broken = await previewVoice("ef_dora", {
      discoverPort: async () => 8080,
      post: async () => {
        throw new Error("ECONNRESET");
      },
    });
    expect(broken).toEqual({ ok: false, detail: "the preview failed (ECONNRESET)" });
  });
});
