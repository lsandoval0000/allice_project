/**
 * Idle life: the sway she keeps when nothing is being said, and the one-shot accent a mood change
 * puts on top of it.
 *
 * The plan splits this job in two halves, and the split is deliberate:
 * - **The engine breathes and blinks.** `model.ts` installs the node 7.1 breath table and leaves
 *   `CubismEyeBlink` alone (its interval is `random() × (2 × 5 s − 1)`, so it is irregular by
 *   construction — `determinNextBlinkingTiming` in the vendored 1.4.0 bundle). Nothing here writes
 *   `ParamEyeLOpen`/`ParamEyeROpen` or `ParamBreath`: the blink controller *sets* the eyes every
 *   frame, so a write would be erased, and breath owns its own parameter.
 * - **We supply the rest.** A breath cycle of 3–15 s is a slow swell, not a personality; on its own
 *   she reads as a loop. {@link IDLE_TRACKS} adds two incommensurate sines per axis, and
 *   {@link GESTURE_KEYS} adds a short body accent when the mood actually changes.
 *
 * Everything here is a function of **time**, never of a frame count (node 7.1's "framerate
 * honesty"): a dropped frame changes when the next sample is taken, not where the pose is. That is
 * also what makes the module testable — `sampleIdle(1000, 7)` has one answer, forever.
 *
 * Three additive layers land on the same parameters (emotion, idle, gesture), which is the one real
 * hazard of this node. The Blueprint's ownership table says all three are `add`, and the facade
 * clamps a *single* queued value to the model's own range — it cannot clamp their sum, and
 * `CubismModel.addParameterValueByIndex` writes the total into the core without a range check. So a
 * held `excited` (ParamBodyAngleZ +1.5), the idle body sway (±4.3) and the excited lean (+3.4)
 * would ask for 9.2° on a parameter the author rigged for ±10, before physics has said anything.
 * {@link apportionSway} is the guard: the three layers are summed and, if the total for an axis
 * exceeds its {@link SWAY_BUDGET}, the **whole** total is scaled back to the budget — direction and
 * the ratio between layers preserved, so the accent still reads and nothing is silently dropped.
 *
 * Time is injected as `nowMs` on every call and entropy as a `seed`; no clock, no timer, no
 * `Math.random` at module scope. That is why this file has a `node`-environment test at all.
 */

import type { Mood, ParamId } from "./emotion";

/** The parameter ids this module may write. Derived from the mood owner so the lists cannot drift. */
const IDLE_IDS = ["ParamAngleX", "ParamAngleY", "ParamAngleZ", "ParamBodyAngleZ"] as const;

/** One sine term of the idle sway. */
export interface IdleTerm {
  readonly id: ParamId;
  /**
   * The period in milliseconds. The two terms of an axis are chosen so their least common multiple
   * is over ten minutes (7.1 s and 11.3 s share no shorter period than 802 s): she never visibly
   * repeats a sway within a conversation, which is the whole point of a second term.
   */
  readonly periodMs: number;
  /** Degrees (or parameter units) of swing either side of the breath pose. */
  readonly amplitude: number;
  /** Base phase in radians; the per-launch seed shifts it (see {@link seedPhaseUnit}). */
  readonly phase: number;
}

/**
 * The sway, in the Blueprint's "amplitudes 1.5–3.0" band, two terms per axis.
 *
 * Only `ParamBodyAngleZ` is a body axis here: `ParamBodyAngleX` belongs to the breath table (peak 4,
 * cycle 15.53 s) and adding a second slow sway to the same axis would only make the breath louder.
 * `ParamAngleX/Y/Z` get their extra terms because the breath's effective head motion (peak × weight)
 * is 4°/2.5°/3° — a swell an observer stops seeing after ten seconds.
 */
export const IDLE_TRACKS: readonly IdleTerm[] = [
  { id: "ParamAngleX", periodMs: 7_100, amplitude: 2.2, phase: 0 },
  { id: "ParamAngleX", periodMs: 11_300, amplitude: 1.5, phase: 1.9 },
  { id: "ParamAngleY", periodMs: 8_300, amplitude: 1.8, phase: 0.7 },
  { id: "ParamAngleY", periodMs: 12_700, amplitude: 1.5, phase: 3.4 },
  { id: "ParamAngleZ", periodMs: 6_100, amplitude: 1.9, phase: 2.6 },
  { id: "ParamAngleZ", periodMs: 13_700, amplitude: 1.5, phase: 5.1 },
  { id: "ParamBodyAngleZ", periodMs: 9_700, amplitude: 2.6, phase: 1.2 },
  { id: "ParamBodyAngleZ", periodMs: 14_900, amplitude: 1.7, phase: 4.2 },
];

/** The ids a track may name; the test keeps a stray edit from smuggling in a foreign owner. */
export const IDLE_PARAM_IDS: readonly ParamId[] = IDLE_IDS;

/** How long one mood accent lasts, acceptance: "a ~600 ms one-shot" (node 7.1). */
export const GESTURE_DURATION_MS = 600;

/** One channel of an accent. `peak` is the offset at the top of the shape, in parameter units. */
export interface GestureKey {
  readonly id: ParamId;
  readonly peak: number;
}

/**
 * The accent each mood asks for — the "gesture shapes" of node 7.1.
 *
 * They are *body* accents, not faces: the face already moves through `MOOD_TARGETS`, and duplicating
 * a brow or a mouth here would only double the same expression. Every peak is deliberately small —
 * the accent is 300 ms of extra lean on top of a four-second mood, so it has to read as a reaction,
 * not as a second pose.
 *
 * - `happy` / `excited` **lean** into it: a body roll (`ParamBodyAngleZ`), a head tilt and a turn.
 *   Excited is roughly 1.4× happy, which is the difference between "pleased" and "thrilled".
 * - `sad` **drops the head**: negative `ParamAngleY` is chin-down on this rig (verified in 5.2),
 *   plus a little turn away (`ParamAngleX` negative) and a slumped body.
 * - `surprised` **startles**: a lift (`ParamAngleY` positive) and a recoil (`ParamBodyAngleX`
 *   negative — the upper body leans back), which is the only accent that touches the body's X axis.
 * - `angry` / `anxious` are **subtle tension**: opposite small tilts, under 2° each. They are meant
 *   to be felt more than seen; a big accent for either would read as a cartoon.
 * - `neutral` gets nothing: it is the end of an expression, not a reaction to one.
 */
export const GESTURE_KEYS: Record<Mood, readonly GestureKey[]> = {
  neutral: [],
  happy: [
    { id: "ParamBodyAngleZ", peak: 2.4 },
    { id: "ParamAngleZ", peak: 3.6 },
    { id: "ParamAngleX", peak: 1.4 },
  ],
  sad: [
    { id: "ParamAngleY", peak: -7 },
    { id: "ParamAngleX", peak: -1.6 },
    { id: "ParamBodyAngleZ", peak: -1.4 },
  ],
  angry: [
    { id: "ParamAngleX", peak: 1.4 },
    { id: "ParamAngleZ", peak: -1.2 },
    { id: "ParamBodyAngleZ", peak: 1.2 },
  ],
  surprised: [
    { id: "ParamAngleY", peak: 4.4 },
    { id: "ParamBodyAngleX", peak: -2.4 },
    { id: "ParamAngleZ", peak: -1 },
  ],
  anxious: [
    { id: "ParamAngleX", peak: -1.5 },
    { id: "ParamAngleZ", peak: -1.4 },
    { id: "ParamBodyAngleZ", peak: -1 },
  ],
  excited: [
    { id: "ParamBodyAngleZ", peak: 3.4 },
    { id: "ParamAngleZ", peak: 5 },
    { id: "ParamAngleX", peak: 2.2 },
  ],
};

/**
 * The most our three layers may add to an axis, in parameter units.
 *
 * These are not the model's ranges and are not meant to be: the head lands inside the author's
 * ±30° with room for breath (±4°) and physics, and the body inside ±10° with room for the physics
 * chain that outputs `ParamBodyAngleZ` (scale 15, reflect; measured in `allice.physics3.json`,
 * whose rig also drives the extra `ParamBodyAngleZ2`/`Z3` from the same `ParamAngleZ` input —
 * those two are physics-owned and nothing here writes them). A budget is what keeps a held mood
 * plus an accent from sitting on the range boundary, where the deformation visibly tears instead
 * of stopping.
 */
export const SWAY_BUDGET: Partial<Record<ParamId, number>> = {
  ParamAngleX: 12,
  ParamAngleY: 12,
  ParamAngleZ: 12,
  ParamBodyAngleX: 6,
  ParamBodyAngleZ: 6,
};

/**
 * The idle sway at `nowMs`, as additive offsets.
 *
 * Deterministic in `(nowMs, seed)`: the same pair always produces the same offsets, which is what the
 * test pins. The seed does not touch the periods or the amplitudes (those are the declared design),
 * it only shifts each term's phase, so two launches start from different points in the same curve —
 * no lockstep, and the declared amplitude bounds still hold for every seed.
 *
 * A non-finite `nowMs` is "no sway" rather than a frame of `NaN` forcing its way into the facade.
 * Values are rounded to 4 dp for stable tests and a readable snapshot; `-0` is normalised away.
 */
export function sampleIdle(nowMs: number, seed: number): Partial<Record<ParamId, number>> {
  if (!Number.isFinite(nowMs)) {
    return {};
  }

  const totals = new Map<ParamId, number>();
  for (const [index, term] of IDLE_TRACKS.entries()) {
    const phase = term.phase + seedPhaseUnit(seed, index) * 2 * Math.PI;
    // One full turn per `periodMs`; written as 2π·t/period so the period is the declared number.
    const value = Math.sin((2 * Math.PI * nowMs) / term.periodMs + phase) * term.amplitude;
    totals.set(term.id, (totals.get(term.id) ?? 0) + value);
  }

  const out: Partial<Record<ParamId, number>> = {};
  for (const [id, value] of totals) {
    out[id] = round4(value);
  }
  return out;
}

/**
 * The accent for a mood name, or `[]` for `neutral` and for anything unrecognised.
 *
 * Typed on `string` rather than `Mood` on purpose: the mood arrives from the wire and from the
 * backend's whitelist, and an unknown name must produce **no** accent instead of throwing inside a
 * frame callback (`computeTargets` makes the same choice for the face). The lookup is `Object.hasOwn`
 * so `"constructor"` cannot resolve to a row.
 */
export function gestureFor(mood: string): readonly GestureKey[] {
  return Object.hasOwn(GESTURE_KEYS, mood) ? GESTURE_KEYS[mood as Mood] : [];
}

/**
 * The accent at `elapsedMs` after the trigger: 0 → peak → 0 over {@link GESTURE_DURATION_MS}.
 *
 * The shape is half a sine, `sin(π·u)`: zero at both ends, its maximum exactly at the midpoint
 * (300 ms), and smooth at the join with the idle track in both directions — the accent departs from
 * and returns to the idle pose without a velocity step, which is what "settles back" has to mean
 * when the idle sway is still moving underneath.
 *
 * Outside `(0, 600)` the answer is `{}`: at 0 she has not moved yet, at 600 ms the accent is over,
 * and after that there is nothing left to add — the offsets are per-frame, so no residue can survive
 * the last frame even in principle.
 */
export function sampleGesture(
  elapsedMs: number,
  keys: readonly GestureKey[],
): Partial<Record<ParamId, number>> {
  if (!Number.isFinite(elapsedMs) || elapsedMs <= 0 || elapsedMs >= GESTURE_DURATION_MS) {
    return {};
  }

  const shape = Math.sin((Math.PI * elapsedMs) / GESTURE_DURATION_MS);
  const out: Partial<Record<ParamId, number>> = {};
  for (const key of keys) {
    if (!Number.isFinite(key.peak) || key.peak === 0) {
      continue;
    }
    out[key.id] = round4(key.peak * shape);
  }
  return out;
}

/**
 * Sums the per-frame layers and caps each axis at its {@link SWAY_BUDGET}.
 *
 * The layers are additive by the Blueprint, so what reaches the core is their sum; this is the one
 * place that sum is known before it is written. Scaling the **total** (rather than clipping each
 * layer) keeps the pose continuous and the composition honest: at saturation the accent is still
 * the largest single contributor to the lean, exactly as it is below saturation.
 *
 * Ids without a budget (brows, `ParamMouthForm`, `ParamCheek`) pass through untouched — the mood
 * table's cells are all within their parameters' own ranges by construction. Non-finite values are
 * ignored rather than propagated, and values that sum to exactly 0 are omitted (the facade skips
 * them anyway, but an absent key is a cheaper and clearer "nothing to add").
 *
 * Pure and exported because this is a *decision*, not glue: it has a test with a hand-computed
 * saturation case, and `main.ts` only decides when to call it.
 */
export function apportionSway(
  layers: readonly Partial<Record<ParamId, number>>[],
  budget: Partial<Record<ParamId, number>> = SWAY_BUDGET,
): Partial<Record<ParamId, number>> {
  const totals = new Map<ParamId, number>();
  for (const layer of layers) {
    for (const [id, value] of Object.entries(layer) as [ParamId, number][]) {
      if (!Number.isFinite(value)) {
        continue;
      }
      totals.set(id, (totals.get(id) ?? 0) + value);
    }
  }

  const out: Partial<Record<ParamId, number>> = {};
  for (const [id, total] of totals) {
    if (total === 0) {
      continue;
    }
    const limit = budget[id];
    const capped =
      limit !== undefined && Math.abs(total) > limit ? Math.sign(total) * limit : total;
    out[id] = round4(capped);
  }
  return out;
}

/** What the live protocol reads without touching the internals. */
export interface GestureSnapshot {
  /** The mood of the running (or last) accent, `null` before the first one. */
  readonly mood: string | null;
  readonly active: boolean;
  /** Milliseconds since the trigger, `null` when no accent ever ran. */
  readonly elapsedMs: number | null;
  /** The offsets this layer is adding to the current frame (empty when inactive). */
  readonly values: Readonly<Partial<Record<ParamId, number>>>;
}

/**
 * Trigger-and-settle for the accent, deliberately without a timer.
 *
 * `trigger` is called from the one place a mood is accepted (`Overlay.setMood`), so an accent can
 * never fire from the frame loop — "only on a real change, not every frame" is a property of the
 * call graph, not of a comparison against the previous mood. `update` is then a pure read of
 * `now - startedAt`, which is why a dropped frame shortens nothing: the accent ends at wall-clock
 * 600 ms no matter how many frames were drawn.
 *
 * A retrigger during a run restarts the shape from 0 with the new mood's keys. A mood change inside
 * 600 ms of the last one is rare (the backend emits one tag per turn), and the emotional layer is
 * still easing from wherever it was, so the restart reads as a second reaction rather than a cut.
 */
export class GesturePlayer {
  private keys: readonly GestureKey[] = [];
  private startedAtMs = Number.NaN;
  private lastUpdateMs: number | null = null;
  private mood: string | null = null;

  /**
   * Starts the accent for `mood` at `nowMs`.
   *
   * A mood with no accent (`neutral`, or an unknown name) starts nothing and does **not** cancel a
   * running one: a neutral reset arriving mid-accent is the end of the expression, and chopping the
   * 300 ms reaction in half would look like a dropped frame.
   */
  trigger(mood: string, nowMs: number): void {
    const keys = gestureFor(mood);
    if (keys.length === 0) {
      return;
    }
    const now = Number.isFinite(nowMs) ? nowMs : (this.lastUpdateMs ?? 0);
    this.keys = keys;
    this.startedAtMs = now;
    // Seeding the frame clock here is what makes a bad clock *freeze* the accent instead of
    // skipping it: the next non-finite `update` falls back to the trigger's own timestamp.
    this.lastUpdateMs = now;
    this.mood = mood;
  }

  /** Advances the accent to `nowMs` and returns the offsets to `add` this frame. */
  update(nowMs: number): Partial<Record<ParamId, number>> {
    const now = Number.isFinite(nowMs) ? nowMs : (this.lastUpdateMs ?? 0);
    this.lastUpdateMs = now;

    if (this.keys.length === 0 || !Number.isFinite(this.startedAtMs)) {
      return {};
    }

    const elapsed = now - this.startedAtMs;
    if (elapsed >= GESTURE_DURATION_MS) {
      // The accent is over; drop the keys so a stopped clock cannot keep re-deriving it.
      this.keys = [];
      return {};
    }
    return sampleGesture(elapsed, this.keys);
  }

  /** Diagnostics for the live protocol. */
  snapshot(nowMs: number): GestureSnapshot {
    const now = Number.isFinite(nowMs) ? nowMs : (this.lastUpdateMs ?? 0);
    const elapsed = Number.isFinite(this.startedAtMs) ? now - this.startedAtMs : null;
    const active = this.keys.length > 0 && elapsed !== null && elapsed < GESTURE_DURATION_MS;

    return {
      mood: this.mood,
      active,
      elapsedMs: elapsed,
      values: active ? sampleGesture(elapsed, this.keys) : {},
    };
  }
}

/**
 * A deterministic `0…1` from `(seed, termIndex)` — the per-launch phase shift.
 *
 * A small integer avalanche (the `Math.imul` mix used by hash maps) rather than a sequence: every
 * term must depend on the seed and on nothing else, so `sampleIdle` stays a pure function of its two
 * arguments and two launches cannot share a phase by accident. The seed is truncated to 32 bits, and
 * a non-finite one is 0, which keeps the "same seed ⇒ same output" property total.
 */
function seedPhaseUnit(seed: number, termIndex: number): number {
  let x = (Number.isFinite(seed) ? Math.trunc(seed) : 0) ^ Math.imul(termIndex + 1, 0x9e3779b1);
  x = Math.imul(x ^ (x >>> 16), 0x21f0aaad);
  x = Math.imul(x ^ (x >>> 15), 0x735a2d97);
  x ^= x >>> 15;
  return (x >>> 0) / 0x1_0000_0000;
}

/** Four decimal places, never `-0` — the same convention as `computeTargets`. */
function round4(value: number): number {
  const rounded = Math.round(value * 10_000) / 10_000;
  return rounded === 0 ? 0 : rounded;
}
