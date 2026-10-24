/**
 * The Pixi stage behind the avatar overlay.
 *
 * Three properties are load-bearing and are the reason this configuration is explicit:
 * - `backgroundAlpha: 0` (+ a black `background`) makes the WebGL clear fully transparent. Node
 *   3.3 proved WebView2 composites that correctly on this machine; an opaque clear would show as
 *   a black or grey box behind her.
 * - `resizeTo: window` + `autoDensity` + `resolution: devicePixelRatio` keep one CSS pixel of
 *   layout equal to one unit in the stage while the canvas backing store follows the display
 *   scale, so she keeps her proportions when the window or the monitor changes.
 * - `preference: "webgl"` pins the renderer: the Cubism renderer talks raw WebGL and this engine
 *   has no WebGPU path, so letting Pixi choose could hand back a renderer the model cannot draw
 *   with.
 *
 * `window.__allice.fps()` is the instrument node 10.2 samples; keep it (and its global type).
 *
 * One more thing is load-bearing, and it is not obvious: {@link keepClearColourOpenGLDefault}.
 * Without it the window turns opaque white the moment the model draws.
 */

import { Application, UPDATE_PRIORITY, WebGLRenderer } from "pixi.js";

/** The live Pixi application. Exported as an alias so `main.ts` needs no `pixi.js` import. */
export type OverlayApp = Application;

/** The element `overlay.html` provides; the canvas is mounted inside it. */
export const OVERLAY_ROOT_ID = "overlay-root";

export interface FpsProbe {
  /** The ticker's rolling frames-per-second average, `0` until the first frames have run. */
  readonly fps: () => number;
}

declare global {
  interface Window {
    /** Installed by {@link createOverlayApp}; read by the validation protocol (node 10.2). */
    __allice?: FpsProbe;
    /** The proprietary Cubism core, loaded as a classic script by `overlay.html`. */
    Live2DCubismCore?: unknown;
  }
}

/**
 * Creates the application, mounts its canvas and installs the fps probe.
 *
 * Throws when the host element or the WebGL context is missing — the caller turns that into the
 * in-window hint, because a transparent window with nothing in it looks identical to a crash.
 */
export async function createOverlayApp(): Promise<OverlayApp> {
  const root = document.getElementById(OVERLAY_ROOT_ID);
  if (root === null) {
    throw new Error(`overlay.html has no #${OVERLAY_ROOT_ID} element`);
  }

  const app = new Application();
  await app.init({
    backgroundAlpha: 0,
    background: 0x000000,
    resizeTo: window,
    antialias: true,
    preference: "webgl",
    autoDensity: true,
    resolution: window.devicePixelRatio || 1,
  });

  // Decorative surface: nothing here is read by a screen reader, and it must never take focus.
  app.canvas.setAttribute("aria-hidden", "true");
  root.replaceChildren(app.canvas);

  watchDevicePixelRatio(app);
  keepClearColourOpenGLDefault(app);
  window.__allice = { fps: () => app.ticker.FPS };

  return app;
}

/**
 * Keeps the GL clear colour legal so the window stays transparent (measured, node 4.2).
 *
 * The Live2D renderer clears its clip-mask buffers with `gl.clearColor(1, 1, 1, 0)` and never
 * restores the previous value. Pixi caches the last colour *it* set and only calls `gl.clearColor`
 * when its own cache changes (`GlRenderTargetAdaptor.clear`), so from the model's first frame on,
 * every canvas clear used (1, 1, 1, 0): white at alpha 0, which is not a legal premultiplied
 * colour. On an opaque page it is invisible; on this transparent overlay Chromium paints those
 * pixels white, so the whole 360 × 520 window went opaque white the moment she appeared while the
 * page's own composite stayed transparent.
 *
 * Measured before the fix: `gl.getParameter(gl.COLOR_CLEAR_VALUE)` === (1, 1, 1, 0) while
 * `renderer.background.colorRgba` === [0, 0, 0, 0]. Restoring the configured colour after every
 * render is one call and makes the three views of the state agree again. `UTILITY` (-50) runs after
 * the render (`LOW`, -25), i.e. after the model has drawn and before the next clear.
 */
function keepClearColourOpenGLDefault(app: OverlayApp): void {
  const renderer = app.renderer;
  if (!(renderer instanceof WebGLRenderer)) {
    return;
  }
  const gl = renderer.gl;

  app.ticker.add(
    () => {
      const [red, green, blue, alpha] = renderer.background.colorRgba;
      gl.clearColor(red, green, blue, alpha);
    },
    undefined,
    UPDATE_PRIORITY.UTILITY,
  );
}

/**
 * Re-applies the display scale when the window moves to a monitor with a different DPI.
 *
 * Pixi's resize plugin only reacts to `window` resizes, so a `100 % → 150 %` move would otherwise
 * keep rendering at the old backing-store scale (blurry, or wastefully sharp). `matchMedia` with
 * the current ratio in the query is the only browser API that reports *this* kind of change; the
 * listener is re-armed because the query itself is ratio-specific. Layout is untouched: the stage
 * is measured in CSS pixels, which do not change with the ratio.
 */
function watchDevicePixelRatio(app: OverlayApp): void {
  let query: MediaQueryList | null = null;

  const onChange = (): void => {
    app.renderer.resolution = window.devicePixelRatio || 1;
    listen();
  };

  const listen = (): void => {
    query?.removeEventListener("change", onChange);
    query = window.matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`);
    query.addEventListener("change", onChange);
  };

  listen();
}
