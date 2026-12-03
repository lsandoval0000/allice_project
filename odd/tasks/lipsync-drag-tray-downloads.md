# Feature: Fix lipsync stall, avatar drag artifact, tray menu bugs, model download state

Branch: TBD — create `fixes/lipsync-drag-tray-downloads` from `main` (`6f1d956`) before the first source write.
Delivery strategy: ask-on-risk (default).
Test runner: `pnpm test` (frontend), `cargo test` (Rust shell, `src-tauri`), `uv run pytest` (Python core, `core/`).
Gate constraint: Kaspersky AV exclusions must be confirmed by the user before any build/test run (unsigned PyInstaller outputs get deleted).

## Specs

Verbatim symptoms reported by the user (2026-12-03):

- S1 (lipsync): "the lipsync stops at some point" — during speech the avatar's mouth animation stalls at some point instead of staying synced until the audio ends.
- S2 (avatar drag): "when you move the avatar, it get bugged and the frame that appears when you are dragging the avatar stays when you finish moving the avatar" — the drag frame/outline artifact that appears while dragging the avatar must be removed when dragging ends.
- S3 (tray menu): "some options from the submenu from the task bar icon does not work or are duplicated, also when you choose the hide/show options, it gets bugged" — every tray (taskbar icon) submenu option must work exactly once (no dead entries, no duplicates), and hide/show must toggle the window correctly without getting stuck.
- S4 (downloads): "Downloads the whisper and Kokoro weights, with per-family state its not working right, also the options on the settings, when the app is already installed, and a redownload is required, is not working" — Whisper and Kokoro weight downloads must track per-family state correctly, and the settings redownload flow must work on an installed app.

Assumption: all four are defect fixes against behavior the README already documents; no redesign requested. The IPC contracts (EVENT_NAMES, ALICE_PORT, window labels, settings key paths) are string contracts that must change on both sides in one commit if touched.

## Tasks

- T1 — Diagnose and fix lipsync stall (S1). Route: delegated exploration (avatar frontend), then inline fix. Status: fixed — RED→GREEN evidence in Log; committed.
- T2 — Diagnose and fix avatar drag frame artifact (S2). Route: delegated exploration (avatar frontend, same explorer as T1), then inline fix. Status: fixed — RED→GREEN evidence in Log; committed.
- T3 — Diagnose and fix tray submenu options: dead/duplicated entries + hide/show desync (S3). Route: delegated exploration (Rust shell), then inline fix. Status: fixed — RED→GREEN evidence in Log; committed.
- T4 — Diagnose and fix per-family Whisper/Kokoro download state + settings redownload on installed app (S4). Route: delegated exploration (core + settings UI), then inline fix. Status: fixed — RED→GREEN evidence in Log; committed.

## Log

- L1 (2026-12-03, user request verbatim): "- the lipsync stops at some point\n- when you move the avatar, it get bugged and the frame that appears when you are dragging the avatar stays when you finish moving the avatar\n- some options from the submenu from the task bar icon does not work or are duplicated, also when you choose the hide/show options, it gets bugged\n- Downloads the whisper and Kokoro weights, with per-family state its not working right, also the options on the settings, when the app is already installed, and a redownload is required, is not working"
- L2 (2026-12-03): Baseline `6f1d956`, clean tree except untracked `.atl/`. No prior engram memory on these bugs. Three read-only explorers launched: (a) avatar frontend — S1 lipsync + S2 drag artifact; (b) Rust tray — S3; (c) core downloads + settings — S4. Fixes will run inline per task after handoffs; no writer trigger identified yet (units are small reads-to-fix, sequential).
- L3 (2026-12-03, T4 fixed inline, branch `fixes/lipsync-drag-tray-downloads`): Explorer confirmed six root causes; all six fixed with RED→GREEN:
  - (R1, primary) No force path: `POST /voice/prefetch` accepted only `families`, so a redownload on an installed app no-opped in milliseconds (the CLI's `--force` is unreachable — an installed Allice ships no uv/Python). Added `force` to `VoicePrefetchRequest` → `PrefetchJob.start` → `prefetch()`/`prefetch_kokoro()`, and a **Redownload speech** button in the Voice tab.
  - (R2) "done" was existence-only: `is_prefetched`/`kokoro_is_prefetched` now require non-zero file size, so a truncated copy reads as missing and gets repaired.
  - (R3) The card headline keyed off the job's process-memory state only: a reinstall with weights on disk said "not installed yet". `prefetchLine` now derives ready from the speech families (disk truth).
  - (R4) Only `requested[0]` was marked running; the second family read "idle" → "not installed" while whisper downloaded. New `queued` state end to end: `PrefetchState` (prefetch_job.py, app.py literals), `voiceApi.ts` union, `STATE_WORDS` "waiting".
  - (R6) `restartRequired` was set on any successful cuda run even when the payload predated the sidecar. Now only a payload that actually _lands_ sets it (`cuda_state()` check before install); a reinstall no longer demands a relaunch.
  - (R5) `assets.signature` was path-only, so an in-place forced rewrite never re-triggered the model load (runtime.py's own docstring promised it would). Signature now includes per-file `name:size:mtime`.
  - Evidence: RED 6 backend + 3 frontend failures observed pre-fix; GREEN `uv run pytest tests/voice` (353 passed), full core suite (1530 passed), `pnpm test` full suite pass, `tsc --noEmit` clean.
  - Contract: internal REST/JSON + TS union changed on both sides in one commit (`idle|queued|running|done|error` + `force` field). No EVENT_NAMES / window-label / settings-key change. Docs updated (README Voice tab row + weights behaviour section). Commit `214c3d3`; native assess: **medium** (`executable_change`), `review_due: false` (`under_budget`) — no review due.
- L4 (2026-12-03, T3 fixed inline): Explorer verdict: every menu id has a handler — the "dead" options are dead *states*. Four fixes, RED→GREEN (4 new source-reading tests failed pre-fix, `cargo test` 142 passed post-fix, `cargo fmt --check` + `cargo clippy` clean):
  - (Hide/show desync) `toggle_chat` hid a *minimized* window: `IsWindowVisible` stays true while minimized, so "Show chat" answered "bring it back" with "put it away". The hide guard now excludes minimized windows (reveal path unminimizes+focuses), and `watch_chat_visibility`'s tick treats minimized as hidden and skips redundant `set_checked` writes (no more fighting the OS's own click toggle).
  - (Dead "Drag avatar") a hidden overlay armed an invisible 8-second click-through lift and a missing one was a silent no-op (stderr only, release has no console). `begin_drag_mode` now reveals a hidden overlay via `reveal_overlay` and creates a missing one via `open_overlay_window`.
  - (Listening double-fire) two rapid tray clicks both read the pre-turn state and could start two turns (`docs/e2e-runbook.md` documents 3.3's double turn). `toggle_listen` is now gated by `LISTEN_TOGGLE_PENDING`; a second click while one decision is in flight is dropped.
  - (Duplicates) **no menu code exists that can duplicate entries** — one menu, 7 unique ids, built once. The report is most consistent with two live `allice.exe` instances (the single-instance plugin does not exit when its `FindWindowW` probe fails, a race Kaspersky can trigger) or with the by-design pairs (Open/Show chat, Show/Drag avatar) reading as duplicates. Needs the user's Task Manager count vs. tray icon count to confirm; no code change made on speculation.
  - Commit `3fc6b5c`; native assess: **medium** (`executable_change`), `review_due: false` (`under_budget`) — no review due.
- L5 (2026-12-03, T1+T2 fixed inline): Explorer root causes, all with path:line evidence; fixes RED→GREEN (2 backend + 1 frontend + 4 Rust RED failures observed pre-fix; post-fix `test_tts.py` 59 passed, full core suite 1531 passed, `lipsync.test.ts` 20 passed, `cargo test` 146 passed, ruff/mypy/biome/tsc/fmt/clippy all clean):
  - (T1, feed) RMS metering was gated on `if filled:` — a silent device block (the CPU-bound Kokoro synthesis gap between sentences, with a 2-chunk playback queue) published **nothing**, contradicting the published `tts.rms` contract (~20 Hz, one frame per block). `SoundDeviceSink._callback` now meters silence as a real 0.0 frame, so the avatar's input clock runs continuously through gaps and `t` counts true played time. The `tts_first` latency stamp now lands only on the first *spoken* block (`value > 0.0`), preserving latency.py's "a silent turn has no tts_first_ms".
  - (T1, amplifier) The frontend had a 90–250 ms dead band: one late frame eased the jaw shut mid-word (and the synthetic fallback was unreachable while rms won for 1000 ms). The rms target is now held until the single 250 ms silence deadline; `RMS_HOLD_MS` removed.
  - (T1, not fixed — verified impossible) The explorer's "one raised publish kills the meter" candidate was checked against `ipc/bus.py`: `EventBus.publish` is a drop-oldest `put_nowait` fan-out that never raises, so no speculative guard was added.
  - (T2) The drag restore was a blind 8 s timer from *arming*: a drag begun near t≈7 s had click-through and style flags flipped mid-move ("it gets bugged"), and nothing owned drag *end* — a click-through window never sees the button-up, and the WebView's drag region goes straight to the OS move loop. `WindowEvent::Moved` on the overlay is now the signal (`windows::note_overlay_moved`): the drag worker waits for movement to go quiet (bounded 30 s grace) before restoring, and a new `watch_overlay_moves` watcher strips the frame the OS repaints during a move loop once movement settles.
  - Contracts: no EVENT_NAMES/payload change (the silence-as-0.0 behaviour *matches* the already-documented contract), no window-label change. Docs updated (README Avatar section).
