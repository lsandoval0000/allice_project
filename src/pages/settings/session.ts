/**
 * One loaded settings document for the settings window.
 *
 * The session owns the in-memory snapshot: a change is written first and only published to
 * readers afterwards, so a failed write can never leave the UI showing a value that is not
 * on disk.
 */

import {
  loadSettings,
  persistSettings,
  type Settings,
  type SettingsOrigin,
} from "../../shared/settings";

export interface SettingsSession {
  readonly settings: Settings;
  /** Absolute path of the document (`%APPDATA%\Allice\settings.json`). */
  readonly path: string;
  readonly origin: SettingsOrigin;
  readonly writable: boolean;
  readonly quarantinedFile: string | null;
  readonly problem: string | null;
  /** Persists `next`, then makes it the current snapshot. Rejects if the write fails. */
  persist(next: Settings): Promise<void>;
}

/** Loads (and on first run creates) the settings document. */
export async function openSettingsSession(): Promise<SettingsSession> {
  const loaded = await loadSettings();
  let current = loaded.settings;

  return {
    get settings() {
      return current;
    },
    path: loaded.path,
    origin: loaded.origin,
    writable: loaded.writable,
    quarantinedFile: loaded.quarantinedFile,
    problem: loaded.problem,
    async persist(next) {
      if (!loaded.writable) {
        throw new Error("The settings file is read-only; nothing was saved.");
      }
      await persistSettings(next, loaded.path);
      current = next;
    },
  };
}
