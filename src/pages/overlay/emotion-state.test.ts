import { describe, expect, it } from "vitest";

import { PARAM_IDS, type ParamId } from "./emotion";
import {
  ATTACK_TAU_MS,
  EmotionState,
  easeTowards,
  HOLD_MS,
  MAX_FRAME_MS,
  RELEASE_TAU_MS,
  SETTLE_EPSILON,
} from "./emotion-state";

/** One frame at 60 Hz — the cadence the overlay's ticker actually runs at. */
const FRAME_MS = 1000 / 60;

/**
 * Feeds the state `toMs - now` of frames and returns the last offsets it produced.
 *
 * The clock is a plain number in the test, which is the point of `nowMs` being a parameter: the
 * "4 s hold" is provable in microseconds.
 */
function run(
  state: EmotionState,
  now: number,
  toMs: number,
): {
  now: number;
  values: Partial<Record<ParamId, number>>;
} {
  let at = now;
  let values = state.update(at);
  while (at < toMs) {
    at = Math.min(at + FRAME_MS, toMs);
    values = state.update(at);
  }
  return { now: at, values };
}

describe("easeTowards", () => {
  it("is the exponential the acceptance numbers assume: ~92 % after 300 ms at tau 120", () => {
    expect(ATTACK_TAU_MS).toBe(120);
    expect(easeTowards(0, 1, 300, ATTACK_TAU_MS)).toBeCloseTo(1 - Math.exp(-2.5), 12);
    expect(easeTowards(0, 1, 300, ATTACK_TAU_MS)).toBeGreaterThan(0.9);
  });

  it("composes: eighteen 60 Hz steps land where one 300 ms step does", () => {
    let stepwise = 0;
    for (let frame = 0; frame < 18; frame += 1) {
      stepwise = easeTowards(stepwise, 1, FRAME_MS, 120);
    }
    expect(stepwise).toBeCloseTo(easeTowards(0, 1, 18 * FRAME_MS, 120), 10);
  });

  it("keeps a released value strictly positive and monotone in time", () => {
    let value = 1;
    for (let frame = 0; frame < 120; frame += 1) {
      const next = easeTowards(value, 0, FRAME_MS, RELEASE_TAU_MS);
      expect(next).toBeLessThan(value);
      expect(next).toBeGreaterThanOrEqual(0);
      value = next;
    }
  });

  it("is NaN-safe and time-safe", () => {
    expect(easeTowards(0.4, Number.NaN, 16, 120)).toBe(0.4);
    expect(easeTowards(Number.NaN, 1, 16, 120)).toBeCloseTo(1 - Math.exp(-16 / 120), 12);
    expect(easeTowards(0.4, 1, Number.NaN, 120)).toBe(0.4);
    expect(easeTowards(0.4, 1, 16, Number.NaN)).toBe(0.4);
    expect(easeTowards(0.4, 1, 0, 120)).toBe(0.4);
    expect(easeTowards(0.4, 1, -16, 120)).toBe(0.4);
    expect(easeTowards(0.4, 1, 16, 0)).toBe(1);
  });
});

describe("EmotionState", () => {
  it("starts neutral and silent", () => {
    const state = new EmotionState();

    const values = state.update(0);

    expect(Object.keys(values).sort()).toEqual([...PARAM_IDS].sort());
    expect(Object.values(values).every((value) => value === 0)).toBe(true);
    expect(state.snapshot().phase).toBe("idle");
    expect(state.snapshot().mood).toBeNull();
  });

  it("reaches ~90 % of a 1.0 mood within 300 ms and keeps rising", () => {
    const state = new EmotionState();
    state.setMood("happy", 1, 0);

    const at150 = run(state, 0, 150).values.ParamMouthForm ?? 0;
    const at300 = run(state, 150, 300).values.ParamMouthForm ?? 0;

    // Target is 0.8 (the happy row); 90 % of it is 0.72.
    expect(at150).toBeGreaterThan(0.4);
    expect(at150).toBeLessThan(0.72);
    expect(at300).toBeGreaterThanOrEqual(0.72);
    expect(at300).toBeLessThan(0.8);
  });

  it("holds ~4 s, then relaxes over ~2 s to exactly neutral", () => {
    const state = new EmotionState();
    state.setMood("happy", 1, 0);

    const held = run(state, 0, HOLD_MS - 100);
    expect(held.now).toBeGreaterThan(3800);
    expect(held.values.ParamMouthForm).toBeGreaterThan(0.79);
    expect(state.snapshot().phase).toBe("holding");

    // 500 ms into the release: exp(-500/900) = 0.574 of the way still to go.
    const early = run(state, held.now, HOLD_MS + 500);
    expect(state.snapshot().phase).toBe("releasing");
    expect(early.values.ParamMouthForm).toBeGreaterThan(0.35);
    expect(early.values.ParamMouthForm).toBeLessThan(0.55);

    // 2 s in: ~11 % of the original offset is left, which the eye reads as neutral.
    const late = run(state, early.now, HOLD_MS + 2000);
    expect(late.values.ParamMouthForm).toBeLessThan(0.09);
    expect(late.values.ParamMouthForm).toBeGreaterThan(0);

    // And it does finish: the exponential is snapped inside the epsilon, so the phase returns to
    // idle and every channel is exactly 0 (not 3e-8 that would be written forever).
    const settled = run(state, late.now, HOLD_MS + 8000);
    expect(state.snapshot().phase).toBe("idle");
    expect(settled.values).toEqual(
      Object.fromEntries(PARAM_IDS.map((id) => [id, 0])) as Record<ParamId, number>,
    );
    expect(SETTLE_EPSILON).toBeLessThan(0.01);
  });

  it("blends from the current value when a new mood lands mid-decay", () => {
    const state = new EmotionState();
    state.setMood("happy", 1, 0);
    const happy = run(state, 0, 600);
    const before = happy.values.ParamMouthForm ?? 0;
    expect(before).toBeGreaterThan(0.7);

    // Sad is the opposite face (mouth form -0.9). Killing the hold by moving into the release and
    // then flipping the mood is the worst case for a "snap to the new target" implementation.
    state.setMood("sad", 1, happy.now);
    const after = state.update(happy.now + FRAME_MS).ParamMouthForm ?? 0;

    // One frame of attack toward a target 1.7 away moves 0.22, not "to -0.9": still smiling.
    expect(after).toBeGreaterThan(0.5);
    expect(before - after).toBeLessThan(0.3);

    // …and it does arrive on the other side, on the attack curve.
    const settled = run(state, happy.now + FRAME_MS, happy.now + 400);
    expect(settled.values.ParamMouthForm).toBeLessThan(-0.7);
    expect(settled.values.ParamMouthForm).toBeGreaterThan(-0.9);
  });

  it("makes intensity 0.2 and 1.0 different faces, proportionally", () => {
    const strong = new EmotionState();
    strong.setMood("happy", 1, 0);
    const soft = new EmotionState();
    soft.setMood("happy", 0.2, 0);

    const strongValues = run(strong, 0, 1000).values;
    const softValues = run(soft, 0, 1000).values;

    expect(strongValues.ParamMouthForm).toBeCloseTo(0.8, 3);
    expect(softValues.ParamMouthForm).toBeCloseTo(0.16, 3);
    expect(softValues.ParamCheek).toBeCloseTo(0.08, 3);
    expect(strong.snapshot().intensity).toBe(1);
    expect(soft.snapshot().intensity).toBe(0.2);
  });

  it("relaxes to neutral for a neutral mood and for an unknown one (the reply.error path)", () => {
    for (const [mood, intensity] of [
      ["neutral", 0],
      ["ecstatic", 1],
    ] as const) {
      const state = new EmotionState();
      state.setMood("happy", 1, 0);
      const held = run(state, 0, 500);

      state.setMood(mood, intensity, held.now);
      const relaxed = run(state, held.now, held.now + 2000);

      expect(relaxed.values.ParamMouthForm).toBeLessThan(0.12);
      expect(state.snapshot().phase).not.toBe("holding");
    }
  });

  it("does not jump the face after a stalled frame", () => {
    const state = new EmotionState();
    state.setMood("happy", 1, 0);
    state.update(0);

    // A hidden or throttled window can hand one frame a whole second (still inside the 4 s hold).
    const afterStall = state.update(1000).ParamMouthForm ?? 0;

    expect(MAX_FRAME_MS).toBe(100);
    expect(afterStall).toBeCloseTo(0.8 * (1 - Math.exp(-100 / 120)), 2);
    expect(afterStall).toBeLessThan(0.5);
  });

  it("survives a broken clock and a bad intensity without poisoning the face", () => {
    const state = new EmotionState();
    state.setMood("happy", Number.NaN, Number.NaN);
    state.setMood("happy", 0.5, 0);
    run(state, 0, 200);
    const nanFrame = state.update(Number.NaN);

    for (const value of Object.values(nanFrame)) {
      expect(Number.isFinite(value)).toBe(true);
    }
    expect(state.snapshot().values.ParamMouthForm).toBeGreaterThan(0);
  });

  it("reports the mood it was given, the phase and every channel", () => {
    const state = new EmotionState();
    state.setMood("surprised", 1.4, 0);

    const snapshot = state.snapshot();

    expect(snapshot.mood).toBe("surprised");
    expect(snapshot.intensity).toBe(1);
    expect(snapshot.phase).toBe("holding");
    expect(Object.keys(snapshot.values).sort()).toEqual([...PARAM_IDS].sort());
  });
});
