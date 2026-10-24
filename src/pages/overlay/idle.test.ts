import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import { type Mood, PARAM_IDS } from "./emotion";
import {
  apportionSway,
  GESTURE_DURATION_MS,
  GESTURE_KEYS,
  GesturePlayer,
  gestureFor,
  IDLE_PARAM_IDS,
  IDLE_TRACKS,
  type IdleTerm,
  SWAY_BUDGET,
  sampleGesture,
  sampleIdle,
} from "./idle";

/** The plan's whitelist (`core/allice_core/llm/mood.py`), lowercased on the wire. */
const MOODS: readonly Mood[] = [
  "neutral",
  "happy",
  "sad",
  "angry",
  "surprised",
  "anxious",
  "excited",
];

/** Parameters another owner writes; an idle/gesture key that touched one would fight or be erased. */
const FOREIGN_IDS = ["ParamMouthOpenY", "ParamEyeLOpen", "ParamEyeROpen", "ParamBreath"];

/** The axes a body accent may use — deliberately narrower than {@link PARAM_IDS}. */
const SWAY_IDS = [
  "ParamAngleX",
  "ParamAngleY",
  "ParamAngleZ",
  "ParamBodyAngleX",
  "ParamBodyAngleZ",
] as const;

function termsFor(id: string): IdleTerm[] {
  return IDLE_TRACKS.filter((term) => term.id === id);
}

function gcd(a: number, b: number): number {
  return b === 0 ? a : gcd(b, a % b);
}

function lcm(a: number, b: number): number {
  return (a / gcd(a, b)) * b;
}

/** Largest |offset| the declared amplitudes allow for one axis. */
function amplitudeBound(id: string): number {
  return termsFor(id).reduce((sum, term) => sum + term.amplitude, 0);
}

function readSource(name: string): string {
  return readFileSync(new URL(`./${name}`, import.meta.url), "utf8");
}

describe("sampleIdle", () => {
  it("is a pure function of (nowMs, seed)", () => {
    const first = sampleIdle(1_234.5, 42);
    const second = sampleIdle(1_234.5, 42);

    expect(second).toEqual(first);
    expect(sampleIdle(1_234.5, 42)).toEqual(first);
    // Every declared axis is present, so a missing track would fail loudly rather than sway less.
    expect(Object.keys(first).sort()).toEqual([...IDLE_PARAM_IDS].sort());
  });

  it("moves: the sway is not a constant", () => {
    const samples = [0, 1_000, 2_000, 3_000, 4_000, 5_000].map((ms) => sampleIdle(ms, 7));

    for (const id of IDLE_PARAM_IDS) {
      const values = new Set(samples.map((sample) => sample[id]));
      expect(values.size).toBeGreaterThan(1);
    }
  });

  it("differs between two launches (seeds change the phase)", () => {
    for (const nowMs of [0, 1_000, 6_000, 60_000]) {
      const a = sampleIdle(nowMs, 1);
      const b = sampleIdle(nowMs, 2);
      expect(b).not.toEqual(a);
      // Not just one axis: every term is re-phased, so all four axes move differently.
      for (const id of IDLE_PARAM_IDS) {
        expect(b[id]).not.toBe(a[id]);
      }
    }
  });

  it("keeps every sample inside the declared amplitude bounds", () => {
    // 16 217 instants × 5 seeds × 4 axes = 324 340 checks. An `expect` per check is what made this
    // test the slowest thing in the suite (it went red on the 5 s default timeout under the
    // parallel run), so the loop collects violations and asserts once: the same coverage at a
    // fraction of the cost. The cap keeps a real regression's failure message readable.
    const violations: string[] = [];
    for (const seed of [0, 1, 7, 12_345, 4_294_967_295]) {
      for (let nowMs = 0; nowMs <= 600_000; nowMs += 37) {
        const sample = sampleIdle(nowMs, seed);
        for (const id of IDLE_PARAM_IDS) {
          const value = sample[id] ?? 0;
          // +1e-3 absorbs the 4 dp rounding; anything bigger would mean a term changed.
          if (!Number.isFinite(value) || Math.abs(value) > amplitudeBound(id) + 1e-3) {
            if (violations.length < 8) {
              violations.push(`seed ${seed} @ ${nowMs} ms: ${id} = ${value}`);
            }
          }
        }
      }
    }

    expect(violations).toEqual([]);
  });

  it("actually uses its range, so the bound is not a ceiling nothing reaches", () => {
    let max = 0;
    let min = 0;
    for (let nowMs = 0; nowMs <= 900_000; nowMs += 11) {
      const value = sampleIdle(nowMs, 3).ParamAngleZ ?? 0;
      max = Math.max(max, value);
      min = Math.min(min, value);
    }

    expect(max).toBeGreaterThan(amplitudeBound("ParamAngleZ") * 0.9);
    expect(min).toBeLessThan(-amplitudeBound("ParamAngleZ") * 0.9);
  });

  it("declares two incommensurate terms per axis with amplitudes in the 1.5–3.0 band", () => {
    for (const id of IDLE_PARAM_IDS) {
      const terms = termsFor(id);
      expect(terms).toHaveLength(2);
      for (const term of terms) {
        expect(term.amplitude).toBeGreaterThanOrEqual(1.5);
        expect(term.amplitude).toBeLessThanOrEqual(3);
        expect(term.periodMs).toBeGreaterThan(0);
      }
      // No shared period inside a conversation: the pair repeats only after >10 minutes.
      expect(lcm(terms[0].periodMs, terms[1].periodMs)).toBeGreaterThan(600_000);
    }
  });

  it("does not repeat on a human timescale", () => {
    for (const seed of [0, 9, 123]) {
      expect(sampleIdle(60_000, seed)).not.toEqual(sampleIdle(0, seed));
      expect(sampleIdle(120_000, seed)).not.toEqual(sampleIdle(60_000, seed));
    }
  });

  it("treats a non-finite clock as no sway rather than writing NaN", () => {
    expect(sampleIdle(Number.NaN, 1)).toEqual({});
    expect(sampleIdle(Number.POSITIVE_INFINITY, 1)).toEqual({});
  });

  it("never names an id another owner writes", () => {
    for (const term of IDLE_TRACKS) {
      expect(PARAM_IDS).toContain(term.id);
      expect(FOREIGN_IDS).not.toContain(term.id);
    }
  });
});

describe("gestureFor", () => {
  it("covers every mood, with the shapes node 7.1 names", () => {
    expect(Object.keys(GESTURE_KEYS).sort()).toEqual([...MOODS].sort());

    for (const mood of MOODS) {
      const keys = gestureFor(mood);
      expect(keys).toEqual(GESTURE_KEYS[mood]);
      if (mood === "neutral") {
        expect(keys).toEqual([]);
      } else {
        expect(keys.length).toBeGreaterThan(0);
      }
    }

    // happy/excited lean: body roll and head tilt in the same direction.
    expect(gestureFor("happy").some((key) => key.id === "ParamBodyAngleZ" && key.peak > 0)).toBe(
      true,
    );
    expect(gestureFor("excited").some((key) => key.id === "ParamBodyAngleZ" && key.peak > 0)).toBe(
      true,
    );
    // excited is the bigger version of happy, not the same accent.
    expect(Math.abs(peakOf("excited", "ParamAngleZ"))).toBeGreaterThan(
      Math.abs(peakOf("happy", "ParamAngleZ")),
    );

    // sad drops the head; surprised lifts it and recoils.
    expect(peakOf("sad", "ParamAngleY")).toBeLessThan(0);
    expect(peakOf("surprised", "ParamAngleY")).toBeGreaterThan(0);
    expect(peakOf("surprised", "ParamBodyAngleX")).toBeLessThan(0);

    // angry/anxious are subtle: under 2 degrees on every channel.
    for (const mood of ["angry", "anxious"] as const) {
      for (const key of gestureFor(mood)) {
        expect(Math.abs(key.peak)).toBeLessThanOrEqual(2);
      }
    }
  });

  it("is safe for an unknown or inherited name", () => {
    expect(gestureFor("ecstatic")).toEqual([]);
    expect(gestureFor("")).toEqual([]);
    expect(gestureFor("constructor")).toEqual([]);
    expect(gestureFor("__proto__")).toEqual([]);
  });

  it("only asks for sway axes, with finite non-zero peaks and unique ids", () => {
    for (const mood of MOODS) {
      const ids = gestureFor(mood).map((key) => key.id);
      expect(new Set(ids).size).toBe(ids.length);
      for (const key of gestureFor(mood)) {
        expect(SWAY_IDS).toContain(key.id);
        expect(FOREIGN_IDS).not.toContain(key.id);
        expect(Number.isFinite(key.peak)).toBe(true);
        expect(key.peak).not.toBe(0);
        // Sanity: an accent is a seasoning, not a second mood table.
        expect(Math.abs(key.peak)).toBeLessThanOrEqual(8);
      }
    }
  });
});

describe("sampleGesture", () => {
  const keys = gestureFor("happy");

  it("is 0 → peak → 0 over exactly 600 ms", () => {
    expect(sampleGesture(0, keys)).toEqual({});
    expect(sampleGesture(-1, keys)).toEqual({});
    expect(sampleGesture(GESTURE_DURATION_MS, keys)).toEqual({});
    expect(sampleGesture(GESTURE_DURATION_MS + 300, keys)).toEqual({});
    expect(GESTURE_DURATION_MS).toBe(600);
  });

  it("peaks at the midpoint and is symmetric around it", () => {
    const mid = sampleGesture(300, keys);
    for (const key of keys) {
      expect(mid[key.id]).toBeCloseTo(key.peak, 6);
    }

    const quarter = sampleGesture(150, keys);
    const threeQuarters = sampleGesture(450, keys);
    for (const key of keys) {
      // sin(π/4) = 0.7071…, the shape's value a quarter of the way in and out.
      expect(quarter[key.id]).toBeCloseTo(key.peak * Math.SQRT1_2, 3);
      expect(threeQuarters[key.id]).toBeCloseTo(key.peak * Math.SQRT1_2, 3);
    }
  });

  it("rises to the peak then falls, never overshooting", () => {
    let previous = -1;
    for (let ms = 1; ms < 300; ms += 10) {
      const value = sampleGesture(ms, keys).ParamAngleZ ?? 0;
      expect(value).toBeGreaterThan(previous);
      previous = value;
    }
    for (let ms = 310; ms < GESTURE_DURATION_MS; ms += 10) {
      const value = sampleGesture(ms, keys).ParamAngleZ ?? 0;
      expect(value).toBeLessThan(previous);
      previous = value;
    }
    for (let ms = 1; ms < GESTURE_DURATION_MS; ms += 10) {
      const value = sampleGesture(ms, keys).ParamAngleZ ?? 0;
      expect(Math.abs(value)).toBeLessThanOrEqual(Math.abs(peakOf("happy", "ParamAngleZ")));
    }
  });

  it("skips non-finite and zero peaks instead of writing them", () => {
    const dirty = [
      { id: "ParamAngleZ" as const, peak: Number.NaN },
      { id: "ParamAngleX" as const, peak: 0 },
      { id: "ParamAngleY" as const, peak: 2 },
    ];

    expect(sampleGesture(300, dirty)).toEqual({ ParamAngleY: 2 });
  });
});

describe("apportionSway", () => {
  it("sums the layers", () => {
    expect(
      apportionSway([
        { ParamAngleZ: 2, ParamMouthForm: 0.4 },
        { ParamAngleZ: 1.5 },
        { ParamAngleZ: -0.5 },
      ]),
    ).toEqual({ ParamAngleZ: 3, ParamMouthForm: 0.4 });
  });

  it("caps a saturated axis at the budget, preserving direction and composition", () => {
    // The measured worst case for `excited`: emotion 4 + idle 3.4 + accent 5 = 12.4 on a ±30 rig.
    const sad = apportionSway([{ ParamAngleY: -6 }, { ParamAngleY: -3.3 }, { ParamAngleY: -7 }]);
    expect(sad.ParamAngleY).toBe(-12);

    const excited = apportionSway([{ ParamAngleZ: 4 }, { ParamAngleZ: 3.4 }, { ParamAngleZ: 5 }]);
    expect(excited.ParamAngleZ).toBe(12);
  });

  it("caps the body at its own, tighter budget", () => {
    expect(SWAY_BUDGET.ParamBodyAngleZ).toBe(6);
    expect(
      apportionSway([{ ParamBodyAngleZ: 1.5 }, { ParamBodyAngleZ: 4.3 }, { ParamBodyAngleZ: 3.4 }]),
    ).toEqual({ ParamBodyAngleZ: 6 });
  });

  it("leaves ids without a budget untouched and never clamps a small total", () => {
    expect(apportionSway([{ ParamBrowLY: 0.35, ParamAngleX: 3.7 }])).toEqual({
      ParamBrowLY: 0.35,
      ParamAngleX: 3.7,
    });
  });

  it("ignores non-finite values, omits exact zeros and never returns -0", () => {
    expect(
      apportionSway([
        { ParamAngleZ: Number.NaN, ParamAngleX: 1 },
        { ParamAngleX: -1 },
        { ParamAngleY: 0 },
      ]),
    ).toEqual({});
    for (const value of Object.values(apportionSway([{ ParamAngleX: -0.0000001 }]))) {
      expect(Object.is(value, -0)).toBe(false);
    }
    expect(apportionSway([])).toEqual({});
  });

  it("uses hand-computed budgets, so a relaxed limit cannot pass unnoticed", () => {
    expect(SWAY_BUDGET).toEqual({
      ParamAngleX: 12,
      ParamAngleY: 12,
      ParamAngleZ: 12,
      ParamBodyAngleX: 6,
      ParamBodyAngleZ: 6,
    });
  });
});

describe("GesturePlayer", () => {
  it("starts an accent, runs it for 600 ms and then adds nothing", () => {
    const player = new GesturePlayer();
    expect(player.update(1_000)).toEqual({});
    expect(player.snapshot(1_000)).toEqual({
      mood: null,
      active: false,
      elapsedMs: null,
      values: {},
    });

    player.trigger("happy", 1_000);
    expect(player.update(1_000)).toEqual({});
    expect(player.snapshot(1_300).active).toBe(true);
    expect(player.snapshot(1_300).elapsedMs).toBe(300);
    expect(player.update(1_300).ParamAngleZ).toBeCloseTo(3.6, 6);
    expect(player.update(1_599).ParamAngleZ).toBeGreaterThan(0);

    // 600 ms after the trigger the shape is over: no residue, not a tiny tail.
    expect(player.update(1_600)).toEqual({});
    expect(player.snapshot(1_600).active).toBe(false);
    expect(player.snapshot(1_600).values).toEqual({});
    expect(player.update(2_000)).toEqual({});
  });

  it("starts nothing for neutral, an unknown name, or a mood with no keys", () => {
    const player = new GesturePlayer();
    player.trigger("neutral", 1_000);
    player.trigger("ecstatic", 1_000);
    player.trigger("", 1_000);

    expect(player.update(1_300)).toEqual({});
    expect(player.snapshot(1_300).mood).toBeNull();
  });

  it("does not cancel a running accent when neutral arrives mid-way", () => {
    const player = new GesturePlayer();
    player.trigger("happy", 1_000);
    player.trigger("neutral", 1_100);

    expect(player.update(1_300).ParamAngleZ).toBeCloseTo(3.6, 6);
  });

  it("restarts the shape when a second mood arrives mid-accent", () => {
    const player = new GesturePlayer();
    player.trigger("happy", 1_000);
    expect(player.update(1_250).ParamAngleZ).toBeGreaterThan(3);

    player.trigger("sad", 1_250);
    // 300 ms into the sad accent: the head-drop is at its peak, not a blend of the two.
    const sample = player.update(1_550);
    expect(sample.ParamAngleY).toBeCloseTo(-7, 6);
    expect(sample.ParamAngleZ).toBeUndefined();
  });

  it("tolerates a bad clock: a non-finite now freezes the accent, it does not skip it", () => {
    const player = new GesturePlayer();
    player.trigger("sad", 1_000);

    // The clock is unusable, so the accent has not advanced — not "0 ms elapsed" and not "over".
    expect(player.update(Number.NaN)).toEqual({});
    expect(player.update(1_300).ParamAngleY).toBeCloseTo(-7, 6);
  });
});

/**
 * Node 7.1's hardest rule is a negative: no code path may call a motion API, because this pack has
 * no `Motions` key (R-003) — a call would throw or no-op, and an authored asset is explicitly out of
 * scope. A unit test is the only place that can hold a "does not exist" invariant, so these read the
 * shipped sources (the same technique the Rust tests use for `generate_handler!`).
 */
describe("no authored motion", () => {
  const sources = ["idle.ts", "main.ts", "model.ts"] as const;

  it("never calls model.motion(...) or a motion-group API", () => {
    for (const name of sources) {
      const source = readSource(name);
      expect(source).not.toMatch(/\.motion\s*\(/);
      expect(source).not.toMatch(/\.startMotion\s*\(/);
      expect(source).not.toMatch(/\.startRandomMotion\s*\(/);
      expect(source).not.toMatch(/motionGroup|motionGroupId/i);
      expect(source).not.toMatch(/["']Motions?["']/);
    }
  });

  it("keeps the single frame loop and leaves the eyes and breath to the engine", () => {
    const main = readSource("main.ts");

    // One loop: everything rides app.ticker through onFrame, never a second rAF.
    expect(main).not.toMatch(/requestAnimationFrame\s*\(/);
    // The only absolute write in the overlay is the mouth's.
    const absoluteWrites = main.match(/params\.set\(/g) ?? [];
    expect(absoluteWrites).toHaveLength(1);
    expect(main).toMatch(/params\.set\("ParamMouthOpenY"/);
    expect(main).not.toMatch(/params\.(add|set)\(\s*["']Param(EyeL|EyeR)Open/);
    expect(main).not.toMatch(/params\.(add|set)\(\s*["']ParamBreath/);
  });

  it("keeps the engine's blink on and configures the breath table", () => {
    const model = readSource("model.ts");

    expect(model).toMatch(/setBreathParameters\(/);
    expect(model).toMatch(/setBreathCycle\(/);
    expect(model).toMatch(/setEyeBlinkEnabled\(true\)/);
    expect(model).not.toMatch(/setEyeBlinkEnabled\(false\)/);
    // Eye-open is the blink controller's to write; this file only reads it in prose.
    expect(model).not.toMatch(/setParameterValueById\(\s*["']ParamEye/);
    expect(model).not.toMatch(/params\.(add|set)\(\s*["']ParamEye/);
  });
});

function peakOf(mood: Mood, id: string): number {
  return gestureFor(mood).find((key) => key.id === id)?.peak ?? 0;
}
