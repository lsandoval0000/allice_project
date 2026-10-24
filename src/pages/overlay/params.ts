/**
 * The overlay's single write path into the Live2D parameters.
 *
 * Why a facade at all: the engine restores parameters from a snapshot it takes mid-update
 * (`Cubism4InternalModel.update()` → `saveParameters()` … `model.update()` → `loadParameters()`),
 * so a write made from the ticker is discarded — sometimes after a visible flicker. The only
 * correct point is the `beforeModelUpdate` event, which fires after motion/expression/breath/
 * physics and immediately before `model.update()`. Application code must not talk to the core
 * model directly: it calls {@link ParamAccess.add} / {@link ParamAccess.set}, and `model.ts`
 * flushes the buffer from that hook.
 *
 * Two write modes, matching the sub-plan's ownership table:
 * - `add` is an offset for the frame it is written in: it accumulates onto whatever the engine
 *   wrote for that frame (breath is additive, so fighting it with absolutes would flicker).
 *   Emotion and idle use it, from a per-frame writer.
 * - `set` is an absolute write that *sticks*: it is re-applied on every frame until it is
 *   replaced. It has to be sticky, otherwise `loadParameters()` would restore the engine's value
 *   on the very next frame and the change would only be visible for 16 ms — the engine's own
 *   writes are per-frame state, not a base that survives. Lip sync is the only owner of
 *   `ParamMouthOpenY` and writes it every frame anyway, so the stickiness costs nothing there.
 *
 * The difference in lifetime is deliberate: an offset that stuck would leak the last value of a
 * writer that simply stopped (a finished gesture would hold her leaning), while an absolute value
 * is a statement about the parameter itself, and "she keeps the pose you set" is the honest
 * meaning of `set`. A writer that wants an offset to hold calls `add` from an `onFrame` writer.
 *
 * Written against the narrow structural interface {@link CoreParameters} rather than the
 * engine's `CubismModel` so the contract is provable in `node` with a fake core — the real
 * engine cannot run in vitest (no WebGL, no Cubism core binary).
 */

/** The five `CubismModel` calls the facade needs; `CubismModel` satisfies this as-is. */
export interface CoreParameters {
  getParameterIndex(parameterId: string): number;
  getParameterCount(): number;
  getParameterMinimumValue(parameterIndex: number): number;
  getParameterMaximumValue(parameterIndex: number): number;
  addParameterValueByIndex(parameterIndex: number, value: number): void;
  setParameterValueByIndex(parameterIndex: number, value: number): void;
}

export interface ParamAccess {
  /** Queues an additive offset for the current frame, clamped to the parameter's own range. */
  add(id: string, value: number): void;
  /**
   * Sets an absolute value that is re-applied every frame, clamped to the parameter's own range.
   * It holds until another `set` replaces it.
   */
  set(id: string, value: number): void;
  /**
   * Applies the queued writes: additive offsets are consumed, absolute values are re-applied.
   * Called once per frame from `beforeModelUpdate`; nothing else may call it, or an offset could
   * land twice.
   */
  applyFrame(): void;
}

interface Handle {
  readonly index: number;
  readonly minimum: number;
  readonly maximum: number;
}

interface Pending {
  readonly handle: Handle;
  value: number;
}

function warnMissing(id: string): void {
  console.warn(`[allice] the avatar model has no parameter ${id}; the write is ignored`);
}

/**
 * Builds the facade over one loaded model.
 *
 * Indices are resolved once per id (a `getParameterIndex` scan per write would be wasteful and
 * is easy to get wrong), and the min/max used for clamping are read from the model by index, so
 * the ranges are the author's own rather than a guess from the cdi3 file.
 */
export function createParamAccess(
  core: CoreParameters,
  warn: (id: string) => void = warnMissing,
): ParamAccess {
  const handles = new Map<string, Handle | null>();
  /** Offsets queued by this frame's writers; consumed by the next `applyFrame`. */
  const additions = new Map<number, Pending>();
  /** Absolute values held across frames; re-applied by every `applyFrame`. */
  const absolutes = new Map<number, Pending>();

  const resolve = (id: string): Handle | null => {
    const cached = handles.get(id);
    if (cached !== undefined) {
      return cached;
    }

    const index = core.getParameterIndex(id);
    const handle =
      index >= 0 && index < core.getParameterCount()
        ? {
            index,
            minimum: core.getParameterMinimumValue(index),
            maximum: core.getParameterMaximumValue(index),
          }
        : null;

    if (handle === null) {
      warn(id);
    }
    handles.set(id, handle);
    return handle;
  };

  return {
    add(id, value) {
      if (!Number.isFinite(value) || value === 0) {
        return;
      }
      const handle = resolve(id);
      if (handle === null) {
        return;
      }
      const pending = additions.get(handle.index);
      if (pending === undefined) {
        additions.set(handle.index, { handle, value });
        return;
      }
      pending.value += value;
    },

    set(id, value) {
      if (!Number.isFinite(value)) {
        return;
      }
      const handle = resolve(id);
      if (handle === null) {
        return;
      }
      absolutes.set(handle.index, { handle, value });
    },

    applyFrame() {
      // Offsets first, absolutes last: if anything ever targets the same id through both paths,
      // the absolute write is the one that survives.
      for (const pending of additions.values()) {
        core.addParameterValueByIndex(pending.handle.index, clamp(pending.value, pending.handle));
      }
      // Additive offsets belong to the frame that wrote them.
      additions.clear();
      // Absolute values do not: the engine restores its own parameters at the end of every
      // update (`loadParameters()`), so re-applying is what makes a `set` outlive one frame.
      for (const pending of absolutes.values()) {
        core.setParameterValueByIndex(pending.handle.index, clamp(pending.value, pending.handle));
      }
    },
  };
}

/** Clamps to the model's own range; a model that reports no usable range is left unclamped. */
function clamp(value: number, handle: Handle): number {
  if (!Number.isFinite(handle.minimum) || !Number.isFinite(handle.maximum)) {
    return value;
  }
  return Math.min(handle.maximum, Math.max(handle.minimum, value));
}
