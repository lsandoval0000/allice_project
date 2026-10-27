/**
 * The avatar model: the only module that imports the Live2D engine.
 *
 * Everything else in `src/pages/overlay/` talks to a {@link Avatar} — `params` for parameter
 * writes, `layout`/`setScale` for placement. That keeps the engine (and the proprietary Cubism
 * core it needs) behind one seam: swapping to the named fallback engine in R-003 would rewrite
 * this file only.
 *
 * Four engine behaviours this file is built around. The first three were verified in the shipped
 * 1.4.0 bundle; the fourth was measured on the live overlay (its evidence lives in `texture-gc.ts`).
 * - `Cubism4InternalModel.update()` ends with `model.update()` *then* `model.loadParameters()`, so
 *   parameters are restored from a snapshot taken mid-update. Writes from the ticker are
 *   discarded; `beforeModelUpdate` (emitted after physics/pose, right before `model.update()`) is
 *   the only point where a write survives the frame. That is where `params.applyFrame()` runs.
 * - `CubismEyeBlink` *sets* `ParamEyeLOpen`/`ParamEyeROpen` every frame, so nothing may write them.
 *   Breathing is additive (`addParameterValueById`), so app offsets are additive too.
 * - The engine's own lip sync is switched off (`lipSyncEnabled = false`) even though this pack's
 *   `LipSync` group lists `ParamMouthOpenY`: the mouth belongs to the facade (node 6, one absolute
 *   write per frame from the voice pipeline), so there must be exactly one owner of that channel.
 * - The Cubism renderer binds raw `WebGLTexture` handles, so Pixi's texture system never sees the
 *   atlases as used and its idle GC deletes them ~90 s into a run — she then draws nothing while
 *   still reporting 60 fps (measured, see {@link excludeFromTextureGc}). Every atlas is opted out
 *   right after load.
 *
 * One behaviour is *used* rather than worked around, by node 7.1: `CubismEyeBlink` picks its next
 * blink as `random() × (2 × 5 s − 1)` (`determinNextBlinkingTiming`), so blinking is irregular
 * without any timer of ours, and `CubismBreath` is one `sin` per parameter whose `cycle` is scaled
 * by `setBreathCycle`. That is why this file only chooses a gentler breath table and a per-launch
 * cycle: the life is the engine's, the tuning is ours.
 *
 * There is also one version skew this file has to absorb — see {@link adoptNewerCore}.
 */

import {
  type BreathParameter,
  type Cubism4InternalModel,
  Live2DModel,
} from "@jannchie/pixi-live2d-display/cubism4";
import type { Container, Ticker } from "pixi.js";

import { MODEL_LIBRARY } from "../../shared/avatar";
import { describeError, renderFallback } from "./fallback";
import { createParamAccess, type ParamAccess } from "./params";
import { ANCHOR_X, ANCHOR_Y, type Box, placeAvatar, type Size } from "./placement";
import { excludeFromTextureGc } from "./texture-gc";

/**
 * The bundled pack, vendored by node 2.1. Served as a static byte range from `public/`, so the
 * overlay needs no asset protocol and no file picker (the model library is a closed list of one).
 *
 * Derived from {@link MODEL_LIBRARY} so the URL and the user's `avatar.modelFile` can never drift
 * apart; the literal is only the fallback for a library that somehow lost its first entry.
 */
export const MODEL_URL: string = MODEL_LIBRARY[0]?.path ?? "/models/allice/allice.model3.json";

/**
 * The URL for a saved `avatar.modelFile`, restricted to the closed library.
 *
 * `null` (never chosen), an empty string, or a hand-edited path that is not in
 * {@link MODEL_LIBRARY} all mean the bundled default — a settings value must never be able to make
 * the renderer fetch an arbitrary URL, which is also what keeps this app out of Live2D's
 * "Expandable Applications" category.
 */
export function modelUrlFor(modelFile: string | null): string {
  return MODEL_LIBRARY.find((entry) => entry.path === modelFile)?.path ?? MODEL_URL;
}

/** What the user can do about a model that will not load. */
export const MODEL_HINT =
  "Add the model folder under public/models/allice/ and reopen the overlay from the tray.";

/**
 * The breath, as node 7.1 specifies it — the plan's table, verbatim.
 *
 * The engine's own default is a much larger sway (peaks 15/8/10/4/0.5 against these 8/5/6/4/0.5 at
 * weight 0.5), and it is the first thing to look at when she seems to loll. At weight 0.5 the
 * effective head motion here is 4°/2.5°/3° over cycles of 6.5/3.5/5.5 s, and `ParamBreath` gives
 * the chest a 0.5 rise every 3.2 s: slow enough to read as breathing rather than as a nod.
 *
 * `weight` stays below 1 because breath is an *additive* layer: at full weight it would eat the
 * room the emotion and idle layers need (see `SWAY_BUDGET` in `idle.ts`).
 *
 * `ParamBodyAngleZ` is deliberately absent — the breath owns the body's X axis, and the idle track
 * owns the body's Z sway, so listing it here would be two sines on one channel.
 */
export const BREATH_PARAMETERS: readonly BreathParameter[] = [
  { parameterId: "ParamAngleX", offset: 0, peak: 8, cycle: 6.53, weight: 0.5 },
  { parameterId: "ParamAngleY", offset: 0, peak: 5, cycle: 3.53, weight: 0.5 },
  { parameterId: "ParamAngleZ", offset: 0, peak: 6, cycle: 5.53, weight: 0.5 },
  { parameterId: "ParamBodyAngleX", offset: 0, peak: 4, cycle: 15.53, weight: 0.5 },
  { parameterId: "ParamBreath", offset: 0, peak: 0.5, cycle: 3.23, weight: 0.5 },
];

/**
 * How far the per-launch breath cycle may drift from the nominal one: `1 ± 0.1`.
 *
 * `CubismBreath._currentTime` starts at 0 on every launch, so without this every start would begin
 * at the same point of the same curve and two windows side by side would move in lockstep. Scaling
 * every cycle by 0.9–1.1 keeps their ratios (the breath still "looks" like the same breath) while
 * the phase between two launches opens up by ~10 %: about 0.65 s per second of runtime on the
 * 6.53 s head term, which is plainly visible within a minute.
 */
export const BREATH_CYCLE_DRIFT = 0.1;

/**
 * The cycle multiplier for this launch, the plan's `1 + (rand − 0.5) × 0.2`.
 *
 * `random` is injectable so the range is a property of the function rather than of `Math.random`;
 * a non-finite draw is the middle of the range instead of a `NaN` cycle (the engine clamps a bad
 * cycle to 0.001 s, which would turn the breath into a 1 Hz shudder).
 */
export function breathCycleFor(random: () => number = Math.random): number {
  const draw = random();
  const unit = Number.isFinite(draw) ? Math.min(1, Math.max(0, draw)) : 0.5;
  return 1 + (unit - 0.5) * 2 * BREATH_CYCLE_DRIFT;
}

export interface AvatarLoadRequest {
  /** `app.stage`. */
  readonly container: Container;
  /** `app.screen` — CSS pixels. */
  readonly viewport: Size;
  /** `avatar.scale` from the settings snapshot. */
  readonly scale: number;
  /**
   * The model to load, from {@link modelUrlFor}. Absent means the bundled default.
   *
   * A URL rather than the raw `avatar.modelFile` on purpose: the caller goes through the closed
   * library, so this module never has to decide what a hand-edited path means.
   */
  readonly modelUrl?: string;
  /**
   * `app.ticker`.
   *
   * Deliberately the application's ticker and not `Ticker.shared`: the engine's automator only
   * accumulates `deltaTime` on it, and the actual update runs inside the render pass (see
   * `Live2DModel._onRenderCallback`). A second ticker would mean a second `requestAnimationFrame`
   * loop, and `window.__allice.fps()` would measure a ticker that is not the one driving her.
   */
  readonly ticker: Ticker;
}

/** The handle later nodes work against; nothing outside this module sees the engine. */
export interface Avatar {
  /** The Pixi display object, for breath tuning (node 7) and stage alpha (node 8). */
  readonly model: Live2DModel;
  /** The single write path into the parameters (nodes 5 and 6). */
  readonly params: ParamAccess;
  /** Re-places her after a window resize or a DPI change. */
  layout(viewport: Size): void;
  /** Applies a new `avatar.scale` without re-measuring the model. */
  setScale(scale: number): void;
}

/**
 * Reconciles the vendored Cubism core with the framework the engine ships (node 4.2, measured).
 *
 * The two are not the same SDK generation. `public/live2d/live2dcubismcore.min.js` comes from the
 * **Cubism 5 SDK for Web** (`csmGetVersion() = 100663297` = 6.0.0.1, node 1.4), while
 * `@jannchie/pixi-live2d-display` 1.4.0 bundles a Cubism 4-era web framework whose
 * `CubismModel.getDrawableRenderOrders()` reads `drawables.renderOrders`. Core 6 moved that array
 * to the model root: in the live model `drawables` has `count, ids, constantFlags, dynamicFlags,
 * textureIndices, drawOrders, opacities, maskCounts, vertexCounts, indexCounts, multiplyColors,
 * screenColors, parentPartIndices, blendModes, masks, vertexPositions, vertexUvs, indices` and no
 * `renderOrders`, while `model.renderOrders` is an `Int32Array(307)`.
 *
 * Without this, `doDrawModel()` throws `TypeError: Cannot read properties of undefined (reading
 * '0')` on every frame (the engine catches it into `console.error` and draws nothing), so the
 * window stays fully transparent with no hint panel — the exact failure mode this node exists to
 * prevent. The fix is a view alias, not an engine patch: the data is the same array the framework
 * expects, it is only stored under a different owner. Older cores are untouched (the guard).
 */
function adoptNewerCore(internal: Cubism4InternalModel): void {
  const core = internal.coreModel as unknown as {
    getModel?: () => {
      readonly renderOrders?: Int32Array;
      readonly drawables?: { renderOrders?: Int32Array };
    };
  };
  const raw = core.getModel?.();
  const drawables = raw?.drawables;
  if (raw === undefined || drawables === undefined) {
    return;
  }
  if (drawables.renderOrders !== undefined || !(raw.renderOrders instanceof Int32Array)) {
    return;
  }
  drawables.renderOrders = raw.renderOrders;
}

/**
 * Shows the in-window hint and hides the canvas.
 *
 * `reason` is appended to the panel verbatim, so callers should pass one sentence that ends in a
 * full stop; the expected model path comes from the request (or the bundled default) rather than
 * from a constant, so a hint can never name a file the user did not ask for.
 */
export function showFallback(reason: string, modelUrl: string = MODEL_URL): void {
  renderFallback({
    title: "The avatar could not load",
    detail: reason,
    expectedPath: modelUrl,
    hint: MODEL_HINT,
  });
}

/**
 * Loads the bundled model, anchors her feet to the bottom of the viewport and returns the handle.
 *
 * Returns `null` — after rendering the hint panel — instead of throwing: the overlay is a
 * transparent window, so an unhandled rejection would leave the user with nothing to look at.
 */
export async function loadAvatar(request: AvatarLoadRequest): Promise<Avatar | null> {
  const modelUrl = request.modelUrl ?? MODEL_URL;
  let model: Live2DModel;
  try {
    model = await Live2DModel.from(modelUrl, { ticker: request.ticker });
  } catch (error) {
    showFallback(`The model could not be loaded (${describeError(error)}).`, modelUrl);
    return null;
  }

  const internal = model.internalModel as Cubism4InternalModel | undefined;
  if (internal === undefined) {
    showFallback("The Live2D engine loaded the model but produced no internal model.", modelUrl);
    return null;
  }

  // Before the first frame. Pixi's idle GC deletes a source whose GL texture nothing has bound for
  // 60 s, and this renderer bypasses Pixi's texture binding entirely, so both 4096² atlases are
  // reclaimed ~90 s into every run: the engine then binds deleted handles, the canvas stays empty
  // and only a reload brings her back (measured — see `texture-gc.ts`). Opting the model's own
  // sources out is the narrow fix: they are the only textures this page must never lose.
  excludeFromTextureGc(model.textures);

  adoptNewerCore(internal);

  // One full update cycle before measuring. Vertex positions are computed by `CubismModel.update()`,
  // which the engine only calls while rendering, so a measurement taken straight after `from()`
  // would read the untouched buffers and anchor a wrong box. `dt = 0` advances nothing: this is
  // the same cycle the first rendered frame runs, minus the time step.
  internal.update(0, 0);

  model.anchor.set(ANCHOR_X, ANCHOR_Y);
  // Engine-owned, left on: blink and breath are the life this node is not implementing itself.
  // `CubismEyeBlink`'s interval is randomized inside the engine (5 s nominal, `random() × 9 s`
  // between blinks), so turning it on *is* the irregularity — a timer here would only make it
  // metronomic, and a write to the eye-open parameters would be erased by the next blink update.
  model.setEyeBlinkEnabled(true);
  model.setBreathEnabled(true);
  // Node 7.1: the plan's gentler breath table, then a per-launch cycle. Order matters only in the
  // sense that `setBreathCycle` re-applies whatever parameters are installed, so the table has to be
  // there first or the cycle is stored without taking effect.
  internal.setBreathParameters([...BREATH_PARAMETERS]);
  internal.setBreathCycle(breathCycleFor());
  // CRITICAL (R-003): one owner per channel. This pack's `LipSync` group does list
  // `ParamMouthOpenY`, but the engine's lip-sync driver is not how the mouth is driven here —
  // node 6 writes `ParamMouthOpenY` through `params.set` from the voice pipeline, and an engine
  // driver writing the same channel would fight it frame by frame. The flag is only on the
  // internal model (the wrapper exposes a getter), which is why this line reaches through
  // `internal`.
  internal.setLipSyncEnabled(false);

  const layout = layoutScale(internal);
  const canvas: Size = { width: internal.width, height: internal.height };
  const box = scaleBox(measureSilhouette(internal), layout);

  const params = createParamAccess(internal.coreModel);
  internal.on("beforeModelUpdate", () => params.applyFrame());

  let viewport = request.viewport;
  let scale = request.scale;

  const place = (): void => {
    const placement = placeAvatar({ box, canvas, viewport, scale });
    model.scale.set(placement.scale);
    model.position.set(placement.x, placement.y);
  };

  place();
  request.container.addChild(model);

  return {
    model,
    params,
    layout(next) {
      viewport = next;
      place();
    },
    setScale(next) {
      scale = next;
      place();
    },
  };
}

/**
 * The union of every drawn vertex, in the model's canvas pixels.
 *
 * The manifest's canvas (3503 × 7777) has 521 px of empty space below her feet and 333 px above
 * her head, so anchoring the *canvas* bottom would leave her floating ~35 px above the window
 * edge at this window size. The silhouette is what "feet at the bottom" means. Drawables with no
 * vertices are skipped; zero-opacity ones are kept on purpose, because an expression or a
 * parameter toggle can reveal them later and a box that grows then would move her.
 */
function measureSilhouette(internal: Cubism4InternalModel): Box {
  const count = internal.getDrawableIDs().length;
  let left = Number.POSITIVE_INFINITY;
  let top = Number.POSITIVE_INFINITY;
  let right = Number.NEGATIVE_INFINITY;
  let bottom = Number.NEGATIVE_INFINITY;

  for (let index = 0; index < count; index += 1) {
    const vertices = internal.getDrawableVertices(index);
    for (let offset = 0; offset < vertices.length; offset += 2) {
      const x = vertices[offset];
      const y = vertices[offset + 1];
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
    }
  }

  if (!Number.isFinite(left) || !Number.isFinite(top)) {
    // Nothing measurable: let `placeAvatar` fall back to the canvas rectangle.
    return { left: 0, top: 0, right: 0, bottom: 0 };
  }
  return { left, top, right, bottom };
}

/** The factor the model's layout applies between canvas pixels and Pixi local units. */
function layoutScale(internal: Cubism4InternalModel): Size {
  return {
    width: internal.originalWidth > 0 ? internal.width / internal.originalWidth : 1,
    height: internal.originalHeight > 0 ? internal.height / internal.originalHeight : 1,
  };
}

/** Converts a measured box from canvas pixels into the model's local units. */
function scaleBox(box: Box, scale: Size): Box {
  return {
    left: box.left * scale.width,
    top: box.top * scale.height,
    right: box.right * scale.width,
    bottom: box.bottom * scale.height,
  };
}
