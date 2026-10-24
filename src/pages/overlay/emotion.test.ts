import { describe, expect, it } from "vitest";

import { computeTargets, MOOD_TARGETS, type Mood, PARAM_IDS, type ParamId } from "./emotion";

/** The plan's whitelist (`core/allice_core/llm/mood.py`). */
const MOODS: readonly Mood[] = [
  "neutral",
  "happy",
  "sad",
  "angry",
  "surprised",
  "anxious",
  "excited",
];

/** Parameters other owners write; a mood that touched them would be erased or would fight. */
const FOREIGN_IDS = ["ParamMouthOpenY", "ParamEyeLOpen", "ParamEyeROpen"];

describe("computeTargets", () => {
  it("returns the blueprint's row multiplied by the intensity", () => {
    // Every cell of the `happy` row, × 0.8, spelled out — this is the acceptance number, and it is
    // also what pins the table itself against the plan.
    expect(computeTargets("happy", 0.8)).toEqual({
      ParamBrowLY: 0.28,
      ParamBrowRY: 0.28,
      ParamBrowLForm: 0.2,
      ParamBrowRForm: 0.2,
      ParamMouthForm: 0.64,
      ParamCheek: 0.32,
      ParamAngleX: 1.6,
      ParamAngleY: 0,
      ParamAngleZ: 2.4,
      ParamBodyAngleX: 0,
      ParamBodyAngleZ: 0.8,
    });
  });

  it("is exactly the table at intensity 1, for every mood", () => {
    for (const mood of MOODS) {
      expect(computeTargets(mood, 1)).toEqual(MOOD_TARGETS[mood]);
    }
  });

  it("pins the documented cell values, so a table edit cannot pass unnoticed", () => {
    expect(computeTargets("sad", 1).ParamAngleY).toBe(-6);
    expect(computeTargets("sad", 1).ParamMouthForm).toBe(-0.9);
    expect(computeTargets("angry", 1).ParamBrowLForm).toBe(-0.8);
    expect(computeTargets("surprised", 1).ParamBrowLY).toBe(0.9);
    expect(computeTargets("anxious", 1).ParamCheek).toBe(0.2);
    expect(computeTargets("excited", 1).ParamCheek).toBe(0.7);
    expect(computeTargets("excited", 1).ParamAngleZ).toBe(4);
  });

  it("maps neutral to all zeros", () => {
    const targets = computeTargets("neutral", 1);

    expect(targets).toEqual(
      Object.fromEntries(PARAM_IDS.map((id) => [id, 0])) as Record<ParamId, number>,
    );
    expect(Object.values(targets).every((value) => value === 0)).toBe(true);
  });

  it("returns no offsets at all for an unknown mood", () => {
    expect(computeTargets("ecstatic", 1)).toEqual({});
    expect(computeTargets("", 1)).toEqual({});
    // Inherited object keys must not resolve to a row.
    expect(computeTargets("constructor", 1)).toEqual({});
    expect(computeTargets("__proto__", 1)).toEqual({});
  });

  it("clamps intensity to 0…1 and treats a negative, NaN or infinite one as 0", () => {
    expect(computeTargets("happy", 5)).toEqual(computeTargets("happy", 1));

    const silent = Object.fromEntries(PARAM_IDS.map((id) => [id, 0]));
    for (const bad of [-0.5, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      expect(computeTargets("happy", bad)).toEqual(silent);
    }
  });

  it("scales monotonically: 0.2 and 1.0 are visibly different faces", () => {
    const soft = computeTargets("happy", 0.2);
    const full = computeTargets("happy", 1);

    expect(soft.ParamMouthForm).toBe(0.16);
    expect(full.ParamMouthForm).toBe(0.8);
    for (const id of PARAM_IDS) {
      expect(Math.abs(full[id] ?? 0)).toBeGreaterThanOrEqual(Math.abs(soft[id] ?? 0));
    }
  });

  it("never returns an id another owner writes", () => {
    for (const mood of MOODS) {
      for (const intensity of [0, 0.2, 0.8, 1]) {
        const keys = Object.keys(computeTargets(mood, intensity));
        for (const foreign of FOREIGN_IDS) {
          expect(keys).not.toContain(foreign);
        }
        for (const key of keys) {
          expect(PARAM_IDS).toContain(key);
        }
      }
    }
  });

  it("rounds to 4 dp and never produces -0", () => {
    const targets = computeTargets("anxious", 0.333);

    expect(targets.ParamBrowLY).toBe(-0.1332);
    for (const value of Object.values(targets)) {
      expect(value).toBe(Math.round((value ?? 0) * 10_000) / 10_000);
      expect(Object.is(value, -0)).toBe(false);
    }
  });

  it("owns a complete row per mood, so no channel can go stale", () => {
    for (const mood of MOODS) {
      expect(Object.keys(MOOD_TARGETS[mood]).sort()).toEqual([...PARAM_IDS].sort());
    }
  });
});
