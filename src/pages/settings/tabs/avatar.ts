/**
 * Avatar tab: the bundled model, the monitor she is anchored to, her scale and her opacity.
 *
 * Four controls and no Save button — the same contract as the Voice and Models tabs: a change is
 * written first and rolled back with an error toast when the write fails, so what the tab shows is
 * always what is on disk. `avatar.enabled` stays in the document but has no control here: the
 * overlay's lifetime belongs to the tray, not to a switch inside the page (R-005).
 *
 * A successful write is also handed to the overlay as {@link AVATAR_CONFIG_EVENT} with the reason
 * `"config"`. The event carries no values on purpose — the overlay re-reads the same
 * `avatar_config` projection it reads at boot, so the document stays the single source of truth for
 * the clamps. It is the only path that reaches her without a restart: scale and opacity apply in
 * place, a monitor change re-anchors the window within a couple of seconds, and a model change is
 * picked up the next time the overlay opens (the renderer loads its model once, at boot).
 *
 * The monitor picker survives both failure modes the placement contract names: a saved monitor that
 * is no longer attached is shown once as "(not connected)" with a note naming the primary
 * fallback, and a monitor list that cannot be read leaves the picker usable — only "Primary
 * monitor" — with a note naming the failure. The tab never computes geometry: `avatar.monitor` is a
 * device name, and the overlay's `monitor-placement.ts` is the one owner of the maths.
 */

import { AVATAR_CONFIG_EVENT, MODEL_LIBRARY, OVERLAY_WINDOW_LABEL } from "../../../shared/avatar";
import type { Settings } from "../../../shared/settings";
import { h, messageOf, paintStatus, toast } from "../dom";
import type { SettingsSession } from "../session";

/** One option of either picker. */
export interface PickerOption {
  readonly value: string;
  readonly label: string;
}

/** A monitor in the words the picker needs: the device name plus the display's resolution. */
export interface MonitorChoice {
  readonly name: string | null;
  readonly width: number;
  readonly height: number;
}

/**
 * Option value for `avatar.monitor === null`.
 *
 * Empty rather than a sentinel string: `null` means "the primary monitor" in the document, and the
 * settings parser maps `""` back to `null`, so the two representations cannot drift.
 */
const PRIMARY_MONITOR_VALUE = "";

/** `null` in the document means the bundled default, which is this library entry's path. */
const DEFAULT_MODEL_PATH = MODEL_LIBRARY[0].path;

/** Must match the clamps in `normaliseSettings` (`src/shared/settings.ts`). */
const SCALE_MIN = 0.1;
const SCALE_MAX = 10;
const OPACITY_MIN = 0;
const OPACITY_MAX = 1;

/**
 * The monitor picker's options: the primary first, then every attached monitor that has a device
 * name, and — when the saved one is gone — that value exactly once, marked "(not connected)".
 *
 * A monitor whose `name` is `null` is unaddressable (it can never equal a stored value), so it is
 * never offered. Keeping the stale value visible instead of silently selecting the first monitor is
 * what makes a moved cable or a renamed display obvious rather than a wrong avatar position.
 */
export function monitorOptions(
  monitors: readonly MonitorChoice[],
  saved: string | null,
): PickerOption[] {
  const options: PickerOption[] = [{ value: PRIMARY_MONITOR_VALUE, label: "Primary monitor" }];
  for (const monitor of monitors) {
    if (monitor.name === null) {
      continue;
    }
    options.push({
      value: monitor.name,
      label: `${monitor.name} — ${monitor.width} × ${monitor.height}`,
    });
  }
  if (saved !== null && saved.length > 0 && !options.some((option) => option.value === saved)) {
    options.push({ value: saved, label: `${saved} (not connected)` });
  }
  return options;
}

/**
 * The sentence the tab shows under the monitor picker, or `null` when the saved monitor is
 * attached (or nothing is saved).
 *
 * The fallback is the resolver's, not a guess: `resolveMonitor` returns the primary monitor with
 * `fellBack: true` for a stored name that matches nothing, so the tab says exactly that.
 */
export function monitorNotice(
  monitors: readonly MonitorChoice[],
  saved: string | null,
): string | null {
  if (saved === null || saved.length === 0) {
    return null;
  }
  if (monitors.some((monitor) => monitor.name === saved)) {
    return null;
  }
  return `The saved monitor ${saved} is not connected, so Allice is using the primary monitor. Pick a monitor above to move her.`;
}

/**
 * The note for a monitor list that could not be read.
 *
 * The saved value is still in the document — the shell's resolver will fall back to the primary on
 * its own — so the sentence says that instead of pretending the choice was lost.
 */
function monitorFailureNotice(detail: string, saved: string | null): string {
  const suffix =
    saved === null || saved.length === 0 ? "" : ` Your saved choice (${saved}) is unchanged.`;
  return `Could not read the monitor list (${detail}), so only the primary monitor is offered.${suffix}`;
}

/** The `avatar` section with `patch` applied, read from the session's current snapshot. */
export function avatarPatch(
  session: SettingsSession,
  patch: Partial<Settings["avatar"]>,
): Settings["avatar"] {
  return { ...session.settings.avatar, ...patch };
}

/**
 * Writes one avatar field, reverts the widget when the write fails, and tells the overlay.
 *
 * Mirrors `persistVoice`: write first, publish after (`SettingsSession.persist`), so a failed write
 * cannot leave the tab showing a value that is not on disk. The overlay signal is only emitted once
 * the write has landed — it is a "re-read your config" nudge, so sending it earlier would make her
 * read the stale document.
 */
async function persistAvatar(
  session: SettingsSession,
  patch: Partial<Settings["avatar"]>,
  revert: () => void,
  label: string,
): Promise<void> {
  const next: Settings = { ...session.settings, avatar: avatarPatch(session, patch) };
  try {
    await session.persist(next);
    toast(`Saved the ${label}.`, "success");
    await notifyOverlay();
  } catch (error) {
    revert();
    toast(`Could not save the ${label} (${messageOf(error)}).`, "error");
  }
}

/**
 * "Re-read your config", addressed to the overlay window.
 *
 * Best-effort by design: a closed overlay, a shell that is still starting, or a plain browser tab
 * with no Tauri host must never turn a saved setting into an error — the next overlay open reads
 * the same document anyway. The import is dynamic so this module (and its pure helpers) stay
 * loadable in the node-environment unit tests.
 */
async function notifyOverlay(): Promise<void> {
  try {
    const { emitTo } = await import("@tauri-apps/api/event");
    await emitTo(OVERLAY_WINDOW_LABEL, AVATAR_CONFIG_EVENT, "config");
  } catch {
    // No overlay to tell: the settings write stands, and the next overlay open reads it.
  }
}

/** The attached monitors, as the picker needs them. */
async function listMonitors(): Promise<MonitorChoice[]> {
  const { availableMonitors } = await import("@tauri-apps/api/window");
  const monitors = await availableMonitors();
  // The display's own size, not `workArea`: the label identifies a monitor to a human, and the
  // anchoring maths is the overlay's business (`monitor-placement.ts`).
  return monitors.map((monitor) => ({
    name: monitor.name,
    width: monitor.size.width,
    height: monitor.size.height,
  }));
}

/** Replace a select's options and select `wanted`, falling back to the first option. */
function fillSelect(
  select: HTMLSelectElement,
  options: readonly PickerOption[],
  wanted: string,
): void {
  select.replaceChildren(
    ...options.map((option) => h("option", { text: option.label, attrs: { value: option.value } })),
  );
  select.value = options.some((option) => option.value === wanted)
    ? wanted
    : (options[0]?.value ?? "");
}

/** A range input's value as a number; a cleared widget keeps the persisted value. */
function sliderNumber(slider: HTMLInputElement, fallback: number): number {
  const value = Number(slider.value);
  return Number.isFinite(value) ? value : fallback;
}

export function renderAvatarTab(panel: HTMLElement, session: SettingsSession): void {
  const avatar = session.settings.avatar;

  const header = h("header", { class: "panel__header" }, [
    h("h2", { class: "panel__title", text: "Avatar" }),
    h("p", {
      class: "panel__subtitle",
      text: "Allice lives in her own window over your desktop. Each change here is saved immediately and reaches her without restarting the app.",
    }),
  ]);

  // ------------------------------------------------------------------- model

  const model = h("select", { class: "select", attrs: { id: "avatar-model" } });
  const modelOptionsWith = (saved: string | null): PickerOption[] => {
    const options: PickerOption[] = MODEL_LIBRARY.map((entry) => ({
      value: entry.path,
      label: entry.label,
    }));
    if (saved !== null && saved.length > 0 && !options.some((option) => option.value === saved)) {
      // A hand-edited path is not bundled; the renderer falls back to the default, so say so.
      options.push({ value: saved, label: `${saved} (not bundled)` });
    }
    return options;
  };
  const fillModel = (): void => {
    const saved = session.settings.avatar.modelFile;
    fillSelect(model, modelOptionsWith(saved), saved ?? DEFAULT_MODEL_PATH);
  };
  fillModel();

  model.addEventListener("change", () => {
    void persistAvatar(
      session,
      { modelFile: model.value.length > 0 ? model.value : null },
      fillModel,
      "avatar model",
    );
  });

  // ----------------------------------------------------------------- monitor

  let attached: readonly MonitorChoice[] = [];
  /** The list has answered: before that, the picker must not claim a monitor is missing. */
  let monitorsLoaded = false;
  /** Why the list could not be read; `null` while it has not failed. */
  let monitorsError: string | null = null;

  const monitor = h("select", { class: "select", attrs: { id: "avatar-monitor" } });
  const monitorNote = h("p", {
    class: "hint",
    text: "Reading the monitor list…",
    attrs: { id: "avatar-monitor-note", role: "status" },
  });
  paintStatus(monitorNote);

  /** Redraw the picker and its note from the attached list and the persisted value. */
  const renderMonitor = (): void => {
    const saved = session.settings.avatar.monitor;
    // Without a list a stored name cannot be verified, so only the primary may be offered there.
    const options = monitorOptions(attached, monitorsError === null ? saved : null);
    fillSelect(monitor, options, saved ?? PRIMARY_MONITOR_VALUE);
    if (monitorsError !== null) {
      paintStatus(monitorNote, monitorFailureNotice(monitorsError, saved));
      return;
    }
    if (!monitorsLoaded) {
      paintStatus(monitorNote, "Reading the monitor list…");
      return;
    }
    const notice = monitorNotice(attached, saved);
    paintStatus(
      monitorNote,
      notice ??
        (saved === null
          ? "The avatar is anchored to the primary monitor. Choosing another one moves her within a couple of seconds."
          : `The avatar is anchored to ${saved}. Choosing another monitor moves her within a couple of seconds.`),
    );
  };
  renderMonitor();

  /** Persist the chosen monitor, then redraw the note from the snapshot that actually landed. */
  async function commitMonitor(): Promise<void> {
    const value = monitor.value.length > 0 ? monitor.value : null;
    await persistAvatar(session, { monitor: value }, renderMonitor, "monitor choice");
    renderMonitor();
  }

  monitor.addEventListener("change", () => {
    void commitMonitor();
  });

  // ---------------------------------------------------------------- appearance

  const scale = h("input", {
    class: "slider",
    attrs: {
      type: "range",
      id: "avatar-scale",
      min: String(SCALE_MIN),
      max: String(SCALE_MAX),
      step: "0.05",
      "aria-describedby": "avatar-scale-hint",
    },
  });
  scale.value = String(avatar.scale);
  const scaleValue = h("output", {
    class: "field__value",
    attrs: { id: "avatar-scale-value", for: "avatar-scale" },
  });

  const opacity = h("input", {
    class: "slider",
    attrs: {
      type: "range",
      id: "avatar-opacity",
      min: String(OPACITY_MIN),
      max: String(OPACITY_MAX),
      step: "0.01",
      "aria-describedby": "avatar-opacity-hint",
    },
  });
  opacity.value = String(avatar.opacity);
  const opacityValue = h("output", {
    class: "field__value",
    attrs: { id: "avatar-opacity-value", for: "avatar-opacity" },
  });

  const showScale = (value: number): void => {
    scaleValue.textContent = `${value.toFixed(2)}×`;
  };
  const showOpacity = (value: number): void => {
    opacityValue.textContent = `${Math.round(value * 100)} %`;
  };
  showScale(avatar.scale);
  showOpacity(avatar.opacity);

  // The readout follows the thumb while it moves; only the committed value is written.
  scale.addEventListener("input", () => {
    showScale(sliderNumber(scale, session.settings.avatar.scale));
  });
  opacity.addEventListener("input", () => {
    showOpacity(sliderNumber(opacity, session.settings.avatar.opacity));
  });

  scale.addEventListener("change", () => {
    const revert = (): void => {
      scale.value = String(session.settings.avatar.scale);
      showScale(session.settings.avatar.scale);
    };
    const value = sliderNumber(scale, session.settings.avatar.scale);
    showScale(value);
    void persistAvatar(session, { scale: value }, revert, "avatar scale");
  });

  opacity.addEventListener("change", () => {
    const revert = (): void => {
      opacity.value = String(session.settings.avatar.opacity);
      showOpacity(session.settings.avatar.opacity);
    };
    const value = sliderNumber(opacity, session.settings.avatar.opacity);
    showOpacity(value);
    void persistAvatar(session, { opacity: value }, revert, "avatar opacity");
  });

  // ------------------------------------------------------------------- layout

  const modelCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Model" }),
    h("div", { class: "field" }, [
      h("label", { class: "field__label", text: "Model", attrs: { for: "avatar-model" } }),
      model,
    ]),
    h("p", {
      class: "hint",
      text: "Allice is the bundled model. A different model is loaded the next time the overlay opens.",
    }),
  ]);

  const placementCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Placement" }),
    h("div", { class: "field" }, [
      h("label", { class: "field__label", text: "Monitor", attrs: { for: "avatar-monitor" } }),
      monitor,
      monitorNote,
    ]),
    h("p", {
      class: "hint",
      text: "She sits at the bottom-right of that monitor, just above the taskbar. Her position is not saved: she re-anchors on the next launch, on Show avatar, and on every monitor change.",
    }),
  ]);

  const appearanceCard = h("section", { class: "card" }, [
    h("h3", { class: "card__title", text: "Appearance" }),
    h("div", { class: "field" }, [
      h("label", { class: "field__label", text: "Scale", attrs: { for: "avatar-scale" } }),
      h("div", { class: "row" }, [scale, scaleValue]),
      h("p", {
        class: "hint",
        text: "Multiplier on her fitted height, 0.1 to 10. Her feet stay on the bottom edge, so only her size changes.",
        attrs: { id: "avatar-scale-hint" },
      }),
    ]),
    h("div", { class: "field" }, [
      h("label", { class: "field__label", text: "Opacity", attrs: { for: "avatar-opacity" } }),
      h("div", { class: "row" }, [opacity, opacityValue]),
      h("p", {
        class: "hint",
        text: "Transparency of the whole avatar, 0 to 1. The window itself stays transparent, so this only fades her.",
        attrs: { id: "avatar-opacity-hint" },
      }),
    ]),
  ]);

  panel.replaceChildren(header, modelCard, placementCard, appearanceCard);

  void listMonitors().then(
    (monitors) => {
      if (!panel.isConnected) {
        return;
      }
      attached = monitors;
      monitorsLoaded = true;
      renderMonitor();
    },
    (error: unknown) => {
      if (!panel.isConnected) {
        return;
      }
      // Only the primary can be offered now, and the note has to say why rather than look empty.
      attached = [];
      monitorsError = messageOf(error);
      renderMonitor();
    },
  );
}
