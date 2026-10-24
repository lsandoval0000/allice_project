/**
 * Keeps the avatar's own textures out of Pixi's idle texture GC.
 *
 * Why this module exists (measured on a live `pnpm tauri dev` overlay, 2026-10-26):
 *
 * 1. `@jannchie/pixi-live2d-display` draws by binding **raw `WebGLTexture` handles** it extracts
 *    from the Pixi `Texture`s once (`Live2DModel._onRenderCallback` → `extractWebGLTexture` →
 *    `renderer.texture.getGlSource`). Pixi's texture system never sees those binds, and
 *    `getGlSource`/`bindSource` are the only places that refresh a source's `_gcLastUsed`.
 * 2. So from the model's first frame on, both 4096² atlas sources look untouched to Pixi's
 *    `GCSystem` (`gcMaxUnusedTime` 60 s, a collection pass every 30 s) even though she is drawing
 *    at 60 fps. Measured: `_gcLastUsed` froze at 725 ms while the page clock ran to 66 s.
 * 3. At t ≈ 90.3 s the collector called `source.unload()` on both, `GlTextureSystem.onSourceUnload`
 *    ran `gl.deleteTexture` on both handles, and the engine kept binding its cached (now deleted)
 *    handles every frame: the console repeated `WebGL: INVALID_OPERATION: bindTexture: attempt to
 *    use a deleted object`, the canvas went to zero non-transparent pixels, and `fps()` stayed at
 *    ~60 with parameters still updating — the blank-canvas defect. A reload cleared it for another
 *    90 s, which is why it read as a first-boot problem.
 *
 * The engine tries to protect itself with `texture.source.touched = renderer.textureGC.count`, but
 * `touched` was the Pixi **v7** counter: in v8 the GC is time-based per source (`_gcLastUsed`), so
 * that write is inert.
 *
 * The fix is per source and opt-out: the model's atlases are the one thing this overlay must never
 * lose. Disabling the collector wholesale (`renderer.gc.enabled = false`) would instead keep every
 * transient texture the page ever creates alive forever — deliberately not done.
 *
 * Structural typing keeps this module pixi-free so the decision is unit-tested in `node`
 * (`vitest.config.ts` has no WebGL): both consumers (`Texture` / `TextureSource`) satisfy these
 * shapes as-is.
 */

/** The one field on a Pixi `TextureSource` that this module needs. */
export interface GcManagedSource {
  /**
   * Pixi's per-source opt-out: while `true`, the GC may unload the source (and delete its GL
   * texture) once it has been unused for `renderer.gc.maxUnusedTime`.
   */
  autoGarbageCollect: boolean;
}

/** A Pixi `Texture`, narrowed to the source the collector tracks. */
export interface GcManagedTexture {
  readonly source: GcManagedSource | null;
}

/**
 * Opts every distinct source behind `textures` out of the idle GC.
 *
 * Idempotent by design — it reports how many sources *this call* changed, so a second call is a
 * no-op and a test can prove it. Entries may be missing (`null`/`undefined`) and two textures may
 * share one atlas; a shared source is touched once, because the flag lives on the source.
 *
 * Call it after the model's textures have loaded, and again if the model is ever reloaded: the
 * flag is per `TextureSource`, and a reload builds new ones.
 */
export function excludeFromTextureGc(
  textures: readonly (GcManagedTexture | null | undefined)[],
): number {
  const seen = new Set<GcManagedSource>();
  let excluded = 0;

  for (const texture of textures) {
    const source = texture?.source;
    if (!source || seen.has(source)) {
      continue;
    }
    seen.add(source);

    if (source.autoGarbageCollect) {
      source.autoGarbageCollect = false;
      excluded += 1;
    }
  }

  return excluded;
}
