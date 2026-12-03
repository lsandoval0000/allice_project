/**
 * Drag-end composite recovery — the repair for the "solid box behind her" artifact.
 *
 * What the user sees: after dragging her, the window's background is a filled box with the
 * avatar still drawn on it, instead of transparency. The window frame is innocent (the shell
 * strips it on drag end); the box is the **page's own composite** — the same class of defect
 * `app.ts` documents for the GL clear colour, resurfacing through the move loop. An OS move
 * loop runs modally and can flush GPU work at the worst moment; a WebGL context that dies and
 * restores there comes back with defaults, and a background that re-initialised opaque
 * composites as exactly this box while she keeps drawing on top of it.
 *
 * Two moments are covered, and both run the same re-present:
 *
 * - **the drag's end**, detected inside the webview: `Moved` events debounced until the window
 *   has been still for {@link DRAG_SETTLE_MS} — the frontend is the only layer that can repaint
 *   the page's composite, and the shell's frame strip cannot reach it;
 * - **a WebGL context restore**, hooked directly on the canvas: whatever killed the context
 *   (a drag, a driver reset, a device loss), the moment it comes back the transparent state is
 *   re-asserted instead of waiting for the next drag.
 *
 * The re-present itself re-asserts the composite's three views of transparency — pixi's
 * `background.alpha`, the raw `gl.clearColor` (the invariant `keepClearColourOpenGLDefault`
 * owns frame-to-frame), and one forced render to make the result land on screen.
 *
 * The Tauri/GL adapter shape follows `window-anchor.ts`: the decision worth testing
 * ({@link createMoveSettle}) is pure and covered by `composite-restore.test.ts`; the listening
 * half has no host in vitest and is proven live.
 */

import { getCurrentWindow } from "@tauri-apps/api/window";
import { type Application, WebGLRenderer } from "pixi.js";

/**
 * How long the window must sit still after a move before the composite is re-presented.
 *
 * Long enough that a live drag never fires it mid-move, short enough that the box, when one
 * appears, is gone a moment after the mouse comes up.
 */
export const DRAG_SETTLE_MS = 300;

/**
 * The settle logic behind {@link watchCompositeAfterDrag}, extracted so it is testable.
 *
 * Returns the "a move happened" callback. Every move re-arms the deadline, so a slow drag keeps
 * pushing it forward and never settles mid-move; the settle fires at most once per drag, one
 * quiet window after the newest move.
 */
export function createMoveSettle(
  onSettled: () => void,
  quietMs: number = DRAG_SETTLE_MS,
): () => void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  return () => {
    if (timer !== null) {
      clearTimeout(timer);
    }
    timer = setTimeout(() => {
      timer = null;
      onSettled();
    }, quietMs);
  };
}

/**
 * Re-asserts the composite's transparent state and forces one present.
 *
 * Order matters: the *configuration* first (`renderer.background.alpha`, which a restored
 * context may have re-initialised opaque), then the raw GL clear colour it implies, then the
 * render. Every write is idempotent, so this is safe to run after any move — the cost is one
 * style write and one frame.
 */
export function restoreTransparentComposite(app: Application): void {
  const renderer = app.renderer;
  renderer.background.alpha = 0;
  if (renderer instanceof WebGLRenderer) {
    const [red, green, blue, alpha] = renderer.background.colorRgba;
    renderer.gl.clearColor(red, green, blue, alpha);
  }
  app.render();
}

/**
 * Wires the drag-end and context-restore re-presents; returns the unlisten bundle.
 *
 * `onMoved` covers every move, including the anchors' own programmatic ones — re-presenting
 * after those is merely redundant, never harmful.
 */
export async function watchCompositeAfterDrag(
  app: Application,
  win = getCurrentWindow(),
): Promise<() => void> {
  const settle = createMoveSettle(() => restoreTransparentComposite(app));

  // Preventing default on `webglcontextlost` is what lets the browser attempt a restore instead
  // of killing the context outright; without it there is nothing left to recover.
  const onLost = (event: Event): void => {
    event.preventDefault();
  };
  const onRestored = (): void => {
    restoreTransparentComposite(app);
  };
  const canvas = app.canvas;
  canvas.addEventListener("webglcontextlost", onLost);
  canvas.addEventListener("webglcontextrestored", onRestored);

  const stopMoves = await win.onMoved(() => settle());
  return () => {
    void stopMoves();
    canvas.removeEventListener("webglcontextlost", onLost);
    canvas.removeEventListener("webglcontextrestored", onRestored);
  };
}
