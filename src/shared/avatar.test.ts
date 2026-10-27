import { describe, expect, it } from "vitest";

import { AVATAR_CONFIG_EVENT, MODEL_LIBRARY, OVERLAY_WINDOW_LABEL } from "./avatar";

/**
 * These three values are seams, not preferences: the Rust shell mirrors the first two
 * (`OVERLAY_LABEL`, `AVATAR_CONFIG_EVENT` in `src-tauri/src/windows.rs`) and `capabilities/
 * overlay.json` names the window, while the model library is the only URL the renderer will
 * accept. A change here that is not mirrored is a silent no-op at runtime, which is exactly what
 * a unit test can catch.
 */
describe("the avatar's cross-surface contract", () => {
  it("names the overlay window the way the shell and the capability file do", () => {
    expect(OVERLAY_WINDOW_LABEL).toBe("overlay");
  });

  it("keeps the config event on the allice:// scheme with a listener-safe name", () => {
    expect(AVATAR_CONFIG_EVENT).toBe("allice://avatar-config");
    // Tauri only delivers names built from alphanumerics, `-`, `/`, `:`, `_`.
    expect(AVATAR_CONFIG_EVENT).toMatch(/^[A-Za-z0-9\-/:]+$/);
  });

  it("keeps the model library closed: one bundled pack, served from /models/", () => {
    expect(MODEL_LIBRARY).toHaveLength(1);
    expect(MODEL_LIBRARY[0]).toEqual({
      id: "allice",
      label: "Allice",
      path: "/models/allice/allice.model3.json",
    });

    const paths = new Set<string>();
    for (const entry of MODEL_LIBRARY) {
      // A relative or absolute-filesystem path would bypass the closed list; a duplicate would
      // mean two ids for one pack.
      expect(entry.path.startsWith("/models/")).toBe(true);
      expect(entry.path.endsWith(".model3.json")).toBe(true);
      expect(paths.has(entry.path)).toBe(false);
      paths.add(entry.path);
    }
  });
});
