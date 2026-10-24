/**
 * Mood → face: the table, and the pure function that scales it by the event's intensity.
 *
 * Everything here is an **additive offset** (`ParamAccess.add`), never an absolute value. Three
 * reasons, all of them measured on this stack (node 4.2, R-003):
 * - `CubismBreath` writes `ParamAngleX/Y/Z` and `ParamBodyAngleX` additively every frame, so an
 *   absolute write would fight it and flicker. Offsets ride on top of the breath.
 * - `CubismEyeBlink` *sets* `ParamEyeLOpen`/`ParamEyeROpen` every frame, so an emotion that wrote
 *   them would be erased between frames — which is why neither id exists in {@link ParamId}.
 * - `ParamMouthOpenY` belongs to lip sync alone (node 6, `ParamAccess.set`); the mouth-open amount
 *   follows the voice, not the mood. It is deliberately absent here too.
 *
 * `ParamMouthForm` is the opposite: smile/frown *is* mood, so it lives in this table and lip sync
 * must never touch it.
 *
 * The vocabulary mirrors `core/allice_core/llm/mood.py` (`MOODS` there is the whitelist the backend
 * already applies, lowercased). This module stays strict: an unknown name maps to no expression at
 * all rather than fuzzy-matching, because a wrong face is worse than no face.
 */

/**
 * The parameters mood is allowed to drive, in table order.
 *
 * Declared as a runtime array so {@link EmotionState} can iterate exactly the ids this module owns
 * (a settled mood has to be able to return *every* channel to zero, including one a previous mood
 * raised). `ParamId` is derived from it, so the type and the runtime list cannot drift.
 *
 * Not here on purpose: `ParamEyeLOpen`, `ParamEyeROpen` (engine blink owns them),
 * `ParamMouthOpenY` (lip sync owns it), `ParamBreath` (engine breath owns it) and
 * `ParamEyeBallX/Y` (engine focus; a click-through window has no pointer to follow).
 */
export const PARAM_IDS = [
  "ParamBrowLY",
  "ParamBrowRY",
  "ParamBrowLForm",
  "ParamBrowRForm",
  "ParamMouthForm",
  "ParamCheek",
  "ParamAngleX",
  "ParamAngleY",
  "ParamAngleZ",
  "ParamBodyAngleX",
  "ParamBodyAngleZ",
] as const;

export type ParamId = (typeof PARAM_IDS)[number];

/** The backend's whitelist (`core/allice_core/llm/mood.py`), lowercased on the wire. */
export type Mood = "neutral" | "happy" | "sad" | "angry" | "surprised" | "anxious" | "excited";

/**
 * The Blueprint table ("Mood → parameter table"), verbatim.
 *
 * Every row is **complete** — all of {@link PARAM_IDS}, zeros included — rather than a sparse
 * object of only the non-zero cells. A complete row makes "what a mood means" one fact instead of
 * two ("what it raises" plus "what the previous mood has to give back"), so a mood change can never
 * leave a stale offset behind on a channel the new mood says nothing about. Zero entries cost
 * nothing at the facade: `ParamAccess.add` returns before resolving the id when the value is 0.
 *
 * Signs are the author's rig, not a convention: `ParamAngleY` is head pitch (negative = looking
 * down) and `ParamBrowLForm/RForm` are brow *shape* (negative = angled inward/down). Node 5.2
 * verified the calibration on the live model; see the worklog if a cell ever needs flipping.
 */
export const MOOD_TARGETS: Record<Mood, Partial<Record<ParamId, number>>> = {
  neutral: {
    ParamBrowLY: 0,
    ParamBrowRY: 0,
    ParamBrowLForm: 0,
    ParamBrowRForm: 0,
    ParamMouthForm: 0,
    ParamCheek: 0,
    ParamAngleX: 0,
    ParamAngleY: 0,
    ParamAngleZ: 0,
    ParamBodyAngleX: 0,
    ParamBodyAngleZ: 0,
  },
  happy: {
    ParamBrowLY: 0.35,
    ParamBrowRY: 0.35,
    ParamBrowLForm: 0.25,
    ParamBrowRForm: 0.25,
    ParamMouthForm: 0.8,
    ParamCheek: 0.4,
    ParamAngleX: 2.0,
    ParamAngleY: 0,
    ParamAngleZ: 3.0,
    ParamBodyAngleX: 0,
    ParamBodyAngleZ: 1.0,
  },
  sad: {
    ParamBrowLY: -0.55,
    ParamBrowRY: -0.55,
    ParamBrowLForm: -0.5,
    ParamBrowRForm: -0.5,
    ParamMouthForm: -0.9,
    ParamCheek: 0,
    ParamAngleX: -4.0,
    ParamAngleY: -6.0,
    ParamAngleZ: -2.0,
    ParamBodyAngleX: 0,
    ParamBodyAngleZ: -2.0,
  },
  angry: {
    ParamBrowLY: -0.7,
    ParamBrowRY: -0.7,
    ParamBrowLForm: -0.8,
    ParamBrowRForm: -0.8,
    ParamMouthForm: -0.6,
    ParamCheek: 0.5,
    ParamAngleX: 1.0,
    ParamAngleY: 2.0,
    ParamAngleZ: 1.0,
    ParamBodyAngleX: 0,
    ParamBodyAngleZ: 2.0,
  },
  surprised: {
    ParamBrowLY: 0.9,
    ParamBrowRY: 0.9,
    ParamBrowLForm: 0.6,
    ParamBrowRForm: 0.6,
    ParamMouthForm: 0,
    ParamCheek: 0,
    ParamAngleX: 0,
    ParamAngleY: -3.0,
    ParamAngleZ: 0,
    ParamBodyAngleX: 0,
    ParamBodyAngleZ: 0,
  },
  anxious: {
    ParamBrowLY: -0.4,
    ParamBrowRY: -0.4,
    ParamBrowLForm: -0.3,
    ParamBrowRForm: -0.3,
    ParamMouthForm: -0.4,
    ParamCheek: 0.2,
    ParamAngleX: -2.0,
    ParamAngleY: -2.0,
    ParamAngleZ: -1.5,
    ParamBodyAngleX: 0,
    ParamBodyAngleZ: -1.0,
  },
  excited: {
    ParamBrowLY: 0.5,
    ParamBrowRY: 0.5,
    ParamBrowLForm: 0.4,
    ParamBrowRForm: 0.4,
    ParamMouthForm: 0.9,
    ParamCheek: 0.7,
    ParamAngleX: 3.0,
    ParamAngleY: 2.0,
    ParamAngleZ: 4.0,
    ParamBodyAngleX: 0,
    ParamBodyAngleZ: 1.5,
  },
};

/**
 * The offsets one `reply.mood` asks for: the row multiplied by the clamped intensity.
 *
 * - Unknown mood → `{}` (no expression; the state machine eases whatever is on the face back to 0).
 * - Intensity is clamped to `0…1`; a negative, `NaN` or infinite value counts as **0**, so a
 *   mangled event can never jolt the face.
 * - Values are rounded to 4 dp: the product `0.35 × 0.8` is `0.28000000000000003` in binary
 *   floating point, and a test that has to spell that out is testing IEEE-754, not the mood.
 */
export function computeTargets(mood: string, intensity: number): Partial<Record<ParamId, number>> {
  const row = rowFor(mood);
  if (row === null) {
    return {};
  }

  const factor = clamp01(intensity);
  const targets: Partial<Record<ParamId, number>> = {};
  for (const id of PARAM_IDS) {
    const offset = row[id];
    if (offset !== undefined) {
      targets[id] = round4(offset * factor);
    }
  }
  return targets;
}

/** The row for exactly this name, or `null`; `Object.hasOwn` keeps `"constructor"` out. */
function rowFor(mood: string): Partial<Record<ParamId, number>> | null {
  return Object.hasOwn(MOOD_TARGETS, mood) ? MOOD_TARGETS[mood as Mood] : null;
}

/** `0…1`, with anything that is not a finite number treated as 0. */
function clamp01(value: number): number {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.min(1, Math.max(0, value));
}

/** Four decimal places, and never `-0` (which `Object.is` and `toEqual` distinguish from `0`). */
function round4(value: number): number {
  const rounded = Math.round(value * 10_000) / 10_000;
  return rounded === 0 ? 0 : rounded;
}
