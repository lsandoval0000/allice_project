import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

import {
  anchorInWorkArea,
  logicalSizeFor,
  type MonitorSummary,
  OVERLAY_PHYSICAL_SIZE,
  resolveMonitor,
} from "./monitor-placement";

/** The reference machine's layout: DISPLAY2 sits to the right of the primary, at 150 %. */
const DISPLAY1: MonitorSummary = {
  name: "\\\\.\\DISPLAY1",
  workArea: { x: 0, y: 0, width: 1920, height: 1040 },
  scaleFactor: 1,
};
const DISPLAY2: MonitorSummary = {
  name: "\\\\.\\DISPLAY2",
  workArea: { x: 1920, y: 0, width: 1920, height: 1040 },
  scaleFactor: 1.5,
};
const MONITORS: readonly MonitorSummary[] = [DISPLAY1, DISPLAY2];

describe("logicalSizeFor", () => {
  it("(a) keeps the physical footprint unchanged at 100 %", () => {
    expect(logicalSizeFor({ width: 360, height: 520 }, 1)).toEqual({ width: 360, height: 520 });
  });

  it("(b) divides by the scale factor so 150 % still lands on 360 × 520 physical", () => {
    const logical = logicalSizeFor({ width: 360, height: 520 }, 1.5);

    expect(logical.width).toBeCloseTo(240, 3);
    expect(logical.height).toBeCloseTo(346.666_666_7, 3);
    // The point of the division: 240 × 1.5 and 346.6… × 1.5 are the physical pixels she keeps.
    expect(logical.width * 1.5).toBeCloseTo(360, 6);
    expect(logical.height * 1.5).toBeCloseTo(520, 6);
  });

  it("(c) treats a zero, negative or non-finite factor as no factor at all", () => {
    const baseline = logicalSizeFor({ width: 360, height: 520 }, 1);

    for (const scaleFactor of [0, Number.NaN, -1, Number.POSITIVE_INFINITY]) {
      expect(logicalSizeFor({ width: 360, height: 520 }, scaleFactor)).toEqual(baseline);
    }
  });
});

describe("anchorInWorkArea", () => {
  it("(d) puts the bottom-right corner flush on the work area's bottom-right corner", () => {
    const anchor = anchorInWorkArea(
      { x: 1920, y: 0, width: 1920, height: 1040 },
      OVERLAY_PHYSICAL_SIZE,
    );

    // 1920 + 1920 − 360 = 3480, and 0 + 1040 − 520 = 520: her window ends exactly where the work
    // area ends, i.e. on the taskbar's top edge, never over it.
    expect(anchor).toEqual({ x: 3480, y: 520 });
  });

  it("(e) accounts for a top taskbar, which moves the work area's origin down by 40 px", () => {
    const anchor = anchorInWorkArea(
      { x: 0, y: 40, width: 1920, height: 1040 },
      OVERLAY_PHYSICAL_SIZE,
    );

    expect(anchor.y).toBe(560);
    expect(anchor.x).toBe(1560);
  });

  it("(f) clamps an oversized window to the work area instead of going negative", () => {
    const anchor = anchorInWorkArea(
      { x: 1920, y: 0, width: 300, height: 400 },
      OVERLAY_PHYSICAL_SIZE,
    );

    // The window is larger than the work area in both axes; the top-left corner is the floor.
    expect(anchor).toEqual({ x: 1920, y: 0 });
  });
});

describe("resolveMonitor", () => {
  it("(g) returns the exact match for a stored name", () => {
    const resolved = resolveMonitor(MONITORS, DISPLAY2.name, DISPLAY1);

    expect(resolved.monitor).toBe(DISPLAY2);
    expect(resolved.fellBack).toBe(false);
  });

  it("(h) treats null as an explicit request for the primary monitor", () => {
    const resolved = resolveMonitor(MONITORS, null, DISPLAY1);

    expect(resolved.monitor).toBe(DISPLAY1);
    expect(resolved.fellBack).toBe(false);
    // A blank name means the same thing: the tab writes null, but a hand-edited file may write "".
    expect(resolveMonitor(MONITORS, "", DISPLAY1)).toEqual(resolved);
    expect(resolveMonitor(MONITORS, "   ", DISPLAY1)).toEqual(resolved);
  });

  it("(i) falls back to the primary, and says so, for a monitor that is not attached", () => {
    const resolved = resolveMonitor(MONITORS, "\\\\.\\DISPLAY9", DISPLAY1);

    expect(resolved.monitor).toBe(DISPLAY1);
    expect(resolved.fellBack).toBe(true);
  });

  it("(j) never matches a monitor that has no name", () => {
    const unnamed: MonitorSummary = {
      name: null,
      workArea: { x: 0, y: 0, width: 1280, height: 1024 },
      scaleFactor: 1,
    };

    // `unnamed` is first and is the primary, so a match that did not happen would show up as a
    // fallback to it: the stored name still has to win on its own.
    const resolved = resolveMonitor([unnamed, DISPLAY1], DISPLAY1.name, unnamed);

    expect(resolved.monitor).toBe(DISPLAY1);
    expect(resolved.fellBack).toBe(false);
  });

  it("(k) returns nothing to anchor to when no monitor is attached", () => {
    expect(resolveMonitor([], "\\\\.\\DISPLAY1", null)).toEqual({ monitor: null, fellBack: true });
  });
});

describe("the placement contract's shape", () => {
  it("(l) is a pure, import-free module: a result depends only on its arguments", () => {
    const source = readFileSync(new URL("./monitor-placement.ts", import.meta.url), "utf8");

    // Zero imports is the whole point: no `@tauri-apps/api`, no engine, and above all not the
    // model-on-stage maths, so this file runs in the node test environment as it is.
    expect(source).not.toMatch(/^\s*import\b/m);
    expect(source).not.toMatch(/require\s*\(/);
    // No module-level mutable state either, so nothing can carry over between two calls.
    expect(source).not.toMatch(/^let\s/m);
    expect(
      [...source.matchAll(/^export (?:interface|const|function) (\w+)/gm)].map((match) => match[1]),
    ).toEqual([
      "WorkArea",
      "MonitorSummary",
      "PhysicalSize",
      "OVERLAY_PHYSICAL_SIZE",
      "logicalSizeFor",
      "anchorInWorkArea",
      "resolveMonitor",
    ]);

    const first = anchorInWorkArea(DISPLAY2.workArea, OVERLAY_PHYSICAL_SIZE);
    expect(anchorInWorkArea(DISPLAY2.workArea, OVERLAY_PHYSICAL_SIZE)).toEqual(first);
    expect(resolveMonitor(MONITORS, DISPLAY2.name, DISPLAY1)).toEqual(
      resolveMonitor(MONITORS, DISPLAY2.name, DISPLAY1),
    );
  });
});
