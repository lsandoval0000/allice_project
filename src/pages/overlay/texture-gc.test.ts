import { describe, expect, it } from "vitest";

import { excludeFromTextureGc, type GcManagedTexture } from "./texture-gc";

/** A stand-in for a Pixi `TextureSource`: the collector's flag is the only thing that matters. */
function makeSource(autoGarbageCollect = true) {
  return { autoGarbageCollect };
}

/** A stand-in for a Pixi `Texture` over a source. */
function makeTexture(source: ReturnType<typeof makeSource> | null): GcManagedTexture {
  return { source };
}

describe("excludeFromTextureGc", () => {
  it("opts every atlas out of the idle GC", () => {
    // The bundled pack has exactly two atlases (both 4096²), and both must survive.
    const first = makeSource();
    const second = makeSource();
    const textures = [makeTexture(first), makeTexture(second)];

    expect(excludeFromTextureGc(textures)).toBe(2);
    expect(first.autoGarbageCollect).toBe(false);
    expect(second.autoGarbageCollect).toBe(false);
  });

  it("reports how many sources it changed, and is a no-op the second time", () => {
    const source = makeSource();
    const textures = [makeTexture(source)];

    expect(excludeFromTextureGc(textures)).toBe(1);
    // A second pass must not claim work: the caller (and its test) can trust the count.
    expect(excludeFromTextureGc(textures)).toBe(0);
    expect(source.autoGarbageCollect).toBe(false);
  });

  it("touches a shared source once, however many textures point at it", () => {
    const shared = makeSource();
    const textures = [makeTexture(shared), makeTexture(shared), makeTexture(shared)];

    expect(excludeFromTextureGc(textures)).toBe(1);
    expect(shared.autoGarbageCollect).toBe(false);
  });

  it("leaves an already-excluded source alone", () => {
    const source = makeSource(false);

    expect(excludeFromTextureGc([makeTexture(source)])).toBe(0);
    expect(source.autoGarbageCollect).toBe(false);
  });

  it("tolerates missing entries and sources instead of throwing mid-load", () => {
    const source = makeSource();

    expect(excludeFromTextureGc([])).toBe(0);
    expect(excludeFromTextureGc([null, undefined])).toBe(0);
    expect(excludeFromTextureGc([makeTexture(null)])).toBe(0);
    // A texture list with holes must still protect the real sources it does carry.
    expect(excludeFromTextureGc([null, makeTexture(source), undefined])).toBe(1);
    expect(source.autoGarbageCollect).toBe(false);
  });
});
