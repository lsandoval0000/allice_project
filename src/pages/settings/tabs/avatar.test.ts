/**
 * Avatar tab logic, without a DOM: the two picker decisions and the section patch.
 *
 * These are the parts where a bug is silent — a picker that drops the saved monitor (the avatar
 * then sits on the wrong display), a picker that offers an unaddressable one, or a patch that
 * forgets the fields it was not asked to change. Everything here is a pure function with no I/O,
 * so it runs in the default `node` environment; the Tauri-facing half is proved in
 * `settings.ui.test.ts`.
 */

import { describe, expect, it } from "vitest";

import { defaultSettings } from "../../../shared/settings";
import type { SettingsSession } from "../session";
import { avatarPatch, type MonitorChoice, monitorNotice, monitorOptions } from "./avatar";

const PRIMARY: MonitorChoice = { name: "\\\\.\\DISPLAY1", width: 1920, height: 1080 };
const SECOND: MonitorChoice = { name: "\\\\.\\DISPLAY2", width: 2560, height: 1440 };
/** A monitor the API reports without a device name: it can never be stored or matched. */
const NAMELESS: MonitorChoice = { name: null, width: 1280, height: 720 };

describe("monitorOptions", () => {
  it("offers the primary first, then each named monitor with its resolution", () => {
    const options = monitorOptions([PRIMARY, SECOND], null);

    expect(options).toEqual([
      { value: "", label: "Primary monitor" },
      { value: "\\\\.\\DISPLAY1", label: "\\\\.\\DISPLAY1 — 1920 × 1080" },
      { value: "\\\\.\\DISPLAY2", label: "\\\\.\\DISPLAY2 — 2560 × 1440" },
    ]);
  });

  it("never offers a monitor without a device name", () => {
    const options = monitorOptions([NAMELESS, PRIMARY], null);

    expect(options.map((option) => option.value)).toEqual(["", "\\\\.\\DISPLAY1"]);
    expect(options).toHaveLength(2);
  });

  it("keeps a saved monitor visible exactly once when it is not attached", () => {
    const options = monitorOptions([PRIMARY], "\\\\.\\DISPLAY2");

    const stale = options.filter((option) => option.value === "\\\\.\\DISPLAY2");
    expect(stale).toHaveLength(1);
    expect(stale[0]?.label).toBe("\\\\.\\DISPLAY2 (not connected)");
  });

  it("does not duplicate a saved monitor that is attached", () => {
    const options = monitorOptions([PRIMARY, SECOND], SECOND.name);

    expect(options.filter((option) => option.value === SECOND.name)).toHaveLength(1);
    expect(options.some((option) => option.label.includes("not connected"))).toBe(false);
  });

  it("treats a blank saved value as the primary, not as a stale monitor", () => {
    const options = monitorOptions([PRIMARY], "");

    expect(options).toHaveLength(2);
    expect(options.some((option) => option.value === "")).toBe(true);
  });
});

describe("monitorNotice", () => {
  it("says nothing when the primary is the choice or the saved monitor is attached", () => {
    expect(monitorNotice([PRIMARY, SECOND], null)).toBeNull();
    expect(monitorNotice([PRIMARY, SECOND], SECOND.name)).toBeNull();
    expect(monitorNotice([PRIMARY], "")).toBeNull();
  });

  it("names the missing monitor and the primary fallback", () => {
    const notice = monitorNotice([PRIMARY], "\\\\.\\DISPLAY9");

    expect(notice).toContain("\\\\.\\DISPLAY9");
    expect(notice).toContain("is not connected");
    expect(notice).toContain("primary monitor");
  });

  it("reports the fallback even when no monitor is attached at all", () => {
    expect(monitorNotice([], "\\\\.\\DISPLAY1")).toContain("primary monitor");
  });
});

describe("avatarPatch", () => {
  /** Only `settings` is read; the rest of the session is not this function's business. */
  function sessionWith(avatar: Partial<ReturnType<typeof defaultSettings>["avatar"]>) {
    const settings = defaultSettings();
    settings.avatar = { ...settings.avatar, ...avatar };
    return { settings } as unknown as SettingsSession;
  }

  it("merges one field and keeps the rest of the section", () => {
    const session = sessionWith({ scale: 0.7, opacity: 0.4, monitor: SECOND.name });

    expect(avatarPatch(session, { opacity: 0.9 })).toEqual({
      enabled: false,
      modelFile: null,
      scale: 0.7,
      opacity: 0.9,
      monitor: "\\\\.\\DISPLAY2",
    });
  });

  it("can clear a field back to its documented null", () => {
    const session = sessionWith({
      monitor: SECOND.name,
      modelFile: "/models/allice/allice.model3.json",
    });

    expect(avatarPatch(session, { monitor: null }).monitor).toBeNull();
    expect(avatarPatch(session, { modelFile: null }).modelFile).toBeNull();
  });

  it("returns a new object, so a failed write cannot mutate the snapshot", () => {
    const session = sessionWith({});
    const patched = avatarPatch(session, { scale: 2 });

    expect(patched).not.toBe(session.settings.avatar);
    expect(session.settings.avatar.scale).toBe(1);
  });
});
