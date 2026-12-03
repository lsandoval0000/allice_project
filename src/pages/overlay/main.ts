/**
 * Overlay entry: the transparent Pixi stage, the bundled model, the face, the mouth and the idle
 * layer.
 *
 * What this file owns: a webgl stage with alpha and DPI handling (`app.ts`), the bundled allice
 * model anchored feet-bottom at `avatar.scale` (`model.ts`), the parameter facade the rest of the
 * sub-plan writes through (`params.ts`), a hint panel instead of a blank transparent window when any
 * of it cannot start (`fallback.ts`), and the wiring that turns backend events into a face:
 * `reply.mood` → `emotion.ts` plus the accent in `idle.ts`, `tts.rms` / `reply.delta` → `lipsync.ts`.
 *
 * What it deliberately does not own: the window's geometry. `window-anchor.ts` owns that — boot,
 * the tray's "Show avatar" and a monitor change are the only re-anchors, and a drag is a
 * session-only override. This file only asks for an anchor and then attaches through the returned
 * {@link Overlay} — `onFrame` for per-frame writers, then `avatar.params.add` / `.set`;
 * `avatar.model` for breath tuning; `avatar.layout` for geometry *inside* the window.
 *
 * Two hard rules live here:
 * - **One loop.** Everything rides `app.ticker` through {@link Overlay.onFrame}. No
 *   `requestAnimationFrame`, no second ticker: `window.__allice.fps()` must measure the loop that
 *   actually draws her, and two loops would also mean two writes per frame into `params`.
 * - **Mood comes from the event only.** `reply.mood` is the single source; `reply.delta` carries
 *   display text and is used for nothing but the lip-sync fallback's timing. Guessing a mood from
 *   words would fight the model's own tag and is exactly what R-002 forbids.
 *
 * The per-frame order is the Blueprint's: the three additive layers (emotion, idle, gesture) are
 * summed and budgeted, then lip sync is written last (`set`). `ParamMouthOpenY` is lip sync's alone,
 * so the order is not a correctness dependency — but keeping it fixed means the one absolute writer
 * has one documented slot and the additive layers cannot accidentally land after it.
 */

import "./styles.css";

import { type BackendClient, backendClient } from "../../shared/api";
import { createOverlayApp, type OverlayApp } from "./app";
import { readAvatarConfig } from "./avatar-config";
import { watchCompositeAfterDrag } from "./composite-restore";
import { PARAM_IDS, type ParamId } from "./emotion";
import { EmotionState } from "./emotion-state";
import { describeError, renderFallback } from "./fallback";
import { apportionSway, GesturePlayer, sampleIdle } from "./idle";
import { LipSync } from "./lipsync";
import type { Avatar } from "./model";
import {
  anchorOverlay,
  probeAnchor,
  subscribeAvatarConfig,
  watchScaleChanges,
} from "./window-anchor";

const CORE_URL = "/live2d/live2dcubismcore.min.js";

/**
 * The idle sway as the live protocol sees it.
 *
 * `sample` is the same pure function the frame writer calls, bound to this launch's seed, so the
 * phase-difference between two launches can be proved as a number (`sample(1000)` on each) instead
 * of by eye.
 */
export interface IdleSway {
  /** This launch's phase seed: 32 random bits, chosen once in {@link bootOverlay}. */
  readonly seed: number;
  sample(nowMs: number): Partial<Record<ParamId, number>>;
}

export interface Overlay {
  readonly app: OverlayApp;
  readonly avatar: Avatar;
  /**
   * The mood machine. Exposed for the live validation protocol (node 5.2/6.x drive it through
   * `window.__alliceAvatar` to measure the easing without needing a model call). Production code
   * should call {@link Overlay.setMood} instead, so the accent is not forgotten.
   */
  readonly emotion: EmotionState;
  /** The mouth. Exposed for the same reason; `tts.rms` / `tts.end` are its production inputs. */
  readonly lipSync: LipSync;
  /**
   * The node 7.1 accent player. Exposed so the live protocol can fire one directly
   * (`__alliceAvatar.gestures.trigger("sad", performance.now())`) and read it back with
   * `snapshot(now)` — before/during/after, without waiting for a chat turn.
   */
  readonly gestures: GesturePlayer;
  /** The idle sway, as a seed plus the pure sampler it drives. */
  readonly idle: IdleSway;
  /**
   * Accepts a mood: the eased face **and** its one-shot accent, in one call.
   *
   * This is the only mood entry point in the overlay. `reply.mood`/`reply.error` go through it, and
   * so should anything else, because the accent has to be triggered by the *event* — deriving it
   * from `emotion.snapshot().mood` every frame would re-fire it 60 times a second.
   */
  setMood(mood: string, intensity: number): void;
  /**
   * Registers a per-frame writer and returns its unsubscribe function.
   *
   * Runs *before* Pixi's render pass (default ticker priority 0 vs. the renderer's `LOW`), which
   * is what lets a writer queue parameter changes that the model applies in the same frame.
   */
  onFrame(callback: (nowMs: number) => void): () => void;
}

declare global {
  interface Window {
    /**
     * Development-only handle on the running overlay: `window.__alliceAvatar.avatar.params` is
     * how the live validation protocol pokes a parameter (`set("ParamAngleZ", 30)`) and how later
     * nodes check their writers without editing this file. `import.meta.env.DEV` drops the whole
     * assignment from a production build; `window.__allice.fps` is the shipped instrument.
     */
    __alliceAvatar?: Overlay;
  }
}

/**
 * Boots the overlay. Returns `null` when a hint panel was rendered instead.
 *
 * The engine is imported dynamically on purpose: `@jannchie/pixi-live2d-display/cubism4` throws
 * while evaluating when `window.Live2DCubismCore` is missing, and a static import would take the
 * whole module graph down before any fallback could run.
 */
export async function bootOverlay(): Promise<Overlay | null> {
  if (typeof window.Live2DCubismCore === "undefined") {
    renderFallback({
      title: "The Live2D runtime did not load",
      detail: `overlay.html loads the Cubism core as a classic script, and ${CORE_URL} did not define it.`,
      hint: "Rebuild the app (pnpm build) so public/live2d/ is served, then reopen the overlay from the tray.",
    });
    return null;
  }

  let app: OverlayApp;
  try {
    app = await createOverlayApp();
  } catch (error) {
    renderFallback({
      title: "The avatar overlay could not start",
      detail: `The WebGL renderer failed to initialise (${describeError(error)}).`,
      hint: "Check that hardware acceleration is enabled for WebView2, then reopen the overlay from the tray.",
    });
    return null;
  }

  let loadAvatar: typeof import("./model")["loadAvatar"];
  let modelUrlFor: typeof import("./model")["modelUrlFor"];
  try {
    ({ loadAvatar, modelUrlFor } = await import("./model"));
  } catch (error) {
    renderFallback({
      title: "The Live2D engine could not load",
      detail: `The rendering module failed to start (${describeError(error)}).`,
      hint: "Reinstall the app's dependencies (pnpm install), then reopen the overlay from the tray.",
    });
    return null;
  }

  // The window first, the model second (node 8.2). The anchor may resize the window, so measuring
  // her against the pre-anchor viewport would lay her out for a footprint that no longer exists —
  // at 150 % the created window is 360 × 520 *logical*, and the anchored one 240 × 346.67.
  const config = await readAvatarConfig();
  let current = config;
  const anchor = await anchorOverlay(current.monitor);
  if (anchor.fellBack && current.monitor !== null) {
    // Exactly one line, naming the monitor that was saved. The Settings tab says the same thing;
    // a silent move to the primary monitor would be indistinguishable from a placement bug.
    console.warn(
      `[allice] the saved monitor ${current.monitor} is not attached; using ${anchor.monitor?.name ?? "the default monitor"}.`,
    );
  }
  // Stage alpha *is* `avatar.opacity` — no idle fade, no timer, no ramp (R-005); it changes only
  // when the config event says the document did.
  app.stage.alpha = current.opacity;

  const avatar = await loadAvatar({
    container: app.stage,
    viewport: { width: app.screen.width, height: app.screen.height },
    scale: current.scale,
    modelUrl: modelUrlFor(current.modelFile),
    ticker: app.ticker,
  });
  if (avatar === null) {
    return null;
  }

  // `resizeTo: window` keeps the canvas at the window size; this keeps *her* bottom-centred in it.
  app.renderer.on("resize", () => {
    avatar.layout({ width: app.screen.width, height: app.screen.height });
  });
  // The anchor above resized the window before that listener existed, so Pixi's queued resize for
  // it has already been delivered and would never be seen again: one explicit layout closes the
  // gap. If the resize is still pending, this call is merely redundant and the listener catches it.
  avatar.layout({ width: app.screen.width, height: app.screen.height });

  const emotion = new EmotionState();
  const lipSync = new LipSync();
  const gestures = new GesturePlayer();
  // 32 random bits, not a fractional `Math.random()`: `sampleIdle` mixes the seed with an integer
  // hash, so an integer is the honest input, and it is short enough to quote in a report.
  const idleSeed = Math.floor(Math.random() * 0x1_0000_0000);
  const idle: IdleSway = {
    seed: idleSeed,
    sample: (nowMs) => sampleIdle(nowMs, idleSeed),
  };

  const overlay: Overlay = {
    app,
    avatar,
    emotion,
    lipSync,
    gestures,
    idle,
    setMood(mood, intensity) {
      const now = performance.now();
      emotion.setMood(mood, intensity, now);
      // The accent is tied to the event, not to the state: this line runs once per accepted mood.
      gestures.trigger(mood, now);
    },
    onFrame(callback) {
      const tick = (): void => callback(performance.now());
      app.ticker.add(tick);
      return () => app.ticker.remove(tick);
    },
  };

  // One frame writer, in the Blueprint's order. The engine has already written blink (absolute) and
  // breath (additive) inside the model's own update by the time this runs; the three layers below
  // are ours, all additive, and the mouth is the single absolute write.
  const stopFrames = overlay.onFrame((nowMs) => {
    // 1. The held mood, eased toward its target (node 5.2).
    // 2. The idle sway — a pure function of the clock and this launch's seed (node 7.1).
    // 3. The accent, empty except for 600 ms after a mood change (node 7.1).
    // Summed and budgeted together: `apportionSway` is where saturation is decided, because the
    // facade can only clamp one queued value to the model's range, not the three layers' total.
    const offsets = apportionSway([
      emotion.update(nowMs),
      idle.sample(nowMs),
      gestures.update(nowMs),
    ]);
    for (const id of PARAM_IDS) {
      const value = offsets[id];
      if (value !== undefined) {
        avatar.params.add(id, value);
      }
    }
    // 4. Lip sync last and absolute: `ParamMouthOpenY` has no other writer (node 6).
    avatar.params.set("ParamMouthOpenY", lipSync.update(nowMs));
  });

  // Live settings (node 8.2). The event carries only the *reason*; the values are re-read from the
  // same projection used at boot, so the settings document stays the single source of truth and no
  // event can deliver a value the document does not hold.
  const stopConfig = await subscribeAvatarConfig(async (reason) => {
    try {
      const next = await readAvatarConfig();
      const monitorChanged = next.monitor !== current.monitor;
      current = next;
      // "Show avatar" is the documented re-anchor; a monitor change has to move her. A scale or
      // opacity change must NOT move the window: that is the whole point of a session-only drag.
      if (reason === "show" || monitorChanged) {
        await anchorOverlay(next.monitor);
      }
      avatar.setScale(next.scale);
      app.stage.alpha = next.opacity;
    } catch (error) {
      // A failed window write must not leave an unhandled rejection behind, and must not stop the
      // next event: the overlay keeps rendering with what it already had.
      console.error("[allice] could not apply the avatar settings", error);
    }
  });
  // A cross-DPI rescale is corrected only inside the short window after our own anchor; a later
  // scale change is the user dragging her across monitors, and it must not be undone.
  const stopScale = await watchScaleChanges(() => current.monitor);

  // The drag's end, inside the webview: the composite re-present that repairs the solid box a
  // move loop can leave behind her (see composite-restore.ts).
  const stopComposite = await watchCompositeAfterDrag(app);

  // The overlay is its own webview with its own module graph, so this is its own client and its own
  // SSE connection: the chat window's stream is a different object in a different JS context, and a
  // mood must reach the face whether or not that window is open.
  const stopEvents = attachBackend(overlay, backendClient);
  window.addEventListener(
    "pagehide",
    () => {
      stopFrames();
      stopEvents();
      stopConfig();
      stopScale();
      stopComposite();
      backendClient.disconnect();
    },
    { once: true },
  );
  void backendClient.connect().catch((error: unknown) => {
    console.error("[allice] the avatar could not reach the sidecar", error);
  });

  if (import.meta.env.DEV) {
    window.__alliceAvatar = overlay;
    // The measuring instrument of nodes 8.2/10.2: `await window.__alliceAnchor.probe()` reports
    // the gap to the work area and the physical footprint, on the monitor the current config names.
    window.__alliceAnchor = { probe: () => probeAnchor(current.monitor) };
  }

  return overlay;
}

/**
 * Subscribes the face and the mouth to the backend's event stream; returns the unsubscribe bundle.
 *
 * Kept in this module (rather than a `behaviour.ts`) because it is pure wiring: each handler is one
 * line into a pure module, and the only thing worth reviewing here is *which* event maps to what.
 * The subscriptions and the connect both belong to this webview — the chat window has its own.
 *
 * Note what is **not** here: nothing derives a mood from `reply.delta` or any other text. The mood
 * tag is parsed by the backend (`core/allice_core/llm/mood.py`), published once per turn as
 * `reply.mood`, and that event is the only writer of `EmotionState.setMood`.
 */
export function attachBackend(overlay: Overlay, client: BackendClient = backendClient): () => void {
  const { lipSync } = overlay;
  const offs = [
    client.on("reply.mood", ({ mood, intensity }) => {
      // Face plus accent in one call, so a mood can never move her without reacting to it.
      overlay.setMood(mood, intensity);
    }),
    // A failed turn has no mood event; the face must not keep the last one for four seconds as if
    // the reply had landed. Neutral asks for no offsets (and no accent), so it relaxes on the
    // release curve.
    client.on("reply.error", () => {
      overlay.setMood("neutral", 0);
    }),
    // `t` is the audio clock in seconds (see `lipsync.ts`); the arrival clock is read inside.
    client.on("tts.rms", ({ value, t }) => {
      lipSync.pushRms(value, t * 1000);
    }),
    // Playback drained or was cut short: the mouth closes on this frame, not on the timeout.
    client.on("tts.end", () => {
      lipSync.closeNow();
    }),
    // Text is still arriving, so the fallback has a rhythm to follow when no rms is driving.
    client.on("reply.delta", () => {
      lipSync.noteDelta(performance.now());
    }),
  ];

  return () => {
    for (const off of offs) {
      off();
    }
  };
}

void bootOverlay().catch((error: unknown) => {
  // Last line of defence: a transparent window with nothing in it looks exactly like a crash.
  renderFallback({
    title: "The avatar overlay hit an unexpected error",
    detail: describeError(error),
    hint: "Reopen the overlay from the tray; if it keeps happening, check the dev console.",
  });
});
