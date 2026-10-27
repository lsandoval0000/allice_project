/**
 * The `avatar` values the overlay needs, as delivered by the shell.
 *
 * The overlay never reads `settings.json` and has no `store:*` capability: the shell owns the
 * document, and one small command (`avatar_config` in `src-tauri/src/settings.rs`) projects the
 * section over IPC — the same split `triggers::configured_binding` already uses for
 * `voice.hotkey`. That keeps a single parser (and a single set of clamps) for the document.
 *
 * All four values travel in one snapshot: `scale` resizes the model on the stage, `opacity` is the
 * stage alpha (there is no idle fade any more — R-005), `monitor` is where the window anchors, and
 * `modelFile` picks the bundled model. `enabled` stays in the document but is not projected: the
 * overlay's lifetime is the tray's business, not a switch inside the page.
 */

export interface AvatarConfig {
  /** Multiplier on the fit, `0.1…10`; see `placeAvatar`. */
  readonly scale: number;
  /** Stage alpha, `0…1`, applied to `app.stage.alpha`. */
  readonly opacity: number;
  /** Saved monitor device name; `null` means the primary monitor. */
  readonly monitor: string | null;
  /** Bundled model file the user picked; `null` means the renderer's default. */
  readonly modelFile: string | null;
}

/** Must match `AvatarConfig::default()` in `src-tauri/src/settings.rs`. */
export const AVATAR_CONFIG_DEFAULTS: AvatarConfig = {
  scale: 1,
  opacity: 1,
  monitor: null,
  modelFile: null,
};

/** Must match `AVATAR_SCALE_MIN` / `AVATAR_SCALE_MAX` (and `shared/settings.ts`). */
export const AVATAR_SCALE_MIN = 0.1;
export const AVATAR_SCALE_MAX = 10;
/** Must match `AVATAR_OPACITY_MIN` / `AVATAR_OPACITY_MAX` (and `shared/settings.ts`). */
export const AVATAR_OPACITY_MIN = 0;
export const AVATAR_OPACITY_MAX = 1;
/** Must match `AVATAR_MONITOR_MAX_LEN` in `src-tauri/src/settings.rs`. */
export const AVATAR_MONITOR_MAX_LENGTH = 260;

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
    opacity: numberOr(
      record.opacity,
      AVATAR_CONFIG_DEFAULTS.opacity,
      AVATAR_OPACITY_MIN,
      AVATAR_OPACITY_MAX,
    ),
    monitor: textOrNull(record.monitor),
    modelFile: textOrNull(record.modelFile),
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

/**
 * Mirrors `monitorOr` in `src/shared/settings.ts` for the two textual fields: a blank or mistyped
 * value means "unset", and the length bound matches the one the document is written with.
 */
function textOrNull(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const text = value.trim();
  return text.length === 0 ? null : text.slice(0, AVATAR_MONITOR_MAX_LENGTH);
}
