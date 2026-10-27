/**
 * Where the overlay *window* sits on a monitor.
 *
 * Pure and import-free on purpose: vitest runs in `node` and can neither create a WebGL context nor
 * import `@tauri-apps/api`, so the geometry that decides "flush bottom-right of the work area" is
 * plain numbers here while the Tauri calls live in `window-anchor.ts`. This is not `placement.ts`:
 * that module places the *model* on the stage, this one places the *window* on the desktop, and the
 * two must never be merged (R-005).
 *
 * Three rules, all from the placement contract:
 * - anchor to the monitor's **work area**, never to its rect: `rcWork` is what excludes the taskbar,
 *   so the window's bottom edge lands on the taskbar's top edge instead of underneath it;
 * - the footprint is **physical** (360 × 520 physical pixels on every display), so the height and
 *   width handed to `setSize(LogicalSize)` are the physical ones divided by the target monitor's
 *   scale factor;
 * - the monitor choice is its GDI device name (`\\.\DISPLAY1`), and a stored name that matches
 *   nothing attached falls back to the primary monitor and *says so* — a silent wrong monitor or a
 *   crash on unplug would both be worse.
 */

/** A monitor's usable rectangle in physical pixels (`Monitor.workArea`). */
export interface WorkArea {
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
}

/**
 * The parts of `@tauri-apps/api`'s `Monitor` this module needs.
 *
 * Structural, not imported: the adapter maps a real `Monitor` into this shape, so the module stays
 * runnable in the test environment. `name` is `string | null` because that is the API's type, and a
 * nameless monitor can never be stored or matched.
 */
export interface MonitorSummary {
  readonly name: string | null;
  readonly workArea: WorkArea;
  readonly scaleFactor: number;
}

/** A width/height pair in physical pixels. */
export interface PhysicalSize {
  readonly width: number;
  readonly height: number;
}

/**
 * The window's footprint in **physical** pixels, on every display.
 *
 * `src-tauri/src/windows.rs`'s `OVERLAY_SIZE` is the same 360 × 520 as the *initial logical* size of
 * a freshly created window; this constant is the contract, and `logicalSizeFor` is how a monitor at
 * any DPI is made to honour it.
 */
export const OVERLAY_PHYSICAL_SIZE: PhysicalSize = { width: 360, height: 520 };

/**
 * The size to hand `setSize(LogicalSize)` so the result is `physical` pixels on this monitor.
 *
 * `setSize` converts logical to physical with the window's scale factor, so dividing here is what
 * keeps her 360 × 520 physical on a 150 % display. A zero, negative or non-finite factor means the
 * monitor has not reported one (or reported nonsense); 1 is the honest default and keeps the size
 * positive rather than collapsing the window to nothing.
 */
export function logicalSizeFor(physical: PhysicalSize, scaleFactor: number): PhysicalSize {
  const factor = Number.isFinite(scaleFactor) && scaleFactor > 0 ? scaleFactor : 1;
  return { width: physical.width / factor, height: physical.height / factor };
}

/**
 * The window position that puts its bottom-right corner on the work area's bottom-right corner.
 *
 * The bottom of the work area is the top of the taskbar (or the screen edge when there is none), and
 * the work area starts *below* a top taskbar — so both offsets are read, never assumed to be zero.
 * An oversized window is clamped to the work area's top-left instead of being pushed off screen.
 */
export function anchorInWorkArea(workArea: WorkArea, size: PhysicalSize): { x: number; y: number } {
  const x = workArea.x + workArea.width - size.width;
  const y = workArea.y + workArea.height - size.height;
  return { x: Math.max(workArea.x, x), y: Math.max(workArea.y, y) };
}

/**
 * Which monitor to anchor to, and whether the stored choice survived.
 *
 * `selected` is a `Monitor.name`; `null` (or blank) is an explicit "the primary monitor", not a
 * guess. A name is matched only against a monitor that has a name — coercing `null` to `""` would
 * make every nameless monitor the same monitor. `fellBack` is true only when a name *was* given and
 * matched nothing (unplugged, renamed, a name from another machine): that is the case the overlay
 * logs and the Settings tab marks "(not connected)", so it must be distinguishable from the ordinary
 * "no preference" path. With nothing attached at all the result is `null` and the window is left
 * where it is.
 */
export function resolveMonitor(
  monitors: readonly MonitorSummary[],
  selected: string | null,
  primary: MonitorSummary | null,
): { monitor: MonitorSummary | null; fellBack: boolean } {
  const wanted = selected?.trim() ?? "";
  if (wanted.length === 0) {
    return { monitor: primary ?? monitors[0] ?? null, fellBack: false };
  }
  for (const monitor of monitors) {
    if (monitor.name !== null && monitor.name === wanted) {
      return { monitor, fellBack: false };
    }
  }
  return { monitor: primary ?? monitors[0] ?? null, fellBack: true };
}
