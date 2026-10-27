/**
 * The avatar's cross-surface contract: the overlay's window label, the "re-read your config"
 * signal, and the closed model library.
 *
 * Shared because both sides of two seams need the same string and neither may import the other's
 * runtime: the settings window emits {@link AVATAR_CONFIG_EVENT} to {@link OVERLAY_WINDOW_LABEL}
 * (`tabs/avatar.ts`, node 9.2) and the overlay listens for it (`window-anchor.ts`, node 8.2),
 * while the Rust shell mirrors both names in `src-tauri/src/windows.rs`. A typo on either side
 * would be a silent no-op — the overlay would simply never re-read its settings.
 *
 * Deliberately free of Tauri imports: vitest runs in a `node` environment and this module is
 * imported by the overlay's model loader, which every overlay module may reach.
 */

/** `windows.rs`'s `OVERLAY_LABEL`; also the `windows` entry of `capabilities/overlay.json`. */
export const OVERLAY_WINDOW_LABEL = "overlay";

/**
 * "Re-read `avatar_config`" — mirrors `AVATAR_CONFIG_EVENT` in `src-tauri/src/windows.rs`.
 *
 * The payload is only the *reason*, never the values: the overlay re-reads the same projection it
 * read at boot, so the settings document stays the single source of truth (one parser, one set of
 * clamps). `"show"` comes from the shell when the window is revealed (a tray "Show avatar" is the
 * documented re-anchor), `"config"` from the Settings tab after a successful write.
 */
export const AVATAR_CONFIG_EVENT = "allice://avatar-config";

/** Why the overlay was asked to re-read its config. */
export type AvatarConfigReason = "show" | "config";

/**
 * The bundled model library: a closed list of one.
 *
 * The user's pack lives in-repo under `public/models/`; a "load any model" picker is explicitly out
 * of scope (licence, and it would make the app a Live2D "Expandable Application"). The paths are
 * also the only values `modelUrlFor` will accept, so a hand-edited `avatar.modelFile` can never
 * make the renderer fetch an arbitrary URL.
 */
export const MODEL_LIBRARY = [
  { id: "allice", label: "Allice", path: "/models/allice/allice.model3.json" },
] as const;
