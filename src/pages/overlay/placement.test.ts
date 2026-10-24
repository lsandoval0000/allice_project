import { describe, expect, it } from "vitest";

import {
  ANCHOR_X,
  ANCHOR_Y,
  type Box,
  FIT_HEADROOM,
  type Placement,
  placeAvatar,
  type Size,
} from "./placement";

/**
 * The bundled model, measured through the vendored core on 2026-10-26:
 * canvas 3503 × 7777 model pixels, drawn silhouette (380.8, 332.6)–(3081.1, 7256.8).
 */
const CANVAS: Size = { width: 3503, height: 7777 };
const SILHOUETTE: Box = { left: 380.8, top: 332.6, right: 3081.1, bottom: 7256.8 };
/** The overlay's client area at 100 % display scale (node 3.3 measured 360 × 520). */
const VIEWPORT: Size = { width: 360, height: 520 };

/** Maps a canvas point through a placement exactly the way Pixi applies anchor + scale. */
function toStage(point: { x: number; y: number }, canvas: Size, placement: Placement) {
  return {
    x: placement.x + (point.x - canvas.width * ANCHOR_X) * placement.scale,
    y: placement.y + (point.y - canvas.height * ANCHOR_Y) * placement.scale,
  };
}

function feetOf(box: Box) {
  return { x: (box.left + box.right) / 2, y: box.bottom };
}

describe("placeAvatar", () => {
  it("pins her feet to the bottom edge and centres her horizontally", () => {
    const placement = placeAvatar({
      box: SILHOUETTE,
      canvas: CANVAS,
      viewport: VIEWPORT,
      scale: 1,
    });
    const feet = toStage(feetOf(SILHOUETTE), CANVAS, placement);

    expect(feet.y).toBeCloseTo(VIEWPORT.height, 6);
    expect(feet.x).toBeCloseTo(VIEWPORT.width / 2, 6);
  });

  it("fits the silhouette to the window height at scale 1, with breathing headroom", () => {
    const placement = placeAvatar({
      box: SILHOUETTE,
      canvas: CANVAS,
      viewport: VIEWPORT,
      scale: 1,
    });
    const drawnHeight = (SILHOUETTE.bottom - SILHOUETTE.top) * placement.scale;

    expect(drawnHeight).toBeCloseTo(VIEWPORT.height * FIT_HEADROOM, 6);
    // 9.2 % of the 520 px window is empty canvas (5.5 % below her feet, 3.7 % above her head),
    // which is exactly what this placement compensates for.
    expect(placement.scale).toBeCloseTo((520 / 6924.2) * FIT_HEADROOM, 5);
    // Her drawn width stays inside the 360 px window: 2700.3 × 0.0736 ≈ 199 px.
    expect((SILHOUETTE.right - SILHOUETTE.left) * placement.scale).toBeLessThan(VIEWPORT.width);
  });

  it("multiplies the fit by avatar.scale and keeps the feet anchored", () => {
    const single = placeAvatar({
      box: SILHOUETTE,
      canvas: CANVAS,
      viewport: VIEWPORT,
      scale: 1,
    });
    const doubled = placeAvatar({
      box: SILHOUETTE,
      canvas: CANVAS,
      viewport: VIEWPORT,
      scale: 2,
    });

    expect(doubled.scale).toBeCloseTo(single.scale * 2, 10);
    expect(toStage(feetOf(SILHOUETTE), CANVAS, doubled).y).toBeCloseTo(VIEWPORT.height, 6);
    expect(toStage(feetOf(SILHOUETTE), CANVAS, doubled).x).toBeCloseTo(VIEWPORT.width / 2, 6);
  });

  it("fits by width when the silhouette is wider than the window", () => {
    const wide: Box = { left: 0, top: 0, right: 1000, bottom: 100 };
    const placement = placeAvatar({
      box: wide,
      canvas: { width: 1000, height: 100 },
      viewport: VIEWPORT,
      scale: 1,
    });

    expect(placement.scale).toBeCloseTo((VIEWPORT.width / 1000) * FIT_HEADROOM, 10);
    expect(toStage(feetOf(wide), { width: 1000, height: 100 }, placement).y).toBeCloseTo(
      VIEWPORT.height,
      6,
    );
  });

  it("falls back to the whole canvas when the measured box is empty or not finite", () => {
    const empty = { left: 0, right: 0, top: 0, bottom: 0 };
    const broken = { left: Number.NaN, right: 10, top: 0, bottom: 10 };

    for (const box of [empty, broken]) {
      const placement = placeAvatar({ box, canvas: CANVAS, viewport: VIEWPORT, scale: 1 });
      expect(placement.scale).toBeCloseTo((VIEWPORT.height / CANVAS.height) * FIT_HEADROOM, 10);
      expect(Number.isFinite(placement.x)).toBe(true);
      expect(Number.isFinite(placement.y)).toBe(true);
      // The canvas bottom is the anchor, so an unmeasured model still stands on the bottom edge.
      expect(placement.y).toBeCloseTo(VIEWPORT.height, 10);
    }
  });

  it("ignores a non-finite, zero or negative scale instead of collapsing the model", () => {
    const baseline = placeAvatar({
      box: SILHOUETTE,
      canvas: CANVAS,
      viewport: VIEWPORT,
      scale: 1,
    });

    for (const scale of [Number.NaN, Number.POSITIVE_INFINITY, 0, -3]) {
      const placement = placeAvatar({ box: SILHOUETTE, canvas: CANVAS, viewport: VIEWPORT, scale });
      expect(placement.scale).toBeCloseTo(baseline.scale, 10);
      expect(placement.x).toBeCloseTo(baseline.x, 10);
      expect(placement.y).toBeCloseTo(baseline.y, 10);
    }
  });

  it("stays finite when the viewport has not been measured yet", () => {
    const placement = placeAvatar({
      box: SILHOUETTE,
      canvas: CANVAS,
      viewport: { width: 0, height: 0 },
      scale: 1,
    });

    expect(placement.scale).toBe(0);
    expect(Number.isFinite(placement.x)).toBe(true);
    expect(Number.isFinite(placement.y)).toBe(true);
  });
});
