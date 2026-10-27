/**
 * The window anchor: the only place in the overlay that moves the window.
 *
 * This is the Tauri adapter for the pure maths in `monitor-placement.ts`. Everything here talks to
 * `@tauri-apps/api` and therefore cannot be unit-tested (vitest runs in `node`, with no Tauri host);
 * the decisions worth testing live in the pure module, and this file is proven by the live probe it
 * also installs.
 *
 * Three rules come straight from the placement contract (R-005):
 * - **Anchor on boot, on "Show avatar" and on a monitor change.** Those three events are the only
 *   re-anchors; there is no timer, no roaming and no persisted position. A user drag is undone by
 *   exactly those three, and by nothing else.
 * - **The work area, never the monitor rect.** `monitor.workArea` is Windows' `rcWork`, which
 *   already has the taskbar subtracted — anchoring to `position + size` would put her bottom edge
 *   *under* the taskbar.
 * - **A later scale change is the user's drag.** `onScaleChanged` re-asserts inside a short window
 *   after our own anchor, because a cross-DPI move makes the toolkit resize the window to preserve
 *   the *logical* size (540 × 780 physical at 150 %). Outside that window a scale change means the
 *   user dragged her across monitors, and snapping her back would be a defect.
 *
 * `probeAnchor` is the measuring instrument for node 8.2/10.2 — `main.ts` installs it on
 * `window.__alliceAnchor` in development builds only.
 */

import {
  availableMonitors,
  getCurrentWindow,
  LogicalSize,
  type Monitor,
  PhysicalPosition,
  primaryMonitor,
} from "@tauri-apps/api/window";

import { AVATAR_CONFIG_EVENT, type AvatarConfigReason } from "../../shared/avatar";
import {
  anchorInWorkArea,
  logicalSizeFor,
  type MonitorSummary,
  OVERLAY_PHYSICAL_SIZE,
  resolveMonitor,
} from "./monitor-placement";

/**
 * How long after our own anchor a scale change is treated as the toolkit's cross-DPI rescale.
 *
 * Windows delivers `WM_DPICHANGED` asynchronously after `setPosition`, so the correction cannot be
 * synchronous with the move; two seconds is far longer than that round trip and far shorter than
 * any deliberate drag to another monitor.
 */
const REASSERT_MS = 2000;

/** When {@link anchorOverlay} last wrote the geometry; 0 means "not anchored yet this page". */
let lastAnchorAt = 0;

/** Where the anchor landed, and whether the saved monitor was actually attached. */
export interface AnchorOutcome {
  /** The monitor that was anchored to; `null` when nothing is attached (nothing was moved). */
  readonly monitor: MonitorSummary | null;
  /** True only when a monitor *name* was saved and matched nothing (unplugged, renamed). */
  readonly fellBack: boolean;
}

/** Copies the four fields of a `Monitor` this module uses into the pure shape. */
function summarise(monitor: Monitor): MonitorSummary {
  return {
    name: monitor.name,
    workArea: {
      x: monitor.workArea.position.x,
      y: monitor.workArea.position.y,
      width: monitor.workArea.size.width,
      height: monitor.workArea.size.height,
    },
    scaleFactor: monitor.scaleFactor,
  };
}

/** Reads the monitor list and the primary monitor, in the pure module's shape. */
async function readMonitors(): Promise<{
  monitors: MonitorSummary[];
  primary: MonitorSummary | null;
}> {
  const monitors = (await availableMonitors()).map(summarise);
  const primary = await primaryMonitor();
  return { monitors, primary: primary === null ? null : summarise(primary) };
}

/**
 * Puts the overlay's painted (client) bottom-right corner on the work area's bottom-right corner.
 *
 * `monitorName` is `avatar.monitor`: `null` means the primary monitor (an explicit choice, not a
 * guess). With nothing attached, `monitor` is `null` and the window is left exactly where it is —
 * moving it against no measurement would be worse than not moving it.
 *
 * The size is handed over as a *logical* value computed for the target monitor's factor, because
 * `setSize` converts with the window's current one: that division is what keeps the footprint
 * 360 × 520 **physical** on a 150 % display.
 *
 * **The order is size → measure the frame → position, and that is deliberate.** `setPosition` takes
 * the window rect, while the contract is about the *painted* area. This window keeps a non-client
 * frame of 8 px left/right and 8 px bottom (0 top) at 100 % even after `strip_overlay_frame` removes
 * the caption bits — measured: `GetWindowRect` 376 × 528 against a 360 × 520 client, with
 * `DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS)` agreeing with the window rect. Positioning the
 * window rect flush therefore put the painted area 8 px past the work area's right edge (the bottom
 * only landed on the taskbar by luck, because the top frame is 0). Measuring `innerPosition −
 * outerPosition` after the size write and subtracting it makes the *client* land on the anchor, at
 * whatever frame width and offset this DPI demands. The frame is only knowable after the size write
 * on a cross-DPI move, which is why this is not "position first" as the pseudocode has it.
 */
export async function anchorOverlay(
  monitorName: string | null,
  win = getCurrentWindow(),
): Promise<AnchorOutcome> {
  const { monitors, primary } = await readMonitors();
  const { monitor, fellBack } = resolveMonitor(monitors, monitorName, primary);
  if (monitor === null) {
    return { monitor: null, fellBack };
  }

  const { x, y } = anchorInWorkArea(monitor.workArea, OVERLAY_PHYSICAL_SIZE);
  const { width, height } = logicalSizeFor(OVERLAY_PHYSICAL_SIZE, monitor.scaleFactor);
  await win.setSize(new LogicalSize(width, height));

  const [outer, inner] = await Promise.all([win.outerPosition(), win.innerPosition()]);
  const frame = { x: inner.x - outer.x, y: inner.y - outer.y };
  await win.setPosition(new PhysicalPosition(x - frame.x, y - frame.y));
  lastAnchorAt = Date.now();
  return { monitor, fellBack };
}

/**
 * Subscribes to DPI changes; returns the unlisten function.
 *
 * The re-assert is gated to {@link REASSERT_MS} after our own anchor. A window that lands on a
 * monitor with a different factor gets `WM_DPICHANGED`, and the toolkit then resizes it to preserve
 * the *logical* size — which would make her 540 × 780 physical at 150 %. Re-applying position and
 * size is the correction. Outside that window the same event means the user dragged her onto
 * another monitor, so it is deliberately ignored.
 */
export async function watchScaleChanges(
  monitorName: () => string | null,
  win = getCurrentWindow(),
): Promise<() => void> {
  return win.onScaleChanged(() => {
    if (Date.now() - lastAnchorAt > REASSERT_MS) {
      return;
    }
    // Not awaited: the listener must return at once, and a failed re-assert leaves her exactly
    // where she already is (the next anchor corrects it).
    void anchorOverlay(monitorName(), win).catch((error: unknown) => {
      console.error("[allice] could not re-assert the avatar anchor after a DPI change", error);
    });
  });
}

/**
 * Subscribes to `allice://avatar-config`; returns the unlisten function.
 *
 * The payload is only the reason (`"show"` from the shell's reveal, `"config"` from the Settings
 * tab). The values are never pushed: the caller re-reads `avatar_config`, so the settings document
 * stays the one source of truth and an event can never carry a value the document does not hold.
 */
export async function subscribeAvatarConfig(
  handler: (reason: AvatarConfigReason) => void,
  win = getCurrentWindow(),
): Promise<() => void> {
  return win.listen<AvatarConfigReason>(AVATAR_CONFIG_EVENT, ({ payload }) => {
    handler(payload === "show" ? "show" : "config");
  });
}

/**
 * What {@link probeAnchor} measures, in physical pixels unless stated otherwise.
 *
 * `gap` is the interesting number: `right` and `bottom` are the distances from the window's
 * **painted** edges to the work area's edges, so an anchored window reports `{right: 0, bottom: 0}`,
 * a window overlapping the taskbar reports a negative `bottom`, and a float reports whatever it
 * has. `position`/`outer` stay the true window rect so the same numbers can be recomputed by hand.
 */
export interface AnchorProbe {
  /** `outerPosition()` — the top-left of the window's outer rect, physical. */
  readonly position: { readonly x: number; readonly y: number };
  /**
   * `outerSize()` — the whole window rect, physical.
   *
   * On this stack it is 16 px wider and 8 px taller than {@link inner} at 100 %: a non-client frame
   * survives even with the caption bits stripped (measured, see {@link anchorOverlay}). It is not
   * painted, but it is what `setPosition` writes, which is why the anchor subtracts it.
   */
  readonly outer: { readonly width: number; readonly height: number };
  /** `innerSize()` — the painted footprint `setSize` controls, physical. Must be 360 × 520. */
  readonly inner: { readonly width: number; readonly height: number };
  /**
   * The *measured* logical size: {@link inner} converted back with the monitor's factor.
   *
   * On a correct anchor this equals `logicalSizeFor(OVERLAY_PHYSICAL_SIZE, scaleFactor)` —
   * 360 × 520 at 100 %, 240 × 346.67 at 150 % — but it is derived from the window, not from the
   * formula, so the two agreeing is a measurement rather than a tautology.
   */
  readonly logical: { readonly width: number; readonly height: number };
  /** The monitor the saved name resolved to. */
  readonly monitor: MonitorSummary | null;
  /** True when a saved name matched nothing and the primary was used instead. */
  readonly fellBack: boolean;
  /**
   * Distance from the window's painted right/bottom edges to the work area's; `NaN` with no monitor.
   *
   * Computed from `innerPosition()` + `innerSize()`. The plan's formula used the window rect, but
   * that rect carries the frame described in {@link outer}: on that definition no placement can be
   * both visually flush and "0", and "0 while the avatar floats 8 px above the taskbar" is the wrong
   * answer to "is she on the taskbar's edge?". The painted rect is what the acceptance is about.
   */
  readonly gap: { readonly right: number; readonly bottom: number };
}

/**
 * Measures the window against the monitor `avatar.monitor` resolves to.
 *
 * Reads the window rect for `position`/`outer`, and the client rect for `gap` — see {@link
 * AnchorProbe.gap} for why the painted edges are the ones that matter. `NaN` (rather than 0) is the
 * answer when nothing is attached: it survives `console.log` and reads as "unknown" in JSON.
 */
export async function probeAnchor(
  monitorName: string | null,
  win = getCurrentWindow(),
): Promise<AnchorProbe> {
  const position = await win.outerPosition();
  const outer = await win.outerSize();
  const innerPosition = await win.innerPosition();
  const inner = await win.innerSize();
  const { monitors, primary } = await readMonitors();
  const { monitor, fellBack } = resolveMonitor(monitors, monitorName, primary);

  const workArea = monitor?.workArea ?? null;
  const gap =
    workArea === null
      ? { right: Number.NaN, bottom: Number.NaN }
      : {
          right: workArea.x + workArea.width - (innerPosition.x + inner.width),
          bottom: workArea.y + workArea.height - (innerPosition.y + inner.height),
        };

  return {
    position: { x: position.x, y: position.y },
    outer: { width: outer.width, height: outer.height },
    inner: { width: inner.width, height: inner.height },
    logical: logicalSizeFor(inner, monitor?.scaleFactor ?? 1),
    monitor,
    fellBack,
    gap,
  };
}

declare global {
  interface Window {
    /**
     * Development-only measuring instrument installed by `main.ts` (node 8.2/10.2):
     * `await window.__alliceAnchor.probe()` returns the numbers this file documents.
     */
    __alliceAnchor?: { probe: () => Promise<AnchorProbe> };
  }
}
