// @vitest-environment happy-dom
/**
 * The status-tone vocabulary the settings page (and the setup window) paints its status lines with.
 *
 * The classifier is a pure function over the English sentence the tab is about to draw, so the
 * contract is pinned by the strings the app actually produces instead of by looking at the window.
 * Every sample below is copy that some tab or wizard step renders today.
 */

import { describe, expect, it } from "vitest";

import { paintStatus, statusClass, statusTone, toneClass } from "./dom";

describe("statusTone", () => {
  it("paints a working state green", () => {
    const good = [
      "OK",
      "Ready",
      "Configured",
      "3 skills installed.",
      "subscription key detected",
      "Voice is ready — listening on Microphone (USB).",
      "Kokoro is ready (54 voices); the next reply uses af_heart.",
      "The model files are ready; voice needs no further download.",
      "1 fact in 1 session. The embedding model is loaded.",
      "The camera works: one 640 x 480 still came back and was discarded.",
      "1 input and 1 output devices found. Allice will listen on Microphone (USB).",
      "Synced catalog · 52 models · last sync 2026-10-30 12:00 UTC",
      "Allice starts when you sign in.",
      "HTTP 200 · 52 models",
    ];
    for (const text of good) {
      expect(`${text} -> ${statusTone(text)}`).toBe(`${text} -> good`);
    }
  });

  it("paints a failure red", () => {
    const bad = [
      "failed",
      "The download did not finish: the network is unreachable. Fix the problem and try again.",
      "Memory is not available right now (the database is locked). Chat still works; nothing new is being remembered.",
      "Voice could not start (portaudio error). Fix the problem and the engine retries without a restart.",
      "The skills library is unavailable right now (no database). Nothing on this page can change trust until it is back.",
      "Could not read the monitor list (no window plugin), so only the primary monitor is offered.",
      "Blocked by its dry run: the command was not on the allow list",
      // An error word beats the "yet" that would otherwise read as "wait for it".
      "The diagnostics could not be read: the sidecar is not running yet",
    ];
    for (const text of bad) {
      expect(`${text} -> ${statusTone(text)}`).toBe(`${text} -> error`);
    }
  });

  it("paints a state that needs attention yellow", () => {
    const warnings = [
      "The speech models are not installed yet. “Prepare speech” downloads them once.",
      "Speech weights: not installed · Voices: not installed · GPU runtime: not installed",
      "subscription key missing — set ALLICE_OPEN_CODE_SUBSCRIPTION_KEY and restart Allice",
      "The saved monitor DELL U2720Q is not connected, so Allice is using the primary monitor.",
      "Voice is starting: loading the speech-detection model in the background.",
      "Preparing the model files…",
      "Bundled default · 52 models · never synced",
      "Unknown until the sidecar answers.",
      "Transcripts are missing",
      "Windows reports no microphones. Plug one in (or enable it in Sound settings) and check again.",
      "No skills yet. A skill is a folder with a SKILL.md file inside the skills folder.",
      "No subscription key is configured, so nothing new is being extracted.",
      "Speech synthesis unknown — the audio engine is not answering yet.",
      "GPU acceleration is installed. Quit and reopen Allice to use GPU speech",
    ];
    for (const text of warnings) {
      expect(`${text} -> ${statusTone(text)}`).toBe(`${text} -> warning`);
    }
  });

  it("waits instead of alarming when the sentence says it is still starting", () => {
    // The one sentence that names both a failure word and the reason to wait: the engine being
    // unavailable while it boots is a state to wait for, not a red line on first open.
    expect(
      statusTone(
        "Audio engine unavailable — it may still be starting. Devices can be picked again once it answers.",
      ),
    ).toBe("warning");
  });

  it("leaves plain information neutral", () => {
    const neutral = [
      "Voice is off. Turn it on to talk to Allice.",
      "The avatar is anchored to the primary monitor. Choosing another one moves her within a couple of seconds.",
      "Memory: on.",
      "Avatar: off; the tray can show her whenever you like.",
      "Not checked",
      "No facts to show.",
      "—",
      "",
    ];
    for (const text of neutral) {
      expect(`${text} -> ${statusTone(text)}`).toBe(`${text} -> neutral`);
    }
  });

  it("does not turn a zero count into a failure", () => {
    expect(statusTone("Last run 27 Oct 2026, 18:04 · 3 succeeded, 0 failed.")).toBe("good");
    expect(statusTone("No warnings or errors in this session.")).toBe("neutral");
  });
});

describe("statusClass", () => {
  it("carries the base class, the status block and the tone", () => {
    expect(statusClass("Ready")).toBe("hint status status--good");
    expect(statusClass("failed")).toBe("hint status status--error");
    expect(statusClass("Configured", "hint wizard__status")).toBe(
      "hint wizard__status status status--good",
    );
  });

  it("names a tone directly when the caller already knows it", () => {
    expect(toneClass("warning")).toBe("hint status status--warning");
    expect(toneClass("neutral", "key-status")).toBe("key-status status status--neutral");
  });
});

describe("paintStatus", () => {
  it("sets the text and the tone together", () => {
    const node = document.createElement("p");
    paintStatus(node, "The speech models are not installed yet.");
    expect(node.textContent).toBe("The speech models are not installed yet.");
    expect(node.className).toBe("hint status status--warning");
  });

  it("re-classifies the text already in the node", () => {
    const node = document.createElement("p");
    node.textContent = "failed";
    paintStatus(node);
    expect(node.className).toBe("hint status status--error");
  });
});
