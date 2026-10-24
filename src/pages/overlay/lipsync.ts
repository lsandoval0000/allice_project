/**
 * Lip sync: two sources, one mouth.
 *
 * `ParamMouthOpenY` has exactly one owner (the Blueprint's parameter table), and this module is it.
 * `main.ts` writes the returned value with `ParamAccess.set` — an absolute, sticky write — because
 * the pack's `LipSync` group is an empty id list (R-003), so the engine's own lip sync iterates
 * nothing and the parameter would otherwise sit at whatever an expression last left it at.
 *
 * **Source 1 — `tts.rms`.** The voice loop publishes the played amplitude of every 50 ms block at
 * ~20 Hz (`core/allice_core/ipc/events.py`). `mouthOpenFor` turns RMS into an opening with a gain
 * and a gamma:
 *
 *     open = ((clamp01(rms) × 3)^0.75)   for rms > 0.04, else 0
 *
 * The gain is what makes ordinary speech visible: a normal speaking RMS sits around 0.05–0.25, so
 * without it the mouth would move in the bottom tenth of its range. The gamma bends the top down so
 * loud syllables do not clamp to a permanently wide-open mouth. Measured against the acceptance
 * numbers: `mouthOpenFor(0.1) = 0.4054`, `mouthOpenFor(0.2) = 0.6817`, `mouthOpenFor(1) = 1`.
 * The dead zone keeps room noise (and the silence between words) from buzzing her lips.
 *
 * **Source 2 — `reply.delta` (the fallback).** With the voice loop disabled there are no rms frames
 * at all, but text still streams. Deltas are an *envelope*, not samples: the plan's rule is a
 * speech-like 4–6 Hz burst for as long as deltas keep arriving, so the mouth moves while she is
 * being "read" and stops when the text does. `syntheticOpen` is a function of the wall clock and the
 * last delta only, so it is deterministic and testable, and it cannot fight the real signal: the
 * source selector prefers rms whenever a frame arrived in the last second.
 *
 * **Closing.** One deadline covers both sources and both acceptance criteria: with no *input* for
 * {@link SILENCE_MS} (250 ms — no rms frame, or no delta) the mouth is forced to 0. The release EMA
 * would leave ~12 % behind at that point, and 12 % of an open mouth reads as a stuck jaw, so the
 * deadline snaps. That is also why node 6.2's "closes ≤300 ms after the last delta" holds while its
 * burst window is 400 ms: the window bounds the *oscillator*, the deadline bounds the *mouth*.
 * `tts.end` closes on the spot, for the case where playback was cut short.
 *
 * **Clock.** `t` in `tts.rms` is the audio clock — seconds since `tts.start` — not the page clock.
 * Mixing the two is the one trap this file exists to avoid: `performance.now()` is thousands of
 * milliseconds, so `now - t*1000` would look like hours and the synthetic fallback would win every
 * frame. The audio clock is kept for diagnostics (and to notice a restarted playback clock); every
 * timeout here uses the *arrival* clock, read from the injectable `clock`.
 */

import { easeTowards } from "./emotion-state";

/** Turns a typical speaking RMS into a visible opening. */
export const MOUTH_GAIN = 3.0;
/** `< 1` bends loud passages down; the curve stays monotone, so louder is still wider. */
export const MOUTH_GAMMA = 0.75;
/** Below this RMS the mouth is shut — room tone and the gaps between words. */
export const DEADZONE = 0.04;

/** One time constant for opening: 40 ms is one rms block, so a syllable lands within one block. */
export const ATTACK_TAU_MS = 40;
/** Closing is slower than opening — a mouth that snaps shut between blocks chatters. */
export const RELEASE_TAU_MS = 120;
/** No input for this long → the mouth is 0, guaranteed (node 6.1 and 6.2). */
export const SILENCE_MS = 250;
/**
 * How long one rms frame is held as the target. The stream is ~20 Hz (50 ms), so this covers a late
 * frame without holding a stale value open; past it the mouth releases even mid-stream.
 */
export const RMS_HOLD_MS = 90;
/** A frame older than this means the voice loop is not driving the mouth any more. */
export const RMS_SOURCE_MS = 1_000;
/** The fallback's syllable rate — inside the plan's 4–6 Hz. */
export const SYNTHETIC_HZ = 4.7;
/** A burst never outlives this long after the last delta. */
export const SYNTHETIC_WINDOW_MS = 400;
/** A slow amplitude wobble so consecutive bursts do not look like the same metronome. */
export const SYNTHETIC_WOBBLE_HZ = 1.1;
/** Within this distance of a target the value snaps, so "closed" is exactly 0. */
export const SETTLE_EPSILON = 0.001;
/** Longest step one frame may apply (a throttled window must not jump the jaw). */
export const MAX_FRAME_MS = 100;

/** Which signal is moving the mouth right now. */
export type MouthSource = "rms" | "synthetic" | "closed";

/** The observed state, for the live protocol and the dev console. */
export interface LipSyncSnapshot {
  readonly open: number;
  readonly source: MouthSource;
  /** Milliseconds since the last rms frame arrived, `null` if none ever did. */
  readonly rmsAgeMs: number | null;
  /** Milliseconds since the last delta arrived, `null` if none ever did. */
  readonly deltaAgeMs: number | null;
  /** The last `tts.rms` audio position, in milliseconds since `tts.start`. */
  readonly audioMs: number | null;
}

export interface LipSyncOptions {
  /** Arrival clock; defaults to `performance.now`. Tests inject a fake. */
  readonly clock?: () => number;
  /** Entropy for the fallback's phase; defaults to `Math.random`. */
  readonly phase?: () => number;
}

/**
 * The RMS → opening curve.
 *
 * Monotone on `0…1` (a product by a positive gain, a power with a positive exponent and a clamp are
 * all monotone), `0` at and below the dead zone, exactly `1` at `1`. Non-finite input is silence.
 */
export function mouthOpenFor(rms: number): number {
  const value = clamp01(rms);
  if (value <= DEADZONE) {
    return 0;
  }
  return clamp01(clamp01(value * MOUTH_GAIN) ** MOUTH_GAMMA);
}

/**
 * The fallback rhythm: a 4–6 Hz burst while deltas are still arriving, then 0.
 *
 * `phaseOffset` (seconds) shifts the waveform so two bursts, or two launches, do not look identical.
 * The shape is a carrier at {@link SYNTHETIC_HZ} times a slow (1.1 Hz) amplitude wobble, which gives
 * roughly 5 openings per second — a syllable rhythm rather than a buzz — and dips to fully closed at
 * the bottom of each cycle, as speech does. The window is hard: at/after
 * {@link SYNTHETIC_WINDOW_MS} this returns 0, whatever the phase.
 */
export function syntheticOpen(nowMs: number, lastDeltaMs: number, phaseOffset: number): number {
  const since = nowMs - lastDeltaMs;
  if (
    !Number.isFinite(since) ||
    since < 0 ||
    since >= SYNTHETIC_WINDOW_MS ||
    !Number.isFinite(nowMs) ||
    !Number.isFinite(phaseOffset)
  ) {
    return 0;
  }

  const t = nowMs / 1000 + phaseOffset;
  const carrier = 0.5 + 0.5 * Math.sin(2 * Math.PI * SYNTHETIC_HZ * t);
  const wobble = 0.65 + 0.35 * (0.5 + 0.5 * Math.sin(2 * Math.PI * SYNTHETIC_WOBBLE_HZ * t + 1.7));
  return clamp01(carrier * wobble);
}

/**
 * The mouth: an asymmetric EMA over whichever source currently owns it.
 *
 * One instance per overlay. `main.ts` calls `pushRms` from the SSE handler, `noteDelta` from
 * `reply.delta`, `closeNow` from `tts.end`, and `update` once per ticker frame — the returned value
 * is written straight into `ParamMouthOpenY` with `set`.
 */
export class LipSync {
  private readonly clock: () => number;
  private readonly phaseOf: () => number;

  /** The value the mouth is at, `0…1`; the only piece of state the renderer consumes. */
  private value = 0;
  /** The opening the newest rms frame asked for, held for {@link RMS_HOLD_MS}. */
  private rmsTarget = 0;
  /** When the newest rms frame *arrived* (page clock), not the audio position it carried. */
  private lastRmsAt: number | null = null;
  /** When the newest delta arrived (page clock). */
  private lastDeltaAt: number | null = null;
  /** The newest frame's audio position, for diagnostics and playback-clock restarts. */
  private audioMs: number | null = null;
  private lastUpdateAt: number | null = null;
  /** Phase offset (seconds) for the current fallback burst. */
  private phase = 0;

  constructor(options: LipSyncOptions = {}) {
    this.clock = options.clock ?? (() => performance.now());
    this.phaseOf = options.phase ?? Math.random;
  }

  /**
   * Records one `tts.rms` frame.
   *
   * `tMs` is the frame's audio position (`t` seconds × 1000) and is **not** used for the timeouts:
   * it counts from `tts.start`, while the deadlines are measured against the page clock. It is kept
   * because a playback clock that goes backwards means a new turn started, which is the moment to
   * give the fallback a fresh phase.
   */
  pushRms(value: number, tMs: number): void {
    this.rmsTarget = mouthOpenFor(value);
    this.lastRmsAt = this.clock();

    if (Number.isFinite(tMs)) {
      if (this.audioMs !== null && tMs < this.audioMs) {
        this.phase = this.randomPhase();
      }
      this.audioMs = tMs;
    }
  }

  /**
   * Records one `reply.delta` — text is still arriving, so the fallback has something to follow.
   *
   * A delta after a lull starts a new burst; the oscillator gets a fresh phase so two answers do not
   * move the mouth in lockstep.
   */
  noteDelta(nowMs: number = this.clock()): void {
    const at = Number.isFinite(nowMs) ? nowMs : this.clock();
    if (this.lastDeltaAt === null || at - this.lastDeltaAt >= SYNTHETIC_WINDOW_MS) {
      this.phase = this.randomPhase();
    }
    this.lastDeltaAt = at;
  }

  /** `tts.end` (or a barge-in): shut the mouth now and forget the input, so it cannot reopen. */
  closeNow(): void {
    this.value = 0;
    this.rmsTarget = 0;
    this.lastRmsAt = null;
    this.lastDeltaAt = null;
    this.audioMs = null;
  }

  /** Advances the mouth to `nowMs` and returns the value to write into `ParamMouthOpenY`. */
  update(nowMs: number): number {
    const now = Number.isFinite(nowMs) ? nowMs : (this.lastUpdateAt ?? 0);
    const previous = this.lastUpdateAt;
    this.lastUpdateAt = now;
    const dtMs = previous === null ? 0 : Math.min(Math.max(now - previous, 0), MAX_FRAME_MS);

    const source = this.sourceAt(now);
    let target = 0;
    let closed = false;

    if (source === "rms") {
      const age = now - (this.lastRmsAt ?? now);
      if (age >= SILENCE_MS) {
        // No frame for a quarter second: the voice is not moving her any more, and a stuck-open
        // mouth is the one failure a viewer notices. This is the node 6.1 acceptance.
        closed = true;
      } else if (age <= RMS_HOLD_MS) {
        target = this.rmsTarget;
      }
    } else if (source === "synthetic") {
      const age = now - (this.lastDeltaAt ?? now);
      if (age >= SILENCE_MS) {
        // The text stopped 250 ms ago; the burst window is 400 ms but the mouth closes here.
        closed = true;
      } else {
        target = syntheticOpen(now, this.lastDeltaAt ?? now, this.phase);
      }
    } else {
      closed = true;
    }

    if (closed) {
      this.value = 0;
      return this.value;
    }

    const tau = target > this.value ? ATTACK_TAU_MS : RELEASE_TAU_MS;
    const eased = easeTowards(this.value, target, dtMs, tau);
    const next = Math.abs(target - eased) < SETTLE_EPSILON ? target : eased;
    this.value = clamp01(next === 0 ? 0 : next);
    return this.value;
  }

  /** Diagnostics for the live protocol: what is driving the mouth, and how stale the input is. */
  snapshot(nowMs: number = this.clock()): LipSyncSnapshot {
    return {
      open: this.value,
      source: this.sourceAt(nowMs),
      rmsAgeMs: this.lastRmsAt === null ? null : nowMs - this.lastRmsAt,
      deltaAgeMs: this.lastDeltaAt === null ? null : nowMs - this.lastDeltaAt,
      audioMs: this.audioMs,
    };
  }

  /**
   * rms wins while a frame is fresh (≤ {@link RMS_SOURCE_MS}), then the fallback gets the mouth if
   * text is flowing. "A fresh rms frame always wins" is this ordering and nothing else: the very
   * next `update` after `pushRms` reads `"rms"`.
   */
  private sourceAt(nowMs: number): MouthSource {
    if (this.lastRmsAt !== null && nowMs - this.lastRmsAt <= RMS_SOURCE_MS) {
      return "rms";
    }
    if (this.lastDeltaAt !== null && nowMs - this.lastDeltaAt < SYNTHETIC_WINDOW_MS) {
      return "synthetic";
    }
    return "closed";
  }

  /** A phase in seconds; kept finite even if the injected entropy is not. */
  private randomPhase(): number {
    const value = this.phaseOf();
    return Number.isFinite(value) ? value : 0;
  }
}

/** `0…1`, with anything that is not a finite number treated as 0. */
function clamp01(value: number): number {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.min(1, Math.max(0, value));
}
