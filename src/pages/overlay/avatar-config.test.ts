import { describe, expect, it } from "vitest";

import {
  AVATAR_CONFIG_DEFAULTS,
  AVATAR_MONITOR_MAX_LENGTH,
  AVATAR_OPACITY_MAX,
  AVATAR_OPACITY_MIN,
  AVATAR_SCALE_MAX,
  AVATAR_SCALE_MIN,
  normaliseAvatarConfig,
} from "./avatar-config";

const MODEL = "/models/allice/allice.model3.json";

describe("normaliseAvatarConfig", () => {
  it("keeps a well-formed snapshot unchanged", () => {
    expect(
      normaliseAvatarConfig({
        scale: 1.6,
        opacity: 0.5,
        monitor: "\\\\.\\DISPLAY2",
        modelFile: MODEL,
      }),
    ).toEqual({
      scale: 1.6,
      opacity: 0.5,
      monitor: "\\\\.\\DISPLAY2",
      modelFile: MODEL,
    });
  });

  it("falls back to the documented defaults for a missing or mistyped snapshot", () => {
    for (const value of [undefined, null, "nope", 42, [], {}]) {
      expect(normaliseAvatarConfig(value)).toEqual(AVATAR_CONFIG_DEFAULTS);
    }
  });

  it("clamps scale and opacity like the settings parser instead of trusting the caller", () => {
    expect(normaliseAvatarConfig({ scale: 99 }).scale).toBe(AVATAR_SCALE_MAX);
    expect(normaliseAvatarConfig({ scale: 0 }).scale).toBe(AVATAR_SCALE_MIN);
    expect(normaliseAvatarConfig({ scale: -4 }).scale).toBe(AVATAR_SCALE_MIN);
    expect(normaliseAvatarConfig({ opacity: 9 }).opacity).toBe(AVATAR_OPACITY_MAX);
    expect(normaliseAvatarConfig({ opacity: -1 }).opacity).toBe(AVATAR_OPACITY_MIN);
  });

  it("rejects non-finite numbers and mistyped text values", () => {
    const config = normaliseAvatarConfig({
      scale: Number.NaN,
      opacity: Number.POSITIVE_INFINITY,
      monitor: 42,
      modelFile: { path: MODEL },
    });

    expect(config).toEqual(AVATAR_CONFIG_DEFAULTS);
  });

  it("trims the two textual values and treats a blank one as unset", () => {
    expect(normaliseAvatarConfig({ monitor: "  \\\\.\\DISPLAY1  " }).monitor).toBe(
      "\\\\.\\DISPLAY1",
    );
    expect(normaliseAvatarConfig({ modelFile: `  ${MODEL}  ` }).modelFile).toBe(MODEL);
    expect(normaliseAvatarConfig({ monitor: "   " }).monitor).toBeNull();
    expect(normaliseAvatarConfig({ modelFile: "" }).modelFile).toBeNull();
    expect(normaliseAvatarConfig({ monitor: "M".repeat(400) }).monitor).toHaveLength(
      AVATAR_MONITOR_MAX_LENGTH,
    );
  });

  it("pins the clamps the Rust projection mirrors", () => {
    // `src-tauri/src/settings.rs` clamps with the same numbers; a drift here would let the
    // settings page and the overlay disagree about the same document.
    expect(AVATAR_SCALE_MIN).toBe(0.1);
    expect(AVATAR_SCALE_MAX).toBe(10);
    expect(AVATAR_OPACITY_MIN).toBe(0);
    expect(AVATAR_OPACITY_MAX).toBe(1);
    expect(AVATAR_MONITOR_MAX_LENGTH).toBe(260);
  });
});
