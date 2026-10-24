/**
 * Where the avatar sits on the stage.
 *
 * Kept pure and free of Pixi so the maths can be proven in `node` — the renderer itself cannot
 * be unit-tested (vitest has no WebGL context). `model.ts` measures the model once, then re-runs
 * this on every resize, DPI change and `avatar.scale` write.
 *
 * The contract with the Pixi model:
 * - `model.anchor` is {@link ANCHOR_X} / {@link ANCHOR_Y}, i.e. the bottom centre of the model's
 *   canvas rectangle;
 * - `box` and `canvas` are in the same units (the model's local space, after its own layout);
 * - the silhouette's bottom edge is pinned to the viewport's bottom edge and its horizontal
 *   centre to the viewport's centre, so she stands on the bottom of the window instead of on the
 *   empty margin her canvas may have below her feet.
 */

/** `model.anchor.x`: the canvas rectangle's horizontal centre. */
export const ANCHOR_X = 0.5;

/** `model.anchor.y`: 1 puts the anchor on the bottom edge, so a position pins her feet. */
export const ANCHOR_Y = 1;

/**
 * Fraction of the viewport the silhouette fills at `scale === 1`.
 *
 * The silhouette is measured once from the rest pose, while breath and physics keep moving hair
 * and shoulders by a few canvas pixels — a couple of screen pixels at 360 × 520. This headroom
 * is what keeps the top of her hair from clipping on the first breath. The bottom edge is not
 * affected: it stays pinned to the window's bottom edge with or without headroom.
 */
export const FIT_HEADROOM = 0.98;

/** A rectangle in the model's own (local) space. */
export interface Box {
  readonly left: number;
  readonly top: number;
  readonly right: number;
  readonly bottom: number;
}

export interface Size {
  readonly width: number;
  readonly height: number;
}

/** What `model.position` / `model.scale` must be set to. */
export interface Placement {
  readonly x: number;
  readonly y: number;
  readonly scale: number;
}

export interface PlacementRequest {
  /** The drawn silhouette, already converted to the model's local space. */
  readonly box: Box;
  /** The model's own canvas (`internalModel.width` / `internalModel.height`). */
  readonly canvas: Size;
  /** The Pixi screen (`app.screen`), i.e. CSS pixels. */
  readonly viewport: Size;
  /** `avatar.scale`: 1 fits the silhouette to the viewport, 2 doubles it. */
  readonly scale: number;
}

/**
 * Computes the model transform for the current viewport.
 *
 * `scale` multiplies the fit, it is not a raw pixel factor: the bundled canvas is 3503 × 7777
 * model pixels, so a literal 1:1 scale inside a 360 × 520 window would show a fragment of her
 * shoulder. `scale === 1` is "as large as the window allows".
 */
export function placeAvatar(request: PlacementRequest): Placement {
  const canvasWidth = positive(request.canvas.width, 1);
  const canvasHeight = positive(request.canvas.height, 1);
  const box = usableBox(request.box, { width: canvasWidth, height: canvasHeight });
  const width = box.right - box.left;
  const height = box.bottom - box.top;
  const multiplier = positive(request.scale, 1);
  const viewportWidth = positive(request.viewport.width, 0);
  const viewportHeight = positive(request.viewport.height, 0);

  const fit = Math.min(viewportWidth / width, viewportHeight / height) * FIT_HEADROOM;
  const scale = fit * multiplier;
  const centreX = (box.left + box.right) / 2;

  return {
    x: viewportWidth / 2 - (centreX - canvasWidth * ANCHOR_X) * scale,
    y: viewportHeight - (box.bottom - canvasHeight * ANCHOR_Y) * scale,
    scale,
  };
}

/** A finite, strictly positive number, or `fallback`. */
function positive(value: number, fallback: number): number {
  return Number.isFinite(value) && value > 0 ? value : fallback;
}

/**
 * The measured box, or the whole canvas when it cannot be trusted.
 *
 * An empty box happens when the engine has not computed vertex positions yet (or when a future
 * model keeps every drawable hidden); anchoring the canvas is then the harmless choice, and it
 * keeps the result finite instead of producing `NaN`/`Infinity` positions.
 */
function usableBox(box: Box, canvas: Size): Box {
  const finite =
    Number.isFinite(box.left) &&
    Number.isFinite(box.top) &&
    Number.isFinite(box.right) &&
    Number.isFinite(box.bottom);
  if (!finite || box.right - box.left <= 0 || box.bottom - box.top <= 0) {
    return { left: 0, top: 0, right: canvas.width, bottom: canvas.height };
  }
  return box;
}
