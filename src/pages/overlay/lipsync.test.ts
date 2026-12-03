import { describe, expect, it } from "vitest";

import {
  DEADZONE,
  LipSync,
  MOUTH_GAIN,
  MOUTH_GAMMA,
  mouthOpenFor,
  RMS_SOURCE_MS,
  SILENCE_MS,
  SYNTHETIC_HZ,
  SYNTHETIC_WINDOW_MS,
  syntheticOpen,
} from "./lipsync";

/** One frame at 60 Hz. */
const FRAME_MS = 1000 / 60;
/** The real stream's cadence: `tts.rms` is published at ~20 Hz. */
const RMS_PERIOD_MS = 50;

interface FakeClock {
  readonly now: () => number;
  set(value: number): void;
  advance(dtMs: number): void;
}

function fakeClock(start = 0): FakeClock {
  let value = start;
  return {
    now: () => value,
    set(next) {
      value = next;
    },
    advance(dtMs) {
      value += dtMs;
    },
  };
}

/** A deterministic phase for the fallback, so a burst is reproducible in a test. */
function newLipSync(clock: FakeClock, phase = 0.37): LipSync {
  return new LipSync({ clock: clock.now, phase: () => phase });
}

describe("mouthOpenFor", () => {
  it("uses the documented curve constants", () => {
    expect(MOUTH_GAIN).toBe(3);
    expect(MOUTH_GAMMA).toBe(0.75);
    expect(DEADZONE).toBe(0.04);
  });

  it("matches the acceptance numbers for 0.1 and 0.2 RMS", () => {
    expect(mouthOpenFor(0.1)).toBeGreaterThanOrEqual(0.38);
    expect(mouthOpenFor(0.1)).toBeLessThanOrEqual(0.44);
    expect(mouthOpenFor(0.2)).toBeGreaterThanOrEqual(0.65);
    expect(mouthOpenFor(0.2)).toBeLessThanOrEqual(0.71);
    // 0.3^0.75 and 0.6^0.75, to 4 dp.
    expect(mouthOpenFor(0.1)).toBeCloseTo(0.4054, 4);
    expect(mouthOpenFor(0.2)).toBeCloseTo(0.6817, 4);
  });

  it("closes at 0 and opens fully at 1", () => {
    expect(mouthOpenFor(0)).toBe(0);
    expect(mouthOpenFor(1)).toBe(1);
  });

  it("is silent inside the dead zone", () => {
    expect(mouthOpenFor(DEADZONE)).toBe(0);
    expect(mouthOpenFor(0.039)).toBe(0);
    expect(mouthOpenFor(-0.3)).toBe(0);
    expect(mouthOpenFor(Number.NaN)).toBe(0);
    expect(mouthOpenFor(Number.POSITIVE_INFINITY)).toBe(0);
  });

  it("is monotone across the whole range, so louder is never narrower", () => {
    let previous = 0;
    for (let rms = 0; rms <= 1.0001; rms += 0.01) {
      const open = mouthOpenFor(rms);
      expect(open).toBeGreaterThanOrEqual(previous);
      expect(open).toBeLessThanOrEqual(1);
      previous = open;
    }
  });
});

describe("syntheticOpen", () => {
  it("bursts only while deltas are still arriving", () => {
    expect(syntheticOpen(0, 0, 0)).toBeGreaterThanOrEqual(0);
    expect(syntheticOpen(SYNTHETIC_WINDOW_MS, 0, 0)).toBe(0);
    expect(syntheticOpen(SYNTHETIC_WINDOW_MS + 1, 0, 0)).toBe(0);
    expect(syntheticOpen(10_000, 9_000, 0)).toBe(0);
  });

  it("moves at 4–6 Hz and dips closed between syllables", () => {
    const start = 1_000;
    const samples: number[] = [];
    // A fresh delta every millisecond isolates the waveform from the 400 ms burst window.
    for (let ms = 0; ms < 1_000; ms += 1) {
      samples.push(syntheticOpen(start + ms, start + ms, 0));
    }

    // Peaks per second: a carrier at SYNTHETIC_HZ produces one opening per period.
    let peaks = 0;
    for (let index = 1; index < samples.length - 1; index += 1) {
      if (samples[index] > samples[index - 1] && samples[index] >= samples[index + 1]) {
        peaks += 1;
      }
    }
    expect(SYNTHETIC_HZ).toBeGreaterThanOrEqual(4);
    expect(SYNTHETIC_HZ).toBeLessThanOrEqual(6);
    expect(peaks).toBeGreaterThanOrEqual(4);
    expect(peaks).toBeLessThanOrEqual(6);

    expect(Math.min(...samples)).toBeLessThan(0.05);
    expect(Math.max(...samples)).toBeGreaterThan(0.5);
  });

  it("is deterministic and phase-shiftable", () => {
    expect(syntheticOpen(1_234, 1_200, 0.25)).toBe(syntheticOpen(1_234, 1_200, 0.25));
    expect(syntheticOpen(1_234, 1_200, 0.25)).not.toBe(syntheticOpen(1_234, 1_200, 0.9));
  });

  it("is NaN-safe", () => {
    expect(syntheticOpen(Number.NaN, 0, 0)).toBe(0);
    expect(syntheticOpen(0, Number.NaN, 0)).toBe(0);
    expect(syntheticOpen(0, 0, Number.NaN)).toBe(0);
  });
});

describe("LipSync", () => {
  it("follows a 20 Hz rms stream and holds the last block between frames", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);
    const target = mouthOpenFor(0.2);

    let value = 0;
    for (let elapsed = 0; elapsed <= 200; elapsed += RMS_PERIOD_MS) {
      clock.set(elapsed);
      mouth.pushRms(0.2, elapsed);
      // Four render frames per rms block.
      for (let frame = 0; frame < 4; frame += 1) {
        clock.advance(FRAME_MS);
        value = mouth.update(clock.now());
        expect(value).toBeGreaterThanOrEqual(0);
        expect(value).toBeLessThanOrEqual(1);
      }
    }

    expect(value).toBeCloseTo(target, 2);
    expect(mouth.snapshot().source).toBe("rms");
  });

  it("tracks a syllable: 0.25 rms opens wider than 0.08 rms", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);
    // The overlay has been ticking since boot; the first rms frame arrives mid-stream.
    mouth.update(0);

    clock.set(10);
    mouth.pushRms(0.25, 0);
    clock.set(100);
    const loud = mouth.update(100);

    clock.set(110);
    mouth.pushRms(0.08, 0.1);
    clock.set(130);
    const quiet = mouth.update(130);

    expect(loud).toBeGreaterThan(quiet);
    expect(quiet).toBeGreaterThan(0);
  });

  it("closes at exactly 0 after 250 ms without a frame", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);
    mouth.update(0);

    clock.set(10);
    mouth.pushRms(0.5, 0);
    clock.set(FRAME_MS);
    expect(mouth.update(clock.now())).toBeGreaterThan(0);

    // 230 ms of silence: still open, on the release curve.
    clock.set(10 + SILENCE_MS - 20);
    expect(mouth.update(clock.now())).toBeGreaterThan(0);

    // The deadline: the mouth is shut, exactly.
    clock.set(10 + SILENCE_MS);
    expect(mouth.update(clock.now())).toBe(0);
    expect(SILENCE_MS).toBe(250);
  });

  it("holds the last target across one late frame instead of easing shut", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);
    mouth.update(0);

    clock.set(10);
    mouth.pushRms(0.5, 0);
    clock.set(70);
    const open = mouth.update(70);
    expect(open).toBeGreaterThan(0.5);

    // 150 ms of nothing — under the silence deadline, but well past one block. A late frame
    // must not ease the jaw shut and back open mid-word: the target holds until the deadline.
    clock.set(220);
    const held = mouth.update(220);
    expect(held).toBeGreaterThan(0.8);

    clock.set(10 + SILENCE_MS + 1);
    expect(mouth.update(clock.now())).toBe(0);
  });

  it("closes on tts.end on the same frame, and does not reopen from stale input", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);
    mouth.update(0);

    clock.set(10);
    mouth.noteDelta(10);
    mouth.pushRms(0.5, 0);
    clock.set(FRAME_MS);
    expect(mouth.update(clock.now())).toBeGreaterThan(0);

    mouth.closeNow();
    clock.advance(FRAME_MS);
    expect(mouth.update(clock.now())).toBe(0);

    // A delta that was already in flight must not resurrect the fallback.
    mouth.noteDelta(clock.now());
    mouth.closeNow();
    clock.advance(FRAME_MS);
    expect(mouth.update(clock.now())).toBe(0);
    expect(mouth.snapshot().source).toBe("closed");
  });

  it("oscillates on reply.delta when there is no rms, then closes after 250 ms", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);
    const samples: number[] = [];

    for (let elapsed = 0; elapsed <= 1_200; elapsed += 60) {
      clock.set(elapsed);
      mouth.noteDelta(elapsed);
      for (let frame = 0; frame < 4; frame += 1) {
        clock.advance(FRAME_MS * 0.8);
        samples.push(mouth.update(clock.now()));
      }
    }

    expect(mouth.snapshot().source).toBe("synthetic");
    expect(Math.max(...samples)).toBeGreaterThan(0.35);
    expect(Math.min(...samples)).toBeLessThan(0.25);
    // A rhythm, not a plateau: several distinct openings per second.
    expect(new Set(samples.map((value) => value.toFixed(2))).size).toBeGreaterThan(10);

    // The last delta was at 1 200 ms; 250 ms later the mouth is shut.
    clock.set(1_200 + SILENCE_MS);
    expect(mouth.update(clock.now())).toBe(0);
  });

  it("yields to a fresh rms frame within one frame", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);

    for (let elapsed = 0; elapsed <= 1_100; elapsed += 60) {
      clock.set(elapsed);
      mouth.noteDelta(elapsed);
      mouth.update(elapsed + 5);
    }
    expect(mouth.snapshot().source).toBe("synthetic");

    clock.set(1_200);
    mouth.pushRms(0.2, 0);
    expect(mouth.snapshot().source).toBe("rms");

    clock.set(1_200 + FRAME_MS);
    const first = mouth.update(clock.now());
    expect(first).toBeGreaterThan(0);
    expect(first).toBeGreaterThan(mouthOpenFor(0.2) * 0.25);

    // Three frames of attack (tau 40 ms) is most of the way there.
    clock.set(1_200 + 3 * FRAME_MS);
    expect(mouth.update(clock.now())).toBeGreaterThan(mouthOpenFor(0.2) * 0.8);
  });

  it("stops trusting rms after one second and hands the mouth to the fallback", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);

    clock.set(0);
    mouth.pushRms(0.3, 0);
    clock.set(100);
    mouth.update(clock.now());
    expect(mouth.snapshot().source).toBe("rms");

    clock.set(RMS_SOURCE_MS - 1);
    expect(mouth.snapshot().source).toBe("rms");

    mouth.noteDelta(RMS_SOURCE_MS - 50);
    clock.set(RMS_SOURCE_MS + 1);
    expect(RMS_SOURCE_MS).toBe(1_000);
    expect(mouth.snapshot().source).toBe("synthetic");
  });

  it("stays shut with no input at all, and reports closed", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);

    clock.set(5_000);
    expect(mouth.update(5_000)).toBe(0);
    expect(mouth.snapshot()).toEqual({
      open: 0,
      source: "closed",
      rmsAgeMs: null,
      deltaAgeMs: null,
      audioMs: null,
    });
  });

  it("keeps the frame's audio clock for diagnostics, not for the timeouts", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);

    // A production frame carries `t` in seconds since `tts.start`, i.e. a *small* number while the
    // page clock is huge — the trap that would make every frame look stale to a naive timeout.
    clock.set(48_000);
    mouth.update(48_000);
    mouth.pushRms(0.2, 1_250);

    expect(mouth.snapshot().audioMs).toBe(1_250);
    expect(mouth.snapshot().rmsAgeMs).toBe(0);
    expect(mouth.snapshot().source).toBe("rms");

    clock.set(48_000 + FRAME_MS);
    expect(mouth.update(clock.now())).toBeGreaterThan(0);
  });

  it("ignores a NaN frame value without opening the mouth", () => {
    const clock = fakeClock();
    const mouth = newLipSync(clock);

    clock.set(0);
    mouth.pushRms(Number.NaN, Number.NaN);
    clock.set(FRAME_MS);
    expect(mouth.update(clock.now())).toBe(0);
    // The frame still counts as activity: the source is rms, the mouth is just shut.
    expect(mouth.snapshot().source).toBe("rms");
  });
});
