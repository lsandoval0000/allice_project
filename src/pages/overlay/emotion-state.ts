/**
 * The mood's state machine: attack, hold, release — and the exponential easing both it and lip
 * sync use.
 *
 * The shape is the sub-plan's node 5.2: an event sets a *target vector*, and every frame moves the
 * current vector toward it. Three constants do all the timing:
 *
 * - {@link ATTACK_TAU_MS} = 120 ms — one time constant, so `1 − e^(−300/120) ≈ 91.8 %` of the target
 *   is reached 300 ms after the event. Fast enough to feel like a reaction, slow enough that it does
 *   not snap.
 * - {@link HOLD_MS} = 4 000 ms — the expression stays up for four seconds even if nothing else
 *   happens, then starts to let go. The hold is measured from the *event*, not from "arrival at
 *   target": a mood is a thing she means for a while, not a spring that has to finish first.
 * - {@link RELEASE_TAU_MS} = 900 ms — three time constants (2.7 s) take the face below 5 % of where
 *   it was; "over ~2 s" is what the eye reads at 89 %.
 *
 * Two properties this file is careful about:
 * - **No jumps.** `setMood` never assigns a value; it assigns a target. A mood that arrives while
 *   the last one is still decaying therefore blends from wherever the face is (the acceptance test
 *   for node 5.2 is exactly that case), and the same easing carries an intensity change from 1.0 to
 *   0.2 without a step.
 * - **It settles exactly.** An exponential never *reaches* its target in finite time, and an offset
 *   that asymptotes at 0.0003 would be written every frame forever. Within {@link SETTLE_EPSILON}
 *   of the target the value is snapped to it, so a released mood ends at exactly 0 and stops
 *   producing writes — which is also what makes "settles back" a unit-test assertion rather than a
 *   screenshot judgement.
 *
 * Time is injected (`nowMs` on every call) and never read from a clock here: the caller passes
 * `performance.now()` from the ticker, and tests pass a synthetic clock. That is also why a stalled
 * frame cannot teleport the face — {@link MAX_FRAME_MS} caps a single step.
 */

import { computeTargets, PARAM_IDS, type ParamId } from "./emotion";

/** One time constant of the attack: ~92 % of a new mood is on the face 300 ms later. */
export const ATTACK_TAU_MS = 120;
/** How long a mood is held before it starts to let go. */
export const HOLD_MS = 4_000;
/** One time constant of the release: ~89 % released after 2 s. */
export const RELEASE_TAU_MS = 900;
/** Within this distance of the target, snap to it — an offset must reach *exactly* 0. */
export const SETTLE_EPSILON = 0.0005;
/** Longest step a single frame may apply, so a throttled tab does not jump the face. */
export const MAX_FRAME_MS = 100;

/** Where the expression is in its lifecycle (reported by {@link EmotionState.snapshot}). */
export type EmotionPhase = "idle" | "holding" | "releasing";

/** What the live protocol and the dev console read without touching internals. */
export interface EmotionSnapshot {
  /** The last `reply.mood` name received, `null` before the first one. */
  readonly mood: string | null;
  /** That event's intensity after clamping. */
  readonly intensity: number;
  readonly phase: EmotionPhase;
  /** The current offsets, every id in {@link PARAM_IDS}. */
  readonly values: Readonly<Partial<Record<ParamId, number>>>;
}

/**
 * One exponential-easing step, frame-rate independent.
 *
 * `easeTowards(current, target, 16.7, 120)` produces the same curve after 300 ms whether it ran in
 * 18 steps or in one: `1 − e^(−t/τ)` composes multiplicatively. That is the reason for the
 * exponential form rather than a fixed `lerp(0.1)` per frame, which would silently speed up on a
 * 144 Hz monitor.
 *
 * NaN-safe by construction, because one bad number must not poison the whole face:
 * - a non-finite `current` starts from 0,
 * - a non-finite `target`, `dtMs` or `tauMs` leaves the value untouched,
 * - `dtMs <= 0` (the same timestamp twice, or a clock that went backwards) moves nothing,
 * - `tauMs <= 0` means "instant".
 */
export function easeTowards(current: number, target: number, dtMs: number, tauMs: number): number {
  const from = Number.isFinite(current) ? current : 0;
  if (!Number.isFinite(target) || !Number.isFinite(dtMs) || !Number.isFinite(tauMs)) {
    return from;
  }
  if (dtMs <= 0) {
    return from;
  }
  if (tauMs <= 0) {
    return target;
  }
  return from + (target - from) * (1 - Math.exp(-dtMs / tauMs));
}

/**
 * Holds the current face and eases it toward the current mood's targets.
 *
 * One instance per overlay; `main.ts` feeds it `reply.mood` / `reply.error` and calls `update` once
 * per ticker frame. It owns no clock, no timer and no DOM, so it is exercised in `node` with a
 * made-up `nowMs` sequence.
 */
export class EmotionState {
  /** Current offset per id; the only mutable face state. */
  private readonly values = new Map<ParamId, number>();
  /** Where the current mood wants each id to be (empty while releasing to neutral). */
  private targets: Partial<Record<ParamId, number>> = {};
  private mood: string | null = null;
  private intensity = 0;
  private phase: EmotionPhase = "idle";
  private holdUntilMs = 0;
  private lastFrameMs: number | null = null;

  constructor() {
    for (const id of PARAM_IDS) {
      this.values.set(id, 0);
    }
  }

  /**
   * Applies one `reply.mood` (or the neutral reset for `reply.error`).
   *
   * Deliberately does **not** reset the current values: the easing starts from the face as it
   * stands, which is what makes a mood change mid-decay a blend instead of a cut.
   */
  setMood(mood: string, intensity: number, nowMs: number): void {
    this.mood = mood;
    this.intensity = clamp01(intensity);
    this.targets = computeTargets(mood, this.intensity);

    // A mood that asks for nothing (neutral, an unknown name, intensity 0) is not a four-second
    // pose of "zero": it is the *end* of an expression, so it relaxes on the release curve at once.
    const expresses = PARAM_IDS.some((id) => (this.targets[id] ?? 0) !== 0);
    this.phase = expresses ? "holding" : "releasing";
    // `nowMs` may be NaN if a caller forgot a clock; the hold then starts at the next frame.
    this.holdUntilMs = expresses && Number.isFinite(nowMs) ? nowMs + HOLD_MS : Number.NaN;
  }

  /** Advances the easing to `nowMs` and returns the offsets to `add` this frame. */
  update(nowMs: number): Partial<Record<ParamId, number>> {
    const now = Number.isFinite(nowMs) ? nowMs : (this.lastFrameMs ?? 0);
    const previous = this.lastFrameMs;
    this.lastFrameMs = now;

    // The first frame after construction has no interval to apply; the next one owns the step.
    const dtMs = previous === null ? 0 : Math.min(Math.max(now - previous, 0), MAX_FRAME_MS);

    if (this.phase === "holding") {
      // `holdUntilMs` is NaN only when `setMood` got a bad clock: treat that as "no hold".
      if (!Number.isFinite(this.holdUntilMs)) {
        this.holdUntilMs = now + HOLD_MS;
      }
      if (now >= this.holdUntilMs) {
        this.phase = "releasing";
        this.targets = {};
      }
    }

    const tau = this.phase === "releasing" ? RELEASE_TAU_MS : ATTACK_TAU_MS;
    let settled = true;

    for (const id of PARAM_IDS) {
      const target = this.targets[id] ?? 0;
      const current = this.values.get(id) ?? 0;
      const eased = easeTowards(current, target, dtMs, tau);
      const next = Math.abs(target - eased) < SETTLE_EPSILON ? target : toZero(eased);
      this.values.set(id, next);
      if (next !== target) {
        settled = false;
      }
    }

    if (this.phase === "releasing" && settled) {
      this.phase = "idle";
    }

    return this.sample();
  }

  /** Diagnostics for the live protocol: what she is meant to look like right now. */
  snapshot(): EmotionSnapshot {
    return {
      mood: this.mood,
      intensity: this.intensity,
      phase: this.phase,
      values: this.sample(),
    };
  }

  private sample(): Partial<Record<ParamId, number>> {
    const out: Partial<Record<ParamId, number>> = {};
    for (const id of PARAM_IDS) {
      out[id] = this.values.get(id) ?? 0;
    }
    return out;
  }
}

/** `-0` and `0` are the same offset but not the same value to `Object.is`; keep one spelling. */
function toZero(value: number): number {
  return value === 0 ? 0 : value;
}

/** Mirrors the clamp in `computeTargets`, for the snapshot's reported intensity. */
function clamp01(value: number): number {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.min(1, Math.max(0, value));
}
