import { describe, expect, it } from "vitest";

import {
  AVATAR_CONFIG_DEFAULTS,
  AVATAR_ROAM_INTERVAL_MAX_SEC,
  AVATAR_ROAM_INTERVAL_MIN_SEC,
  AVATAR_SCALE_MAX,
  AVATAR_SCALE_MIN,
  normaliseAvatarConfig,
} from "./avatar-config";

describe("normaliseAvatarConfig", () => {
  it("keeps a well-formed snapshot unchanged", () => {
    expect(normaliseAvatarConfig({ scale: 1.6, roam: true, roamIntervalSec: 20 })).toEqual({
      scale: 1.6,
      roam: true,
      roamIntervalSec: 20,
    });
  });

  it("falls back to the documented defaults for a missing or mistyped snapshot", () => {
    for (const value of [undefined, null, "nope", 42, [], {}]) {
      expect(normaliseAvatarConfig(value)).toEqual(AVATAR_CONFIG_DEFAULTS);
    }
  });

  it("clamps like the settings parser instead of trusting the caller", () => {
    expect(normaliseAvatarConfig({ scale: 99 }).scale).toBe(AVATAR_SCALE_MAX);
    expect(normaliseAvatarConfig({ scale: 0 }).scale).toBe(AVATAR_SCALE_MIN);
    expect(normaliseAvatarConfig({ scale: -4 }).scale).toBe(AVATAR_SCALE_MIN);
    expect(normaliseAvatarConfig({ roamIntervalSec: 1 }).roamIntervalSec).toBe(
      AVATAR_ROAM_INTERVAL_MIN_SEC,
    );
    expect(normaliseAvatarConfig({ roamIntervalSec: 1_000_000 }).roamIntervalSec).toBe(
      AVATAR_ROAM_INTERVAL_MAX_SEC,
    );
  });

  it("rejects non-finite numbers and non-boolean flags", () => {
    const config = normaliseAvatarConfig({
      scale: Number.NaN,
      roam: "yes",
      roamIntervalSec: Number.POSITIVE_INFINITY,
    });

    expect(config).toEqual(AVATAR_CONFIG_DEFAULTS);
  });

  it("pins the clamps the Rust projection mirrors", () => {
    // `src-tauri/src/settings.rs` clamps with the same numbers; a drift here would let the
    // settings page and the overlay disagree about the same document.
    expect(AVATAR_SCALE_MIN).toBe(0.1);
    expect(AVATAR_SCALE_MAX).toBe(10);
    expect(AVATAR_ROAM_INTERVAL_MIN_SEC).toBe(5);
    expect(AVATAR_ROAM_INTERVAL_MAX_SEC).toBe(86_400);
  });
});
