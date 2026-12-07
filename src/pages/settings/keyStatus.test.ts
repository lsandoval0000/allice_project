/**
 * Unit tests for the subscription-key presence copy.
 *
 * No DOM here: the wording is a pure function, and the loader must degrade to `"unknown"`
 * when the Tauri runtime is absent (the node test environment is exactly that case).
 */

import { describe, expect, it } from "vitest";

import {
  KEY_STATUS_ID,
  keyStatusTone,
  keyStatusView,
  readKeyStatus,
  SUBSCRIPTION_KEY_ENV,
} from "./keyStatus";

describe("key status copy", () => {
  it("confirms a detected key without ever showing a value", () => {
    expect(keyStatusView("present").text).toBe("subscription key detected");
  });

  it("names the environment variable when the key is missing", () => {
    const view = keyStatusView("missing");
    expect(view.text).toContain("subscription key missing");
    expect(view.text).toContain(SUBSCRIPTION_KEY_ENV);
    expect(SUBSCRIPTION_KEY_ENV).toBe("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY");
  });

  it("reports an unknown state instead of guessing", () => {
    expect(keyStatusView("unknown").text).toContain("unavailable");
    expect(keyStatusView("unknown").text).toContain(SUBSCRIPTION_KEY_ENV);
  });

  it("keeps the element id the runtime evidence reads", () => {
    expect(KEY_STATUS_ID).toBe("key-status");
  });

  it("paints each state with the shared status tone", () => {
    // Green when the key is there, amber while it is still to be configured, red when the check
    // itself could not run: the same three tones every other status line uses.
    expect(keyStatusTone("present")).toBe("good");
    expect(keyStatusTone("missing")).toBe("warning");
    expect(keyStatusTone("unknown")).toBe("error");
  });
});

describe("readKeyStatus", () => {
  it("degrades to unknown when the Tauri runtime is unreachable", async () => {
    await expect(readKeyStatus()).resolves.toBe("unknown");
  });
});
