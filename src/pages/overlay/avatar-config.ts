/**
 * The `avatar` values the overlay needs, as delivered by the shell.
 *
 * The overlay never reads `settings.json` and has no `store:*` capability: the shell owns the
 * document, and one small command (`avatar_config` in `src-tauri/src/settings.rs`) projects the
 * section over IPC — the same split `triggers::configured_binding` already uses for
 * `voice.hotkey`. That keeps a single parser (and a single set of clamps) for the document.
 *
 * `avatar.scale` is the only value node 4.2 uses; `roam` and `roamIntervalSec` travel in the
 * same snapshot so node 8 does not need a second round-trip or a second command.
 */

export interface AvatarConfig {
  /** Multiplier on the fit, `0.1…10`; see `placeAvatar`. */
  readonly scale: number;
  readonly roam: boolean;
  readonly roamIntervalSec: number;
}

/** Must match `AvatarConfig::default()` in `src-tauri/src/settings.rs`. */
export const AVATAR_CONFIG_DEFAULTS: AvatarConfig = {
  scale: 1,
  roam: false,
  roamIntervalSec: 300,
};

/** Must match `AVATAR_SCALE_MIN` / `AVATAR_SCALE_MAX` (and `shared/settings.ts`). */
export const AVATAR_SCALE_MIN = 0.1;
export const AVATAR_SCALE_MAX = 10;
/** Must match `AVATAR_ROAM_INTERVAL_MIN_SEC` / `..._MAX_SEC` (and `shared/settings.ts`). */
export const AVATAR_ROAM_INTERVAL_MIN_SEC = 5;
export const AVATAR_ROAM_INTERVAL_MAX_SEC = 86_400;

/**
 * Normalises whatever the command returned.
 *
 * The Rust side already clamps, so this is defence in depth for the one case it cannot cover:
 * an overlay page opened against a shell that does not have the command (a stale dev build), or
 * a hand-edited settings file the Rust projection had to guess at. It never throws — a bad
 * value must not cost the user her avatar.
 */
export function normaliseAvatarConfig(value: unknown): AvatarConfig {
  const record =
    typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
  return {
    scale: numberOr(record.scale, AVATAR_CONFIG_DEFAULTS.scale, AVATAR_SCALE_MIN, AVATAR_SCALE_MAX),
    roam: typeof record.roam === "boolean" ? record.roam : AVATAR_CONFIG_DEFAULTS.roam,
    roamIntervalSec: numberOr(
      record.roamIntervalSec,
      AVATAR_CONFIG_DEFAULTS.roamIntervalSec,
      AVATAR_ROAM_INTERVAL_MIN_SEC,
      AVATAR_ROAM_INTERVAL_MAX_SEC,
    ),
  };
}

/** Reads the snapshot; any failure (no Tauri host, missing command) falls back to defaults. */
export async function readAvatarConfig(): Promise<AvatarConfig> {
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return normaliseAvatarConfig(await invoke<unknown>("avatar_config"));
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    console.warn(`[allice] avatar settings unavailable (${detail}); using defaults`);
    return { ...AVATAR_CONFIG_DEFAULTS };
  }
}

/** Mirrors `numberOr` in `src/shared/settings.ts`: mistyped or non-finite means "default". */
function numberOr(value: unknown, fallback: number, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return fallback;
  }
  return Math.min(max, Math.max(min, value));
}
