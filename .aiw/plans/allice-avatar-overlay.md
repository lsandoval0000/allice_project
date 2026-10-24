# Sub-Plan: Allice Avatar — Live2D Overlay, Emotions, Lip Sync & Roaming
> Slug: allice-avatar-overlay · Parent index: .aiw/global-plan.md · Status: In progress · Created 2026-10-23 · Rewritten 2026-10-26 (R-003)

## Why
Phase 2: the visible companion. Renders the user's owned Live2D Cubism 3 model ("March 7th") in a transparent, always-on-top, click-through Tauri overlay; drives the standard parameter set from the chat agent's `reply.mood` events, drives the mouth from the voice loop's `tts.rms` stream, adds code-driven idle/blink/gesture behaviour on top of the engine's built-in breath and eye-blink, and roams the avatar across multiple monitors. This is what makes Allice feel present rather than being a chat box.

> **Pivot note (R-003).** This sub-plan was written against VRM 1.0 + `three` + `@pixiv/three-vrm` / `@pixiv/three-vrm-animation` / VRMA clips. On 2026-10-26 the user chose Live2D Cubism and supplied their own model pack, so those three packages and the whole VRM/VRMA approach are **removed from scope**. No VRM artefact may be created by any node below; the only surviving mentions of VRM in this file are the append-only rulings R-001/R-002 (preserved verbatim) and this sentence.

## Success Criteria
- [ ] A Live2D model renders in a **transparent**, borderless, always-on-top window that ignores mouse input except while drag mode is armed; the avatars's alpha edges are clean (no black or grey box behind her).
- [ ] Chat replies visibly change the face: `reply.mood` drives intensity-scaled **additive parameter offsets** (brows, mouth form, cheek, head/body angle) with an eased transition and a timed return to neutral; blinking and idle sway run continuously with no authored motion files.
- [ ] The mouth follows the voice loop: `tts.rms` → `ParamMouthOpenY` via a monotone curve, closing ≤250 ms after the last rms frame and immediately on `tts.end`; when the voice loop is off, a `reply.delta`-timed synthetic oscillation keeps her plausible.
- [ ] The avatar roams: with roam on she moves within the current monitor every `roamIntervalSec`, hops to another monitor at least once per five moves, keeps a constant **physical** size across monitors of different DPI, and fades to `avatar.opacity` on activity / to 0 after 10 minutes idle.
- [ ] Settings → **Avatar** is a real tab: model chosen from the bundled library, scale, opacity, roam on/off and roam interval — each write persisted through `SettingsSession.persist` with rollback, and taking effect in the overlay without a restart.
- [ ] The bundled pack lives in-repo under `public/models/march-7th/` with its licence text (`LICENSE-model.txt`) and a `SOURCE.md` recording author, source and the three restrictions; `public/models/README.md` states the repository must stay private.
- [ ] `pnpm biome check .`, `pnpm exec tsc --noEmit`, `cargo clippy --all-targets -- -D warnings`, `pnpm vitest run` (178 tests today) and `cargo test` (40 today) are green, and the overlay sustains **≥30 fps** over a measured 60 s of live speech on the reference machine (RTX 3060 12 GB + Vega 11, Windows 10, WebView2).

## What
- **Fourth window** `overlay` (label `overlay`), created on demand and **last** per the tauri#14019 rule: `transparent: true`, `always_on_top: true`, `decorations: false`, `skip_taskbar: true`, `resizable: false`, created invisible, shown after the first frame, `set_ignore_cursor_events(true)` immediately after build. Creation mirrors `open_settings_window` exactly — worker thread, pending guard, no creation inside Win32 message dispatch. Because the label is absent from `tauri.conf.json`, the window would start with **no capability at all**: it gets its own capability file.
- **Vite entry** `overlay.html` at the **repo root** (mirroring `settings.html`), registered in `build.rolldownOptions.input`. It loads the proprietary Cubism core as a classic script, then the module page.
- **Rendering**: `pixi.js` v8 + `@jannchie/pixi-live2d-display` 1.4.0 (`cubism4` entry), with the official `live2dcubismcore.min.js` vendored under `public/live2d/`. WebGL, `backgroundAlpha: 0`, `preference: "webgl"`, `autoDensity: true`.
- **Model**: bundled pack served as static bytes from `/models/march-7th/` (Vite `public/` → `dist/`, and Tauri serves `dist`). No asset protocol, no `convertFileSrc`, no per-user file picker in v1 — the model library is a closed list, which also keeps the app out of Live2D's "Expandable Applications" category (see the licence note).
- **Runtime logic** (all in TypeScript, all pure maths exported for vitest): mood→parameter targets, easing, RMS→mouth curve, idle/blink configuration, roam geometry and its state machine.
- **Event input**: `reply.mood` (mood + intensity), `tts.rms` (20 Hz amplitude), `tts.end` (close the mouth), `reply.delta` (fallback talking) — over the existing SSE client. Four of those six names already travel; `tts.rms` and `tts.end` do **not**, which is prerequisite 1.1.
- **Settings**: `avatar.opacity` is added to the document (it does not exist today) and a new `tabs/avatar.ts` replaces the placeholder panel for the avatar tab.

### Rendering runtime decision (researched 2026-10-26)
Verified against the npm registry, the published tarballs and the upstream sources — not assumed.

| Candidate | Version / date | Licence | Cubism 3 `.moc3`? | Pixi | Deps | Notes |
|---|---|---|---|---|---|---|
| **`@jannchie/pixi-live2d-display`** (chosen) | 1.4.0, published 2026-07-17; 9 versions since 2025-08 | MIT (crate), core still proprietary | **Yes** — supports Cubism 2/3/4; `cubism4` bundle + `live2dcubismcore.min.js` | peer `pixi.js ^8.0.0` only, **0 runtime deps** | tarball 2.58 MB unpacked; `cubism4.es.js` 398 KB | Maintained fork of `guansss/pixi-live2d-display`; built-in `CubismBreath` + `CubismEyeBlink`; typed (`types/index.d.ts`); low usage (155 weekly downloads) |
| `untitled-pixi-live2d-engine` | 1.4.0, published 2026-09-20 | MIT | Yes — Cubism 2–5 | **hard dependency** on `pixi.js ^8.13.1` **and** `@pixi/sound ^6.0.1` | 3.41 MB unpacked | Better rendering features (texture LOD for 4096 atlases, automatic high-precision masks, parallel motions); pulls an audio library this overlay never uses |
| Official Cubism Web Framework + `CubismWebSamples` | SDK 5 (zip download) | Proprietary + Open Software licence | Yes | none (raw WebGL) | large, no npm package (`@live2d/cubism-framework` is **404 on npm**) | No TypeScript types as a package, must vendor and hand-wire the renderer; wrong effort/risk ratio for one model |

**Chosen: `@jannchie/pixi-live2d-display@1.4.0`.** Reasons, in order: it has **zero runtime dependencies** beyond the `pixi.js` peer (the overlay runs 24/7 — the plan's own dependency-light rule); it loads a Cubism **3** `.moc3` through its `cubism4` entry (Cubism 4 is backward compatible with v3, and the README states Cubism 2/3/4); it exposes exactly the two things this plan needs — the official `CubismModel` at `model.internalModel.coreModel` for direct parameter writes, and a `beforeModelUpdate` event as the correct write point; and it ships its own `types/index.d.ts`. `untitled-pixi-live2d-engine` is the **named fallback** if the 2 × 4096² textures or the mask count cause artifacts/VRAM pressure: it is the only candidate with texture LOD (`textureOptions: { lod: "single-auto" }`) and automatic high-precision mask detection, and its extra `@pixi/sound` dependency is the price. Swapping means changing `model.ts` only (both expose `Live2DModel.from(...)`); the decision is recorded here so the fallback is a one-node change, not a re-plan.

**How the proprietary core enters the build.** `live2dcubismcore.min.js` is **not** on npm legitimately (the `live2dcubismcore` npm package is a 2022 third-party upload: 135 MB unpacked, no README, an "ISC" licence field that cannot be true for Live2D's proprietary runtime — do not use it). The file is extracted from the official **Cubism 5 SDK for Web** download and committed to `public/live2d/live2dcubismcore.min.js`, loaded by a classic `<script>` in `overlay.html` *before* the module script. Provenance, download URL and date go in `public/live2d/README.md`, with the licence text beside it. It is vendored once by hand — not fetched at build time — so the app never depends on `cubism.live2d.com` at runtime (the upstream README explicitly warns that direct link is unreliable in production).

**Licence obligations (verified on live2d.com).**
- Development is free under the *Live2D Proprietary Software License Agreement* + *Live2D Open Software License Agreement*; a **SDK Release License (Publication License Agreement) is only required on release**, and **individuals and small-scale enterprises are exempt from the agreement and the fee** — except *Expandable Applications*, which need prior review and a special agreement. Allice is a personal, non-distributed application, so it sits in the exempt band; it must stay that way (see the anti-pattern about not becoming a general "load any model" tool).
- The *Trademarks and Showcase Guide* makes Live2D logo display (splash/start screen, ≥1 s) and a "Live2D" mention in the store description **mandatory for licensed content**. We are exempt, but shipping a "Powered by Live2D" credit line is cheap and keeps the option of publishing open — do it (Settings footer or an About line), and record it in `Implementation Notes` rather than as a gate.
- The **bundled model's own terms** are separate and stricter — see node 2.2. The Live2D sample-model terms do **not** apply: the user supplies their own commissioned pack.

## Context & References

### Documentation & References
```yaml
# MUST READ — include these in context window

- file: src/shared/api.ts
  why: the event allow-list that currently blocks tts.rms. ChatEventPayloads (:65-72), CHAT_EVENT_NAMES (:77-84), dispatchFrame's drop at :276-279, decodePayload (:575-610). Every avatar event must pass through this gate.

- file: src-tauri/src/windows.rs
  why: the creation pattern to MIRROR — SETTINGS_PENDING (:31, :56), worker-thread spawn (:62-69), create_or_focus_settings (:88-102), bring_to_front (:115-119), and the four tests that pin the conventions (:127-158).

- file: src-tauri/src/tray.rs
  why: where the toggle/drag items go — MENU_* consts (:21-24), TrayAction (:31-37), action_for_menu_id (:40-48), menu order (:55-61), dispatch (:90-100), test (:112-118).

- file: src/pages/settings/tabs/voice.ts
  why: the tab to MIRROR — pure exported helpers, renderVoiceTab(panel, session) (:284), persistVoice with revert + toast (:259-274), deviceOptions/statusLine as the "pure function + test" shape.

- file: src/pages/settings/shell.ts
  why: TABS (:17-24) and the if-chain in selectTab (:48-69) that must gain an avatar arm.

- file: src/shared/settings.ts
  why: AvatarSettings (:77-84) — no opacity field today; defaults (:161); clamps (:309-315); settingsDocument copies the section verbatim (:337-355).

- url: https://github.com/Jannchie/pixi-live2d-display
  why: engine API (Live2DModel.from, ticker, transforms, breath/blink toggles). Read `src/cubism4/Cubism4InternalModel.ts` and `src/cubism4/Cubism4MotionManager.ts` — the lip-sync/eye-blink behaviour below is quoted from them and re-verified in the 1.4.0 tarball.

- url: https://www.live2d.com/en/sdk/license/
  section: "SDK Release License (Publication License Agreement)" + "AI / Chatbot" flow
  critical: individuals and small-scale enterprises are exempt; Expandable Applications are not.

- url: https://www.live2d.com/en/sdk/guidelines/
  critical: logo-on-splash + "Live2D" mention are the mandatory items for licensed content; voluntary credits otherwise.

- url: https://v2.tauri.app/reference/javascript/api/namespacewindow/
  why: setPosition/setSize/setIgnoreCursorEvents/availableMonitors/currentMonitor/scaleFactor used by roaming.

- url: https://github.com/tauri-apps/tauri/issues/14019
  why: multi-monitor multi-window creation bug — mitigation: create the overlay on demand, serially, and reposition after show.

- file: core/allice_core/ipc/events.py
  why: canonical payloads — TtsRms {turnId, value, t} (:247-258), TtsEnd {turnId, detail?} (:261-269), REPLY_MOOD (:78).

- file: core/allice_core/voice/tts.py
  why: the rms producer — linear RMS of the 50 ms block (0..1, 4-dp) at 20 Hz (:1096-1106); silent blocks emit nothing, so the consumer needs its own close timeout.

- file: core/allice_core/agent.py
  why: reply.mood is published AFTER reply.done (:159-166) — the avatar must not gate on ordering.
```

### The bundled model (read, not assumed)
```text
D:\Users\Luis\Downloads\March_7th\
├── marth7.txt                      # 1066 B — the pack's terms (Chinese + English)
└── March 7th\
    ├── march 7th.model3.json       # "Version": 3  (Cubism 3)
    ├── March 7th.moc3              # 3,736,768 B
    ├── March 7th.4096\texture_00.png  # 5,675,815 B  (4096²)
    ├── March 7th.4096\texture_01.png  # 4,616,158 B  (4096²)
    ├── March 7th.physics3.json     # 113,067 B
    ├── March 7th.cdi3.json         # 26,556 B — standard parameter ids
    ├── exp\1..8.exp3.json          # each writes ONE custom param: Param26,27,28,30,31,32,33,37
    └── motions\{zhaiyan,zhaoxiang}.motion3.json   # NOT referenced by the manifest
```

Manifest facts that shape the design (verified line by line):
- `Groups`: `EyeBlink → [ParamEyeLOpen, ParamEyeROpen]`; **`LipSync → []` (empty)**.
- **No `Motions` key** → the two `motions/*.motion3.json` files are dead weight; treat the model as having **no authored motions**.
- `HitAreas: []`.
- The cdi3 exposes the full standard set: `ParamAngleX/Y/Z`, `ParamBodyAngleX/Z`, `ParamEyeLOpen/ROpen`, `ParamEyeBallX/Y`, `ParamBrowLY/RY`, `ParamBrowLForm/RForm`, `ParamMouthForm`, `ParamMouthOpenY`, `ParamCheek`, `ParamBreath`.
- The 8 expressions write **only** `Param26…Param37` — no standard parameter. They are art toggles behind Chinese names (捂脸/比耶/照相/脸红/黑脸/哭/流汗/星星), **not a mood taxonomy**, and their visual effect is unverified. Do not build the emotion engine on them.

### Current Codebase Structure
```bash
src/shared/api.ts                 # 6-name allow-list; blocks tts.rms + tts.end
src/shared/settings.ts            # avatar {enabled, modelFile, scale, roam, roamIntervalSec} — no opacity
src/pages/settings/shell.ts       # 6 tabs; avatar → renderPlaceholderTab
src/pages/settings/tabs/placeholder.ts
src-tauri/src/windows.rs          # chat + on-demand settings (worker thread + pending flag)
src-tauri/src/tray.rs             # Open chat / Listening / Settings / Quit
src-tauri/capabilities/default.json  # windows: ["chat","settings"] — overlay absent
vite.config.ts                    # rolldownOptions.input: main, settings (no public/ dir today)
settings.html                     # repo-root second entry (the pattern for overlay.html)
src-tauri/src/main.rs             # 7 commands registered at :61-69
```

### Desired Structure (files to add/modify)
```bash
overlay.html                                   # NEW root entry (mirrors settings.html) + classic core script
public/live2d/live2dcubismcore.min.js          # NEW vendored proprietary runtime + README.md + licence
public/models/march-7th/                       # NEW bundled pack, normalized names + LICENSE-model.txt + SOURCE.md
public/models/README.md                        # NEW: private-repo caveat
src/pages/overlay/
├── main.ts            # entry: wires app + model + engines + events + roam
├── app.ts             # Pixi Application (alpha 0, webgl, DPI) + fps probe
├── model.ts           # loader, beforeModelUpdate facade, breath/blink config, fallback panel
├── emotion.ts         # PURE: MOOD_TARGETS + computeTargets(mood, intensity)
├── emotion-state.ts   # PURE: easeTowards + hold/decay state machine
├── lipsync.ts         # PURE: mouthOpenFor(rms), syntheticOpen(...) + rms/synthetic switch
├── idle.ts            # PURE: sine tracks + gestureFor(mood)
├── roam-math.ts       # PURE: logicalSizeFor, anchorFor, pickNextMonitor
├── roam.ts            # state machine (injected clock/random) + fade
├── styles.css         # transparent html/body, no scrollbars
└── *.test.ts          # node-env vitest for every pure module
src/pages/settings/tabs/avatar.ts              # NEW tab (mirrors voice.ts)
src-tauri/capabilities/overlay.json            # NEW capability scoped to the overlay label
src-tauri/src/windows.rs                       # MODIFY: overlay consts, open_overlay_window, toggle, drag mode
src-tauri/src/tray.rs                          # MODIFY: two menu items + actions + dispatch
src-tauri/src/main.rs                          # MODIFY: register show_overlay
vite.config.ts                                 # MODIFY: overlay input
src/shared/api.ts                              # MODIFY: + tts.rms, tts.end
src/shared/settings.ts                         # MODIFY: + avatar.opacity
src/pages/settings/shell.ts                    # MODIFY: avatar arm
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (this model, verified in @jannchie/pixi-live2d-display 1.4.0 dist):
#   Cubism4MotionManager does `this.lipSyncIds = settings.getLipSyncParameters() || ["ParamMouthOpenY"]`
#   and getLipSyncParameters() returns groups.find(g => g.Name === "LipSync")?.Ids.
#   Our model HAS a LipSync group with Ids: [] — an empty array is truthy — so lipSyncIds === [].
#   The engine loop `for (const id of this.motionManager.lipSyncIds) model.addParameterValueById(...)`
#   therefore iterates NOTHING. `model.speak()` / `startLipSync()` / `setLipSyncValue()` are SILENT NO-OPS
#   for this model. Drive ParamMouthOpenY yourself. Set model.lipSyncEnabled = false and delete the illusion.

# GOTCHA (blink owns the eyes): CubismEyeBlink.updateParameters ends with
#   model.setParameterValueById(id, value) for each eye id — it SETS, it does not add. Any emotion write to
#   ParamEyeLOpen/ROpen is erased the same frame. Emotion must never write the eye-open params; a "surprise"
#   is expressed by brows + head angle instead. (Verified in the 1.4.0 bundle.)

# GOTCHA (breath is additive): CubismBreath adds ParamAngleX/Y/Z, ParamBodyAngleX and ParamBreath every frame
#   with addParameterValueById. Therefore every emotion/idle offset is ADDITIVE too — never absolute writes to
#   those five ids, or you will fight the breath on every frame.

# GOTCHA (write point): Cubism4InternalModel.update() ends with model.update(); model.loadParameters() —
#   parameters are restored from the snapshot taken mid-update, so writes made outside the cycle are discarded
#   and can even flicker. The only correct place for app parameter writes is the "beforeModelUpdate" event,
#   which the engine emits after physics/pose and immediately before model.update().

# GOTCHA (no motions): the manifest has no "Motions" key and Groups has no "Idle". model.motion(...) would
#   throw or no-op. Do not add a motion bank; idle is breath + our sine tracks.

# GOTCHA (expressions ≠ moods): all 8 exp3 files write only Param26..Param37. They are UI toggles for the
#   author's own art; using them for happy/sad would be guesswork. Out of scope.

# GOTCHA (4096² textures): 4096×4096×4 B ≈ 67 MB decoded each, ≈134 MB for the pair before mipmaps; on a
#   12 GB card that is acceptable, on the Vega 11 it is the first thing to suspect if fps drops. There is no
#   LOD in this engine (that is the one advantage of the named fallback engine). Measure VRAM at 10.2.

# GOTCHA (filenames): the pack has spaces in directory AND file names, and the manifest file is lowercase
#   "march 7th.model3.json" while the moc is "March 7th.moc3". Normalize when vendoring (node 2.1) instead of
#   relying on URL percent-encoding through Vite dev and Tauri's custom protocol.

# GOTCHA (capabilities): the `overlay` label is absent from capabilities/default.json, so a new window would
#   have NO core permissions (not even window.show). Give it capabilities/overlay.json. `core:window:default`
#   is read-only — setPosition / setSize / setIgnoreCursorEvents / show / hide need the explicit allow- ids.

# GOTCHA (transparency): a WebView2 alpha failure looks like a black or opaque box behind the canvas. Verify
#   it at node 3.3 with a magenta test surface BEFORE any Live2D code exists, so the failure costs an hour.

# GOTCHA (DPI): monitor position/size are physical pixels; setPosition takes PhysicalPosition, setSize takes
#   LogicalSize. To keep a constant PHYSICAL avatar size across monitors, logical = physicalTarget / scaleFactor.

# GOTCHA (vitest): vitest.config.ts uses environment "node" and include ["src/**/*.test.ts"]. It cannot create a
#   WebGL context. Every decision-bearing module must therefore be pixi-free and DOM-free; the renderer is a thin
#   adapter that is not unit-tested (it is proven at 10.2 instead).

# PATTERN: the overlay imports only @tauri-apps/api/window + src/shared/api.ts. It never touches the settings
#   store directly; settings arrive as a snapshot from the Rust side or a one-shot read.
```

## Task Tree
## 1. Prerequisites — the four gaps that block everything  [x]  owner: builder
- accept: all four are closed and the gates are green before any feature code lands; nothing in this branch changes chat or voice behaviour.
- how: 1.1 api allow-list · 1.2 Vite entry + smoke page · 1.3 overlay capability · 1.4 engine + core acquisition. PRESERVE every existing event name, capability and Vite input.

### 1.1. Widen the event allow-list for the avatar  [x]  owner: builder
- accept: `tts.rms` and `tts.end` reach a handler registered with `client.on("tts.rms", …)`; a frame whose `value` is not a finite number is dropped; `transcript.partial` is still dropped (the existing assertion at `api.test.ts:274` stays green and unedited).
- how: MODIFY `src/shared/api.ts` — ADD `TtsRms {turnId: string; value: number; t: number}` and `TtsEnd {turnId: string; detail?: string}` next to `ReplyMood` (:45-50); ADD both to `ChatEventPayloads` (:65-72) and **append** both to `CHAT_EVENT_NAMES` (:77-84, after `backend.status` — do not reorder); EXTEND `decodePayload` (:575-610) with `case "tts.rms"` requiring `Number.isFinite(value.value) && Number.isFinite(value.t)` plus the existing non-empty `turnId` guard, and `case "tts.end"` returning `{ turnId }` (ignore `detail` in the payload's optional field). MODIFY `src/shared/api.test.ts` — ADD one delivery test (`eventFrame("tts.rms", { turnId: "t1", value: 0.21, t: 0.4 })`) and one rejection test (`value: "loud"`); ADD one `tts.end` test with and without `detail`; DO NOT touch the `transcript.partial` case at :274. Preserve `backend.status`'s early return and the "malformed → null" contract.

### 1.2. Register the overlay page in Vite  [x]  owner: builder
- accept: `pnpm build` emits `dist/overlay.html` (and NOT `dist/src/pages/overlay/index.html`), and the build copies `public/live2d/` and `public/models/` to `dist/` root.
- how: CREATE `overlay.html` at the **repo root**, MIRRORING `settings.html` (`<div id="overlay-root"></div>`), with `<script src="/live2d/live2dcubismcore.min.js"></script>` **before** `<script type="module" src="/src/pages/overlay/main.ts"></script>` (classic scripts execute before deferred modules, so the global exists when the module runs); CREATE `src/pages/overlay/main.ts` as a smoke page for now: transparent body plus a `background: rgb(255,0,255)` panel and a 50 %-alpha panel so an alpha failure is unmistakable (node 3.3 consumes it); MODIFY `vite.config.ts` — ADD `overlay: resolve(import.meta.dirname, "overlay.html")` to `build.rolldownOptions.input` (:27-32). PRESERVE the `main` and `settings` inputs and the `chrome110` target.

### 1.3. Give the overlay window its own capability  [x]  owner: builder
- accept: `src-tauri/capabilities/overlay.json` exists, names only the `overlay` window, and every permission identifier in it is present in the generated `src-tauri/gen/schemas/desktop-schema.json`; `capabilities/default.json` is byte-identical to today.
- how: CREATE `src-tauri/capabilities/overlay.json` — `identifier: "overlay"`, `windows: ["overlay"]`, permissions: `core:default`, `core:window:allow-set-position`, `core:window:allow-set-size`, `core:window:allow-set-always-on-top`, `core:window:allow-set-ignore-cursor-events`, `core:window:allow-show`, `core:window:allow-hide`, `core:window:allow-current-monitor`, `core:window:allow-available-monitors`, `core:window:allow-scale-factor`. Then run `pnpm tauri dev` once to regenerate the schema and `Select-String` each id; a typo fails the build loudly ("permission not found"), a missing one fails silently at runtime — so record the grep output in the builder report. Do NOT add `store:*` or `http:*`: the overlay reads no store key and makes no HTTP call of its own.

### 1.4. Acquire the Live2D runtime (engine + proprietary core)  [x]  owner: builder
- accept: `pixi.js` and `@jannchie/pixi-live2d-display` are pinned in `package.json`; `public/live2d/live2dcubismcore.min.js` exists; in the overlay page console `typeof Live2DCubismCore !== "undefined"` and `typeof Live2DCubismCore.Moc === "function"`; `pnpm exec tsc --noEmit` resolves `@jannchie/pixi-live2d-display/cubism4`.
- how: run `pnpm add pixi.js@^8.19.0 @jannchie/pixi-live2d-display@1.4.0` (exact engine version — see the decision table); CREATE `public/live2d/README.md` with the download URL (Cubism 5 SDK for Web), the extraction date, the file's SHA-256, and the note that this file is proprietary and vendored under the Cubism Proprietary Software License; PLACE the extracted `live2dcubismcore.min.js` there. DO NOT install the `live2dcubismcore` npm package (third-party 2022 upload, 135 MB, invalid licence metadata) and DO NOT hotlink `cubism.live2d.com`.

## 2. The bundled model, in-repo  [x]  owner: builder
- accept: the normalized pack loads from `/models/march-7th/` with every referenced file resolving, the pack's terms travel with it, and the private-repo constraint is written down.
- how: 2.1 rename + rewrite references; 2.2 licence + provenance. PRESERVE the binary bytes of `.moc3`, both PNGs and the physics/cdi JSON.

### 2.1. Vendor and normalize the pack  [x]  owner: builder
- accept: no `Moc`, `Textures[]`, `Physics`, `DisplayInfo` or `Expressions[].File` value in `public/models/march-7th/march-7th.model3.json` contains a space or an uppercase drive-letter path; a hash comparison proves `march-7th.moc3` and both textures are byte-identical to the source; the loader fetches all six files with no 404 in devtools.
- how: CREATE the tree by copying with these renames — `March 7th.moc3` → `march-7th.moc3`; `March 7th.4096/texture_00.png` → `textures/texture_00.png` (and `_01`); `March 7th.physics3.json` → `march-7th.physics3.json`; `March 7th.cdi3.json` → `march-7th.cdi3.json`; `exp/N.exp3.json` → `exp/N.exp3.json` (unchanged); `march 7th.model3.json` → `march-7th.model3.json`. **Do not copy** `motions/` (unreferenced — the manifest has no `Motions` key). MODIFY `march-7th.model3.json` — REPLACE the five path fields with the new relative paths; PRESERVE `"Version": 3`, the whole `Groups` block (including the deliberately empty `LipSync` ids) and `HitAreas` verbatim. Verify with `Get-FileHash` on source vs copy.

### 2.2. Licence, provenance and the private-repo caveat  [x]  owner: builder
- accept: `public/models/march-7th/LICENSE-model.txt` is byte-identical to `D:\Users\Luis\Downloads\March_7th\marth7.txt`; `SOURCE.md` names the author (DG Studio / KenKenMo6, links from the file), the pack name and date, and quotes the restrictions; `public/models/README.md` states in one bold sentence that **this repository must never be made public**.
- how: CREATE `LICENSE-model.txt` (verbatim copy — do not translate, do not summarize away the Chinese); CREATE `SOURCE.md` recording: copyright remains with the author; use must follow the official secondary-creation rules; **live streaming for profit is prohibited**; **secondary distribution (二次配布) is prohibited**. Then record the honest reading: bundling the pack in a *private, self-use* repository is the user's own storage, not distribution — publishing it, in any form (public repo, release bundle, showcase), would breach clause 3 outright, independently of the "no profit" clause. Point `public/models/README.md` at that sentence and at `SOURCE.md`.

## 3. Overlay window shell  [x]  owner: builder
- accept: the `overlay` window exists on demand, is transparent/borderless/top-most/click-through, and the tray can toggle it and arm drag mode.
- how: 3.1 Rust creation (mirror settings), 3.2 tray + drag mode, 3.3 the cheap transparency gate.

### 3.1. Create the overlay window (mirror `open_settings_window`)  [x]  owner: builder
- accept: `show_overlay` brings the overlay up; asking twice in one tick creates exactly one window; the window is transparent, undecorated, always-on-top, absent from taskbar and Alt-Tab, and starts click-through; `cargo test` covers the label and the entry.
- how: MODIFY `src-tauri/src/windows.rs` — ADD `pub const OVERLAY_LABEL: &str = "overlay";`, `const OVERLAY_ENTRY: &str = "overlay.html";`, `const OVERLAY_SIZE: (f64, f64) = (360.0, 520.0);`, `static OVERLAY_PENDING: AtomicBool = AtomicBool::new(false);` and `pub fn open_overlay_window(app: &AppHandle) -> tauri::Result<()>` MIRRORING `open_settings_window` (:52-75) line for line: focus-if-exists → `swap(true)` guard → `std::thread::Builder::new().name("allice-overlay-window")` → `create_or_focus_overlay`; in the builder use `WebviewWindowBuilder::new(app, OVERLAY_LABEL, WebviewUrl::App(OVERLAY_ENTRY.into()))` with `.inner_size(...)`, `.transparent(true)`, `.decorations(false)`, `.always_on_top(true)`, `.skip_taskbar(true)`, `.resizable(false)`, `.visible(false)`, `.build()`; after build `set_ignore_cursor_events(true)` and `show()`. ADD `#[tauri::command] pub async fn show_overlay(app: AppHandle) -> Result<(), String>` (MIRROR `show_settings` :81-84). MODIFY `src-tauri/src/main.rs` — ADD `windows::show_overlay` to `generate_handler!` (:61-69). EXTEND `windows.rs` tests — `overlay_label_is_the_documented_one` (asserts `OVERLAY_LABEL == "overlay"`), `overlay_window_loads_the_overlay_entry` (`OVERLAY_ENTRY == "overlay.html"` and ≠ `SETTINGS_ENTRY`), `overlay_window_is_not_declared_for_startup` (`!include_str!("../tauri.conf.json").contains(OVERLAY_LABEL)`). PRESERVE `CHAT_LABEL`/`SETTINGS_LABEL` and the four existing tests untouched.

### 3.2. Tray toggle + drag mode  [x]  owner: builder
- accept: the menu reads Open chat · Listening · Show avatar · Drag avatar · Settings · Quit; "Show avatar" toggles visibility; "Drag avatar" re-enables cursor events for 8 s and re-arms click-through afterwards even if the user never drags; both ids route through `action_for_menu_id` and are covered by `cargo test`.
- how: MODIFY `src-tauri/src/tray.rs` — ADD `pub const MENU_TOGGLE_AVATAR: &str = "toggle_avatar";` and `pub const MENU_DRAG_AVATAR: &str = "drag_avatar";` (:21-24), `TrayAction::ToggleAvatar` / `TrayAction::DragAvatar` (:31-37), the two match arms in `action_for_menu_id` (:40-48), two `MenuItem::with_id` entries and the new `Menu::with_items` order (:55-61), and two `dispatch` arms (:90-100) calling `windows::toggle_overlay(app)` / `windows::begin_drag_mode(app)`. MODIFY `windows.rs` — ADD `pub fn toggle_overlay(app: &AppHandle) -> tauri::Result<()>` (focus-if-exists semantics via `is_visible()`, then `show()`/`hide()`) and `pub fn begin_drag_mode(app: &AppHandle)` spawning a named `"allice-overlay-drag"` thread: `set_ignore_cursor_events(false)` → `std::thread::sleep(Duration::from_secs(8))` → `set_ignore_cursor_events(true)`. EXTEND `menu_ids_route_to_their_actions` (:112-118) with the two new ids. PRESERVE `TrayAction::Quit` → `app.exit(0)` and the `Ignore` default.

### 3.3. Transparency + click-through gate (fail cheap, before Live2D)  [x]  owner: tester
- accept: a recorded verdict on the **smoke page only**: the overlay's background is see-through to the desktop (magenta test panel visible, no black box), clicks pass to Notepad behind it, it stays above other windows, and it is absent from the taskbar and Alt-Tab. On failure the node is `[!]` with the exact symptom, GPU and driver — nothing further is built on top.
- how: `pnpm tauri dev` → tray → Show avatar; desktop visible on the second monitor; click a Notepad window through the overlay region; open Task Manager → Performance to record which GPU drives the display; screenshot the alpha edge; record the WebView2 version from `edge://version` equivalent. No Live2D code exists yet, so this is a one-hour gate.

## 4. Renderer + parameter facade  [x]  owner: builder
- accept: the real model renders with clean alpha, upright and correctly scaled, and application code can write parameters through one facade that survives the engine's update cycle.
- how: 4.1 Pixi app + DPI; 4.2 loader + `beforeModelUpdate` facade + fallback panel.

### 4.1. Pixi application with alpha and DPI sizing  [x]  owner: builder
- accept: the canvas fills the window with a fully transparent clear colour; a window resize or a monitor scale change keeps the avatar's proportions and her feet anchored to the bottom edge; `window.__allice.fps()` returns the live ticker FPS.
- how: CREATE `src/pages/overlay/app.ts` — `const app = new Application(); await app.init({ backgroundAlpha: 0, background: 0x000000, resizeTo: window, antialias: true, preference: "webgl", autoDensity: true, resolution: window.devicePixelRatio });` then mount `app.canvas` into `#overlay-root`; expose `declare global { interface Window { __allice?: { fps: () => number } } }` and set `window.__allice = { fps: () => app.ticker.FPS }` (this is the fps instrument 10.2 reads). CREATE `src/pages/overlay/styles.css` with `html,body,#overlay-root{margin:0;padding:0;background:transparent;overflow:hidden;height:100%;cursor:default}` and import it from `main.ts`. REPLACE the 1.2 smoke panel with this canvas. PRESERVE: no pixi import in any `*.test.ts` dependency chain.

### 4.2. Loader + parameter facade + friendly failure  [x]  owner: builder
- accept: with the bundled model she renders upright, centred horizontally, feet at the bottom, at `avatar.scale`; `ParamAccess.add(id, value)` and `ParamAccess.set(id, value)` change the face on the next frame and are never clobbered; a missing/renamed model file shows an in-window hint panel naming the expected path — never a blank transparent window.
- how: CREATE `src/pages/overlay/model.ts` — `import { Live2DModel } from "@jannchie/pixi-live2d-display/cubism4";` `const model = await Live2DModel.from(MODEL_URL, { ticker: Ticker.shared });` (`MODEL_URL = "/models/march-7th/march-7th.model3.json"`, exported); `model.anchor.set(0.5, 1)`; position at `app.screen.width / 2, app.screen.height`; `model.eyeBlinkEnabled = true`; `model.breathEnabled = true`; `model.lipSyncEnabled = false` **with a comment quoting the empty-LipSync-group finding**; `model.scale.set(scale)` from settings. ADD the facade: resolve each driven id once via `coreModel.getParameterIndex(id)`, clamp with the model's own min/max (read by index — confirm exact method names against `types/index.d.ts` while implementing), and apply inside `model.internalModel.on("beforeModelUpdate", () => applyFrame())`. ADD `showFallback(reason: string)` that hides the canvas and renders a `.overlay-fallback` panel (title + path + "Add the model folder under public/models/march-7th/"); wrap `Live2DModel.from` in `try/catch` and call it on rejection. PRESERVE the facade as the **only** module that imports the engine.

## 5. Emotion engine  [x]  owner: builder
- accept: a mood event visibly changes the face with intensity scaling and an eased return to neutral, and the mapping is a pure, table-driven function.
- how: 5.1 `computeTargets` + table; 5.2 easing state machine + event wiring.

### 5.1. `computeTargets(mood, intensity)` — the mapping table  [x]  owner: builder
- accept: vitest proves `computeTargets("happy", 0.8)` equals the table × 0.8; `computeTargets("neutral", 1)` is all zeros; an unknown mood returns `{}`; the returned keys never include `ParamMouthOpenY`, `ParamEyeLOpen` or `ParamEyeROpen`; intensity is clamped to 0…1 and a negative/NaN intensity behaves as 0.
- how: CREATE `src/pages/overlay/emotion.ts` — export `type Mood = "neutral" | "happy" | "sad" | "angry" | "surprised" | "anxious" | "excited"` (mirrors `core/allice_core/llm/mood.py`), `type ParamId` (union of the driven ids only), `MOOD_TARGETS: Record<Mood, Partial<Record<ParamId, number>>>` holding the table in the Blueprint, and `computeTargets(mood: string, intensity: number): Partial<Record<ParamId, number>>` (unknown → `{}`; multiply by clamped intensity; round to 4 dp for stable tests). PRESERVE additive semantics — the values are offsets, not absolutes.

### 5.2. Easing, hold and decay  [x]  owner: builder
- accept: a `reply.mood` of intensity 1.0 reaches ~90 % of target within 300 ms; it holds ~4 s then relaxes to neutral over ~2 s; a new mood arriving mid-decay blends from the current value without a jump; intensity 0.2 and 1.0 are visibly different; the engine also returns to neutral on `reply.error`.
- how: CREATE `src/pages/overlay/emotion-state.ts` — export `easeTowards(current: number, target: number, dtMs: number, tauMs: number): number` (`current + (target - current) * (1 - Math.exp(-dtMs / tauMs))`, NaN-safe) and `class EmotionState { setMood(mood, intensity, nowMs); update(nowMs): Partial<Record<ParamId, number>>; }` with `ATTACK_TAU_MS = 120`, `HOLD_MS = 4000`, `RELEASE_TAU_MS = 900`. MODIFY `main.ts` — subscribe `client.on("reply.mood", ({ mood, intensity }) => emotion.setMood(mood, intensity, performance.now()))` and `client.on("reply.error", () => emotion.setMood("neutral", 0, performance.now()))`; call `emotion.update(...)` in the frame callback and feed `ParamAccess.add` for each key. PRESERVE: mood comes **only** from the event, never from text heuristics.

## 6. Lip sync  [x]  owner: builder
- accept: the mouth tracks the voice loop's RMS within a frame or two, closes cleanly when speech stops, and still moves when the voice loop is off.
- how: 6.1 RMS curve + smoothing; 6.2 delta fallback + `tts.end` close.

### 6.1. `mouthOpenFor(rms)` and the rms path  [x]  owner: builder
- accept: vitest proves `mouthOpenFor(0) === 0`, monotonicity across 0…1, `mouthOpenFor(0.1)` within [0.38, 0.44], `mouthOpenFor(0.2)` within [0.65, 0.71], `mouthOpenFor(1) === 1`; in the live overlay the mouth follows a spoken sentence; with no `tts.rms` for 250 ms the mouth reaches 0.
- how: CREATE `src/pages/overlay/lipsync.ts` — export `MOUTH_GAIN = 3.0`, `MOUTH_GAMMA = 0.75`, `DEADZONE = 0.04`, `mouthOpenFor(rms: number): number` = `rms <= DEADZONE ? 0 : clamp01(Math.pow(clamp01(rms) * MOUTH_GAIN, MOUTH_GAMMA))`, and `class LipSync { pushRms(value: number, tMs: number): void; update(nowMs: number): number; }` with attack 40 ms / release 120 ms EMA and a 250 ms silence timeout. Wire in `main.ts`: `client.on("tts.rms", ({ value, t }) => lipSync.pushRms(value, t * 1000))`; each frame write `ParamAccess.set("ParamMouthOpenY", value)` (set, not add — the mouth is ours alone).

### 6.2. `reply.delta` fallback and `tts.end`  [x]  owner: builder
- accept: with `voice.enabled === false`, or when there has been no rms for 1 s while deltas still arrive, the mouth oscillates in a speech-like rhythm and closes ≤300 ms after the last delta; `tts.end` closes the mouth on the same frame; the two sources never drive the mouth at once (a fresh rms frame always wins).
- how: MODIFY `src/pages/overlay/lipsync.ts` — ADD exported `syntheticOpen(nowMs: number, lastDeltaMs: number, phaseOffset: number): number` (a 4–6 Hz burst while `nowMs - lastDeltaMs < 400`, then 0) and a `source: "rms" | "synthetic"` selection keyed on `nowMs - lastRmsMs > 1000`. MODIFY `main.ts` — subscribe `client.on("reply.delta", …)` to stamp `lastDeltaMs` and `client.on("tts.end", () => lipSync.closeNow())` (sets the value to 0 and clears the timeout). PRESERVE `ParamMouthForm`: it belongs to emotion, never to lip sync.

## 7. Idle, blink and gestures  [x]  owner: builder
- accept: she blinks irregularly, sways continuously with no motion files, and reacts to a mood change with a one-shot body accent that settles back.
- how: 7.1 configure the engine's native breath/blink and add our sine/gesture layer.

### 7.1. Native breath/blink + code-driven sway and gesture  [x]  owner: builder
- accept: blinking is not metronomic and the eyes still blink while a mood is held; head/body sway is continuous and phase-differs between launches; a mood change produces a ~600 ms one-shot accent (lean for happy/excited, head-drop for sad, startle for surprised) that returns to the idle track; no code path calls `model.motion(...)` or references a motion group.
- how: MODIFY `src/pages/overlay/model.ts` — `model.internalModel.setBreathParameters([{ parameterId: "ParamAngleX", offset: 0, peak: 8, cycle: 6.53, weight: 0.5 }, { parameterId: "ParamAngleY", offset: 0, peak: 5, cycle: 3.53, weight: 0.5 }, { parameterId: "ParamAngleZ", offset: 0, peak: 6, cycle: 5.53, weight: 0.5 }, { parameterId: "ParamBodyAngleX", offset: 0, peak: 4, cycle: 15.53, weight: 0.5 }, { parameterId: "ParamBreath", offset: 0, peak: 0.5, cycle: 3.23, weight: 0.5 }])` and `setBreathCycle(1 + (Math.random() - 0.5) * 0.2)` so two launches do not move in lockstep; leave `eyeBlinkEnabled = true` and rely on the engine's randomized interval (its default is set to 5 s with a random window — do not replace it with a fixed timer). CREATE `src/pages/overlay/idle.ts` — export `IDLE_TRACKS` (two sine terms per axis with coprime periods: e.g. `ParamAngleX` 7.1 s / 11.3 s, `ParamBodyAngleZ` 9.7 s / 14.9 s, amplitudes 1.5–3.0) and `sampleIdle(nowMs: number, seed: number): Partial<Record<ParamId, number>>` (pure, deterministic), plus `gestureFor(mood: Mood): { id: ParamId; peak: number }[]` and `sampleGesture(elapsedMs: number, keys)` returning a 0→peak→0 shape over 600 ms. Apply both additively in the frame callback. PRESERVE: no new dependency; no authored motion asset.

## 8. Roaming, DPI and idle fade  [ ]  owner: builder
- accept: with roam on she wanders inside the current monitor, changes monitor, keeps a constant physical size, and fades out when nothing happens.
- how: 8.1 pure geometry; 8.2 state machine + fade.

### 8.1. Monitor and DPI maths (pure)  [ ]  owner: builder
- accept: vitest proves `logicalSizeFor(360, 1.0) === {w:360,h:520}`, `logicalSizeFor(360, 1.5)` gives `{w:240,h:346.67}` (within 0.01), `anchorFor` keeps the whole window inside the monitor minus the margin for all four corners, and `pickNextMonitor(current, count, random)` never returns `current` when `count > 1` and stays in range for a stubbed `random` of 0 and 1.
- how: CREATE `src/pages/overlay/roam-math.ts` — pure, no Tauri imports: `interface MonitorGeom { x: number; y: number; width: number; height: number; scaleFactor: number }`, `logicalSizeFor(physicalWidth: number, scaleFactor: number): { width: number; height: number }` (height = width × 520/360), `anchorFor(monitor, size, margin): { x: number; y: number }` (bottom-right by default, clamped), `pickNextMonitor(currentIndex, count, random): number`. MODIFY `main.ts` — read `availableMonitors()` / `currentMonitor()` (`@tauri-apps/api/window`), apply with `getCurrentWindow().setSize(new LogicalSize(w, h))` and `setPosition(new PhysicalPosition(x, y))`. **No `monitors.rs`**: the JS API already returns position/size/scaleFactor and the maths is the part that needs tests, so a Rust mirror would duplicate the source of truth for nothing — recorded deviation from the earlier sketch.

### 8.2. Roam state machine + idle fade  [ ]  owner: builder
- accept: set `roamIntervalSec` to 20 s and the avatar moves to a new anchor every interval, hops monitors at least once in five moves, never leaves the current monitor's bounds, fades to `avatar.opacity` when any event arrives and to 0 after 10 min without one, and is click-through before and after every move.
- how: CREATE `src/pages/overlay/roam.ts` — `class Roam { constructor(deps: { clock: () => number; random: () => number; monitors: MonitorGeom[]; intervalMs: number; margin: number }); tick(nowMs): { x: number; y: number; width: number; height: number } | null; noteActivity(nowMs: number); opacity(nowMs: number): number; }` with `IDLE_FADE_MS = 600_000` and a 1.5 s opacity ramp; injectable clock/random so the state machine is unit-testable without Tauri. MODIFY `main.ts` — build it from `GET` settings snapshot + monitor list, call `tick` on an interval, apply the returned geometry, drive `app.stage.alpha` from `opacity()` (not a CSS or window opacity call), and `noteActivity` from every `reply.*`/`tts.*` handler. PRESERVE: click-through is re-asserted (`setIgnoreCursorEvents(true)`) after each move because a move can recreate the cursor region.

## 9. Settings — the Avatar tab  [ ]  owner: builder
- accept: the Avatar tab is functional and persistent, and the document gained exactly one field.
- how: 9.1 `avatar.opacity`; 9.2 the tab + shell wiring + the two affected tests.

### 9.1. Add `avatar.opacity`  [ ]  owner: builder
- accept: `defaultSettings().avatar.opacity === 1`; `normaliseSettings({ avatar: { opacity: 5 } }).avatar.opacity === 1` and `opacity: -1` → `0`; a document written before this change (no `opacity` key) parses with `opacity: 1`; `src/shared/settings.test.ts` passes **unmodified**.
- how: MODIFY `src/shared/settings.ts` — ADD `/** Opacity of the whole overlay stage, 0…1. */ opacity: number;` to `AvatarSettings` (:77-84), ADD `opacity: 1` to the avatar default (:161), ADD `opacity: numberOr(avatar.opacity, 1, 0, 1)` in `normaliseSettings` (:309-315). VERIFY `settingsDocument` (:337-355) needs no change — it spreads the section, so the new key is written automatically; state that verification in the report. ADD tests to `settings.test.ts` for the default, both clamps and the legacy-document case. PRESERVE the existing avatar clamps (`scale` 0.1…10, `roamIntervalSec` 5…86400) and the `SETTINGS_SECTIONS` order.

### 9.2. `tabs/avatar.ts` + shell wiring + UI test update  [ ]  owner: builder
- accept: the Avatar tab renders a model picker (bundled library only), a scale slider, an opacity slider, a roam switch and a roam-interval field; each control writes through `session.persist` and rolls back with an error toast when the write rejects; the placeholder text no longer appears on this tab; `TABS` is still 6 entries and the panel's `aria-labelledby` is `tab-avatar`.
- how: CREATE `src/pages/settings/tabs/avatar.ts` MIRRORING `renderVoiceTab` (`tabs/voice.ts:284-646`): export `MODEL_LIBRARY = [{ id: "march-7th", label: "March 7th", path: "/models/march-7th/march-7th.model3.json" }]` and `avatarPatch(session, patch)`; a private `persistAvatar(session, patch, revert, label)` copied from `persistVoice` (:259-274) using `session.persist` + `toast` + `messageOf`; render cards with `h()` (`dom.ts:18-35`), `<input type="range" class="slider">` with a live `<span class="field__value">` (both CSS classes already exist unused at `settings.css:202-213`), a `<select>` for the model, and a checkbox for roam; persist on `change`, not on `input`, except updating the `.field__value` text live. MODIFY `src/pages/settings/shell.ts` — import `renderAvatarTab`, ADD `if (id === "avatar") { renderAvatarTab(panel, session); return; }` before the placeholder fallback (:59-68). MODIFY `src/pages/settings/settings.ui.test.ts` — REPLACE the placeholder assertion (:267-278) with an Avatar-tab test (controls exist, `PLACEHOLDER_MESSAGE` absent, `aria-labelledby === "tab-avatar"`, a change writes through `plugin:store|set`); PRESERVE the six-tab assertion (:243-257).

## 10. Validation  [ ]  owner: tester
- accept: every pure decision has a unit test and the visual/fps protocol has a labelled report.
- how: 10.1 the vitest surface; 10.2 the live exit check.

### 10.1. Unit tests for every pure module  [ ]  owner: tester
- accept: `pnpm vitest run` is green with at least 178 baseline tests plus the new ones, and no test file imports `pixi.js`, `@jannchie/*` or `@tauri-apps/api`.
- how: co-locate `src/pages/overlay/emotion.test.ts`, `emotion-state.test.ts`, `lipsync.test.ts`, `idle.test.ts`, `roam-math.test.ts`, `roam.test.ts`; they must run under the default `node` environment (`vitest.config.ts`), which is only possible because those modules are pixi-free — use `// @vitest-environment happy-dom` **only** if a module genuinely needs `performance`, and prefer injecting a clock instead. EXTEND `src/shared/api.test.ts` and `src/shared/settings.test.ts` per 1.1/9.1. Run `pnpm vitest run` and paste the counts into the report. Also run `cargo test` (windows.rs + tray.rs additions must be covered).

### 10.2. Live visual, roaming and fps protocol  [ ]  owner: tester
- accept: a report in which every line is labelled `witnessed`, `driven programmatically` or `not run`, covering: (1) transparency + click-through + always-on-top + no taskbar entry; (2) three moods (`happy` 0.9, `sad` 0.8, `surprised` 1.0) each visibly changing the face and settling back; (3) `tts.rms` lip sync during a real voiced turn, mouth closed ≤250 ms after speech; (4) fallback oscillation with voice disabled; (5) blink + sway; (6) roam with a 20 s interval: at least one monitor hop, no size jump across a DPI boundary, no drift outside the monitor; (7) settings changed live for scale/opacity/roam/interval; (8) **≥30 fps** measured by sampling `window.__allice.fps()` every 5 s for 60 s while she speaks, plus VRAM from Task Manager; (9) the GPU that actually drives the display.
- how: `pnpm tauri dev`; use `mimo-v2.6-flash` for the chat turns per GR-003 (run a catalog sync first so the id is present). Drive moods by asking for emotional replies or by posting `reply.mood` frames to a test double; the FPS sampling is a pasted devtools snippet (`setInterval(() => console.log(window.__allice?.fps()), 5000)`); screenshots per state. Record the model pack path and the engine version in the report header.

## Implementation Blueprint

### Parameter ownership (the single most important rule)
| Parameter | Owner | Mode | Why |
|---|---|---|---|
| `ParamEyeLOpen`, `ParamEyeROpen` | **engine blink** | `setParameterValueById` every frame | `CubismEyeBlink.updateParameters` overwrites them — any emotion write is erased |
| `ParamMouthOpenY` | **lip sync** | `set` (absolute) | the only mouth-open driver; the engine's own lip sync iterates an empty id list |
| `ParamMouthForm` | **emotion** | `add` (offset) | smile/frown shape is mood, not sound |
| `ParamBrowLY/RY`, `ParamBrowLForm/RForm`, `ParamCheek` | **emotion** | `add` | the readable half of a mood |
| `ParamAngleX/Y/Z`, `ParamBodyAngleX/Z`, `ParamBodyAngleZ` | **breath + idle + emotion** | `add` only | all three are additive layers; never write absolutes |
| `ParamBreath` | **engine breath** | `add` | engine owns it; do not touch |
| `ParamEyeBallX/Y` | engine focus | `add` | no mouse tracking in a click-through window; leave at 0 |

### Mood → parameter table (additive offsets; multiply every cell by intensity)
| Mood | `ParamBrowLY/RY` | `ParamBrowLForm/RForm` | `ParamMouthForm` | `ParamCheek` | `ParamAngleZ` | `ParamAngleX` | `ParamAngleY` | `ParamBodyAngleZ` |
|---|---|---|---|---|---|---|---|---|
| neutral | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| happy | +0.35 | +0.25 | +0.80 | +0.40 | +3.0 | +2.0 | 0 | +1.0 |
| sad | -0.55 | -0.50 | -0.90 | 0 | -2.0 | -4.0 | -6.0 | -2.0 |
| angry | -0.70 | -0.80 | -0.60 | +0.50 | +1.0 | +1.0 | +2.0 | +2.0 |
| surprised | +0.90 | +0.60 | 0 | 0 | 0 | 0 | -3.0 | 0 |
| anxious | -0.40 | -0.30 | -0.40 | +0.20 | -1.5 | -2.0 | -2.0 | -1.0 |
| excited | +0.50 | +0.40 | +0.90 | +0.70 | +4.0 | +3.0 | +2.0 | +1.5 |

Calibration note for the builder: `ParamBrowLForm/RForm` and `ParamAngleY` signs are the two places the author's rig may read inverted; if node 5.2 shows a "happy" face that looks angry, flip **that single table cell's sign** and record it in the builder report — do not add a second mapping. Brows and mouth-form are the load-bearing channels; angles are seasoning.

### Pure function contracts (these are what vitest tests)
```ts
// src/pages/overlay/emotion.ts
export type Mood = "neutral" | "happy" | "sad" | "angry" | "surprised" | "anxious" | "excited";
export type ParamId =
  | "ParamBrowLY" | "ParamBrowRY" | "ParamBrowLForm" | "ParamBrowRForm"
  | "ParamMouthForm" | "ParamCheek"
  | "ParamAngleX" | "ParamAngleY" | "ParamAngleZ"
  | "ParamBodyAngleX" | "ParamBodyAngleZ";
export const MOOD_TARGETS: Record<Mood, Partial<Record<ParamId, number>>>;
export function computeTargets(mood: string, intensity: number): Partial<Record<ParamId, number>>;

// src/pages/overlay/emotion-state.ts
export function easeTowards(current: number, target: number, dtMs: number, tauMs: number): number;

// src/pages/overlay/lipsync.ts
export const MOUTH_GAIN = 3.0;
export const MOUTH_GAMMA = 0.75;
export function mouthOpenFor(rms: number): number;              // 0 → 0, 1 → 1, monotone
export function syntheticOpen(nowMs: number, lastDeltaMs: number, phase: number): number;

// src/pages/overlay/idle.ts
export function sampleIdle(nowMs: number, seed: number): Partial<Record<ParamId, number>>;
export function gestureFor(mood: Mood): { id: ParamId; peak: number }[];

// src/pages/overlay/roam-math.ts
export function logicalSizeFor(physicalWidth: number, scaleFactor: number): { width: number; height: number };
export function anchorFor(m: MonitorGeom, s: { width: number; height: number }, margin: number): { x: number; y: number };
export function pickNextMonitor(current: number, count: number, random: () => number): number;
```

### Per-frame order (matters)
```ts
// src/pages/overlay/main.ts
app.ticker.add(() => {
  const now = performance.now();
  // 1. engine owns blink + breath; we never write eye-open or ParamBreath.
  // 2. emotion is additive offsets on brows/mouth-form/cheek/angles.
  for (const [id, value] of Object.entries(emotion.update(now))) params.add(id, value);
  // 3. idle sway on top (additive, deterministic per seed).
  for (const [id, value] of Object.entries(sampleIdle(now, seed))) params.add(id, value);
  // 4. lipsync is the ONLY absolute writer of ParamMouthOpenY; written in the beforeModelUpdate hook.
  params.set("ParamMouthOpenY", lipSync.update(now));
  // 5. roam only moves the window; it never touches the model.
  const next = roam.tick(now);
  if (next) void applyGeometry(next);
  app.stage.alpha = roam.opacity(now);
});
```

### Rust: overlay creation (mirror of `open_settings_window`)
```rust
pub fn open_overlay_window(app: &AppHandle) -> tauri::Result<()> {
    if focus_existing_overlay(app)? { return Ok(()); }
    if OVERLAY_PENDING.swap(true, Ordering::SeqCst) { return Ok(()); }   // same guard as SETTINGS_PENDING
    let handle = app.clone();
    std::thread::Builder::new()
        .name("allice-overlay-window".to_owned())
        .spawn(move || {
            OVERLAY_PENDING.store(false, Ordering::SeqCst);
            if let Err(error) = create_or_focus_overlay(&handle) {
                eprintln!("allice: could not open the overlay window: {error}");
            }
        })?;
    Ok(())
}

fn create_or_focus_overlay(app: &AppHandle) -> tauri::Result<()> {
    if focus_existing_overlay(app)? { return Ok(()); }
    let (w, h) = OVERLAY_SIZE;
    let window = WebviewWindowBuilder::new(app, OVERLAY_LABEL, WebviewUrl::App(OVERLAY_ENTRY.into()))
        .inner_size(w, h)
        .transparent(true)
        .decorations(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .resizable(false)
        .visible(false)          // shown after the first frame: no white flash
        .build()?;
    window.set_ignore_cursor_events(true)?;
    window.show()?;
    Ok(())
}
```

### Loading the model (the one engine seam)
```ts
const MODEL_URL = "/models/march-7th/march-7th.model3.json";
try {
  const model = await Live2DModel.from(MODEL_URL, { ticker: Ticker.shared });
  model.anchor.set(0.5, 1);
  model.position.set(app.screen.width / 2, app.screen.height);
  model.scale.set(settings.avatar.scale);
  model.eyeBlinkEnabled = true;
  model.breathEnabled = true;
  // CRITICAL: the model's LipSync group is empty, so the engine's lip sync iterates zero ids.
  // `model.speak()`/`setLipSyncValue()` are no-ops here — ParamMouthOpenY is driven by our facade.
  model.lipSyncEnabled = false;
  model.internalModel.on("beforeModelUpdate", () => applyFrameParameters());
  app.stage.addChild(model);
} catch (error) {
  showFallback(`The avatar model could not be loaded (${messageOf(error)}). Expected ${MODEL_URL}.`);
}
```

## Validation Loop
L1 Syntax & style:
- `pnpm biome check .`
- `pnpm exec tsc --noEmit`
- `cd src-tauri; cargo clippy --all-targets -- -D warnings`

L2 Tests:
- `pnpm vitest run` — **178 tests today**, must be ≥178 + the new avatar tests, all green.
- `cd src-tauri; cargo test` — **40 tests today**, plus the overlay label/entry/routing additions.
- Note: vitest runs in `node` and **cannot create a WebGL context**. Rendering is therefore not unit-tested; the renderer sits behind the `model.ts` seam and is proven by L3.

L3 End-to-end (scripted, manual, on the reference machine):
1. `pnpm tauri dev` → tray → **Show avatar**; confirm transparency/click-through (node 3.3 protocol) and that the avatar renders at `avatar.scale`.
2. Three scripted moods (happy 0.9 / sad 0.8 / surprised 1.0) via real `mimo-v2.6-flash` turns (GR-003; run a catalog sync first) — each visibly changes the face, holds ~4 s, relaxes.
3. One voiced turn: mouth tracks the audio; ≤250 ms to close; `tts.end` closes it at once; then disable voice and repeat for the `reply.delta` fallback.
4. Roam: `roamIntervalSec = 20`, `roam = true`; observe 5 moves incl. one monitor hop across different DPI; confirm no size jump and no click capture.
5. FPS: `setInterval(() => console.log(window.__allice?.fps()), 5000)` for 60 s while she speaks; record the minimum, the GPU driving the display, and VRAM. **Pass at ≥30 fps.**

## Anti-Patterns
- ❌ **Do not** call `model.speak()`, `startLipSync()` or `setLipSyncValue()` — verified no-ops for this model (empty `LipSync` group makes `lipSyncIds === []`).
- ❌ **Do not** write `ParamEyeLOpen`/`ParamEyeROpen` from emotion or idle — the blink controller sets them every frame and will erase the write.
- ❌ **Do not** write parameters from the ticker callback directly; only inside the `beforeModelUpdate` hook exists between the engine's `saveParameters()` and `loadParameters()`.
- ❌ **Do not** use absolute writes for `ParamAngle*`/`ParamBodyAngle*`/`ParamBreath` — breath is additive and you will fight it.
- ❌ **Do not** put `overlay.html` under `src/pages/overlay/` — Vite would emit `dist/src/pages/overlay/index.html` while `WebviewUrl::App("overlay.html")` expects the root entry.
- ❌ **Do not** add `three`, `@pixiv/three-vrm`, `@pixiv/three-vrm-animation`, any VRMA file, or a `convertFileSrc` asset path — those are the removed engine (R-003); the pack is bundled and served from `/models/...`.
- ❌ **Do not** widen `api.ts` for events nothing consumes (`transcript.*`, `voice.state`, `backend.latency` stay out).
- ❌ **Do not** let vitest import `pixi.js` or reach for a WebGL context — keep decisions in pixi-free modules.
- ❌ **Do not** build the emotion engine on the 8 bundled expressions — they write only `Param26…Param37` and their visual meaning is unverified.
- ❌ **Do not** add `@pixi/sound`, an `<audio>` element, or any audio playback in the overlay — the audio lives in Python and the overlay only consumes rms numbers.
- ❌ **Do not** hardcode monitor coordinates or a single DPI assumption; always go through `roam-math.ts`.
- ❌ **Do not** make the repository public, publish a release containing the pack, or add a "load any Live2D model" feature — the first breaches the pack's terms (二次配布 prohibited), the second also risks moving the app into Live2D's "Expandable Applications" category.
- ❌ Don't skip validation because "it should work".

## Assumptions
- The Cubism core file can be obtained from the official SDK download once, by hand (no legitimate npm source exists — verified). If it cannot, the whole sub-plan blocks at 1.4; there is no substitute.
- WebView2 on Windows 10 composites a transparent WebGL canvas correctly (widely used, but not proven *on this machine*) — node 3.3 exists precisely to prove or kill it cheaply.
- The model is usable with no authored motions: idle is breath + our sine tracks, gestures are parameter keyframes. The two `motions/*.motion3.json` files are unreferenced and are not copied.
- 2 × 4096² textures fit comfortably in 12 GB VRAM (≈134 MB decoded); if the display path lands on the Vega 11 the fps gate may need the named fallback engine or a downscaled texture copy.
- `availableMonitors()`/`currentMonitor()`/`scaleFactor()` are covered by the existing read permissions; 1.3 verifies rather than assumes.

## Risks
- **Transparency fails on this WebView2 build** — mitigation: node 3.3 is a one-hour gate before any Live2D work; fallback options (opaque window with a borderless "sticker" look, or an Electron shell) are out of this sub-plan's scope and would need a set-level decision.
- **Engine is a single-maintainer fork** (155 weekly downloads) — mitigation: version pinned exactly at 1.4.0, MIT so it can be forked, and the official framework is the documented last resort.
- **FPS/VRAM on the Vega 11** — mitigation: measure at 10.2, name the `single-auto` LOD engine as the escape hatch, keep the overlay at 360×520 logical rather than full-screen.
- **Filename/path breakage** — mitigation: normalization at 2.1 removes spaces and mixed case before they reach a URL.
- **Blink/emotion fighting** — mitigation: the ownership table, plus the anti-pattern; a regression shows up as flickering eyes and is easy to attribute.
- **Licence drift** — the pack's terms forbid redistribution; if the repo is ever opened, the model must be removed first. Recorded in `public/models/README.md`, not just in this plan.

## Implementation Notes
- Keep the overlay dependency surface at exactly `pixi.js` + `@jannchie/pixi-live2d-display` (+ `@tauri-apps/api`). She runs 24/7; every added import is permanent cost.
- The `motions/` folder in the source pack is dead weight (the manifest has no `Motions` key). Do not copy it, do not add a motion bank.
- The 8 expressions are the author's art toggles over custom params (`Param26…Param37`). If a later milestone wants a "photo pose" accent, wire expression index 3 and **verify the visual effect first**; do not put them in the mood path.
- Add a one-line "Powered by Live2D" credit in the Settings footer (or an About row) even though the individual-use exemption does not require it — it keeps the door open to publishing and costs nothing.
- 30 fps is measured, not asserted: `window.__allice.fps()` is the instrument, and the devtools sampling snippet is in node 10.2. If `autoDensity` is on and the monitor scale changes, re-read `devicePixelRatio` after a move rather than caching it.
- The overlay never reads `settings.json` directly: the settings snapshot and `avatar.*` values are pushed in once at load and refreshed on a store event (`plugin:store` change) or a `show_overlay` re-invocation. Keeping one reader avoids two sources of truth for `opacity`.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:15] Sub-plan created — by: planner — basis: options-report.md §2c + Context7 (three-vrm examples incl. VRMExpressionManager mouth-multiplier behavior; tauri#14019 mitigation) · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:15] Ruling: lip sync input is the voice loop's `tts.rms` SSE events (amplitude-driven visemes), not in-webpage audio analysis — keeps overlay decoupled from audio hardware — by: planner — supersedes: none · approved-by: n/a
- R-003 [2026-10-26 14:02] **Engine pivot: VRM/three.js → Live2D Cubism, with the user's own model bundled in-repo.** (1) *Engine*: the avatar is rendered with `pixi.js` v8 + `@jannchie/pixi-live2d-display` 1.4.0 (MIT, zero runtime deps, `cubism4` entry for a Cubism 3 `.moc3`) over the official proprietary `live2dcubismcore.min.js` vendored in `public/live2d/`; `three`, `@pixiv/three-vrm`, `@pixiv/three-vrm-animation`, VRMA clips, the expression-blendshape rig and every `convertFileSrc`/asset-protocol path are **removed from scope**. `untitled-pixi-live2d-engine` 1.4.0 is the named fallback (texture LOD `single-auto` + auto high-precision masks) if the 2 × 4096² atlases or mask count cause artifacts, at the cost of a hard `@pixi/sound` dependency. Verified: `getLipSyncParameters()` returns `groups.find(g => g.Name === "LipSync")?.Ids` and our model's `Ids` is `[]` (truthy), so `lipSyncIds === []` and the engine's own `speak()`/`setLipSyncValue()` are no-ops — `ParamMouthOpenY` is driven by us on `beforeModelUpdate`; `CubismEyeBlink` uses `setParameterValueById` (so emotion must never write eye-open); `CubismBreath` uses `addParameterValueById` (so all offsets are additive); the 8 bundled expressions write only `Param26…Param37` and are therefore not a mood mechanism; the manifest has no `Motions` key so there are no authored motions. (2) *Bundled model*: the user's commissioned "March 7th" pack is committed under `public/models/march-7th/` with spaces removed from filenames and the manifest references rewritten; the pack's terms (`marth7.txt`, copied byte-identical to `LICENSE-model.txt`) say copyright stays with the author, profit streaming is prohibited, and secondary distribution (二次配布) is prohibited — the repository must stay **private** and may never publish the pack, and no "load any model" feature may be added (that would also push the app toward Live2D's "Expandable Applications" category, which is the one case an individual is **not** exempt from on the release licence). Cubism core licence obligations are documented rather than gated: development is free, the Release License is exempt for individuals (this is a personal, non-distributed app), and a "Powered by Live2D" credit is added anyway. (3) *`avatar.opacity` added*: Success Criteria require an opacity control and the field does not exist anywhere in the repo, so `AvatarSettings` gains `opacity: number` with default 1 and a 0…1 clamp — the "new field is unavoidable" case node 7.1 of the previous revision anticipated; `settingsDocument` needs no change because it spreads the section. (4) *`api.ts` allow-list widening accepted as a prerequisite*: `tts.rms` and `tts.end` are added to `ChatEventPayloads`, `CHAT_EVENT_NAMES` and `decodePayload` in its own node (1.1) with new tests; `transcript.*`, `voice.state` and `backend.latency` stay out because nothing in this sub-plan consumes them. Everything else in this file was rewritten to match (Why, Success Criteria, What, the rendering-decision table, Context & References, the model manifest facts, the whole Task Tree, Validation Loop, Anti-Patterns, Assumptions, Risks, Blueprint); R-001 and R-002 are preserved byte-identical and are read through this ruling. — by: planner — basis: user decisions 2026-10-26 (Live2D chosen over layered sprites and VRM; model bundled in a private repo) + direct reads of `march 7th.model3.json`, `March 7th.cdi3.json`, the 8 `exp3` files and `marth7.txt`, plus the 1.4.0 npm tarball (`dist/cubism4.es.js` lines 6466-6469, 10609, 10861) and the live npm registry + live2d.com licence/guideline pages · supersedes: R-001 and R-002 as they describe the engine, model source and lip-sync mechanism (their text stands unchanged as history) · approved-by: user
- R-004 [2026-10-26 23:35] **Model pack swap: "March 7th" → the user's own "allice_model" pack, on the user's instruction.** (1) *Swap*: the bundled March 7th pack (`public/models/march-7th/`) is replaced by the user's "allice_model" pack, vendored to `public/models/allice/` (normalized names: `allice.model3.json`, `allice.moc3`, `allice.physics3.json`, `allice.cdi3.json`, `textures/texture_0{0,1}.png`, `exp/1…8.exp3.json`, `SOURCE.md`); every live reference purged (`MODEL_URL`, `MODEL_HINT` and the header comments in `model.ts`, the `idle.ts` physics-chain comment, the `biome.json` exclusions, `public/models/README.md`); nodes 2.1/2.2 re-executed and verified — tester verdict 9/9 PASS, zero fixes. (2) *Provenance*: the new pack's binaries (moc3/textures/physics/cdi3) are byte-identical to the March 7th pack's recorded hashes — the same rig re-packaged, not a re-skin; the exp files match the same scheme. (3) *Terms* (user assertion, dated 2026-10-26): the pack is user-owned/commissioned; use is **non-commercial only**; redistribution is allowed for non-commercial use; no licence file accompanied the pack — recorded as absent in `SOURCE.md`, not faked. (4) *Motions*: the source manifest references two authored motions (`Idle` zhaiyan, `TapBody` zhaoxiang); per user decision the vendored manifest has **no `Motions` key** and `motions/` is not bundled — the verified code-driven idle/blink/sway (node 7.1) remains the sole motion source, as R-003 already decided. (5) *Lip sync*: the new manifest's `LipSync` group is **populated** (`ParamMouthOpenY`) unlike the old empty one; engine lip sync stays **off** and `lipSyncEnabled = false` is now load-bearing (one owner per channel — the engine driver would fight `params.set` frame by frame) with `ParamMouthOpenY` still driven by our facade, so the behaviour is unchanged. (6) *Manifest surgery*: five path fields rewritten + the Motions block stripped (1,296 B → 988 B) by string replacement; `Version`, both `Groups`, `HitAreas` and the Chinese expression names preserved verbatim. **Supersession scope**: only R-003's March-7th terms clause — including "this repository must never be made public" — and R-003's March-7th pack references are superseded for this pack; the engine decision (`pixi.js` v8 + `@jannchie/pixi-live2d-display` 1.4.0 over the vendored proprietary Cubism core), the no-authored-motions design, the facade/blink/breath ownership rules and everything else in R-003 stand. — by: allice — basis: user instruction 2026-10-26 + builder swap entry 23:08 + tester verification 23:30 (gates green; purge proven by repo-wide grep; binaries re-hashed against the owner's source pack `D:\Users\Luis\Downloads\allice models\allice_model\`; live overlay protocol on the new pack) · supersedes: R-003's March-7th terms/private-repo clause and its March-7th pack references only · approved-by: user

CONFIDENCE: 8/10 — the engine's three decisive behaviours (empty LipSync group, blink overwriting eye params, additive breath) were verified in the shipped 1.4.0 bundle rather than assumed, the model's manifest and terms were read directly, and every code seam names a real symbol in this repo; the residual 2 points are that WebView2 transparency on this specific machine is still unproven until node 3.3 runs, and that the fps/VRAM headroom with two 4096² atlases is a calculation until node 10.2 measures it.
