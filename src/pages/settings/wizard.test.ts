// @vitest-environment happy-dom
/**
 * The first-run wizard: the pure decisions, and the DOM flow that writes them.
 *
 * The Tauri boundary is stubbed through {@link WizardDeps}: `snapshot`/`persist` stand in for the
 * Rust command and `tauri-plugin-store`, and the sidecar calls (`devices`, `preview`, `capture`,
 * `prefetchStatus`, `startPrefetch`) are plain fakes. What this file proves is the contract the
 * node is accepted on - the wizard opens on no document, every step is skippable, "Prepare
 * speech" starts the one job, voice can never be enabled before its files are ready, and
 * finishing writes exactly one document.
 */

import { describe, expect, it } from "vitest";

import { MODEL_LIBRARY } from "../../shared/avatar";
import { defaultSettings, type Settings, type SettingsSnapshot } from "../../shared/settings";
import type { AudioDeviceList } from "./voiceApi";
import type { CaptureResult, WizardChoices, WizardDeps, WizardDocument } from "./wizard";
import {
  cameraLine,
  cameraPermissionHint,
  documentFor,
  initialChoices,
  keyPowerShellLines,
  keyStepLine,
  microphoneLine,
  openWizardDocument,
  parseCapture,
  previewLine,
  renderWizard,
  SUBSCRIPTION_KEY_ENV,
  speechReady,
  summaryLines,
  WIZARD_STEPS,
} from "./wizard";

// ---------------------------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------------------------

const DOCUMENT_PATH = "C:\\Users\\Luis\\AppData\\Roaming\\Allice\\settings.json";

/** A snapshot of a profile with no document: the wizard's own trigger. */
function absentSnapshot(path = DOCUMENT_PATH): SettingsSnapshot {
  return { path, exists: false, contents: null };
}

/** A snapshot of a profile that already has one. */
function presentSnapshot(settings: Settings): SettingsSnapshot {
  return { path: DOCUMENT_PATH, exists: true, contents: JSON.stringify(settings) };
}

function choicesFor(base: Settings, patch: Partial<WizardChoices> = {}): WizardChoices {
  return { ...initialChoices(base), ...patch };
}

const READY_STATUS = {
  state: "done" as const,
  families: { whisper: "done" as const, kokoro: "done" as const, cuda: "idle" as const },
  detail: null,
  restartRequired: false,
  jobId: "job-1",
};

const IDLE_STATUS = {
  state: "idle" as const,
  families: { whisper: "idle" as const, kokoro: "idle" as const, cuda: "idle" as const },
  detail: null,
  restartRequired: false,
  jobId: null,
};

const DEVICES: AudioDeviceList = {
  inputs: [
    { id: "MME::Microphone (USB)", name: "Microphone (USB)", hostApi: "MME", isDefault: true },
    { id: "MME::Line In", name: "Line In", hostApi: "MME", isDefault: false },
  ],
  outputs: [{ id: "MME::Speakers", name: "Speakers", hostApi: "MME", isDefault: true }],
  defaultInput: "MME::Microphone (USB)",
  defaultOutput: "MME::Speakers",
  available: true,
  detail: null,
};

/** Every call the page made, so one assertion can prove the whole flow. */
interface Recorded {
  readonly persisted: { settings: Settings; path: string }[];
  finished: number;
  overlays: number;
  keyChecks: number;
  devices: number;
  previews: string[];
  captures: number;
  prefetchReads: number;
  prefetchStarts: (readonly string[])[];
}

function fakeDeps(
  overrides: Partial<WizardDeps> = {},
  snapshot: SettingsSnapshot = absentSnapshot(),
): { deps: WizardDeps; calls: Recorded } {
  const calls: Recorded = {
    persisted: [],
    finished: 0,
    overlays: 0,
    keyChecks: 0,
    devices: 0,
    previews: [],
    captures: 0,
    prefetchReads: 0,
    prefetchStarts: [],
  };
  const deps: WizardDeps = {
    snapshot: async () => snapshot,
    persist: async (settings, path) => {
      calls.persisted.push({ settings, path });
    },
    finish: async () => {
      calls.finished += 1;
    },
    showOverlay: async () => {
      calls.overlays += 1;
    },
    keyStatus: async () => {
      calls.keyChecks += 1;
      return "present";
    },
    devices: async () => {
      calls.devices += 1;
      return DEVICES;
    },
    preview: async (voice) => {
      calls.previews.push(voice);
      return { ok: true, voice, language: "en", note: null };
    },
    capture: async (): Promise<CaptureResult> => {
      calls.captures += 1;
      return {
        ok: true,
        capture: {
          available: false,
          detail: "the webcam is switched off in Settings",
          image: null,
          width: 0,
          height: 0,
          capturedAt: null,
        },
      };
    },
    prefetchStatus: async () => {
      calls.prefetchReads += 1;
      return IDLE_STATUS;
    },
    startPrefetch: async (families) => {
      calls.prefetchStarts.push(families);
      return { ok: true, status: IDLE_STATUS };
    },
    ...overrides,
  };
  return { deps, calls };
}

/** Let the page's fire-and-forget promise chains settle. */
async function flush(): Promise<void> {
  for (let tick = 0; tick < 8; tick += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

function mount(): HTMLElement {
  const root = document.createElement("div");
  document.body.append(root);
  return root;
}

function button(root: HTMLElement, id: string): HTMLButtonElement {
  const found = root.querySelector(`#${id}`);
  if (found === null) {
    throw new Error(`#${id} is not on screen`);
  }
  return found as HTMLButtonElement;
}

function checkbox(root: HTMLElement, id: string): HTMLInputElement {
  const found = root.querySelector(`#${id}`);
  if (found === null) {
    throw new Error(`#${id} is not on screen`);
  }
  return found as HTMLInputElement;
}

async function click(root: HTMLElement, id: string): Promise<void> {
  button(root, id).click();
  await flush();
}

/** Walk forward to `target` with the primary button. */
async function advanceTo(root: HTMLElement, target: number): Promise<void> {
  for (let position = 0; position < target; position += 1) {
    await click(root, "wizard-next");
  }
}

function currentStep(root: HTMLElement): string | null {
  return root.querySelector(".wizard__step--current")?.textContent ?? null;
}

function text(root: HTMLElement, id: string): string {
  return root.querySelector(`#${id}`)?.textContent ?? "";
}

// ---------------------------------------------------------------------------------------------
// The document projection
// ---------------------------------------------------------------------------------------------

describe("documentFor", () => {
  it("keeps a skipped step at the document's own value", () => {
    const base = defaultSettings();
    base.avatar.enabled = true;
    base.memory.enabled = false;
    base.permissions.webcam = true;

    // Nothing touched: the wizard's copy of the document comes back unchanged.
    expect(documentFor(initialChoices(base), base)).toEqual(base);
  });

  it("never enables voice while the speech files are not ready", () => {
    const base = defaultSettings();
    const choices = choicesFor(base, { speechReady: false, voiceEnabled: true });
    expect(documentFor(choices, base).voice.enabled).toBe(false);
  });

  it("enables voice once the speech pair is ready", () => {
    const base = defaultSettings();
    const choices = choicesFor(base, { speechReady: true, voiceEnabled: true });
    expect(documentFor(choices, base).voice.enabled).toBe(true);
  });

  it("writes the avatar opt-in and the bundled pack", () => {
    const base = defaultSettings();
    const choices = choicesFor(base, {
      avatarEnabled: true,
      avatarModel: MODEL_LIBRARY[0].path,
    });
    const document = documentFor(choices, base);
    expect(document.avatar.enabled).toBe(true);
    // The bundled pack is what `null` already means, so the document stays canonical.
    expect(document.avatar.modelFile).toBeNull();
  });

  it("stores a pack that is not the bundled default by its path", () => {
    const base = defaultSettings();
    const choices = choicesFor(base, { avatarEnabled: true, avatarModel: "/models/other/a.json" });
    expect(documentFor(choices, base).avatar.modelFile).toBe("/models/other/a.json");
  });

  it("leaves the avatar's model alone when the opt-in is off", () => {
    const base = defaultSettings();
    base.avatar.modelFile = null;
    const choices = choicesFor(base, {
      avatarEnabled: false,
      avatarModel: MODEL_LIBRARY[0].path,
    });
    expect(documentFor(choices, base).avatar.modelFile).toBeNull();
  });

  it("applies the memory and camera answers", () => {
    const base = defaultSettings();
    const choices = choicesFor(base, { memoryEnabled: false, cameraAllowed: true });
    const document = documentFor(choices, base);
    expect(document.memory.enabled).toBe(false);
    expect(document.permissions.webcam).toBe(true);
    // The other switches are the document's, never the wizard's.
    expect(document.permissions.computerControl).toBe(base.permissions.computerControl);
    expect(document.permissions.destructiveAlwaysConfirm).toBe(true);
  });
});

describe("initialChoices", () => {
  it("mirrors the document and starts with no key answer", () => {
    const base = defaultSettings();
    base.avatar.enabled = true;
    base.avatar.modelFile = MODEL_LIBRARY[0].path;
    const choices = initialChoices(base);
    expect(choices.keyDetected).toBeNull();
    expect(choices.avatarEnabled).toBe(true);
    expect(choices.memoryEnabled).toBe(true);
    expect(choices.voiceEnabled).toBe(false);
    expect(choices.speechReady).toBe(false);
  });
});

// ---------------------------------------------------------------------------------------------
// Steps and copy
// ---------------------------------------------------------------------------------------------

describe("the flow", () => {
  it("runs the eight steps in the planned order", () => {
    expect(WIZARD_STEPS).toEqual([
      "welcome",
      "key",
      "microphone",
      "camera",
      "speech",
      "avatar",
      "memory",
      "done",
    ]);
  });
});

describe("the key step", () => {
  it("shows both PowerShell lines for the documented variable", () => {
    const lines = keyPowerShellLines();
    expect(lines).toHaveLength(2);
    expect(lines[0]).toContain(`$env:${SUBSCRIPTION_KEY_ENV} =`);
    expect(lines[1]).toContain("[Environment]::SetEnvironmentVariable");
    expect(lines[1]).toContain('"User"');
    for (const line of lines) {
      // Never a value, only the placeholder.
      expect(line).toContain("<your key>");
      expect(line).not.toContain("sk-");
    }
    expect(SUBSCRIPTION_KEY_ENV).toBe("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY");
  });

  it("says what a missing key costs", () => {
    expect(keyStepLine("present")).toContain("detected");
    expect(keyStepLine("missing")).toContain("cannot reach the model");
    expect(keyStepLine("unknown")).toContain(SUBSCRIPTION_KEY_ENV);
  });
});

describe("the microphone step", () => {
  it("names the default input once the engine answers", () => {
    expect(microphoneLine(DEVICES)).toContain("2 input and 1 output devices");
    expect(microphoneLine(DEVICES)).toContain("Microphone (USB)");
  });

  it("says so when the engine reports nothing", () => {
    const empty = microphoneLine({ ...DEVICES, available: false, detail: "portaudio failed" });
    expect(empty).toContain("portaudio failed");
  });

  it("reports a refused preview without blaming the microphone", () => {
    const line = previewLine({ ok: false, detail: "speech synthesis is not ready" });
    expect(line).toContain("speech synthesis is not ready");
    expect(line).toContain("next step");
  });
});

describe("the camera step", () => {
  it("shows the refusal with its reason", () => {
    const line = cameraLine({
      ok: true,
      capture: {
        available: false,
        detail: "the webcam is switched off in Settings",
        image: null,
        width: 0,
        height: 0,
        capturedAt: null,
      },
    });
    expect(line).toContain("the webcam is switched off in Settings");
    expect(line).toContain("Permissions");
  });

  it("validates a capture and rejects anything else", () => {
    expect(parseCapture({ available: false, detail: "no device" })).toEqual({
      available: false,
      detail: "no device",
      image: null,
      width: 0,
      height: 0,
      capturedAt: null,
    });
    expect(parseCapture({ detail: "no available flag" })).toBeNull();
    expect(parseCapture(null)).toBeNull();
  });

  it("says what the checkbox will write either way", () => {
    expect(cameraPermissionHint(true)).toContain("on in Permissions");
    expect(cameraPermissionHint(false)).toContain("leave it off");
  });
});

describe("the speech step", () => {
  it("is ready only when both speech families are on disk", () => {
    expect(speechReady(READY_STATUS)).toBe(true);
    expect(
      speechReady({ ...READY_STATUS, families: { ...READY_STATUS.families, kokoro: "running" } }),
    ).toBe(false);
    expect(speechReady(null)).toBe(false);
  });
});

describe("the finish step", () => {
  it("summarises every decision, including the ones that stay off", () => {
    const base = defaultSettings();
    const lines = summaryLines(
      choicesFor(base, { speechReady: true, voiceEnabled: true, avatarEnabled: true }),
    );
    const joined = lines.join("\n");
    expect(joined).toContain("voice will be on");
    expect(joined).toContain("Avatar: she will appear");
    expect(joined).toContain("Memory: on");
    expect(joined).toContain("Camera: off");
    expect(lines).toHaveLength(5);
  });
});

// ---------------------------------------------------------------------------------------------
// Opening the document
// ---------------------------------------------------------------------------------------------

describe("openWizardDocument", () => {
  it("starts from the defaults on a profile with no document, without creating it", async () => {
    const { deps, calls } = fakeDeps();
    const opened: WizardDocument = await openWizardDocument(deps);
    expect(opened.firstRun).toBe(true);
    expect(opened.writable).toBe(true);
    expect(opened.path).toBe(DOCUMENT_PATH);
    expect(opened.settings).toEqual(defaultSettings());
    expect(calls.persisted).toHaveLength(0);
  });

  it("reads an existing document instead of replacing it", async () => {
    const existing = defaultSettings();
    existing.avatar.enabled = true;
    existing.memory.enabled = false;
    const { deps } = fakeDeps({}, presentSnapshot(existing));
    const opened = await openWizardDocument(deps);
    expect(opened.firstRun).toBe(false);
    expect(opened.settings.avatar.enabled).toBe(true);
    expect(opened.settings.memory.enabled).toBe(false);
  });

  it("refuses to write over a document it cannot read", async () => {
    const { deps } = fakeDeps({}, { path: DOCUMENT_PATH, exists: true, contents: "{ broken" });
    const opened = await openWizardDocument(deps);
    expect(opened.writable).toBe(false);
    expect(opened.firstRun).toBe(false);
  });
});

// ---------------------------------------------------------------------------------------------
// The page
// ---------------------------------------------------------------------------------------------

describe("the setup window", () => {
  it("opens on the welcome step and reads the key only when its step is reached", async () => {
    const root = mount();
    const { deps, calls } = fakeDeps();
    await renderWizard(root, deps);
    expect(currentStep(root)).toContain("Welcome");
    expect(calls.keyChecks).toBe(0);

    await click(root, "wizard-next");
    expect(currentStep(root)).toContain("Subscription key");
    expect(calls.keyChecks).toBe(1);
    expect(root.querySelector(".wizard__code")?.textContent).toContain(
      "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY",
    );

    // Re-check asks Rust again, and never sends a value.
    await click(root, "wizard-key-recheck");
    expect(calls.keyChecks).toBe(2);
    expect(text(root, "wizard-key-state")).toContain("detected");
    // The answer is green: the same tone the header pill uses for a detected key.
    expect(root.querySelector("#wizard-key-state")?.className).toContain("status--good");
  });

  it("checks the microphone and plays exactly one sample", async () => {
    const root = mount();
    const { deps, calls } = fakeDeps();
    await renderWizard(root, deps);
    await advanceTo(root, 2);

    expect(calls.devices).toBe(1);
    expect(text(root, "wizard-mic-devices")).toContain("Microphone (USB)");
    expect(calls.previews).toHaveLength(0);

    await click(root, "wizard-mic-play");
    expect(calls.previews).toEqual(["af_heart"]);
    expect(text(root, "wizard-mic-sample")).toContain("The sample played");
  });

  it("asks the camera once and shows the refusal with its reason", async () => {
    const root = mount();
    const { deps, calls } = fakeDeps();
    await renderWizard(root, deps);
    await advanceTo(root, 3);

    expect(calls.captures).toBe(1);
    expect(text(root, "wizard-camera-state")).toContain("switched off");
    // Off by default on a fresh document, and the checkbox says what it will write.
    expect(checkbox(root, "wizard-camera-allow").checked).toBe(false);
    expect(text(root, "wizard-camera-allow-hint")).toContain("leave it off");
  });

  it("starts the one acquisition job from the speech step", async () => {
    const root = mount();
    const { deps, calls } = fakeDeps();
    await renderWizard(root, deps);
    await advanceTo(root, 4);

    expect(calls.prefetchReads).toBe(1);
    // Nothing is downloaded on arrival.
    expect(calls.prefetchStarts).toHaveLength(0);
    // The voice switch is not offered while the files are missing.
    expect(root.querySelector("#wizard-voice-enabled")).toBeNull();

    await click(root, "wizard-speech-prepare");
    expect(calls.prefetchStarts).toEqual([["whisper", "kokoro"]]);
  });

  it("offers voice only once the files are ready, and then enables it on a first run", async () => {
    const root = mount();
    let status = IDLE_STATUS as typeof READY_STATUS | typeof IDLE_STATUS;
    const { deps } = fakeDeps({
      prefetchStatus: async () => status,
      startPrefetch: async () => {
        status = READY_STATUS;
        return { ok: true, status: READY_STATUS };
      },
    });
    await renderWizard(root, deps);
    await advanceTo(root, 4);
    await flush();

    await click(root, "wizard-speech-prepare");
    expect(checkbox(root, "wizard-voice-enabled").checked).toBe(true);
    expect(root.querySelector("#wizard-speech-families")?.textContent).toContain("ready");
  });

  it("paints each summary line with the tone its answer carries", async () => {
    const root = mount();
    const { deps } = fakeDeps();
    await renderWizard(root, deps);
    await advanceTo(root, 7);

    const items = Array.from(root.querySelectorAll<HTMLElement>(".wizard__summary li"));
    expect(items).toHaveLength(5);
    // The key check answered "present", so that line is green...
    expect(items[0]?.className).toContain("status--good");
    // ...the speech files were never downloaded, so that one is a warning...
    expect(items[1]?.className).toContain("status--warning");
    // ...and "Memory: on." is plain information.
    expect(items[3]?.className).toContain("status--neutral");
    // The label carries the weight and the sentence itself is unchanged.
    expect(items[3]?.textContent).toBe("Memory: on.");
    expect(items[3]?.querySelector("strong")?.textContent).toBe("Memory:");
  });

  it("writes one document at finish, and closes the window", async () => {
    const root = mount();
    const { deps, calls } = fakeDeps();
    await renderWizard(root, deps);
    await advanceTo(root, 7);

    expect(currentStep(root)).toContain("Finish");
    await click(root, "wizard-next");

    expect(calls.persisted).toHaveLength(1);
    const written = calls.persisted[0];
    expect(written?.path).toBe(DOCUMENT_PATH);
    // A skipped speech step leaves voice off; memory keeps its default (on); the avatar stays off.
    expect(written?.settings.voice.enabled).toBe(false);
    expect(written?.settings.memory.enabled).toBe(true);
    expect(written?.settings.avatar.enabled).toBe(false);
    expect(written?.settings.permissions.webcam).toBe(false);
    expect(calls.finished).toBe(1);
    expect(calls.overlays).toBe(0);
  });

  it("opens the overlay only when the avatar was ticked, and only after the write", async () => {
    const root = mount();
    const order: string[] = [];
    const { deps } = fakeDeps({
      persist: async () => {
        order.push("persist");
      },
      showOverlay: async () => {
        order.push("overlay");
      },
      finish: async () => {
        order.push("finish");
      },
    });
    await renderWizard(root, deps);
    await advanceTo(root, 5);

    button(root, "wizard-avatar-enabled").click();
    await flush();
    expect(text(root, "wizard-avatar-line")).toContain("bottom right");

    await advanceTo(root, 2);
    await click(root, "wizard-next");

    // The write lands first: `avatar.enabled` is on disk when the overlay opens.
    expect(order).toEqual(["persist", "overlay", "finish"]);
  });

  it("lets every step be passed without acting, and writes the defaults", async () => {
    const root = mount();
    const { deps, calls } = fakeDeps();
    await renderWizard(root, deps);

    // Skip is offered on the steps that perform a call, and never on the informational ones.
    await advanceTo(root, 1);
    expect(button(root, "wizard-skip").hidden).toBe(false);
    for (let step = 1; step < 7; step += 1) {
      await click(root, "wizard-skip");
    }
    expect(currentStep(root)).toContain("Finish");

    await click(root, "wizard-next");
    // Visiting a step runs its check (that is the step); skipping means no *action* was taken.
    expect(calls.previews).toHaveLength(0);
    expect(calls.prefetchStarts).toHaveLength(0);
    expect(calls.persisted[0]?.settings).toEqual(defaultSettings());
  });

  it("disables finishing when an existing document cannot be read", async () => {
    const root = mount();
    const { deps, calls } = fakeDeps(
      {},
      { path: DOCUMENT_PATH, exists: true, contents: "not json" },
    );
    await renderWizard(root, deps);
    await advanceTo(root, 7);

    expect(button(root, "wizard-next").disabled).toBe(true);
    expect(root.querySelector(".banner--warning")?.textContent).toContain("will not overwrite");
    expect(calls.persisted).toHaveLength(0);
  });

  it("keeps the window open when the write fails and never claims success", async () => {
    const root = mount();
    const { deps, calls } = fakeDeps({
      persist: async () => {
        throw new Error("disk is full");
      },
    });
    await renderWizard(root, deps);
    await advanceTo(root, 7);
    await click(root, "wizard-next");

    expect(calls.finished).toBe(0);
    expect(text(root, "wizard-status")).toContain("disk is full");
    expect(button(root, "wizard-next").disabled).toBe(false);
  });

  it("re-reads the document at finish, so a Settings write is merged rather than replaced", async () => {
    const root = mount();
    let snapshot = absentSnapshot();
    const { deps, calls } = fakeDeps({
      snapshot: async () => snapshot,
    });
    await renderWizard(root, deps);

    // Someone opened Settings while setup was on screen: the document now exists, with a custom
    // model slot and voice already on.
    const written = defaultSettings();
    written.models.chat = "mimo-v2.6-flash-custom";
    written.voice.enabled = true;
    snapshot = presentSnapshot(written);

    await advanceTo(root, 7);
    await click(root, "wizard-next");

    const persisted = calls.persisted[0]?.settings;
    expect(persisted?.models.chat).toBe("mimo-v2.6-flash-custom");
    // The wizard's own answers still win for the fields it owns.
    expect(persisted?.memory.enabled).toBe(true);
  });
});
