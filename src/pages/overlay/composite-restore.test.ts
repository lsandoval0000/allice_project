import { afterEach, describe, expect, it, vi } from "vitest";

import { createMoveSettle, DRAG_SETTLE_MS } from "./composite-restore";

afterEach(() => {
  vi.useRealTimers();
});

describe("createMoveSettle", () => {
  it("never fires a settle without a move", () => {
    vi.useFakeTimers();
    const settled = vi.fn();
    createMoveSettle(settled);

    vi.advanceTimersByTime(DRAG_SETTLE_MS * 10);

    expect(settled).not.toHaveBeenCalled();
  });

  it("fires exactly once, quiet after the move", () => {
    vi.useFakeTimers();
    const settled = vi.fn();
    const move = createMoveSettle(settled);

    move();
    vi.advanceTimersByTime(DRAG_SETTLE_MS - 1);
    expect(settled).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1);
    expect(settled).toHaveBeenCalledTimes(1);

    // One settle per drag, not one per quiet window.
    vi.advanceTimersByTime(DRAG_SETTLE_MS * 10);
    expect(settled).toHaveBeenCalledTimes(1);
  });

  it("a slow drag keeps re-arming and never settles mid-move", () => {
    vi.useFakeTimers();
    const settled = vi.fn();
    const move = createMoveSettle(settled);

    for (let tick = 0; tick < 10; tick += 1) {
      move();
      // 100 ms between moves, under the quiet window: the drag is still going.
      vi.advanceTimersByTime(100);
    }
    expect(settled).not.toHaveBeenCalled();

    vi.advanceTimersByTime(DRAG_SETTLE_MS);
    expect(settled).toHaveBeenCalledTimes(1);
  });
});
