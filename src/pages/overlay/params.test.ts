import { describe, expect, it, vi } from "vitest";

import { type CoreParameters, createParamAccess } from "./params";

/** Parameter ranges measured on the bundled model through the vendored core. */
const RANGES: Record<string, readonly [number, number]> = {
  ParamAngleZ: [-30, 30],
  ParamMouthForm: [-1, 1],
  ParamBrowLY: [-1, 1],
  ParamMouthOpenY: [0, 1],
};

interface FakeCore {
  readonly core: CoreParameters;
  /** What the "engine" has written for this frame, by index. */
  readonly values: Map<number, number>;
  readonly calls: {
    index: number;
    add: [number, number][];
    set: [number, number][];
  };
}

/**
 * A stand-in for `CubismModel` that keeps the two behaviours the facade relies on: `add` reads
 * the current value, `set` replaces it. Deliberately does *not* clamp — the real core clamps the
 * result, so clamping only in the facade would go unnoticed against a clamping fake.
 */
function fakeCore(): FakeCore {
  const ids = Object.keys(RANGES);
  const values = new Map<number, number>();
  const calls: FakeCore["calls"] = { index: 0, add: [], set: [] };

  const core: CoreParameters = {
    getParameterIndex(parameterId) {
      calls.index += 1;
      return ids.indexOf(parameterId);
    },
    getParameterCount: () => ids.length,
    getParameterMinimumValue: (index) => RANGES[ids[index]][0],
    getParameterMaximumValue: (index) => RANGES[ids[index]][1],
    addParameterValueByIndex(index, value) {
      calls.add.push([index, value]);
      values.set(index, (values.get(index) ?? 0) + value);
    },
    setParameterValueByIndex(index, value) {
      calls.set.push([index, value]);
      values.set(index, value);
    },
  };

  return { core, values, calls };
}

const indexOf = (id: string): number => Object.keys(RANGES).indexOf(id);

describe("createParamAccess", () => {
  it("resolves each parameter id once, not once per write", () => {
    const { core, calls } = fakeCore();
    const params = createParamAccess(core);

    params.add("ParamMouthForm", 0.2);
    params.add("ParamMouthForm", 0.1);
    params.applyFrame();
    params.add("ParamMouthForm", 0.3);
    params.applyFrame();

    expect(calls.index).toBe(1);
  });

  it("adds onto the value the engine wrote for the frame", () => {
    const { core, values } = fakeCore();
    const params = createParamAccess(core);
    const mouthForm = indexOf("ParamMouthForm");

    // The engine's own writers (a motion, an expression) got there first.
    values.set(mouthForm, 0.25);

    params.add("ParamMouthForm", 0.5);
    params.applyFrame();

    expect(values.get(mouthForm)).toBeCloseTo(0.75, 10);
  });

  it("sums several additive writes queued in one frame", () => {
    const { core, values } = fakeCore();
    const params = createParamAccess(core);

    params.add("ParamBrowLY", 0.2);
    params.add("ParamBrowLY", 0.3);
    params.applyFrame();

    expect(values.get(indexOf("ParamBrowLY"))).toBeCloseTo(0.5, 10);
  });

  it("overwrites with set, whatever the engine wrote", () => {
    const { core, values } = fakeCore();
    const params = createParamAccess(core);
    const mouth = indexOf("ParamMouthOpenY");

    values.set(mouth, 0.9);

    params.set("ParamMouthOpenY", 0.2);
    params.applyFrame();

    expect(values.get(mouth)).toBe(0.2);
  });

  it("lets a set win over an add for the same parameter in the same frame", () => {
    const { core, values } = fakeCore();
    const params = createParamAccess(core);

    params.add("ParamMouthForm", 0.4);
    params.set("ParamMouthForm", -0.6);
    params.applyFrame();

    expect(values.get(indexOf("ParamMouthForm"))).toBe(-0.6);
  });

  it("clamps to the model's own range, read by index", () => {
    const { core, values } = fakeCore();
    const params = createParamAccess(core);
    const angle = indexOf("ParamAngleZ");
    const mouth = indexOf("ParamMouthOpenY");

    params.set("ParamAngleZ", 99);
    params.add("ParamAngleZ", 100);
    params.set("ParamMouthOpenY", -5);
    params.applyFrame();

    expect(values.get(angle)).toBe(30);
    expect(values.get(mouth)).toBe(0);
  });

  it("is additive-safe across frames: the engine's new value is the base", () => {
    const { core, values } = fakeCore();
    const params = createParamAccess(core);
    const angle = indexOf("ParamAngleZ");

    params.add("ParamAngleZ", 5);
    params.applyFrame();
    expect(values.get(angle)).toBe(5);

    // Next frame: the engine wrote its own value again (breath, physics) and we add on top.
    values.set(angle, -12);
    params.add("ParamAngleZ", 5);
    params.applyFrame();
    expect(values.get(angle)).toBe(-7);
  });

  it("clears the additive offsets after a frame, so an offset is never applied twice", () => {
    const { core, values } = fakeCore();
    const params = createParamAccess(core);
    const angle = indexOf("ParamAngleZ");

    params.add("ParamAngleZ", 5);
    params.applyFrame();
    // The engine rewrote the parameter for the next frame; the offset must not be added again.
    values.set(angle, 0);
    params.applyFrame();

    expect(values.get(angle)).toBe(0);
  });

  it("re-applies an absolute value every frame, so a set outlives the engine's restore", () => {
    const { core, values, calls } = fakeCore();
    const params = createParamAccess(core);
    const angle = indexOf("ParamAngleZ");

    params.set("ParamAngleZ", 30);
    params.applyFrame();
    expect(values.get(angle)).toBe(30);

    // What `Cubism4InternalModel.update()` does at the end of every frame: parameters go back to
    // the snapshot taken mid-update. Without the re-apply the poke would be visible for 16 ms.
    values.set(angle, 0);
    params.applyFrame();
    expect(values.get(angle)).toBe(30);
    values.set(angle, 0);
    params.applyFrame();
    expect(values.get(angle)).toBe(30);

    expect(calls.set).toHaveLength(3);
  });

  it("replaces an absolute value instead of stacking it", () => {
    const { core, values } = fakeCore();
    const params = createParamAccess(core);
    const angle = indexOf("ParamAngleZ");

    params.set("ParamAngleZ", 12);
    params.set("ParamAngleZ", -4);
    params.applyFrame();

    expect(values.get(angle)).toBe(-4);
  });

  it("ignores unknown ids, non-finite values and no-op offsets", () => {
    const { core, calls } = fakeCore();
    const warn = vi.fn();
    const params = createParamAccess(core, warn);

    params.add("ParamNope", 1);
    params.set("ParamNope", 1);
    params.add("ParamMouthForm", Number.NaN);
    params.set("ParamMouthOpenY", Number.POSITIVE_INFINITY);
    params.add("ParamMouthForm", 0);
    params.applyFrame();

    expect(calls.add).toHaveLength(0);
    expect(calls.set).toHaveLength(0);
    // One warning per unknown id, not one per write.
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn).toHaveBeenCalledWith("ParamNope");
  });

  it("reports only ids the model actually lacks (index bounds, not just -1)", () => {
    const { core } = fakeCore();
    const warn = vi.fn();
    const outOfRange: CoreParameters = {
      ...core,
      getParameterCount: () => 2,
      getParameterIndex: () => 3,
    };

    createParamAccess(outOfRange, warn).add("ParamAngleZ", 1);

    expect(warn).toHaveBeenCalledWith("ParamAngleZ");
  });
});
