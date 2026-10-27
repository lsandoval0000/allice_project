# Sub-Plan: Avatar — Live2D Overlay, Emotions, Lip Sync & Placement
> Slug: allice-avatar-overlay · Parent index: .aiw/global-plan.md · Status: Done · Created 2026-10-23 · Rewritten 2026-10-26 (R-003) · Rewritten 2026-10-27 (R-005)

## Why
Phase 2: the visible companion. Renders the user's owned Live2D Cubism 3 model in a transparent, always-on-top, click-through Tauri overlay; drives the standard parameter set from the chat agent's `reply.mood` events, drives the mouth from the voice loop's `tts.rms` stream, adds code-driven idle/blink/gesture behaviour on top of the engine's built-in breath and eye-blink, and sits anchored at the bottom-right of a monitor the user picks, just above the taskbar. This is what makes Allice feel present rather than being a chat box.

> **Pivot note (R-003).** This sub-plan was written against VRM 1.0 + `three` + `@pixiv/three-vrm` / `@pixiv/three-vrm-animation` / VRMA clips. On 2026-10-26 the user chose Live2D Cubism and supplied their own model pack, so those three packages and the whole VRM/VRMA approach are **removed from scope**. No VRM artefact may be created by any node below; the only surviving mentions of VRM in this file are the append-only rulings R-001/R-002 (preserved verbatim) and this sentence.

> **Placement note (R-005, 2026-10-27).** Roaming and the idle fade are **removed from the product**: the bundled pack has no roam/walk motion, so periodic repositioning read as a sliding statuette, and no replacement animation is coming. The avatar is anchored — bottom-right of one picked monitor, bottom edge on that monitor's **work-area** edge (so she clears the taskbar). Position is not persisted; a drag is a session-only override. `avatar.roam` / `avatar.roamIntervalSec` are deleted from the document, and the tray gains a truthful "Show chat" check item. Detail and the node map are in R-005.

## Success Criteria
- [x] A Live2D model renders in a **transparent**, borderless, always-on-top window that ignores mouse input except while drag mode is armed; the avatar's alpha edges are clean (no black or grey box behind her).
- [x] Chat replies visibly change the face: `reply.mood` drives intensity-scaled **additive parameter offsets** (brows, mouth form, cheek, head/body angle) with an eased transition and a timed return to neutral; blinking and idle sway run continuously with no authored motion files.
- [x] The mouth follows the voice loop: `tts.rms` → `ParamMouthOpenY` via a monotone curve, closing ≤250 ms after the last rms frame and immediately on `tts.end`; when the voice loop is off, a `reply.delta`-timed synthetic oscillation keeps her plausible.
- [x] **Placement:** every launch and every tray "Show avatar" anchors her at the **bottom-right of the monitor saved in `avatar.monitor`** with the window's bottom edge on that monitor's **work-area** bottom edge — she sits just above the taskbar and never overlaps it; her footprint stays a constant **360 × 520 physical pixels** on every attached monitor; nothing moves her on its own; a drag holds for the rest of the session and is undone only by the next launch, the next Show-avatar, or a monitor change. The physical↔logical conversion for a non-unit factor is covered by the unit assertion 8.1(b) (`logicalSizeFor({360,520}, 1.5)` → `240 × 346.666…`) and by the derived `probe().logical`, which is the accepted evidence — the reference machine has no display with a scale factor other than 1, so no live reading at another factor is claimed (R-008).
- [x] Settings → **Avatar** is a real tab with exactly four controls — model (closed bundled library), monitor, scale, opacity — each write persisted through `SettingsSession.persist` with rollback and pushed to the overlay live (model changes on the next overlay open); the tab states the primary-monitor fallback when the saved monitor is not connected.
- [x] The tray menu's **Show chat** check item hides the chat window when unticked and brings it back focused at its saved size/position when ticked, its check state follows the real window (including a close-to-tray by the window's own close button), "Open chat" and "Quit" keep working, and hiding the chat never exits the app.
- [x] The bundled pack lives in-repo under `public/models/allice/` with `SOURCE.md` recording its provenance and terms (R-004: user-owned, **non-commercial use only**, **redistribution allowed for non-commercial use**, no licence file shipped — recorded as absent, not faked); `public/models/README.md` states the same two terms in one bold sentence and points at `SOURCE.md` for the full assertion.
- [x] `pnpm biome check .`, `pnpm exec tsc --noEmit`, `cargo clippy --all-targets -- -D warnings`, `pnpm vitest run` (**330 tests / 22 files at close**) and `cargo test` (**60 at close**) are green, and the overlay sustains **≥30 fps** over a measured 60 s of live speech on the reference machine (RTX 3060 12 GB + Vega 11, Windows 10, WebView2).

## What
- **Fourth window** `overlay` (label `overlay`), created on demand and **last** per the tauri#14019 rule: `transparent: true`, `always_on_top: true`, `decorations: false`, `skip_taskbar: true`, `resizable: false`, `focusable: false`, created invisible, shown after the first frame, `set_ignore_cursor_events(true)` immediately after build. Creation mirrors `open_settings_window` exactly — worker thread, pending guard, no creation inside Win32 message dispatch. Because the label is absent from `tauri.conf.json`, the window would start with **no capability at all**: it gets its own capability file (branch 1.3, extended by 8.2 with `core:window:allow-start-dragging`).
- **Vite entry** `overlay.html` at the **repo root** (mirroring `settings.html`), registered in `build.rolldownOptions.input`. It loads the proprietary Cubism core as a classic script, then the module page, and carries `data-tauri-drag-region="deep"` on `#overlay-root` so "Drag avatar" can actually move the window (8.2).
- **Rendering**: `pixi.js` v8 + `@jannchie/pixi-live2d-display` 1.4.0 (`cubism4` entry), with the official `live2dcubismcore.min.js` vendored under `public/live2d/`. WebGL, `backgroundAlpha: 0`, `preference: "webgl"`, `autoDensity: true`.
- **Model**: bundled pack served as static bytes from `/models/allice/` (Vite `public/` → `dist/`, and Tauri serves `dist`). No asset protocol, no `convertFileSrc`, no per-user file picker — the model library is a closed list of one entry (`MODEL_LIBRARY`), which also keeps the app out of Live2D's "Expandable Applications" category (see the licence note).
- **Runtime logic** (all in TypeScript, all decision-making pure and exported for vitest): mood→parameter targets, easing, RMS→mouth curve, idle/blink configuration, and **monitor geometry** — work-area anchor, physical↔logical conversion, and monitor resolution with fallback.
- **Event input**: `reply.mood` (mood + intensity), `tts.rms` (20 Hz amplitude), `tts.end` (close the mouth), `reply.delta` (fallback talking) — over the existing SSE client. Four of those six names already travel; `tts.rms` and `tts.end` do **not**, which is prerequisite 1.1.
- **Settings**: the `avatar` section becomes `{ enabled, modelFile, scale, opacity, monitor }` — `opacity` and `monitor` are new, `roam` and `roamIntervalSec` are deleted (9.1) — and a new `tabs/avatar.ts` replaces the placeholder panel (9.2). The overlay never reads `settings.json`: `avatar_config` projects the section, and `allice://avatar-config` tells the overlay to re-read it.
- **Tray**: "Show chat" joins the existing items as a `CheckMenuItem` whose state is polled from the real window (8.3).

### Placement contract (decided 2026-10-27, evidence in Context & References)
1. **Anchor = bottom-right of one monitor's work area.** `x = workArea.x + workArea.width − physicalWidth`, `y = workArea.y + workArea.height − physicalHeight`, clamped so an oversized work area can never push the window off the top-left. The work area — not the monitor rect — is what excludes the taskbar, so the bottom edge lands on the taskbar's top edge, never over it.
2. **Physical size is constant.** The window's inner size must be 360 × 520 **physical** pixels on every monitor. The API is asked for `LogicalSize(360 / scaleFactor, 520 / scaleFactor)` of the target monitor, because `setSize` converts logical to physical with the window's *current* scale factor and the pure conversion is the part worth testing (`logicalSizeFor`). Consequence: the first call after a cross-DPI move can land undersized (the window still reports the old factor) — rule 3 is the correction, not an optimisation.
3. **Re-assert once after a cross-DPI move.** A window that lands on a monitor with a different DPI receives `WM_DPICHANGED`, and the toolkit then resizes it to keep the *logical* size — which would make her 540 × 780 physical at 150 %. `onScaleChanged` inside a short window after our own anchor re-applies position + size; outside that window it is ignored, so a user drag across monitors is never snapped back.
4. **Never persisted.** There is no `avatar.position`/`avatar.x`/`avatar.y`. Boot anchors; every tray "Show avatar" anchors; a monitor-picker change anchors. A drag (8 s of click-through lifted) is the only other mover and lasts until one of those three events.
5. **Monitor choice is a stable string.** `avatar.monitor` is `string | null`; `null` means "primary monitor" (explicit, not a guess). The value is the Windows GDI device name exposed as `Monitor.name` (`MONITORINFOEXW.szDevice`, e.g. `\\.\DISPLAY1`) — stable per port/cable, unlike an index which shifts when a monitor is plugged or the primary changes. `Monitor.name` is `string | null`; a monitor without a name can never be stored or matched, so the picker does not offer it and the resolver treats it as unaddressable.
6. **Missing monitor ⇒ primary, and say so.** If the stored name matches no attached monitor (unplugged, renamed), the resolver returns the primary monitor with `fellBack: true`; the overlay anchors to it and logs one line, and the Settings tab shows the "(not connected)" option plus a sentence naming the fallback. If no primary exists either, the first available monitor is used; if the list is empty, nothing is moved.
7. **No Rust monitor maths.** `Monitor.workArea`, `Monitor.scaleFactor`, `setPosition` and `setSize` are all in the vendored JS API at the locked versions (evidence below). A Rust `monitors.rs` would duplicate the source of truth; the only Rust part is emitting "re-read your config" and the tray.

### Tray visibility contract (8.3)
"Show chat" is a `CheckMenuItem` mirroring "Show avatar" in *position*, but truthful in *state*: unticking hides the chat window (no process exit, `CloseRequested` semantics untouched), ticking calls the existing `windows::show_chat` (`show` + `unminimize` + `set_focus`, which preserves the saved size/position). The check mark is polled from `is_visible()` every 500 ms — the same mechanism and the same reason as the Listening item: the menu cannot know that the user closed the window with its own close button, and a hard-coded tick would lie. `MENU_OPEN_CHAT` / `TrayAction::OpenChat` stay in place for the tray icon's left click.

## Context & References

### Documentation & References
```yaml
# MUST READ — include these in context window

- file: src/shared/settings.ts
  why: AvatarSettings (:77-84) — today {enabled, modelFile, scale, roam, roamIntervalSec}; defaults (:161); clamps in normaliseSettings (:309-315); settingsDocument spreads the section verbatim (:337-355) so a new key is written with no extra code. AvatarSettings.scale's doc comment still says "VRM model" — stale since R-003, fix it in 9.1.

- file: src/shared/settings.test.ts
  why: :135 and :151-152 are the roam clamp assertions that must become opacity/monitor assertions; :61-70 pins SETTINGS_SECTIONS and the document keys.

- file: src/pages/overlay/avatar-config.ts (+ avatar-config.test.ts)
  why: the overlay's own normaliser for the `avatar_config` projection — the only shape the renderer ever sees. `roam`/`roamIntervalSec` and AVATAR_ROAM_INTERVAL_* live here and must become `opacity`/`monitor`/`modelFile` (9.1).

- file: src-tauri/src/settings.rs
  why: the projection the overlay reads — AVATAR_SCALE_* (:130-135), AVATAR_ROAM_INTERVAL_* (:136-141), AvatarConfig (:143-167), avatar_config_from (:180-201), avatar_config command (:216-244), tests (:305-355). NOTE: `roaming_root`/`fn roaming()` (:59-75, :250-252) are about %APPDATA%\Roaming and must NOT be renamed.

- file: src/pages/overlay/main.ts
  why: the seam branch 8 wires into. bootOverlay (:111-238) reads the config at :145 then loads the model at :146-151; onFrame (:185-190) carries the per-frame writers; the `Overlay` interface (:56-90) is what the live protocol drives; the header comment at :11 claims roaming (8) — fix it.

- file: src/pages/overlay/model.ts
  why: MODEL_URL (:50), MODEL_HINT (:53-54), AvatarLoadRequest (:102-118), loadAvatar (:189-270), `layout`/`setScale` (:261-268). The alpha/scale/monitor wiring goes through `Avatar.setScale` and `app.stage.alpha`; the model URL becomes `modelUrlFor(config.modelFile)`.

- file: src/pages/overlay/app.ts
  why: app.screen is CSS pixels; `resizeTo: window` + `autoDensity` (:55-64); watchDevicePixelRatio (:119-134) already re-applies resolution on a DPI change; `window.__allice.fps` (:72) is the 10.2 instrument.

- file: src/pages/overlay/placement.ts
  why: the **model-on-stage** maths from branch 4.2 (feet on the stage bottom, fit × avatar.scale). Branch 8 is WINDOW placement and must not be confused with it — hence `monitor-placement.ts`, not `placement.ts`.

- file: src-tauri/src/windows.rs
  why: show_chat (:155-160), toggle_overlay (:288-304), begin_drag_mode (:316-354), create_or_focus_overlay (:358-399), reveal_overlay (:428-446), restore_caret (:543-554), and the tests that pin the conventions (:634-794). The OVERLAY_SIZE doc comment (:43-45) and `overlay_size_matches_the_roam_ratios` (:700-705) still reference `roam-math.ts` — repoint them in 8.2.

- file: src-tauri/src/tray.rs
  why: the menu to extend — MENU_* consts (:25-30), TrayAction (:36-49), action_for_menu_id (:52-62), init (:68-124) with the plain-item rationale for "Show avatar" (:73-78), the pinned order (:81-93), dispatch (:126-139), and the two tests (:151-197). `triggers::watch_tray` (:185-201) is the poll pattern to mirror; its comment ("the menu cannot know the loop's state on its own, and guessing would make the tick lie") is the standard for "Show chat".

- file: src/pages/settings/tabs/voice.ts
  why: the tab to MIRROR — persistVoice with revert + toast (:259-274), renderVoiceTab (:284-646), `<select>` population (:660, :700), slider + `.field__value` usage.

- file: src/pages/settings/tabs/models.ts
  why: the `<select>` pattern to MIRROR for both pickers (:190-217), including the `option` construction and the `change` handler.

- file: src/pages/settings/shell.ts
  why: TABS (:17-24) and the if-chain in selectTab (:48-69) that must gain an avatar arm before the placeholder fallback.

- file: src/pages/settings/session.ts
  why: SettingsSession.persist (:42-48) — write first, publish after; the rollback contract the tab must honour.

- file: src/pages/settings/settings.ui.test.ts
  why: the Tauri stub (:106-148, a `switch` that throws on unknown commands — `plugin:window|available_monitors` and `plugin:event|emit_to` must be added), the six-tab assertion (:243-257, keep), and the placeholder test (:267-278, replace).

- file: node_modules/@tauri-apps/api/window.d.ts
  why: the primary source for placement. Monitor at :32-76 — `name: string | null` (:34), `size` physical (:43), `position` physical (:61), `workArea: { position: PhysicalPosition; size: PhysicalSize }` (:62-70, "excluding taskbars and docks"), `scaleFactor` (:75). `setSize(size: LogicalSize | PhysicalSize | Size)` (:1110) and `setPosition(position: LogicalPosition | PhysicalPosition | Position)` (:1172) — both accept either form; `setSize` needs `core:window:allow-set-size` (:1107), `setPosition` needs `core:window|allow-set-position` (:1169). `onScaleChanged` (:1765). `currentMonitor` (:2295), `primaryMonitor` (:2307), `availableMonitors` (:2329).

- file: node_modules/@tauri-apps/api/window.js
  why: mapMonitor (:2384-2397) proves the wire shape carries `workArea` (camelCase) — i.e. the JS API populates it, so no Rust fallback command is needed. Command names for the settings-tab test stub: `plugin:window|available_monitors` (:2453), `plugin:window|primary_monitor` (:2424), `plugin:window|set_position` (:1390), `plugin:window|set_size` (:1300).

- file: src-tauri/gen/schemas/desktop-schema.json
  why: the permission ids this plan depends on. `core:window:default` includes `allow-current-monitor`, `allow-primary-monitor`, `allow-monitor-from-point`, `allow-available-monitors` — so the settings window (which has `core:default`) can list monitors with NO capability change. `core:default` includes `core:window:default` and `core:event:default` (which includes `allow-listen`, `allow-unlisten`, `allow-emit`, `allow-emit-to`). `core:window:allow-start-dragging` exists. `allow-set-position`/`allow-set-size` are NOT in the default set — the overlay already has them.

- file: src-tauri/capabilities/overlay.json
  why: already grants set-position, set-size, set-always-on-top, set-ignore-cursor-events, show, hide, current-monitor, available-monitors, scale-factor. 8.2 adds exactly one id: `core:window:allow-start-dragging`.

- file: src-tauri/capabilities/default.json
  why: `windows: ["chat", "settings"]`, permissions `core:default` + store + http. Unchanged by this sub-plan (verified: the monitor getters come from `core:window:default`).

- file: src/shared/api.ts
  why: the event allow-list. ChatEventPayloads (:65-72), CHAT_EVENT_NAMES (:77-84), dispatchFrame's drop (:276-279), decodePayload (:575-610). Unchanged by R-005.

- file: src-tauri/src/main.rs
  why: show_overlay registration (:61-69) and the close-to-tray handler (:98-114) whose `CloseRequested` semantics the Show-chat toggle must not touch. `TrayAction::Quit => app.exit(0)` stays in `tray.rs` (:136).

- url: https://v2.tauri.app/reference/javascript/api/namespacewindow/
  why: availableMonitors / primaryMonitor / Monitor.workArea / setPosition / setSize / onScaleChanged. Cross-checked against the vendored 2.12.4 typings above rather than trusted alone.

- url: https://github.com/Jannchie/pixi-live2d-display
  why: engine API (Live2DModel.from, ticker, transforms, breath/blink toggles), already verified for R-003.

- url: https://www.live2d.com/en/sdk/license/
  section: "SDK Release License (Publication License Agreement)" + "AI / Chatbot" flow
  critical: individuals and small-scale enterprises are exempt; Expandable Applications are not.

- url: https://github.com/tauri-apps/tauri/issues/14019
  why: multi-monitor multi-window creation bug — mitigation: create the overlay on demand, serially, and position after show.

- file: core/allice_core/ipc/events.py
  why: canonical payloads — TtsRms {turnId, value, t} (:247-258), TtsEnd {turnId, detail?} (:261-269), REPLY_MOOD (:78).

- file: core/allice_core/voice/tts.py
  why: the rms producer — linear RMS of the 50 ms block (0..1, 4-dp) at 20 Hz (:1096-1106); silent blocks emit nothing, so the consumer needs its own close timeout.

- file: core/allice_core/agent.py
  why: reply.mood is published AFTER reply.done (:159-166) — the avatar must not gate on ordering.
```

### Placement evidence (verified in this repo, 2026-10-27 — not assumed)
```text
LOCKED VERSIONS: @tauri-apps/api 2.12.4 (package.json), tauri 2.12.5 (Cargo.lock :3782-3784),
tauri-runtime-wry 2.12.3 (Cargo.lock :4033-4035), tao 0.37.2 (Cargo.lock :3725-3727).

1. WORK AREA IS REAL AND EXCLUDES THE TASKBAR
   - tauri-runtime-wry 2.12.3 src/monitor/windows.rs:9-23 — `work_area()` is built from
     `MONITORINFOEXW.rcWork` (position = rcWork.left/top, size = rcWork right-left / bottom-top).
     rcWork is the rect Windows reserves *after* the taskbar and app bars.
   - tauri 2.12.5 src/window/mod.rs:55-72 — `Monitor` serialises `work_area` with
     `#[serde(rename_all = "camelCase")]`, i.e. `workArea`.
   - @tauri-apps/api 2.12.4 window.d.ts:62-70 — `workArea: { position; size }` in physical pixels;
     window.js:2384-2397 — mapMonitor rebuilds it as PhysicalPosition/PhysicalSize.
   ⇒ The JS API is the primary source. No Rust work-area command, no extra capability.

2. MONITOR NAME IS THE WINDOWS DEVICE NAME
   - tao 0.37.2 src/platform_impl/windows/monitor.rs:181-186 — `MonitorHandle::name()` is
     `MONITORINFOEXW.szDevice` (`\\.\DISPLAY1`), and `native_identifier()` (:189-191) is defined as
     `name().unwrap()`.
   - @tauri-apps/api 2.12.4 window.d.ts:34 — typed `string | null`.
   ⇒ Key on `name`. Not index (shifts on plug/unplug), not `deviceName` (not exposed in JS).
   `null` is possible; such a monitor is unaddressable and is not offered by the picker.

3. POSITION/SIZE ARE PHYSICAL/AUTO-CONVERTED
   - window.d.ts:1110, :1172 — both setters accept Logical* or Physical*; the Rust side converts
     with the window's current scale factor. Position is therefore always physical in practice;
     the size is passed as LogicalSize so the physical↔logical conversion is one tested function.

4. THE DRAG AFFORDANCE DOES NOT EXIST YET, AND THE ATTRIBUTE NEEDS `"deep"`
   - tauri 2.12.5 src/window/scripts/drag.js:44-67 — a bare/`"true"` `data-tauri-drag-region`
     drags only when the *direct* target is that element (`el === composedPath[0]`); `"deep"`
     drags from any descendant. The Pixi canvas is the direct target, so the attribute must be
     `data-tauri-drag-region="deep"` on `#overlay-root` (or on body).
   - drag.js:103 — double-click invokes `plugin:window|internal_toggle_maximize`.
   - tauri 2.12.5 src/window/plugin.rs:220-233 — `internal_toggle_maximize` is a NO-OP when
     `!window.is_resizable()`; the overlay is `.resizable(false)`, so double-click cannot blow her
     up to full screen.
   - drag.js:104 — the drag itself is `plugin:window|start_dragging`, which needs
     `core:window:allow-start-dragging` (present in the schema, absent from overlay.json today).
```

### The bundled model (read, not assumed — pack now `public/models/allice/`, per R-004)
```text
The files below were read from the original March 7th pack; R-004 replaced it with the user's
"allice" pack, whose binaries are byte-identical (same rig, re-packaged) and whose manifest has
the same cdi3 parameter set. TWO facts changed and are marked; the rest still hold.
public/models/allice/
├── allice.model3.json      # 988 B — Version 3, no "Motions" key (R-004)
├── allice.moc3             # 3,736,768 B  (byte-identical to the March 7th moc3)
├── textures/texture_00.png # 5,675,815 B  (4096²)
├── textures/texture_01.png # 4,616,158 B  (4096²)
├── allice.physics3.json    # 113,067 B
├── allice.cdi3.json        # 26,556 B — standard parameter ids
├── exp/1..8.exp3.json      # each writes ONE custom param: Param26,27,28,30,31,32,33,37
└── SOURCE.md               # provenance + terms (no licence file accompanied the pack)
```

Manifest facts that shape the design (verified line by line, R-003):
- `Groups`: `EyeBlink → [ParamEyeLOpen, ParamEyeROpen]`.
- **CHANGED (R-004):** `LipSync → [ParamMouthOpenY]` — the new manifest populates it, unlike the
  old empty list. `lipSyncEnabled = false` is therefore load-bearing, not cosmetic: the engine
  driver would write `ParamMouthOpenY` every frame and fight our `params.set`.
- **No `Motions` key** → treat the model as having **no authored motions**; `motions/` is not bundled.
- `HitAreas: []`.
- The cdi3 exposes the full standard set: `ParamAngleX/Y/Z`, `ParamBodyAngleX/Z`, `ParamEyeLOpen/ROpen`, `ParamEyeBallX/Y`, `ParamBrowLY/RY`, `ParamBrowLForm/RForm`, `ParamMouthForm`, `ParamMouthOpenY`, `ParamCheek`, `ParamBreath`.
- The 8 expressions write **only** `Param26…Param37` — no standard parameter. They are art toggles behind Chinese names (捂脸/比耶/照相/脸红/黑脸/哭/流汗/星星), **not a mood taxonomy**, and their visual effect is unverified. Do not build the emotion engine on them.

### Current Codebase Structure
```bash
src/pages/overlay/
├── main.ts            # boot + wiring; no window placement today (header comment still says "roaming (8)")
├── app.ts             # Pixi Application (alpha 0, webgl, DPI) + fps probe
├── model.ts           # loader, breath/blink config, texture-gc opt-out, MODEL_URL = /models/allice/allice.model3.json
├── params.ts          # serialized parameter facade (beforeModelUpdate)
├── fallback.ts        # in-window hint panel
├── placement.ts       # MODEL-on-stage maths (feet on the stage bottom, fit × avatar.scale)
├── emotion.ts / emotion-state.ts / lipsync.ts / idle.ts / texture-gc.ts
├── avatar-config.ts   # reads the `avatar_config` projection — carries roam/roamIntervalSec today
└── *.test.ts          # 18 test files / 281 tests repo-wide
src/shared/settings.ts              # avatar {enabled, modelFile, scale, roam, roamIntervalSec} — no opacity, no monitor
src/shared/settings.test.ts         # roam clamp assertions at :135, :151-152
src/pages/settings/shell.ts         # 6 tabs; avatar → renderPlaceholderTab
src/pages/settings/tabs/placeholder.ts
src/pages/settings/tabs/voice.ts    # the tab pattern to copy
src/pages/settings/settings.ui.test.ts  # placeholder assertion for avatar at :267-278
src-tauri/src/windows.rs            # chat + on-demand settings + on-demand overlay; show_chat, toggle_overlay, begin_drag_mode
src-tauri/src/tray.rs               # Open chat · Listening · Show avatar · Drag avatar · Settings · Quit
src-tauri/src/settings.rs           # AvatarConfig {scale, roam, roam_interval_sec} + avatar_config command
src-tauri/capabilities/default.json # windows: ["chat","settings"]  (core:default → monitor getters allowed)
src-tauri/capabilities/overlay.json # overlay-only; set-position/set-size/ignore-cursor/monitors, no start-dragging
overlay.html                        # root entry; #overlay-root has no drag region
public/models/allice/               # the bundled pack (R-004), unchanged by this rewrite
vite.config.ts                      # rolldownOptions.input: main, settings, overlay
src-tauri/src/main.rs               # 8 commands registered; chat close → hide
```

### Desired Structure (files to add/modify — branches 1–7 already shipped the rest)
```bash
src/shared/avatar.ts                # NEW: OVERLAY_WINDOW_LABEL, AVATAR_CONFIG_EVENT, AvatarConfigReason, MODEL_LIBRARY
src/shared/settings.ts              # MODIFY: avatar {opacity, monitor} in; {roam, roamIntervalSec} out; scale doc de-VRM'd
src/shared/settings.test.ts         # MODIFY: roam clamps → opacity/monitor/legacy-document assertions
src/pages/overlay/monitor-placement.ts       # NEW, PURE: logicalSizeFor, anchorInWorkArea, resolveMonitor
src/pages/overlay/monitor-placement.test.ts  # NEW: the vitest contract for the three functions
src/pages/overlay/window-anchor.ts           # NEW (Tauri adapter): anchorOverlay, watchScaleChanges, subscribeAvatarConfig, probeAnchor
src/pages/overlay/main.ts                    # MODIFY: anchor on boot, alpha, live config events, model URL from settings
src/pages/overlay/model.ts                   # MODIFY: modelUrlFor(modelFile) against MODEL_LIBRARY; AvatarLoadRequest.modelUrl
src/pages/overlay/avatar-config.ts           # MODIFY: {scale, opacity, monitor, modelFile}; roam consts deleted
src/pages/overlay/avatar-config.test.ts      # MODIFY: same reshape
overlay.html                                 # MODIFY: data-tauri-drag-region="deep" on #overlay-root
src-tauri/capabilities/overlay.json          # MODIFY: + core:window:allow-start-dragging
src-tauri/src/windows.rs                     # MODIFY: emit AVATAR_CONFIG_EVENT on reveal; toggle_chat; roam comments/test renamed
src-tauri/src/tray.rs                        # MODIFY: MENU_TOGGLE_CHAT check item + ToggleChat + poll + order test
src-tauri/src/settings.rs                    # MODIFY: AvatarConfig {scale, opacity, monitor, model_file}; roam consts/tests gone
src/pages/settings/tabs/avatar.ts            # NEW tab (mirrors voice.ts): 4 controls + fallback notice
src/pages/settings/shell.ts                  # MODIFY: avatar arm before the placeholder
src/pages/settings/settings.ui.test.ts       # MODIFY: avatar test replacing the placeholder; window/event stubs
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (work area, not monitor rect): anchoring to `monitor.position + monitor.size` puts her
#   bottom edge on the physical screen edge — under the taskbar. Only `monitor.workArea` excludes
#   it (rcWork). At 100 % with a 40 px bottom taskbar, monitor.height − workArea.height = 40.

# GOTCHA (physical vs logical): the footprint contract is PHYSICAL (360 × 520 px on every display).
#   `setPosition` is physical by nature (work-area coords are physical). `setSize` accepts either
#   form and converts with the window's *current* scale factor, so the plan passes
#   `LogicalSize(physical / scaleFactor)` of the TARGET monitor and re-asserts after a DPI change.

# GOTCHA (cross-DPI rescale): moving onto a 150 % monitor makes Windows send WM_DPICHANGED, and the
#   toolkit then resizes the window to preserve the LOGICAL size — 360 × 520 logical becomes
#   540 × 780 physical. Re-applying position + size on `onScaleChanged` is mandatory; re-applying it
#   unconditionally would also undo a user drag, so it is gated to ~2 s after our own anchor.

# GOTCHA (position is not persisted, on purpose): do not add avatar.x/avatar.y and do not save the
#   window's position on close. Boot, Show avatar and a monitor change are the only re-anchors.

# GOTCHA (drag needs `"deep"`): tauri 2.12.5's drag.js drags from a bare attribute only when the
#   event target IS the element; the Pixi canvas is the target, so `data-tauri-drag-region="deep"`
#   on `#overlay-root` is required, plus `core:window:allow-start-dragging` in overlay.json.
#   Double-click cannot maximize: `internal_toggle_maximize` returns early when !is_resizable().

# GOTCHA (Monitor.name may be null): typed `string | null`; tao builds it from szDevice. A null name
#   can never equal a stored setting — never coerce it to "" and match, or two nameless monitors
#   would collide. The picker omits them; the resolver treats them as unaddressable.

# GOTCHA (settings window can list monitors already): `core:default` → `core:window:default` →
#   allow-available-monitors / allow-primary-monitor / allow-current-monitor. Do NOT add window
#   permissions to default.json; only the overlay needs the new start-dragging id.

# GOTCHA (live apply needs a signal): the overlay has no store permission and reads `avatar_config`
#   once. `allice://avatar-config` (payload "show" | "config") means "re-read avatar_config";
#   Rust emits "show" from reveal_overlay, the Settings tab emits "config" after a successful
#   persist. Emitting to a closed overlay is a no-op — catch and ignore.

# GOTCHA (Pixi resize lags the window resize): `resizeTo: window` reacts to the window's resize
#   event, so app.screen can still be the old size for a frame after setSize. Branch 4.1 already
#   re-lays her out on `app.renderer.on("resize")`; nothing extra is needed. The stage is empty
#   until the model loads, so no wrong-size frame is ever visible.

# GOTCHA (this model, verified in @jannchie/pixi-live2d-display 1.4.0 dist):
#   `Cubism4MotionManager` takes `lipSyncIds` from the manifest's LipSync group. Since R-004 that
#   group lists ParamMouthOpenY, so the engine driver WOULD write it every frame — keep
#   `lipSyncEnabled = false` and keep `ParamMouthOpenY` ours alone.

# GOTCHA (blink owns the eyes): CubismEyeBlink.updateParameters ends with setParameterValueById for
#   each eye id — it SETS. Any emotion write to ParamEyeLOpen/ROpen is erased the same frame.

# GOTCHA (breath is additive): CubismBreath adds ParamAngleX/Y/Z, ParamBodyAngleX and ParamBreath
#   every frame; therefore every emotion/idle offset is ADDITIVE too.

# GOTCHA (write point): writes made outside the cycle are discarded (loadParameters restores the
#   snapshot). The only correct place is the "beforeModelUpdate" event (params.applyFrame).

# GOTCHA (no motions): the manifest has no "Motions" key. model.motion(...) would throw or no-op.
#   Idle is breath + our sine tracks; gestures are parameter keyframes.

# GOTCHA (4096² textures): ≈134 MB decoded for the pair before mipmaps; fine on 12 GB, the first
#   suspect on the Vega 11 if fps drops. Measure VRAM at 10.2.

# GOTCHA (vitest): vitest.config.ts uses environment "node" and include ["src/**/*.test.ts"]; it
#   cannot create a WebGL context and must not import @tauri-apps/api. `monitor-placement.ts` is
#   therefore structural (plain numbers), and `window-anchor.ts` is never unit-tested.

# GOTCHA (style rewrites): every tao style write (show, hide, set_ignore_cursor_events, a DPI
#   change) puts the caption frame back; `strip_overlay_frame` must keep running after those.

# PATTERN: the overlay imports only @tauri-apps/api (window + event) and src/shared/*. It never
#   touches the settings store; settings arrive through the `avatar_config` projection.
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
- accept: the normalized pack loads from `/models/allice/` with every referenced file resolving, the pack's terms travel with it, and those terms are recorded beside the bytes (`SOURCE.md` + `README.md`).
- how: 2.1 rename + rewrite references; 2.2 licence + provenance. PRESERVE the binary bytes of `.moc3`, both PNGs and the physics/cdi JSON.

### 2.1. Vendor and normalize the pack  [x]  owner: builder
- accept: no `Moc`, `Textures[]`, `Physics`, `DisplayInfo` or `Expressions[].File` value in `public/models/allice/allice.model3.json` contains a space or an uppercase drive-letter path; a hash comparison proves `allice.moc3` and both textures are byte-identical to the source; the loader fetches all six files with no 404 in devtools.
- how: CREATE the tree by copying with these renames — `March 7th.moc3` → `allice.moc3`; `March 7th.4096/texture_00.png` → `textures/texture_00.png` (and `_01`); `March 7th.physics3.json` → `allice.physics3.json`; `March 7th.cdi3.json` → `allice.cdi3.json`; `exp/N.exp3.json` → `exp/N.exp3.json` (unchanged); `march 7th.model3.json` → `allice.model3.json`. **Do not copy** `motions/` (unreferenced — the manifest has no `Motions` key). MODIFY `allice.model3.json` — REPLACE the five path fields with the new relative paths; PRESERVE `"Version": 3`, both `Groups` blocks (the `LipSync` group is populated in this pack — R-004) and `HitAreas` verbatim. Verify with `Get-FileHash` on source vs copy. (Re-executed for `public/models/allice/` under R-004: tester 9/9 PASS.)

### 2.2. Licence, provenance and the pack's terms  [x]  owner: builder
- accept: `public/models/allice/SOURCE.md` records the pack's provenance and terms (no licence file accompanied it — recorded as absent, not faked); `public/models/README.md` states those terms in one bold sentence — **non-commercial use only; redistribution allowed for non-commercial use** — and points at `SOURCE.md`.
- how: per R-004 — the pack is user-owned/commissioned, use is **non-commercial only**, redistribution is allowed for non-commercial use, and no licence file was supplied. CREATE `SOURCE.md` (author, date, the byte-identical relationship to the earlier pack's binaries, the terms, the absent licence file); point `public/models/README.md` at it and at the same terms sentence. DO NOT ship a licence file the author did not supply; DO NOT add a "load any model" feature.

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
- how: CREATE `src/pages/overlay/model.ts` — `import { Live2DModel } from "@jannchie/pixi-live2d-display/cubism4";` `const model = await Live2DModel.from(MODEL_URL, { ticker: Ticker.shared });` (`MODEL_URL = "/models/allice/allice.model3.json"`, exported — R-004); `model.anchor.set(0.5, 1)`; position at `app.screen.width / 2, app.screen.height`; `model.eyeBlinkEnabled = true`; `model.breathEnabled = true`; `model.lipSyncEnabled = false` **with a comment quoting the populated-LipSync-group finding (R-004)**; `model.scale.set(scale)` from settings. ADD the facade: resolve each driven id once via `coreModel.getParameterIndex(id)`, clamp with the model's own min/max (read by index — confirm exact method names against `types/index.d.ts` while implementing), and apply inside `model.internalModel.on("beforeModelUpdate", () => applyFrame())`. ADD `showFallback(reason: string)` that hides the canvas and renders a `.overlay-fallback` panel (title + path + "Add the model folder under public/models/allice/"); wrap `Live2DModel.from` in `try/catch` and call it on rejection. PRESERVE the facade as the **only** module that imports the engine.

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

## 8. Placement — anchored bottom-right, chosen monitor, and the Show-chat toggle  [x]  owner: builder
- accept: after 9.1, the overlay anchors itself on every launch and every tray "Show avatar" to the bottom-right of `avatar.monitor` (or the primary when unset/absent), bottom edge on the work-area edge so she clears the taskbar, at a constant 360 × 520 **painted** (client) footprint across DPIs — the stack keeps an 8 px unpainted non-client frame on each side, so `anchorOverlay` subtracts the frame it measures (`innerPosition − outerPosition`) before `setPosition`, and `probe().gap` measures the painted edges, `{right:0,bottom:0}` meaning her own edge is flush (R-006); a drag survives the rest of the session; the tray's "Show chat" check item hides and restores the chat window with a truthful state. No roaming, no timers, no persisted position.
- how: 8.1 pure maths (no Tauri) · 8.2 the Tauri adapter + wiring + drag-region capability · 8.3 the tray item. **Execution order inside the remaining work: 9.1 → 8.1 → 8.2 → 8.3 → 9.2 → 10** (8.2 and 9.2 consume `avatar.opacity`, which 9.1 adds). If 9.1 has not landed, 8.2 still compiles with `opacity` defaulted to 1 in `avatar-config.ts` — but do not merge it that way; run 9.1 first.

### 8.1. Monitor and work-area maths (pure)  [x]  owner: builder
- accept: `pnpm vitest run src/pages/overlay/monitor-placement.test.ts` proves, exactly:
  (a) `logicalSizeFor({width:360,height:520}, 1) === {width:360,height:520}`;
  (b) `logicalSizeFor({width:360,height:520}, 1.5)` → `{width:240,height:346.666…}` (closeTo 0.001);
  (c) `logicalSizeFor({width:360,height:520}, 0)` / `NaN` / `-1` → the same numbers as scale 1 (no divide-by-zero, no negative size);
  (d) `anchorInWorkArea({x:1920,y:0,width:1920,height:1040}, {width:360,height:520})` → `{x:3480,y:520}` — i.e. right edge flush and bottom edge exactly on the work-area bottom;
  (e) a **top** taskbar is handled by the offset: work area `{x:0,y:40,width:1920,height:1040}` → `y:560`;
  (f) oversized window clamps, never goes negative: work area `{x:1920,y:0,width:300,height:400}` with a 360 × 520 window → `{x:1920,y:0}`;
  (g) `resolveMonitor` returns the exact match for `"\\\\.\\DISPLAY2"` with `fellBack:false`;
  (h) `resolveMonitor(monitors, null, primary)` → primary with `fellBack:false`;
  (i) `resolveMonitor(monitors, "\\\\.\\DISPLAY9", primary)` → primary with `fellBack:true` (unplugged/renamed);
  (j) a monitor whose `name` is `null` is never matched (stored `"\\\\.\\DISPLAY1"` + an unnamed first monitor → still the named one);
  (k) `resolveMonitor([], "\\\\.\\DISPLAY1", null)` → `{monitor:null,fellBack:true}`;
  (l) no test mentions an interval, a timer or a random source.
- how: CREATE `src/pages/overlay/monitor-placement.ts` — **pure, zero imports** (not even type-only Tauri imports). Export:
  `export interface WorkArea { x: number; y: number; width: number; height: number }`,
  `export interface MonitorSummary { name: string | null; workArea: WorkArea; scaleFactor: number }`,
  `export interface PhysicalSize { width: number; height: number }`,
  `export const OVERLAY_PHYSICAL_SIZE: PhysicalSize = { width: 360, height: 520 }`,
  `export function logicalSizeFor(physical: PhysicalSize, scaleFactor: number): PhysicalSize`,
  `export function anchorInWorkArea(workArea: WorkArea, size: PhysicalSize): { x: number; y: number }`,
  `export function resolveMonitor(monitors: readonly MonitorSummary[], selected: string | null, primary: MonitorSummary | null): { monitor: MonitorSummary | null; fellBack: boolean }`.
  Semantics: `logicalSizeFor` divides by `scaleFactor` and falls back to 1 for non-finite/≤0; `anchorInWorkArea` computes `x = wa.x + wa.width − size.width`, `y = wa.y + wa.height − size.height`, then `Math.max(wa.x, x)` / `Math.max(wa.y, y)`; `resolveMonitor` trims `selected`, treats `""`/null as "primary", matches by `name === selected` only when `name !== null`, and falls back `primary ?? monitors[0] ?? null`. CREATE `src/pages/overlay/monitor-placement.test.ts` with the twelve assertions above (a)–(l). PRESERVE `src/pages/overlay/placement.ts` untouched — that is the *model-on-stage* maths, and this file must not import it.

### 8.2. Anchor adapter, boot wiring, drag affordance and live config  [x]  owner: builder
- accept: on the reference machine — (1) `pnpm tauri dev`, tray → Show avatar: she appears bottom-right with her bottom edge on the taskbar's top edge (screenshot; no pixel of the window overlaps the taskbar); (2) **`await window.__alliceAnchor.probe()` in the overlay devtools** returns `gap: {right: 0, bottom: 0}` (|gap| ≤ 1 px, from the window's outer rect) and `inner: {width:360,height:520}` on the picked monitor; (3) after Settings → Monitor moves her to a monitor with a different scale factor, the same probe still returns `inner:{360,520}` and `logical` equal to `logicalSizeFor({360,520}, scaleFactor)` (360 × 520 at 1.0, 240 × 346.67 at 1.5); (4) "Drag avatar" → drag her to the middle of the screen; after the 8 s window ends and click-through returns she stays there, and changing **scale** or **opacity** in Settings does **not** move her, while tray → Show avatar snaps her back to the anchor; (5) changing **Monitor** in Settings moves her to the new work-area corner within 2 s without a restart; (6) with `avatar.monitor` set to a monitor that is not attached, boot anchors to the primary (`probe().fellBack === true`) and logs exactly one `console.warn` naming the fallback; (7) `cargo clippy --all-targets -- -D warnings` and `cargo test` are green.
- how: CREATE `src/shared/avatar.ts` — `export const OVERLAY_WINDOW_LABEL = "overlay";`, `export const AVATAR_CONFIG_EVENT = "allice://avatar-config";`, `export type AvatarConfigReason = "show" | "config";`, `export const MODEL_LIBRARY = [{ id: "allice", label: "Allice", path: "/models/allice/allice.model3.json" }] as const;` (no Tauri import → safe in node-env vitest). CREATE `src/pages/overlay/window-anchor.ts` — imports `{ availableMonitors, getCurrentWindow, LogicalSize, PhysicalPosition, primaryMonitor }` from `@tauri-apps/api/window`, `{ anchorInWorkArea, logicalSizeFor, OVERLAY_PHYSICAL_SIZE, resolveMonitor, type MonitorSummary }` from `./monitor-placement`, and `{ AVATAR_CONFIG_EVENT, type AvatarConfigReason }` from `../../shared/avatar`. Export:
  `export interface AnchorOutcome { readonly monitor: MonitorSummary | null; readonly fellBack: boolean }`;
  `export async function anchorOverlay(monitorName: string | null, win = getCurrentWindow()): Promise<AnchorOutcome>` — list `availableMonitors()` + `primaryMonitor()`, map through a private `summarise()` that copies `name`, `workArea: { x: position.x, y: position.y, width: size.width, height: size.height }` and `scaleFactor`, call `resolveMonitor`, return early when the monitor is null, else `await win.setPosition(new PhysicalPosition(x, y))` **then** `await win.setSize(new LogicalSize(w, h))`, record `lastAnchorAt = Date.now()`, and return the outcome;
  `export async function watchScaleChanges(monitorName: () => string | null, win = getCurrentWindow()): Promise<() => void>` — `win.onScaleChanged(() => { if (Date.now() - lastAnchorAt <= REASSERT_MS) void anchorOverlay(monitorName(), win); })` with `const REASSERT_MS = 2000` and a comment that a later scale change is a user drag across monitors and must not be undone;
  `export async function subscribeAvatarConfig(handler: (reason: AvatarConfigReason) => void, win = getCurrentWindow()): Promise<() => void>` — `win.listen<AvatarConfigReason>(AVATAR_CONFIG_EVENT, ({ payload }) => handler(payload === "show" ? "show" : "config"))`;
  `export interface AnchorProbe { readonly position: { x: number; y: number }; readonly outer: { width: number; height: number }; readonly inner: { width: number; height: number }; readonly logical: { width: number; height: number }; readonly monitor: MonitorSummary | null; readonly fellBack: boolean; readonly gap: { right: number; bottom: number } }` and `export async function probeAnchor(monitorName: string | null, win = getCurrentWindow()): Promise<AnchorProbe>` — reads `outerPosition()`, `outerSize()` and `innerSize()`, resolves the monitor, and computes `gap.right = (wa.x + wa.width) − (position.x + outer.width)`, `gap.bottom = (wa.y + wa.height) − (position.y + outer.height)` (both `0` when anchored, negative when overlapping the taskbar; `inner` is the physical footprint `setSize` controls). `declare global { interface Window { __alliceAnchor?: { probe: () => Promise<AnchorProbe> } } }`
  MODIFY `src/pages/overlay/main.ts` — in `bootOverlay`, after `const config = await readAvatarConfig()` (:145) and **before** `loadAvatar` (:146): `let current = config; const anchor = await anchorOverlay(current.monitor); if (anchor.fellBack && current.monitor !== null) console.warn(\`[allice] the saved monitor ${current.monitor} is not attached; using ${anchor.monitor?.name ?? "the default monitor"}.\`); app.stage.alpha = current.opacity;`; pass `modelUrl: modelUrlFor(current.modelFile)` into `loadAvatar`; subscribe `const stopConfig = await subscribeAvatarConfig(async (reason) => { const next = await readAvatarConfig(); const monitorChanged = next.monitor !== current.monitor; current = next; if (reason === "show" || monitorChanged) await anchorOverlay(next.monitor); avatar.setScale(next.scale); app.stage.alpha = next.opacity; });` plus `const stopScale = await watchScaleChanges(() => current.monitor);`; add `stopConfig()` / `stopScale()` to the `pagehide` cleanup (:220-228); and, under `if (import.meta.env.DEV)`, install `window.__alliceAnchor = { probe: () => probeAnchor(current.monitor) };` (the 8.2/10.2 measuring instrument — same pattern as `window.__alliceAvatar` at :233-235). Update the file header comment (:11): the overlay does not own "roaming"; it owns the window anchor.
  MODIFY `src/pages/overlay/model.ts` — ADD `export function modelUrlFor(modelFile: string | null): string { return MODEL_LIBRARY.find((entry) => entry.path === modelFile)?.path ?? MODEL_URL; }` (import `MODEL_LIBRARY` from `../../shared/avatar`; a hand-edited path can never fetch an arbitrary URL); ADD `readonly modelUrl?: string` to `AvatarLoadRequest` and use `request.modelUrl ?? MODEL_URL` in `loadAvatar` **and** in `showFallback`'s expected path.
  MODIFY `overlay.html` — `#overlay-root` becomes `<div id="overlay-root" data-tauri-drag-region="deep"></div>`; add a comment citing drag.js (`"deep"` is required because the canvas is the event target).
  MODIFY `src-tauri/capabilities/overlay.json` — ADD `"core:window:allow-start-dragging"` (verify the exact id in `src-tauri/gen/schemas/desktop-schema.json`; it is present).
  MODIFY `src-tauri/src/windows.rs` — `use tauri::{Emitter, …}`; ADD `pub const AVATAR_CONFIG_EVENT: &str = "allice://avatar-config";` with a doc comment "mirrors `AVATAR_CONFIG_EVENT` in `src/shared/avatar.ts`"; in `reveal_overlay`, after `window.show()` + `restore_caret` + `strip_overlay_frame`, `let _ = window.emit(AVATAR_CONFIG_EVENT, "show");` (payload is the reason the overlay re-reads; a closed/not-yet-loaded webview is not an error). REPLACE the OVERLAY_SIZE doc comment (:43-45) — it currently cites `roam-math.ts` that must never exist — with "initial **logical** size; the physical footprint contract is `OVERLAY_PHYSICAL_SIZE` in `src/pages/overlay/monitor-placement.ts`". RENAME the test `overlay_size_matches_the_roam_ratios` (:700-705) to `overlay_size_is_the_initial_creation_size` and rewrite its doc comment the same way (the assertion stays `OVERLAY_SIZE == (360.0, 520.0)`). ADD a test `avatar_config_event_name_is_the_documented_one` asserting `AVATAR_CONFIG_EVENT == "allice://avatar-config"`. PRESERVE `toggle_overlay`, `begin_drag_mode`, `reveal_overlay`'s caret handling and every existing test.

### 8.3. Tray "Show chat" check item  [x]  owner: builder
- accept: the tray menu reads **Open chat · Show chat · Listening · Show avatar · Drag avatar · Settings · Quit**; unticking "Show chat" hides the chat window and the process keeps running (the tray icon remains, no `RunEvent::Exit`); ticking it shows the window at its previous size/position and focused (type immediately without clicking); pressing the window's own close button leaves the item unticked within 1 s; "Open chat" still front-focuses it; "Quit" still ends the process; `cargo test` covers the id routing, the item order and that the item is a check item.
- how: MODIFY `src-tauri/src/tray.rs` — ADD `pub const MENU_TOGGLE_CHAT: &str = "toggle_chat";` next to `MENU_OPEN_CHAT` (:25); ADD `TrayAction::ToggleChat` with a doc comment that it owns the window's visibility while `OpenChat` owns bring-to-front (left click); ADD the `action_for_menu_id` arm; ADD `let toggle_chat = CheckMenuItem::with_id(app, MENU_TOGGLE_CHAT, "Show chat", true, true, None::<&str>)?;` (checked at build time because the window declared in `tauri.conf.json` is visible when `init` runs, and the poll owns the state from then on) and insert `&toggle_chat` into `Menu::with_items` **immediately after `&open_chat`**; ADD `TrayAction::ToggleChat => report("show chat", windows::toggle_chat(app))` to `dispatch`; ADD `const CHAT_VISIBILITY_POLL: Duration = Duration::from_millis(500);` and `fn watch_chat_visibility(app: &AppHandle, item: CheckMenuItem<Wry>)` spawning a named `"allice-chat-visibility"` thread that loops `let visible = app.get_webview_window(windows::CHAT_LABEL).and_then(|w| w.is_visible().ok()).unwrap_or(true);` then `app.run_on_main_thread(move || { if let Err(error) = item.set_checked(visible) { eprintln!(…) } })` and sleeps `CHAT_VISIBILITY_POLL` (MIRROR `triggers::watch_tray` :185-201, including its "the tick must not lie" rationale); call `watch_chat_visibility(app, toggle_chat.clone())` next to `triggers::watch_tray(app, listen)` (:122).
  MODIFY `src-tauri/src/windows.rs` — ADD `pub fn toggle_chat(app: &AppHandle) -> tauri::Result<()>`: `Some(window) if window.is_visible()? => { window.hide()?; let own = …hwnd…; let target = caret_target(); if target != own { restore_caret(target, own); } Ok(()) }` (the guard matters: the remembered caret holder may be the chat window itself, and `SetForegroundWindow` on a hidden window only logs an error), `Some(_) => show_chat(app)` (show + unminimize + set_focus ⇒ saved size/position preserved), `None => Err(tauri::Error::WindowNotFound)`. PRESERVE `show_chat`, the `CloseRequested` handler in `main.rs` (hide-to-tray, `api.prevent_close()`), and `TrayAction::Quit => app.exit(0)`.
  MODIFY the tray tests — `menu_ids_route_to_their_actions`: ADD `assert_eq!(action_for_menu_id(MENU_TOGGLE_CHAT), TrayAction::ToggleChat);` **without** removing the `MENU_OPEN_CHAT → TrayAction::OpenChat` line; `menu_items_are_in_the_documented_order`: insert `"&toggle_chat"` after `"&open_chat"`; ADD `show_chat_is_a_check_item` reading `include_str!("tray.rs")` with `concat!("CheckMenuItem::with_id(app, ", "MENU_TOGGLE_CHAT")` (split so the assertion cannot match itself) and `concat!("watch_chat_visibility(app, ", "toggle_chat")`.

### 8.4. The composer takes focus when the chat window is shown  [x]  owner: builder
- accept: (a) cold boot → tray → **Show chat** → three `KEYEVENTF_UNICODE` keystrokes land in `#chat-composer` with no click anywhere (`document.activeElement.id === "chat-composer"`, `composer.value` grows by exactly those characters, no message appears); (b) the same through the tray's **Open chat**, after a page reload; (c) the page loads **already visible and focused** (cold boot, before any tray action) → the composer is focused without a click; (d) an existing draft is preserved byte for byte, nothing is submitted and nothing is cleared, and the caret sits at its end (`selectionStart === selectionEnd === value.length`); (e) a second call is a no-op — it returns `false`, the caret does not move and no second `focus` event fires; (f) a chat page that is visible but **not** focused never takes the caret from the Settings or the overlay window (the load-time branch is gated on `document.hasFocus()`); (g) `pnpm vitest run src/pages/chat/` proves (c)–(f) in happy-dom (`chat.focus.test.ts`, with an injectable focus predicate because happy-dom reports a document that never has focus) and `chat.test.ts` / `chat.backend.test.ts` stay green **unedited**; (h) `composer.focus()` at `chat.ts:251`, the `submit` path and the Enter/Shift+Enter/IME `keydown` handler (:264-270) are byte-identical, no Rust file changes, `cargo test` still **60 passed**; and the live report names which signal fired (`window` `focus` or `visibilitychange`) and where 10.2(10)'s keystrokes landed.
- how: MODIFY `src/pages/chat/chat.ts` — the composer is built at :216-273 (`buildComposer`; `const composer = element("textarea", "composer__input")` :220, `composer.id = COMPOSER_ID` :221, `COMPOSER_ID = "chat-composer"` :45), and the only existing focus call is `composer.focus()` :251 inside `submit()`; `mountChat` :462 mounts the shell, `startChat` :442 is the app entry (`src/main.ts:13`). ADD next to `buildComposer`:
  `function documentHasFocus(): boolean { return document.hasFocus(); }` — a wrapper, **not** `document.hasFocus` passed by reference (Chromium throws "Illegal invocation" for a `Document` method called unbound);
  `export function focusComposer(hasFocus: () => boolean = documentHasFocus): boolean` — `const composer = document.getElementById(COMPOSER_ID); if (!(composer instanceof HTMLTextAreaElement) || composer === document.activeElement || !hasFocus()) return false;` then `composer.focus(); composer.setSelectionRange(composer.value.length, composer.value.length); return true;` (the caret is placed at the end of a draft explicitly — Chromium's own `focus()` caret position is not a contract — the value is never touched, and "already focused" is a no-op by construction);
  `export function attachComposerFocus(hasFocus: () => boolean = documentHasFocus): () => void` — `window.addEventListener("focus", onFocus)`, `document.addEventListener("visibilitychange", onVisibility)` (onVisibility focuses only when `document.visibilityState === "visible"`), then `if (hasFocus()) focusComposer(hasFocus);` — the page-already-visible path, because on a cold boot the window is created focused (`src-tauri/tauri.conf.json:16-26` sets no `"focus": false`), so the `focus` event that carried it has already fired before the listener exists; return a detach that removes both.
  MODIFY `startChat` (:442-449) — call `attachComposerFocus()` after `mountChat` + `attachBackend` (the app entry owns page-lifetime listeners, exactly as it already discards `attachBackend`'s detach). PRESERVE `startChat`'s signature and return value, `mountChat`'s signature, `buildComposer`, `submit` and the `keydown` handler; do **not** register listeners in `mountChat` — ~20 DOM tests mount it and must not accumulate global handlers.
  CREATE `src/pages/chat/chat.focus.test.ts` (`// @vitest-environment happy-dom`, mirroring `chat.test.ts:1`) — (i) `focusComposer(() => true)` focuses the composer and returns `true`; (ii) with `composer.value = "hola"` it returns `true`, keeps the value, sets `selectionStart === selectionEnd === 4` and adds no `.message` to `#chat-messages`; (iii) the second call returns `false` and leaves `document.activeElement` alone; (iv) `focusComposer(() => false)` focuses nothing and returns `false`; (v) `attachComposerFocus(() => true)` focuses immediately (the load branch); (vi) after `composer.blur()`, `window.dispatchEvent(new Event("focus"))` focuses it again (the Show-chat analogue); (vii) after the detach, the same dispatch leaves `activeElement` on `BODY`.
  Seam evidence (`focus` vs `visibilitychange`): `src-tauri/src/windows.rs:169-174` `show_chat` → `bring_to_front` (:280-284) = `show()` + `unminimize()` + `set_focus()`, so the OS gives the page the keyboard; the measured failing run had `GetForegroundWindow` = the chat hwnd, `GetGUIThreadInfo.hwndFocus` inside the page and `document.hasFocus() === true` while `activeElement` was `BODY` — the document does transition into focus, it just has no **element** focus, which is exactly what `focusComposer` supplies. **`window` `focus` is the primary signal** (the event a browsing context receives when it gains focus; it also covers a click on the page), and **`visibilitychange → visible` is the second** because hiding the native window flips WebView2's page visibility and a re-show is that same transition. Whether Chromium dispatches `focus` after a `SW_HIDE` → `show()` cycle on this build is **not** measured, so (h) requires reporting which of the two fired; if neither does, the recorded fallback is a single `allice://chat-shown` emit from `reveal_chat`/`toggle_chat` — deliberately **not** built here, because that is a Rust change and `show_chat` already delivers window focus.
  DO NOT add `autofocus` to the composer or to any other page, DO NOT poll or use a timer, DO NOT focus from `attachBackend` (it is detached in tests), and DO NOT try to focus the overlay — it is built `focusable(false)` (`WS_EX_NOACTIVATE`).

## 9. Settings — the Avatar tab  [x]  owner: builder
- accept: the avatar section holds exactly `{enabled, modelFile, scale, opacity, monitor}`, the Avatar tab drives four controls, and the overlay consumes every one of them.
- how: 9.1 the document + projection reshape; 9.2 the tab + shell wiring + the UI test.

### 9.1. Reshape the `avatar` section: `opacity` and `monitor` in, `roam`/`roamIntervalSec` out  [x]  owner: builder
- accept (assert exactly these in `src/shared/settings.test.ts` and `src-tauri/src/settings.rs`):
  (a) `defaultSettings().avatar` deep-equals `{ enabled: false, modelFile: null, scale: 1, opacity: 1, monitor: null }`;
  (b) `normaliseSettings({ avatar: { opacity: 5 } }).avatar.opacity === 1` and `opacity: -1 → 0` and `opacity: "x" → 1`;
  (c) `normaliseSettings({ avatar: { monitor: "  \\\\.\\DISPLAY2  " } }).avatar.monitor === "\\\\.\\DISPLAY2"`, `monitor: "" → null`, `monitor: 42 → null`, and a 400-character name is truncated (length ≤ 260);
  (d) a **legacy document** `parseSettingsDocument('{"avatar":{"roam":true,"roamIntervalSec":20}}')` parses `kind: "ok"` and its `settings.avatar` deep-equals the default object — the keys are dropped, not carried;
  (e) `Object.keys(settingsDocument(defaultSettings()).avatar)` equals `["enabled","modelFile","scale","opacity","monitor"]` — no `roam`, no `roamIntervalSec` is ever written again;
  (f) `AvatarSettings` no longer declares `roam`/`roamIntervalSec`, and `Get-ChildItem -Recurse -File -Path src,src-tauri\src -Include *.ts,*.rs | Select-String -Pattern "roamIntervalSec|AVATAR_ROAM"` returns nothing (the only allowed "roaming" strings are `roaming_root` / `fn roaming()` in `settings.rs`, which are about `%APPDATA%\Roaming`);
  (g) Rust: `avatar_config_from(&json!({"avatar":{"roam":true,"roamIntervalSec":20}}))` equals `AvatarConfig::default()`; `{scale:1.6,opacity:0.5,monitor:"\\\\.\\DISPLAY2",modelFile:"/models/allice/allice.model3.json"}` round-trips through the projection; `opacity: 9 → 1.0`, `-1 → 0.0`; `monitor: "   " → None`;
  (h) `pnpm vitest run src/shared/settings.test.ts src/pages/overlay/avatar-config.test.ts` and `cargo test settings` are green.
- how: MODIFY `src/shared/settings.ts` — `AvatarSettings` (:77-84) becomes `{ enabled: boolean; modelFile: string | null; /** Uniform scale applied to the model, 0.1…10. */ scale: number; /** Opacity of the whole overlay stage, 0…1. */ opacity: number; /** Saved monitor device name (`Monitor.name`, e.g. `\\\\.\\DISPLAY1`), or null for the primary. */ monitor: string | null }` (delete the stale "VRM model" wording in `scale`); defaults (:161) → `{ enabled: false, modelFile: null, scale: 1, opacity: 1, monitor: null }`; in `normaliseSettings` (:309-315) replace the two roam lines with `opacity: numberOr(avatar.opacity, 1, 0, 1)` and `monitor: monitorOr(avatar.monitor)`; ADD a private `function monitorOr(value: unknown): string | null` (trim, `null` for non-string/blank, `slice(0, 260)`) and `const AVATAR_MONITOR_MAX_LENGTH = 260;`. `settingsDocument` (:337-355) needs NO change — it spreads the section; state that verification in the report. MODIFY `src/shared/settings.test.ts` — replace the roam assertions at :135 and :151-152 with (a)–(e); keep `SETTINGS_SECTIONS` (:61-70) and every other clamp untouched.
  MODIFY `src-tauri/src/settings.rs` — DELETE `AVATAR_ROAM_INTERVAL_DEFAULT_SEC/MIN_SEC/MAX_SEC` (:136-141) and ADD `pub const AVATAR_OPACITY_DEFAULT: f64 = 1.0;`, `AVATAR_OPACITY_MIN: f64 = 0.0;`, `AVATAR_OPACITY_MAX: f64 = 1.0;`, `pub const AVATAR_MONITOR_MAX_LEN: usize = 260;`; `AvatarConfig` (:143-167) becomes `{ scale: f64, opacity: f64, monitor: Option<String>, model_file: Option<String> }` with `Default` = `{1.0, 1.0, None, None}`; `avatar_config_from` (:180-201) clamps scale and opacity with `number_or`, reads `monitor`/`modelFile` through a private `fn option_string(value: Option<&serde_json::Value>, max: usize) -> Option<String>` (trim, empty ⇒ None, `${…}` truncation); rewrite the four avatar tests (:305-355) to (g) and add the legacy-roam test. PRESERVE `roaming_root`, `data_dir_in`, `settings_file_in`, `corrupt_file_in`, `avatar_config`'s command signature and its IPC-registration test.
  MODIFY `src/pages/overlay/avatar-config.ts` (+ `.test.ts`) — `AvatarConfig` becomes `{ readonly scale: number; readonly opacity: number; readonly monitor: string | null; readonly modelFile: string | null }`, `AVATAR_CONFIG_DEFAULTS` follows, `AVATAR_OPACITY_MIN/MAX` replace the roam constants, `normaliseAvatarConfig` clamps opacity 0…1 and trims `monitor`/`modelFile` to null-or-string. PRESERVE `readAvatarConfig()`'s never-throw contract and its fallback to defaults.

### 9.2. `tabs/avatar.ts` + shell wiring + UI test update  [x]  owner: builder
- accept: the Avatar tab renders exactly four controls with these ids — `avatar-model` (`<select>`), `avatar-monitor` (`<select>`), `avatar-scale` (`<input type="range" min="0.1" max="10" step="0.05">`), `avatar-opacity` (`<input type="range" min="0" max="1" step="0.01">`) — plus a live `.field__value` next to each slider; each write goes through `session.persist` and rolls back with an error toast when the write rejects; the placeholder text is gone from this tab; `TABS` still has 6 entries and the panel's `aria-labelledby` is `tab-avatar`; with `avatar.monitor` set to a name that is not in the monitor list, the select shows that value once with a `(not connected)` label and a visible note that the primary monitor is being used; with monitors unavailable (`availableMonitors()` rejects) the tab still renders, offering only "Primary monitor", with a note naming the failure; `pnpm vitest run src/pages/settings/settings.ui.test.ts` is green and the new test asserts (i) the four ids exist, (ii) `PLACEHOLDER_MESSAGE` is absent, (iii) moving the opacity slider writes `plugin:store|set` with `avatar.opacity === 0.5`, (iv) a successful write calls `plugin:event|emit_to` with `event === "allice://avatar-config"` and `target.label === "overlay"`, (v) the "(not connected)" note appears for a stale monitor.
- how: CREATE `src/pages/settings/tabs/avatar.ts` MIRRORING `renderVoiceTab` (`tabs/voice.ts:284`) — exports `renderAvatarTab(panel, session)`, `avatarPatch(session, patch)`, and the two pure helpers `monitorOptions(monitors: readonly {name: string | null; width: number; height: number}[], saved: string | null): { value: string; label: string }[]` and `monitorNotice(monitors, saved): string | null` (both vitest-testable, no DOM); a private `persistAvatar(session, patch, revert, label)` copied from `persistVoice` (:259-274) using `session.persist` + `toast` + `messageOf`; private `notifyOverlay()` = `emitTo(OVERLAY_WINDOW_LABEL, AVATAR_CONFIG_EVENT, "config").catch(() => {})` (`emitTo` from `@tauri-apps/api/event`), called only after a successful persist. Populate the model select from `MODEL_LIBRARY` and the monitor select from `availableMonitors()` (`name` ⇒ value; skip `name === null`; label `${name} — ${width} × ${height}`; keep a stale saved value as `${saved} (not connected)`); persist on `change`, update `.field__value` on `input` (the `slider` / `field__value` classes already exist at `settings.css:202-213`). Use `h()` from `dom.ts`; `select` uses `class: "select"` (as `tabs/models.ts:196`). MODIFY `src/pages/settings/shell.ts` — import `renderAvatarTab`, ADD `if (id === "avatar") { renderAvatarTab(panel, session); return; }` before the placeholder fallback (:59-68). MODIFY `src/pages/settings/settings.ui.test.ts` — extend the stub `invoke` switch (:111-143) with `case "plugin:window|available_monitors": return [ {name: "\\\\.\\DISPLAY1", …}, {name: "\\\\.\\DISPLAY2", …} ]` and `case "plugin:event|emit_to": return null`; REPLACE the placeholder test (:267-278) with the avatar test described above; PRESERVE the six-tab assertion (:243-257) and every voice/models test. No new dependency.

## 10. Validation  [x]  owner: tester
- accept: every pure decision has a unit test and the visual/fps protocol has a labelled report.
- how: 10.1 the vitest surface; 10.2 the live exit check.

### 10.1. Unit tests for every pure module  [x]  owner: tester
- accept: `pnpm vitest run` is green with at least **281** baseline tests plus the new ones (18 baseline files plus `monitor-placement.test.ts`), and no test file imports `pixi.js`, `@jannchie/*` or `@tauri-apps/api`. No test mentions roam, an interval, a random hop or an idle fade: `Get-ChildItem -Recurse -File -Path src -Include *.test.ts | Select-String -Pattern "roam|roamIntervalSec|noteActivity"` returns nothing.
- how: co-locate `src/pages/overlay/monitor-placement.test.ts` with the twelve assertions from 8.1; EXTEND `src/shared/settings.test.ts` per 9.1 and `src/pages/settings/settings.ui.test.ts` per 9.2; verify `src/pages/overlay/avatar-config.test.ts` covers the reshaped snapshot. Run `pnpm vitest run` and paste the counts into the report (`Test Files` / `Tests`). Also run `cargo test` and paste the count; the new tray test, the renamed overlay-size test and the rewritten avatar projection tests must be listed by name.

### 10.2. Live visual, placement and fps protocol  [x]  owner: tester
- accept: a report in which every line is labelled `witnessed`, `driven programmatically` or `not run`, covering: (1) transparency + click-through + always-on-top + no taskbar entry (re-run of 3.3 on the current build); (2) three moods (`happy` 0.9, `sad` 0.8, `surprised` 1.0) each visibly changing the face and settling back; (3) `tts.rms` lip sync during a real voiced turn, mouth closed ≤250 ms after speech; (4) fallback oscillation with voice disabled; (5) blink + sway; (6) **placement**: on the picked monitor her bottom edge is on the work-area edge with no overlap of the taskbar, `probe()` reports `gap: {right: 0, bottom: 0}`, `inner` is `{360,520}` on both a 100 % and a 150 % monitor, and 10 minutes of idle produce zero movement (probe before/after reports the same `position`); (7) **drag override**: drag her away, wait past the 8 s drag window, change scale and opacity in Settings — she does not move — then Show avatar and she snaps back; (8) **monitor picker**: change the monitor in Settings, she moves within 2 s; unplug the saved monitor and reboot, she lands on the primary, the console shows one warning and the tab shows "(not connected)"; (9) settings changed live for model/scale/opacity, model taking effect on the next overlay open; (10) **Show chat**: untick → the window disappears and the process survives; tick → it returns focused at the same size/position (type without clicking); close with the window's × → the item unticks within 1 s; "Open chat" and "Quit" still behave; the "type without clicking" clause is **8.4**'s — re-run this item once 8.4 lands and state where the keystrokes landed (the 2026-10-27 run had the window foreground, `document.hasFocus()` true and `activeElement` still `BODY`: that clause is the item's one open failure); (11) **≥30 fps** measured by sampling `window.__allice.fps()` every 5 s for 60 s while she speaks, plus VRAM from Task Manager; (12) the GPU that actually drives the display.
- how: `pnpm tauri dev`; use `mimo-v2.6-flash` for the chat turns per GR-003 (run a catalog sync first so the id is present). Drive moods by asking for emotional replies or by posting `reply.mood` frames to a test double; the geometry readings come from `await window.__alliceAnchor.probe()` in the overlay page console (dev-only, installed by 8.2); the FPS sampling is a pasted snippet (`setInterval(() => console.log(window.__allice?.fps()), 5000)`); screenshots per state with the taskbar visible. Record the model pack path (`public/models/allice/`), the engine version (1.4.0) and the monitor layout (names, sizes, scale factors) in the report header.

## Implementation Blueprint

### Parameter ownership (the single most important rule)
| Parameter | Owner | Mode | Why |
|---|---|---|---|
| `ParamEyeLOpen`, `ParamEyeROpen` | **engine blink** | `setParameterValueById` every frame | `CubismEyeBlink.updateParameters` overwrites them — any emotion write is erased |
| `ParamMouthOpenY` | **lip sync** | `set` (absolute) | the only mouth-open driver; the engine's own lip sync is disabled deliberately (R-004 made its id list non-empty) |
| `ParamMouthForm` | **emotion** | `add` (offset) | smile/frown shape is mood, not sound |
| `ParamBrowLY/RY`, `ParamBrowLForm/RForm`, `ParamCheek` | **emotion** | `add` | the readable half of a mood |
| `ParamAngleX/Y/Z`, `ParamBodyAngleX/Z` | **breath + idle + emotion** | `add` only | all three are additive layers; never write absolutes |
| `ParamBreath` | **engine breath** | `add` | engine owns it; do not touch |
| `ParamEyeBallX/Y` | engine focus | `add` | no mouse tracking in a click-through window; leave at 0 |
| **the window rect** | **placement (8)** | `setPosition` + `setSize` | one owner for window geometry; nothing else moves the window except the user's drag |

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

Calibration note for the builder: `ParamBrowLForm/RForm` and `ParamAngleY` signs are the two places the author's rig may read inverted; if node 5.2 shows a "happy" face that looks angry, flip **that single table cell's sign** and record it in the builder report — do not add a second mapping.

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

// src/pages/overlay/monitor-placement.ts   (PURE — zero imports; branch 8.1)
export interface WorkArea { x: number; y: number; width: number; height: number }
export interface MonitorSummary { name: string | null; workArea: WorkArea; scaleFactor: number }
export interface PhysicalSize { width: number; height: number }
export const OVERLAY_PHYSICAL_SIZE: PhysicalSize;                 // { width: 360, height: 520 }
export function logicalSizeFor(physical: PhysicalSize, scaleFactor: number): PhysicalSize;
export function anchorInWorkArea(workArea: WorkArea, size: PhysicalSize): { x: number; y: number };
export function resolveMonitor(
  monitors: readonly MonitorSummary[],
  selected: string | null,
  primary: MonitorSummary | null,
): { monitor: MonitorSummary | null; fellBack: boolean };

// src/shared/avatar.ts   (new; no Tauri import — safe in node-env vitest)
export const OVERLAY_WINDOW_LABEL: "overlay";
export const AVATAR_CONFIG_EVENT: "allice://avatar-config";
export type AvatarConfigReason = "show" | "config";
export const MODEL_LIBRARY: readonly { id: string; label: string; path: string }[];
```

### Anchor pseudocode (branch 8.2 — the only place the window moves)
```ts
// src/pages/overlay/window-anchor.ts
const REASSERT_MS = 2000;          // a scale change later than this is the user's drag: do not undo it
let lastAnchorAt = 0;

export async function anchorOverlay(monitorName: string | null, win = getCurrentWindow()) {
  const monitors = (await availableMonitors()).map(summarise);   // name, workArea(from position+size), scaleFactor
  const primary = summariseNullable(await primaryMonitor());
  const { monitor, fellBack } = resolveMonitor(monitors, monitorName, primary);
  if (monitor === null) return { monitor: null, fellBack };       // nothing attached: leave the window alone
  const { x, y } = anchorInWorkArea(monitor.workArea, OVERLAY_PHYSICAL_SIZE);
  const { width, height } = logicalSizeFor(OVERLAY_PHYSICAL_SIZE, monitor.scaleFactor);
  await win.setPosition(new PhysicalPosition(x, y));              // physical, flush right/bottom of the work area
  await win.setSize(new LogicalSize(width, height));              // 360 × 520 PHYSICAL on every DPI
  lastAnchorAt = Date.now();
  return { monitor, fellBack };
}

// A cross-DPI move makes Windows rescale the window to preserve the LOGICAL size; re-assert while
// the anchor is still settling, and ignore later scale changes (that is a drag across monitors).
export async function watchScaleChanges(monitorName: () => string | null, win = getCurrentWindow()) {
  return win.onScaleChanged(() => {
    if (Date.now() - lastAnchorAt > REASSERT_MS) return;
    void anchorOverlay(monitorName(), win);
  });
}
```

### Per-frame order (matters)
```ts
// src/pages/overlay/main.ts
overlay.onFrame((now) => {
  // 1. engine owns blink + breath; we never write eye-open or ParamBreath.
  // 2. emotion is additive offsets on brows/mouth-form/cheek/angles.
  for (const [id, value] of Object.entries(emotion.update(now))) params.add(id, value);
  // 3. idle sway + gesture accent on top (additive, deterministic per seed, budgeted).
  for (const [id, value] of Object.entries(apportionSway([idle.sample(now), gestures.update(now)]))) params.add(id, value);
  // 4. lipsync is the ONLY absolute writer of ParamMouthOpenY; written in the beforeModelUpdate hook.
  params.set("ParamMouthOpenY", lipSync.update(now));
  // 5. stage alpha IS avatar.opacity — no timer, no ramp, no activity tracking.
  app.stage.alpha = current.opacity;
});
```

### Rust: the tray item to add (branch 8.3)
```rust
pub const MENU_TOGGLE_CHAT: &str = "toggle_chat";
// menu order: open_chat · toggle_chat · listen · toggle_avatar · drag_avatar · settings · quit

let toggle_chat = CheckMenuItem::with_id(app, MENU_TOGGLE_CHAT, "Show chat", true, true, None::<&str>)?;

TrayAction::ToggleChat => report("show chat", windows::toggle_chat(app)),

// windows.rs
pub fn toggle_chat(app: &AppHandle) -> tauri::Result<()> {
    match app.get_webview_window(CHAT_LABEL) {
        Some(window) if window.is_visible()? => {
            window.hide()?;                       // hide, never close: CloseRequested semantics untouched
            let own = window.hwnd().ok().map_or(std::ptr::null_mut(), |hwnd| hwnd.0);
            let target = caret_target();          // the tray menu took the caret; give it back
            if target != own { restore_caret(target, own); }
            Ok(())
        }
        Some(_) => show_chat(app),                // show + unminimize + set_focus ⇒ saved size/position
        None => Err(tauri::Error::WindowNotFound),
    }
}
```

### Rust: the anchor signal (branch 8.2)
```rust
// src-tauri/src/windows.rs — mirrors AVATAR_CONFIG_EVENT in src/shared/avatar.ts
pub const AVATAR_CONFIG_EVENT: &str = "allice://avatar-config";

// inside reveal_overlay's main-thread task, after show() + restore_caret() + strip_overlay_frame():
//   the overlay answers by re-reading `avatar_config` and re-applying anchor + scale + opacity.
let _ = window.emit(AVATAR_CONFIG_EVENT, "show");
```

### Loading the model (the one engine seam)
```ts
const MODEL_URL = MODEL_LIBRARY[0]?.path ?? "/models/allice/allice.model3.json";
export function modelUrlFor(modelFile: string | null): string {
  return MODEL_LIBRARY.find((entry) => entry.path === modelFile)?.path ?? MODEL_URL;
}
try {
  const model = await Live2DModel.from(request.modelUrl ?? MODEL_URL, { ticker: request.ticker });
  model.anchor.set(ANCHOR_X, ANCHOR_Y);          // placement.ts — model-on-stage, not the window
  model.setEyeBlinkEnabled(true);
  model.setBreathEnabled(true);
  // CRITICAL: this pack's LipSync group lists ParamMouthOpenY (R-004), so the engine driver WOULD
  // write it every frame. One owner per channel: `params.set` from the voice pipeline drives it.
  internal.setLipSyncEnabled(false);
  internal.on("beforeModelUpdate", () => params.applyFrame());
} catch (error) {
  showFallback(`The model could not be loaded (${messageOf(error)}). Expected ${request.modelUrl ?? MODEL_URL}.`);
}
```

## Validation Loop
L1 Syntax & style:
- `pnpm biome check .`
- `pnpm exec tsc --noEmit`
- `cd src-tauri; cargo clippy --all-targets -- -D warnings`

L2 Tests:
- `pnpm vitest run` — **281 tests / 18 files today**, must be ≥281 + the new placement/UI assertions, all green.
- `cd src-tauri; cargo test` — **57 tests today**, plus `avatar_config_event_name_is_the_documented_one`, the renamed `overlay_size_is_the_initial_creation_size`, the rewritten avatar projection tests (including legacy-roam) and the two new tray assertions.
- Note: vitest runs in `node` and **cannot create a WebGL context**. Rendering and the window API are therefore not unit-tested; `monitor-placement.ts` is pure and `window-anchor.ts` is proven by L3.

L3 End-to-end (scripted, manual, on the reference machine):
1. `pnpm tauri dev` → tray → **Show avatar**; transparency/click-through/always-on-top/no taskbar entry (3.3 protocol), then **placement**: bottom-right of the picked monitor, bottom edge on the taskbar's top edge, and in the overlay devtools `await window.__alliceAnchor.probe()` returns `gap: {right: 0, bottom: 0}` with `inner: {width: 360, height: 520}`.
2. **DPI**: repeat `await window.__alliceAnchor.probe()` after moving her (Settings → Monitor) to a monitor with a different scale factor; `inner` stays `{width:360,height:520}` and `logical` matches `logicalSizeFor({width:360,height:520}, probe.monitor.scaleFactor)`.
3. **Drag override**: Drag avatar → drop her mid-screen → wait 10 s → change scale and opacity in Settings (she must not move) → Show avatar (she must return to the anchor).
4. **Fallback**: set `avatar.monitor` to a disconnected name in `%APPDATA%\Allice\settings.json`, reopen the overlay — primary anchor, one console warning, and the Avatar tab shows "(not connected)".
5. Three scripted moods (happy 0.9 / sad 0.8 / surprised 1.0) via real `mimo-v2.6-flash` turns (GR-003; catalog sync first) — each visibly changes the face, holds ~4 s, relaxes.
6. One voiced turn: mouth tracks the audio; ≤250 ms to close; `tts.end` closes at once; then disable voice and repeat for the `reply.delta` fallback.
7. **Show chat**: untick/tick from the tray, then close the chat window with its own × and watch the item untick within 1 s; "Open chat" still front-focuses; "Quit" exits.
8. FPS: `setInterval(() => console.log(window.__allice?.fps()), 5000)` for 60 s while she speaks; record the minimum, the GPU driving the display, and VRAM. **Pass at ≥30 fps.**

## Anti-Patterns
- ❌ **No roam engine.** Do not create `src/pages/overlay/roam.ts` or `roam-math.ts`, do not add an interval, a hop rule, a random monitor picker or an idle-fade timer. The pack has no walk motion and the product has no roaming.
- ❌ **No position persistence.** Do not add `avatar.position` / `avatar.x` / `avatar.y`, do not save the window rect on hide/close, and do not "restore" a drag on the next frame. Boot, Show avatar and a monitor change are the only anchors.
- ❌ **Never anchor to the full-monitor rect** (`position` + `size`). That puts her bottom edge under the taskbar. Use `workArea` only.
- ❌ **Never let the avatar cover the taskbar.** If a probe shows overlap, the work area was mis-read (or position/size were mixed up between physical and logical) — fix the maths, not the taskbar detection.
- ❌ **Do not re-anchor on every scale change** — that undoes a legitimate drag. The re-assert is gated to ~2 s after our own anchor.
- ❌ **Do not keep a settings switch that does nothing.** `avatar.roam` / `avatar.roamIntervalSec` are deleted, not hidden; every remaining control (model, monitor, scale, opacity) is consumed by the overlay.
- ❌ **Do not make the settings window emit window geometry** or add `allow-set-position` to `capabilities/default.json` — only the overlay moves itself.
- ❌ **Do not call `model.speak()`, `startLipSync()` or `setLipSyncValue()`** — the engine driver is switched off on purpose (one owner for `ParamMouthOpenY`).
- ❌ **Do not** write `ParamEyeLOpen`/`ParamEyeROpen` from emotion or idle — the blink controller sets them every frame and will erase the write.
- ❌ **Do not** write parameters from the ticker callback directly; only inside the `beforeModelUpdate` hook.
- ❌ **Do not** use absolute writes for `ParamAngle*`/`ParamBodyAngle*`/`ParamBreath` — breath is additive and you will fight it.
- ❌ **Do not** put `overlay.html` under `src/pages/overlay/` — Vite would emit `dist/src/pages/overlay/index.html` while `WebviewUrl::App("overlay.html")` expects the root entry.
- ❌ **Do not** add `three`, `@pixiv/three-vrm`, any VRMA file, or a `convertFileSrc` asset path — those are the removed engine (R-003).
- ❌ **Do not** widen `api.ts` for events nothing consumes (`transcript.*`, `voice.state`, `backend.latency` stay out).
- ❌ **Do not** let vitest import `pixi.js` or `@tauri-apps/api` — `monitor-placement.ts` takes plain numbers, `window-anchor.ts` takes the window.
- ❌ **Do not** build the emotion engine on the 8 bundled expressions — they write only `Param26…Param37` and their visual meaning is unverified.
- ❌ **Do not** add `@pixi/sound`, an `<audio>` element, or any audio playback in the overlay — the audio lives in Python and the overlay only consumes rms numbers.
- ❌ **Do not** hardcode a monitor index or a single DPI assumption; always go through `monitor-placement.ts`.
- ❌ **Do not** change the chat window's close semantics, hide it via `close()`, or make "Show chat" a destructive action — hiding must never end the process.
- ❌ **Do not** invent or ship a licence file the pack's owner did not supply, and **do not** add a "load any Live2D model" feature (that is Live2D's *Expandable Applications* category — see `public/models/README.md`).
- ❌ Don't skip validation because "it should work".

## Assumptions
- **Verified, not assumed:** `Monitor.workArea` is populated on Windows by the locked stack (tauri 2.12.5 → tauri-runtime-wry 2.12.3 → `rcWork`; @tauri-apps/api 2.12.4 maps it) and the settings window can already list monitors (`core:window:default` contains `allow-available-monitors`, `allow-primary-monitor`, `allow-current-monitor`).
- **Verified, not assumed:** `data-tauri-drag-region="deep"` is required for a canvas-covered window, `start_dragging` needs `core:window:allow-start-dragging`, and double-click cannot maximize because the overlay is not resizable.
- The user runs a single taskbar edge (bottom by default); a top/side taskbar is handled by the work-area offset, which the pure tests cover but the live protocol only checks on the bottom.
- The bundled pack stays the only entry in `MODEL_LIBRARY`; a second pack would be a licence decision before it is a code change.
- The WebView2 page can call the window API while the window is hidden (it is; the store-free `avatar_config` read already runs at boot) and Tauri delivers `allice://avatar-config` to a hidden overlay; if a future Tauri release throttles that, the "show" event still arrives after the window becomes visible.
- 2 × 4096² textures fit comfortably in 12 GB VRAM (≈134 MB decoded); if the display path lands on the Vega 11 the fps gate may need the named fallback engine.
- The chat window is never destroyed (close hides it), so `toggle_chat` never has to recreate it.

## Risks
- **DPI re-assert timing** — Windows delivers `WM_DPICHANGED` asynchronously after our `setPosition`, so the first frame on a new monitor may still be at the old physical size for a moment. Mitigation: the 2 s window around `onScaleChanged` re-applies, and the probe in L3 (2) is the binding check. If a machine proves flaky, the escape hatch is passing `PhysicalSize` instead of `LogicalSize` *and* keeping the same re-assert (one-line change in `applyAnchor`).
- **Taskbar auto-hide / app bars / multiple bars** — `rcWork` reflects the current reserved area, so an auto-hidden taskbar reports a larger work area and she would sit at the screen edge. Mitigation: documented in the gotchas; the live protocol (6) is measured with a visible taskbar; if the user runs auto-hide, "just above the taskbar" means "at the screen edge", which is what the OS reports.
- **A drag is forgotten on Show avatar** — by design (requirement 5). If the user finds it surprising, the only change is *when* we re-anchor, not a new settings field.
- **`Monitor.name` instability across reboots** — GDI device names can shift when cables are moved; the fallback keeps her on the primary and the tab says so. No crash, no silent wrong monitor.
- **Transparency fails on this WebView2 build** — mitigation: node 3.3 was the one-hour gate and is re-run in 10.2; fallback options are out of this sub-plan's scope.
- **Engine is a single-maintainer fork** — mitigation: version pinned exactly at 1.4.0, MIT, official framework documented as the last resort.
- **FPS/VRAM on the Vega 11** — mitigation: measure at 10.2, `single-auto` LOD engine as the escape hatch, 360 × 520 physical footprint rather than full-screen.
- **Blink/emotion fighting** — mitigation: the ownership table plus the anti-pattern; a regression shows as flickering eyes.
- **Terms drift** — the pack's use is **non-commercial only** (non-commercial redistribution allowed); the terms live beside the bytes in `public/models/allice/SOURCE.md` and `public/models/README.md`, so a distribution decision must read them first: a commercial release or store listing would need the owner's separate permission, a non-commercial share does not.
- **Tray poll cost** — one `is_visible()` every 500 ms on a worker thread; negligible, and the same shape as the Listening poll.

## Implementation Notes
- **Execution order for the remaining work is 9.1 → 8.1 → 8.2 → 8.3 → 9.2 → 10.** Branch 8 consumes `avatar.opacity` (9.1) and the tab (9.2) consumes `AVATAR_CONFIG_EVENT` (8.2). The tree keeps the 8-before-9 numbering above because branch 8 holds the placement story; do not read it as a dependency.
- Keep the overlay dependency surface at exactly `pixi.js` + `@jannchie/pixi-live2d-display` + `@tauri-apps/api`. She runs 24/7; every added import is permanent cost.
- `Placement` is an overloaded word in this sub-plan: `placement.ts` = where the model sits **on the stage** (branch 4.2); `monitor-placement.ts` = where the **window** sits on a monitor (branch 8.1). Keep both names; do not merge them.
- The tray keeps **both** "Open chat" and "Show chat": the former is the bring-to-front action (also the tray icon's left click) and the latter owns visibility with a truthful tick. That is deliberate — the instruction was to keep `MENU_OPEN_CHAT` working. If the duplication ever bothers the user, the fix is to route the left click through `show_chat` and drop the plain item, which is a one-node change.
- `avatar.enabled` remains in the document but is not exposed in the tab and is not read by the overlay — pre-existing, out of scope for R-005. Do not add a fifth control for it.
- Add a one-line "Powered by Live2D" credit in the Settings footer even though the individual-use exemption does not require it.
- 30 fps is measured, not asserted: `window.__allice.fps()` is the instrument; the sampling snippet is in 10.2. If `autoDensity` is on and the monitor scale changes, `app.ts` re-reads `devicePixelRatio` rather than caching it.
- The overlay never reads `settings.json`: it reads the `avatar_config` projection once at boot and again whenever `allice://avatar-config` arrives. One reader ⇒ one source of truth for scale, opacity, monitor and model.
- `strip_overlay_frame` must keep running after every style rewrite. A DPI change is a style rewrite: if a 1 px border ever appears after a move, that is the cause.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:15] Sub-plan created — by: planner — basis: options-report.md §2c + Context7 (three-vrm examples incl. VRMExpressionManager mouth-multiplier behavior; tauri#14019 mitigation) · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:15] Ruling: lip sync input is the voice loop's `tts.rms` SSE events (amplitude-driven visemes), not in-webpage audio analysis — keeps overlay decoupled from audio hardware — by: planner — supersedes: none · approved-by: n/a
- R-003 [2026-10-26 14:02] **Engine pivot: VRM/three.js → Live2D Cubism, with the user's own model bundled in-repo.** (1) *Engine*: the avatar is rendered with `pixi.js` v8 + `@jannchie/pixi-live2d-display` 1.4.0 (MIT, zero runtime deps, `cubism4` entry for a Cubism 3 `.moc3`) over the official proprietary `live2dcubismcore.min.js` vendored in `public/live2d/`; `three`, `@pixiv/three-vrm`, `@pixiv/three-vrm-animation`, VRMA clips, the expression-blendshape rig and every `convertFileSrc`/asset-protocol path are **removed from scope**. `untitled-pixi-live2d-engine` 1.4.0 is the named fallback (texture LOD `single-auto` + auto high-precision masks) if the 2 × 4096² atlases or mask count cause artifacts, at the cost of a hard `@pixi/sound` dependency. Verified: `getLipSyncParameters()` returns `groups.find(g => g.Name === "LipSync")?.Ids` and our model's `Ids` is `[]` (truthy), so `lipSyncIds === []` and the engine's own `speak()`/`setLipSyncValue()` are no-ops — `ParamMouthOpenY` is driven by us on `beforeModelUpdate`; `CubismEyeBlink` uses `setParameterValueById` (so emotion must never write eye-open); `CubismBreath` uses `addParameterValueById` (so all offsets are additive); the 8 bundled expressions write only `Param26…Param37` and are therefore not a mood mechanism; the manifest has no `Motions` key so there are no authored motions. (2) *Bundled model*: the user's commissioned "March 7th" pack is committed under `public/models/march-7th/` with spaces removed from filenames and the manifest references rewritten; the pack's terms (`marth7.txt`, copied byte-identical to `LICENSE-model.txt`) say copyright stays with the author, profit streaming is prohibited, and secondary distribution (二次配布) is prohibited — the repository must stay **private** and may never publish the pack, and no "load any model" feature may be added (that would also push the app toward Live2D's "Expandable Applications" category, which is the one case an individual is **not** exempt from on the release licence). Cubism core licence obligations are documented rather than gated: development is free, the Release License is exempt for individuals (this is a personal, non-distributed app), and a "Powered by Live2D" credit is added anyway. (3) *`avatar.opacity` added*: Success Criteria require an opacity control and the field does not exist anywhere in the repo, so `AvatarSettings` gains `opacity: number` with default 1 and a 0…1 clamp — the "new field is unavoidable" case node 7.1 of the previous revision anticipated; `settingsDocument` needs no change because it spreads the section. (4) *`api.ts` allow-list widening accepted as a prerequisite*: `tts.rms` and `tts.end` are added to `ChatEventPayloads`, `CHAT_EVENT_NAMES` and `decodePayload` in its own node (1.1) with new tests; `transcript.*`, `voice.state` and `backend.latency` stay out because nothing in this sub-plan consumes them. Everything else in this file was rewritten to match (Why, Success Criteria, What, the rendering-decision table, Context & References, the model manifest facts, the whole Task Tree, Validation Loop, Anti-Patterns, Assumptions, Risks, Blueprint); R-001 and R-002 are preserved byte-identical and are read through this ruling. — by: planner — basis: user decisions 2026-10-26 (Live2D chosen over layered sprites and VRM; model bundled in a private repo) + direct reads of `march 7th.model3.json`, `March 7th.cdi3.json`, the 8 `exp3` files and `marth7.txt`, plus the 1.4.0 npm tarball (`dist/cubism4.es.js` lines 6466-6469, 10609, 10861) and the live npm registry + live2d.com licence/guideline pages · supersedes: R-001 and R-002 as they describe the engine, model source and lip-sync mechanism (their text stands unchanged as history) · approved-by: user
- R-004 [2026-10-26 23:35] **Model pack swap: "March 7th" → the user's own "allice_model" pack, on the user's instruction.** (1) *Swap*: the bundled March 7th pack (`public/models/march-7th/`) is replaced by the user's "allice_model" pack, vendored to `public/models/allice/` (normalized names: `allice.model3.json`, `allice.moc3`, `allice.physics3.json`, `allice.cdi3.json`, `textures/texture_0{0,1}.png`, `exp/1…8.exp3.json`, `SOURCE.md`); every live reference purged (`MODEL_URL`, `MODEL_HINT` and the header comments in `model.ts`, the `idle.ts` physics-chain comment, the `biome.json` exclusions, `public/models/README.md`); nodes 2.1/2.2 re-executed and verified — tester verdict 9/9 PASS, zero fixes. (2) *Provenance*: the new pack's binaries (moc3/textures/physics/cdi3) are byte-identical to the March 7th pack's recorded hashes — the same rig re-packaged, not a re-skin; the exp files match the same scheme. (3) *Terms* (user assertion, dated 2026-10-26): the pack is user-owned/commissioned; use is **non-commercial only**; redistribution is allowed for non-commercial use; no licence file accompanied the pack — recorded as absent in `SOURCE.md`, not faked. (4) *Motions*: the source manifest references two authored motions (`Idle` zhaiyan, `TapBody` zhaoxiang); per user decision the vendored manifest has **no `Motions` key** and `motions/` is not bundled — the verified code-driven idle/blink/sway (node 7.1) remains the sole motion source, as R-003 already decided. (5) *Lip sync*: the new manifest's `LipSync` group is **populated** (`ParamMouthOpenY`) unlike the old empty one; engine lip sync stays **off** and `lipSyncEnabled = false` is now load-bearing (one owner per channel — the engine driver would fight `params.set` frame by frame) with `ParamMouthOpenY` still driven by our facade, so the behaviour is unchanged. (6) *Manifest surgery*: five path fields rewritten + the Motions block stripped (1,296 B → 988 B) by string replacement; `Version`, both `Groups`, `HitAreas` and the Chinese expression names preserved verbatim. **Supersession scope**: only R-003's March-7th terms clause — including "this repository must never be made public" — and R-003's March-7th pack references are superseded for this pack; the engine decision (`pixi.js` v8 + `@jannchie/pixi-live2d-display` 1.4.0 over the vendored proprietary Cubism core), the no-authored-motions design, the facade/blink/breath ownership rules and everything else in R-003 stand. — by: allice — basis: user instruction 2026-10-26 + builder swap entry 23:08 + tester verification 23:30 (gates green; purge proven by repo-wide grep; binaries re-hashed against the owner's source pack `D:\Users\Luis\Downloads\allice models\allice_model\`; live overlay protocol on the new pack) · supersedes: R-003's March-7th terms/private-repo clause and its March-7th pack references only · approved-by: user
- R-005 [2026-10-27 10:20] **Scope change: roaming removed, placement added, idle fade removed, the avatar section reshaped, and the tray gains a truthful "Show chat".** The user decided each point explicitly on 2026-10-27. (1) *Roaming removed from the product*: the bundled pack has no roam/walk motion, so periodic repositioning read as a sliding statuette, and no replacement animation is coming. `src/pages/overlay/roam.ts` and `roam-math.ts` **must never exist**; hops, intervals and "at least one monitor hop per five moves" are gone. (2) *Idle fade removed*: stage alpha is `avatar.opacity` at all times — no 10-minute timer, no 1.5 s ramp, no `noteActivity` plumbing; `avatar.opacity` therefore becomes a value the overlay **consumes**, so 9.1 precedes 8.2 (execution order 9.1 → 8.1 → 8.2 → 8.3 → 9.2 → 10). (3) *Settings fields deleted*: `avatar.roam` and `avatar.roamIntervalSec` disappear from `AvatarSettings`, from the defaults, from `normaliseSettings`, from the Rust `AvatarConfig`/`avatar_config` projection, from `avatar-config.ts` and from their tests; a legacy document that still carries them must parse cleanly with the keys dropped (never re-written). A settings switch must not exist unless something reads it. (4) *Placement = bottom-right of one monitor, bottom edge on the WORK-AREA edge* (just above the taskbar, never overlapping), constant 360 × 520 **physical** footprint across DPIs, via `Monitor.workArea` + `setPosition(PhysicalPosition)` + `setSize(LogicalSize)` and a re-assert inside a ~2 s window after our own anchor. Verified rather than asserted: `Monitor.workArea` at `node_modules/@tauri-apps/api/window.d.ts:62-70` (2.12.4) and the wire mapping at `window.js:2384-2397`; `rcWork` at `tauri-runtime-wry-2.12.3/src/monitor/windows.rs:9-23`; `tauri-2.12.5/src/window/mod.rs:55-72` serialises it as `workArea` — so the JS API is the primary source and **no Rust work-area command is added**. (5) *Position is not persisted*: no `avatar.position`/`avatar.x`/`avatar.y`; boot, tray "Show avatar" and a monitor-picker change re-anchor; a drag is a session-only override. (6) *Monitor picker*: new field `avatar.monitor: string | null` (default `null` = primary), keyed on `Monitor.name` — the Windows GDI device name (`MONITORINFOEXW.szDevice`, e.g. `\\.\DISPLAY1`), verified at `tao-0.37.2/src/platform_impl/windows/monitor.rs:181-186`; a monitor whose `name` is `null` is unaddressable and is not offered; an absent/unplugged saved monitor falls back to the primary with a console warning and a "(not connected)" note in the tab. Index is rejected (shifts on plug/unplug) and `deviceName` is not exposed in JS. (7) *Tray "Show chat"*: new `MENU_TOGGLE_CHAT` check item + `TrayAction::ToggleChat` → `windows::toggle_chat` (hide/show+focus), a 500 ms `is_visible()` poll driving the tick, `MENU_OPEN_CHAT`/`OpenChat` and the left-click path preserved, `Quit` still `app.exit(0)`, and the chat window's `CloseRequested` hide semantics untouched. (8) *Node map*: old **8.1** (monitor and DPI maths, roam anchor + `pickNextMonitor`) is replaced by new **8.1** (`monitor-placement.ts`: `logicalSizeFor`, `anchorInWorkArea`, `resolveMonitor` — no picker); old **8.2** (roam state machine + idle fade) is **deleted** and its remaining work splits into new **8.2** (`window-anchor.ts` + boot/live-apply wiring + the `data-tauri-drag-region="deep"` drag affordance + `allow-start-dragging` + the `allice://avatar-config` signal) and new **8.3** (the tray Show-chat item, placed in branch 8 because adding a pending child under the `[x]` branch 3 would contradict its completed accept); **9.1** grows from "add opacity" to the whole section reshape (opacity + monitor + modelFile in, roam out, TS document + Rust projection + overlay normaliser); **9.2**'s controls become model/monitor/scale/opacity and its `MODEL_LIBRARY` path is corrected from the stale `march-7th` to `/models/allice/allice.model3.json` (R-004); 10.1/10.2 drop the roam/interval/fade assertions and gain the placement, DPI, drag-override, monitor-fallback and Show-chat checks. (9) *Housekeeping*: every live `march-7th` path outside the rulings is repointed to `public/models/allice/` (Success Criteria, `## What`, the model section, Desired Structure, the loading blueprint, 2.1/2.2 and 4.2's `MODEL_URL` — documentation only, no `[x]` node's acceptance or state is changed); `windows.rs`'s `OVERLAY_SIZE` doc comment and the `overlay_size_matches_the_roam_ratios` test are repointed/renamed by 8.2 because they cite a file that must never exist; `src-tauri/src/settings.rs`'s `roaming_root`/`fn roaming()` are about `%APPDATA%\Roaming` and must **not** be renamed. The plan is retitled "Avatar — Live2D Overlay, Emotions, Lip Sync & Placement"; the registry row is retitled by the orchestrator under a new global ruling. — by: planner — basis: the seven user decisions of 2026-10-27 + the vendored evidence in "Placement evidence" (window.d.ts 2.12.4, tauri 2.12.5, tauri-runtime-wry 2.12.3, tao 0.37.2, desktop-schema.json) + a repo-wide sweep for `roam`/`march-7th` · supersedes: branch 8 and nodes 9.1/9.2 as written under R-003/R-004; the R-003 phrase "roams the avatar across multiple monitors" is also superseded · approved-by: user (2026-10-27, decision by decision)

- R-006 [2026-10-27 10:35] **Anchor correction: position the *painted* rect, not the window rect, using the measured non-client frame.** (1) *What forced it*: this overlay keeps a non-client frame after `strip_overlay_frame` — measured live, `GetWindowRect` is **376 × 528** while the client is **360 × 520**, and `DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS)` agrees with the window rect, so the 8 px per side and 8 px at the bottom are a real unpainted NC frame, not a DWM shadow. The plan's formula anchors the *outer* rect, which leaves her painted area **8 px inside the work area's right edge and 8 px above its bottom edge**; compensating by pushing the outer rect down instead puts the **window 8 px onto the taskbar** — no outer-rect placement makes her flush, which is why the letter changed rather than the promise. (2) *Where the correction lives*: `src/pages/overlay/window-anchor.ts::anchorOverlay` only — `setSize` first, then `innerPosition() − outerPosition()` (the frame is only knowable after the size write on a cross-DPI move), then `setPosition(anchor − frame)`. `src/pages/overlay/monitor-placement.ts` is **unchanged**: `anchorInWorkArea` still answers for a 360 × 520 rect, its twelve assertions 8.1(a)–(l) are byte-identical and still true, and the module still has zero imports. (3) *What `probe().gap` now means*: `gap.right`/`gap.bottom` are computed from `innerPosition() + innerSize()` — the painted rect — so `{right:0,bottom:0}` means "the avatar's own edge is flush with the work-area corner", which is the criterion the node and 10.2(6) exist to check; `position`/`outer` remain the true window rect, so the raw outer gap is recoverable by hand (−16 right / −8 bottom at the reference anchor). (4) *Evidence*: the live probe on the reference machine at a 1920 × 1050 work area reads `position 1552,530 · outer 376×528 · inner 360×520 · gap {right:0,bottom:0}`; her client bottom is 1050 = the taskbar's top edge; the taskbar strip under her (188 × 30 px at x = 1552) is **pixel-identical with her shown, hidden and shown again — 0 of 5,640 pixels differ**. — by: planner — basis: the 8.2 builder entry (2026-10-27 09:25, decisions (1)–(2)) and the 10.2 tester report items (1) and (6) in `.aiw/worklogs/allice-avatar-overlay.md`, all measured on the live `pnpm tauri dev` window · supersedes: the literal outer-rect formula in the Placement contract §1, the "from the window's outer rect" parenthetical in 8.2's `accept:` (2), and the plain `gap` definition in 8.2's `how:` — those three readings only; the placement promise itself (painted bottom edge on the work-area edge, no taskbar overlap, constant 360 × 520 physical footprint) is unchanged and no `[x]` marker moves · approved-by: user (they chose to record the deviation and its measurement rather than re-derive the contract)

- R-007 [2026-10-27 10:35] **Scope addition: node 8.4 — the chat composer takes focus when the window is shown, inside this sub-plan.** (1) *Why*: 8.3's `accept:` promises a tick that returns the window "focused (type immediately without clicking)" and 10.2(10) tests exactly that. Measured on the reference build: after ticking "Show chat" the window is genuinely foreground (`GetForegroundWindow` = the chat hwnd, `GetGUIThreadInfo.hwndFocus` inside the page, `document.hasFocus()` true), yet `document.activeElement` is `BODY`, `composer.value` is `""` and three `KEYEVENTF_UNICODE` keystrokes reach nothing. Window focus is not element focus: `src/pages/chat/chat.ts` calls `composer.focus()` only at :251, inside `submit()`, so nothing in the page ever asks for the composer when the window appears. (2) *Not a branch-8 regression*: the pre-existing "Open chat" path uses the same `windows.rs::show_chat` → `bring_to_front` (`:169-174`, `:280-284`) and fails identically; reproducing it needs no tray item at all. (3) *Decision*: fix it **here**, as node 8.4, because the tray item is what promises it — the user chose not to defer it to SP-2 (chat) or SP-8 (integration), so the fix is a composer-focus behaviour in the chat page (`focusComposer` / `attachComposerFocus`, called from `startChat`) with **no Rust change**. (4) *Adding a node inside an already-`[x]` branch is intentional*: branch 8's marker stays `[x]` (8.1/8.2/8.3 are done), 8.4 is its one open leaf exactly as 5.3/5.4 sit under voice's `[x]` branch 5, and nothing is renumbered — 9.x/10.x keep their ids. (5) *Side effects accepted*: the same behaviour repairs the boot and "Open chat" paths, and is a no-op when the composer already holds focus (no caret jump, no second `focus` event). — by: planner — basis: the 10.2 tester entry (2026-10-27 10:20, Issue 1) and the 8.3 builder entry (09:25, Issue 3) in `.aiw/worklogs/allice-avatar-overlay.md`, plus `src/pages/chat/chat.ts` read in this pass (`COMPOSER_ID :45`, `buildComposer :216-273`, `composer.focus() :251`, `keydown :264-270`, `mountChat :462`, `startChat :442`) · supersedes: none (no branch promised the composer; 8.3's parenthetical was untested and untestable until now) · approved-by: user (decision of 2026-10-27: fix in this branch rather than defer)
- R-008 [2026-10-27 11:16] **Two success criteria corrected to what the machine can prove, and the stale "private repository" wording removed from the plan's live prose.** (1) *Criterion 4 (placement) loses the live 150 % half.* There is no display with a scale factor other than 1 on the reference machine and there will not be one (both `availableMonitors()` entries report `scaleFactor 1`; 10.2(6) recorded the half as `not run` and 8.2's Issues 1 recorded the same limit), so asserting her footprint "on 100 % and 150 % monitors" asked for evidence the machine cannot produce and the criterion could never close. The clause is **withdrawn, not reinterpreted**: the rewritten criterion asserts the constant 360 × 520 **physical** footprint on every attached monitor plus the work-area anchor, and the physical↔logical conversion is accepted on the evidence that already exists — the pure unit assertion 8.1(b) (`logicalSizeFor({360,520}, 1.5)` → `240 × 346.666…`) and `probe().logical`, which is derived from the live window and equalled `logicalSizeFor(OVERLAY_PHYSICAL_SIZE, 1)` on both monitors. R-005's footprint contract itself (360 × 520 physical, one re-assert after a cross-DPI move) is unchanged; only the *live* verification clause for a non-unit factor is withdrawn. (2) *Criterion 7 (the pack) is corrected to R-004's terms.* The criterion said `public/models/README.md` "states the repository must stay private" — wording from R-003's March-7th pack, whose terms R-004 replaced. Read on disk before writing: `public/models/allice/SOURCE.md:33-39` records "Use is **non-commercial only**" and "**Redistribution is allowed for non-commercial use**", and `public/models/README.md:32-34` states the same two terms and points at `SOURCE.md`; no licence file is shipped and the absence is recorded rather than faked. The criterion now says exactly that. (3) *Sweep of the same stale claim outside the rulings* (R-001…R-007 are byte-identical): branch 2's `accept:` ("the private-repo constraint is written down" → the terms are recorded beside the bytes), node 2.2's title and `accept:` (private-repo caveat → the pack's terms), node 2.2's `how:` ("point … at the private-repo sentence", "DO NOT publish, release or showcase the pack" → record the absent licence and do not invent one), the anti-pattern at the end of the file ("do not make the repository public, publish a release containing the pack" → do not invent or ship a licence file; the closed-model-library rule stays for Live2D's Expandable-Applications reason), and the Risks line ("if the repo is ever opened, the model must be removed first" → the terms live beside the bytes and a *commercial* release would need the owner's separate permission, which non-commercial redistribution does not). (4) *Both criteria are ticked on evidence already in `.aiw/worklogs/allice-avatar-overlay.md`*, not on new measurement: criterion 4 — `probe()` `gap {right:0,bottom:0}`, `inner {360,520}` on `\\.\DISPLAY1` and `\\.\DISPLAY2`, 0/5,640 taskbar pixels differing with her shown/hidden/shown, 10 min 16 s idle with 42 samples and one distinct rect, the drag-override and Show-avatar re-anchor cycles, and the monitor-picker move with the not-attached fallback (10.2 items 6–8, 2026-10-27 10:20); criterion 7 — the files on disk cited above. (5) *Nothing else in this sub-plan changed*: no node marker, no node id, no `how:` beyond the four stale phrases named in (3), no Validation Loop line, no CONFIDENCE re-stamp (still 8/10 — the residual is unchanged: the DPI re-assert timing remains a design until a non-unit display exists). (6) *Residual deliberately left, and named here so it cannot look overlooked*: 10.2(6)'s `accept:` still says `inner` is `{360,520}` "on both a 100 % and a 150 % monitor". That is a **node** criterion, not a success criterion, and this change's edit list covers the success criteria plus the stale pack wording — so it was not rewritten. The tester has already recorded that half as `not run` (10.2 entry, 2026-10-27 10:20, Issue (3)); with criterion 4 corrected, the binding statement is now "every attached monitor" and the accepted evidence for the conversion is 8.1(b) + `probe().logical`. — by: planner — basis: user decision 2026-10-27 (no 150 % display available, so that clause is withdrawn; R-004's terms supersede the "must stay private" wording) + re-read of `public/models/README.md` and `public/models/allice/SOURCE.md` in this pass + the 10.2 tester entry of 2026-10-27 10:20 in `.aiw/worklogs/allice-avatar-overlay.md` · supersedes: the live-150 % half of criterion 4 as written in R-005 item 4, and R-003's "repository must stay private" sentence (already superseded by R-004) — every other R-003/R-004/R-005/R-006/R-007 term stands · approved-by: user

CONFIDENCE: 8/10 — the placement contract is built on evidence read in this repo (work area = `rcWork` end-to-end through the three locked layers, the monitor-name source, the `"deep"` drag-region rule and the `is_resizable` guard against double-click maximize), every remaining node names real files/symbols/ids, and the settings reshape has an explicit legacy-document assertion. The residual 2 points are that the DPI re-assert timing is a design until 10.2 measures it on the reference machine, and that the "just above the taskbar" claim is only proven by the live probe on the user's actual taskbar configuration (auto-hide or a non-bottom bar changes what `rcWork` reports).
