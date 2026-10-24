# Worklog: Allice Voice Loop — Wake Word, STT, TTS & Barge-in
> Sub-plan: SP-3 · allice-voice-loop · Created 2026-10-23 · Goal: VAD + openWakeWord + faster-whisper-medium-int8 + Kokoro streaming, barge-in, <800ms budget, Voice settings tab

## [2026-10-25 11:07] builder — 1.1, 1.2, 2.1, 2.2, 2.3: voice-loop foundation (capture, settings wiring, VAD, wake word, state machine)
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE (with the wake-word fallback ISSUE below)
- Summary: Local audio path implemented end to end on CPU: capture thread -> bounded ring buffer ->
  Silero VAD + openWakeWord gates -> `IDLE -> LISTEN -> THINK -> SPEAK` state machine, wired into
  FastAPI (`/audio/devices`, `/voice/status`, `/voice/listen`) and into the Voice settings tab.
  STT/TTS are deliberately absent; `SpeechPipeline` in `voice/loop.py` is the seam SP-4 fills.
- Files touched:
  - core/allice_core/voice/{__init__,audio,assets,capture,vad,wakeword,loop,runtime}.py — new package
  - core/allice_core/app.py — voice runtime injection, 3 routes, lifespan start/stop
  - core/allice_core/config.py — `VoiceSettings` (clamped per field, camelCase, never cached)
  - core/allice_core/ipc/events.py — `transcript.*`/`tts.*` declared, `voice.state`, `loading` backend state
  - core/tests/voice/ (+ fixtures/) — new, 94 tests; core/tests/test_entrypoint.py — hermetic APPDATA
  - core/pyproject.toml — numpy/onnxruntime/openwakeword/sounddevice + mypy overrides for untyped native libs
  - core/tests/__init__.py, core/tests/voice/__init__.py — mypy needs distinct `conftest` modules
  - assets/vad/silero_vad.onnx, assets/wakeword/{melspectrogram,embedding_model,hey_jarvis_v0.1}.onnx, assets/README.md
  - src/pages/settings/tabs/voice.ts, src/pages/settings/voiceApi.ts (+ tabs/voice.test.ts), shell.ts, settings.css
  - src/shared/settings.ts (`outputDevice`, `VOICE_SENSITIVITY_DEFAULT`), src/shared/api.ts (`loading`)
  - README.md / core/README.md — endpoint + voice-loop documentation, gate counts refreshed
- Decisions:
  - Two-layer VAD/wake design: ONNX model wrapper + *pure* gate (probabilities/scores in, events out) so
    the timing contract is testable to the millisecond without a model or a clock.
  - Event numbers: speech_start after 96 ms voiced; speech_end at 256 ms of silence (kept under the
    300 ms requirement after frame quantisation); EOU at 700 ms; hard cap 10 s -> `utterance_overflow`.
  - The loop "stop marker" and the "turn boundary" are separate signals on purpose: one sentence with a
    320 ms comma pause must not become two turns.
  - Audio clock = samples processed (32 ms/frame), not wall clock -> replaying a fixture is deterministic.
  - Model loading is fully backgrounded after the port handshake; `backend.status` is
    loading -> ready -> (listening on <device>), or error with an actionable detail. Missing model or
    busy microphone never stops the sidecar (verified with a missing-assets and a failing-factory test).
  - Device ids are `"<host api>::<device name>"` (PortAudio indices are not stable across reboots);
    resolution is id -> name substring -> system default, and an unknown selector raises instead of
    silently recording from the wrong microphone.
  - Settings reconciliation runs on a 1 s tick and re-reads the document every time (no cache), plus on
    every voice state transition — that is what makes device/sensitivity/PTT/enable changes apply live.
  - `outputDevice` added to both schemas (additive, default null): node 1.2 asks for an output picker and
    the TS section previously only had `inputDevice`.
  - `backend.status` gained a `loading` state (additive) because background voice-model warm-up has to be
    reported somewhere; the chat notice only reacts to `error`, so nothing regresses.
  - `voice.state` is a new event name instead of overloading `backend.status` with conversational
    state: the process state and the conversation state are different things.
  - PTT is wired to `pushToTalk` = wake gate off + `POST /voice/listen` as the trigger (the robust
    echo fallback the plan's gotcha (c) asks for); no UI button shipped yet.
  - Tests never touch hardware: `FrameSource`/`DeviceBackend`/`model_loader`/`assets_provider` seams.
    Fixtures are locally synthesized (Windows SAPI + seeded numpy), documented in fixtures/README.md.
- Verified (real command output, not claims):
  - `uv run ruff check .` -> All checks passed. `uv run mypy .` -> no issues in 45 source files (was 25).
  - `uv run pytest -q` -> 202 passed in 50s (was 108). `pnpm biome check .` -> 37 files, no fixes.
    `pnpm exec tsc --noEmit` -> exit 0. `pnpm vitest run` -> 10 files / 152 tests (was 9/126).
    `cargo clippy --all-targets -- -D warnings` and `cargo fmt --check` -> clean (untouched).
  - Standalone sidecar: handshake in 2.185 s, exactly one stdout line `ALICE_PORT=65065`, `/health` 200,
    `/audio/devices` 200 (21 inputs / 42 outputs), `/voice/status` 200, `/voice/listen` 409 while disabled.
  - Real hardware probe (isolated settings, PTT on): `start()` returned in 0 ms, ready in 7.06 s
    (cold import of sklearn/openwakeword; warm reload ~1.7 s: VAD 0.17 s + wake 1.57 s), capture at
    16 kHz captured 63 frames in 2 s with 0 dropped, clean shutdown.
  - VAD on fixtures: silence_1s -> 0 signals; speech_en.wav -> 1 speech_start, speech_end 256 ms after the
    last voiced frame, EOU 704 ms after it; max probability 1.000; white noise -> 0 signals.
  - Wake word on fixtures: wake_fallback.wav ("Hey Jarvis") -> 1 detection at score 0.996 (cooldown
    swallows the rest of the phrase); speech_en.wav and wake_allice_en.wav -> 0 detections.
  - 5 minutes of looped background speech through the live VAD+wake path: 0 false wakes, 26.5 s of CPU
    (~7.7% of one core in real time).
- Issues:
  - WAKE-WORD FALLBACK (needs a planner ruling, sub-plan not edited): no `allice.onnx` exists, so the
    shipped model is openWakeWord's pretrained `hey_jarvis_v0.1.onnx` and the app really listens for
    "hey jarvis", not "Allice". Declared as the constants `WAKE_MODEL_FILE` / `FALLBACK_WAKE_MODEL_FILE`
    / `FALLBACK_WAKE_PHRASE` in `voice/assets.py`; the Voice tab and `/voice/status` state it explicitly;
    a test asserts the word "Allice" does *not* trigger the fallback, so this cannot read as green.
    Dropping a real `assets/wakeword/allice.onnx` in is picked up on the next reconcile (tested).
  - Vendored model licences: openWakeWord is Apache-2.0 and Silero VAD MIT, but the pretrained *model
    files* are distributed separately; verify their terms before a commercial build (assets/README.md).
  - `openwakeword` pulls scipy + scikit-learn (~45 MB more than onnxruntime alone) because its package
    imports the custom-verifier trainer at import time. Fine for a desktop app; noted as a weight, and
    the import stays lazy so it never touches startup.
  - Wake scoring is suppressed while SPEAKing (self-wake mitigation) and while PTT is on; barge-in itself
    (VAD during SPEAK -> cancel) is only the state-machine seam, since TTS does not exist yet.
  - `sounddevice` opened a 16 kHz stream on the default device on this machine; a device whose driver
    refuses 16 kHz would surface as a `backend.status` error and retry after 15 s (untested hardware).
  - Root README.md needed `biome format` (CRLF -> LF, table padding) for `pnpm biome check .` to stay
    green in this working tree; content unchanged apart from the gate counts and the voice rows.

## [2026-10-25 15:45] builder - 2.2.1, 2.2.2, 2.2.3, 2.2.4, 2.2.5: wake word deleted, three triggers wired
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE
- Summary: The openWakeWord runtime is gone (module, tests, `assets/wakeword/`, the `openwakeword`
  dependency + mypy override, `uv.lock` regenerated) and entry into a turn is now three triggers:
  the global push-to-talk hotkey (Rust, default `Ctrl+Shift+Space`, rebindable live), the tray
  `Listening` check item, and open-mic VAD. `voice.wakeSensitivity` became `voice.hotkey`;
  `voice.pushToTalk` is the single mode switch. The state machine gained the open-mic start, the
  barge-in threshold (0.8) and the 250 ms post-speech echo tail, all with injected-clock tests.
- Files touched:
  - core/allice_core/voice/wakeword.py - DELETED; core/tests/voice/test_wakeword.py - DELETED
  - core/tests/voice/fixtures/{wake_fallback,wake_allice_en}.wav - DELETED, fixtures/README.md rewritten
  - assets/wakeword/ (melspectrogram, embedding_model, hey_jarvis_v0.1) - DELETED; assets/README.md now VAD-only
  - core/allice_core/voice/assets.py - rewritten: `VoiceAssets(vad, missing)` + `signature`, resolution order kept
  - core/allice_core/voice/loop.py - no wake gate; `VoiceEventKind` without `"wake"`; `score` on
    `speech_start`; `VoiceStateMachine(open_mic=...)`/`set_open_mic`; `ECHO_BARGE_IN_THRESHOLD`,
    `ECHO_TAIL_MS`, `VoiceLoop(open_mic=..., clock=...)` + `_is_echo`
  - core/allice_core/voice/runtime.py - VAD-only `LoadedModels`/`load_models`; `VoiceStatus`
    (`push_to_talk`, `hotkey`, `trigger_mode`); `request_cancel()`; `_ensure_loop(settings)`
  - core/allice_core/voice/__init__.py, voice/audio.py - docstrings (no wake module / no keyword model)
  - core/allice_core/config.py - `wake_sensitivity` removed; `hotkey` + before-validator; `VOICE_HOTKEY_DEFAULT`,
    `VOICE_HOTKEY_MAX_LENGTH`
  - core/allice_core/app.py - `VoiceStatusResponse` (13 keys); `POST /voice/cancel` + `VoiceCancelResponse`;
    `threshold_for_sensitivity` import removed
  - core/pyproject.toml - `openwakeword>=0.6.0` and its mypy override removed; core/uv.lock regenerated
  - core/tests/voice/{test_state_machine,test_loop,test_voice_runtime,test_voice_settings,test_voice_api,conftest}.py
  - core/tests/test_config.py - the "fresh install" document fixture now carries `hotkey`, not `wakeSensitivity`
  - core/README.md - IPC table + voice-loop section (triggers, echo guard, VAD-only assets)
  - src/shared/settings.ts - `wakeSensitivity`/`VOICE_SENSITIVITY_DEFAULT` out; `hotkey`, `VOICE_HOTKEY_DEFAULT`,
    `VOICE_HOTKEY_MAX_LENGTH`, `hotkeyOr()` in `normaliseSettings`; src/shared/settings.test.ts
  - src/pages/settings/voiceApi.ts - wake fields out; `applyVoiceHotkey` + `APPLY_HOTKEY_COMMAND`; trigger-mode
    parsing with a `pushToTalk` fallback
  - src/pages/settings/tabs/voice.ts - sensitivity slider replaced by the `#voice-hotkey` recorder
    (`bindingFromKeyboard`), default reset, apply-then-rollback on a refused binding, `triggerLine`
  - src/pages/settings/tabs/voice.test.ts, settings.ui.test.ts - new recorder/trigger/apply coverage
  - src/shared/api.test.ts - one stale fixture detail string (it named the removed loading message)
  - src-tauri/Cargo.toml - `tauri-plugin-global-shortcut = "2"`; `serde_json` moved to [dependencies]; Cargo.lock updated
  - src-tauri/src/triggers.rs - NEW: `DEFAULT_HOTKEY`, `install`, `apply_hotkey`, `trigger_listen/cancel`,
    `toggle_listen`, `read_state`, `watch_tray`, `apply_voice_hotkey`, binding normaliser, HTTP-over-TcpStream
  - src-tauri/src/tray.rs - `MENU_LISTEN`/`TrayAction::ToggleListen` + `CheckMenuItem("Listening")` + 1 s poll
  - src-tauri/src/main.rs - plugin registration, `triggers::install` in setup, command in `generate_handler!`
  - src-tauri/src/settings.rs - `settings_file` is `pub(crate)` for the boot-time read of `voice.hotkey`
- Decisions:
  - Barge-in threshold lives in the reducer (pure, unit-tested); the echo tail lives in the driver because
    it needs the injected clock. Same file, two testable layers, no duplicated rule.
  - `VoiceAssets` keeps a `signature` property (VAD path only) instead of a stored field: the reconcile
    "reload when the file changes" behaviour stays, and `replace()` in the old test still works.
  - TS `hotkeyOr()` is stricter than the plan's `stringOr(...)`: it trims, maps blank to the default and
    caps at 64, so the field shows the binding the backend would actually use (planner's `stringOr` would
    have displayed "" for a blank file).
  - Rust normalises the binding before touching the registry, so an unparsable value never costs the
    working binding; a register failure re-registers the previous one and returns the error to the tab,
    which then rolls the document back (a restart cannot resurrect the refused value).
  - A bare letter is rejected on both sides (global shortcuts fire while typing); only `F1`-`F24` may stand
    alone. Both the short (`J`, `Space`) and code (`KeyJ`, `Digit5`) spellings are accepted on the Rust side.
  - `toggle_listen` reads `/voice/status` on its own worker and then calls the same `trigger_listen`/
    `trigger_cancel` the hotkey uses: one trigger path, one place to log failures.
  - The tray poll sets the check mark through `run_on_main_thread` (menu handles are main-thread) and means
    "a turn is in progress" (`state != "idle"`), the node's definition.
  - `apply_voice_hotkey` is `async fn` so the plugin's blocking main-thread dispatch happens on Tauri's async
    runtime, never on the IPC thread; every trigger is a plain worker thread so the tray/hotkey never block.
- Verified (real command output from this working tree):
  - Removal proof, rg 14.1.1 (rg is not installed on this machine; the official Windows release was
    downloaded to %TEMP% and run): `rg -n -g '!src-tauri/target/**'
    "openwakeword|wakeword|WAKE_|wake_|allice\.onnx|hey_jarvis" core src src-tauri assets` -> no output,
    exit 1. The `target/**` exclusion is build output (gitignored; it only matched third-party tokio paths
    like `util/wake.rs` inside `.d` dep-files).
  - `uv sync --locked` -> exit 0; `uv run python -c "import importlib.util as u;
    print(u.find_spec('openwakeword'))"` -> `openwakeword spec: None`; `Select-String` over core/pyproject.toml
    and core/uv.lock -> no match.
  - `uv run ruff check .` -> All checks passed. `uv run mypy .` -> no issues in 43 source files.
    `uv run pytest -q` -> 216 passed in 19.03s (was 202).
  - `pnpm biome check .` -> Checked 37 files, no fixes. `pnpm exec tsc --noEmit` -> exit 0.
    `pnpm vitest run` -> 10 files / 162 tests passed (was 152).
  - `cargo fmt --check` -> exit 0. `cargo clippy --all-targets -- -D warnings` -> exit 0.
    `cargo test` -> 40 passed (13 new in `triggers::tests`, incl. a real loopback round-trip).
  - `pnpm tauri build --no-bundle` -> `Built application at: ...\src-tauri\target\release\allice.exe`.
  - Live sidecar (scratch APPDATA, script in %TEMP%, not committed): exactly one `ALICE_PORT=51909` line;
    `/health` 200; `/voice/status` -> `mode: ready`, `detail: "voice: listening on the default microphone"`,
    `triggerMode: open-mic`, `hotkey: Ctrl+Shift+Space`, `vadReady: true`, `assetsComplete: true`, and the
    key set is exactly the 13 documented fields; `POST /voice/listen` -> 200 `{"state":"listening"}` (status
    then `listening`); `POST /voice/cancel` -> 200 `{"state":"idle"}` (status then `idle`); graceful shutdown
    (`allice-core stopped`). A second run with an impossible input device reports `mode: error` +
    "microphone unavailable" while models stay ready - the fail-soft path still holds.
  - State-machine tests cover both modes (`test_push_to_talk_mode_ignores_speech_alone`,
    `test_open_mic_mode_turns_speech_into_a_user_message`), the echo tail (`FakeClock`, 200 ms ignored /
    300 ms accepted), the barge-in threshold (0.79 ignored, 0.8 cancels) and cancel from every state.
- Not witnessed (needs a GUI session; no manual test is claimed):
  - Pressing the real hotkey while the window is unfocused, a real tray click, and the check mark following
    the loop within 1 s. Instead: the binding normaliser, the request bytes, the status-body parser and a
    real loopback request/response round-trip are unit-tested; the trigger endpoints are proven live above;
    `install`/`watch_tray` are wired in `setup` and asserted by a source-level test (`main.rs`).
  - 60 s of TTS on speakers producing no self-turn, and barge-in on real audio: TTS does not exist yet
    (SP-4), so the guards are proven on the state machine with injected scores, not with a speaker.
- Issues:
  - `voice.pushToTalk` still defaults to `false` - what changed is its meaning (corrected 2026-10-25
    15:52: earlier wording said "now defaults to false"; the default was already false and no migration is
    needed, the field just became the mode switch). With `false` the microphone is always on unless the
    user switches mode; the Voice tab states the live mode and offers the one-click switch, and the plan's
    Implementation Notes record the choice.
  - Intentional mentions of the word that are *not* the runtime: the docstrings/README lines that say
    "there is no wake word (R-003)" (they document the removal), the provenance URL of `silero_vad.onnx`
    in `assets/README.md` (it is distributed in that project's release set), and `wakeRetry` in
    `src/shared/api.ts` (an unrelated SSE reconnect helper from SP-2, left untouched). Root `README.md`
    still describes the wake word in the roadmap/status text - the sub-plan assigns that to SP-8.
  - Rust-side HTTPS/HTTP client was not added: triggers use a hand-rolled `TcpStream` request (mirroring
    `sidecar::probe_health`), so `parse_status_line` is duplicated in `triggers.rs` rather than exported
    from `sidecar.rs` (out of this node's file scope).
  - The barge-in score is the probability of the frame that fired `speech_start` (third voiced frame), not a
    window maximum; 0.8 is a wide margin over measured close-mic speech (>0.9) but SP-5 owns the tuning.

## [2026-10-25 17:05] builder — 3.1, 3.2: whisper medium int8 on CUDA, partial transcripts
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE
- Summary: faster-whisper `medium` (int8, CUDA) loads once at boot behind the existing
  `SpeechPipeline` seam and transcribes finalized utterances in Spanish and English with automatic
  language detection; provisional transcripts come from re-transcribing a growing buffer at every
  VAD pause ≥600 ms (≤3 Hz, newest snapshot only) and are replaced by the `transcript.final` that
  carries the same `turnId`. The weights live in a per-user cache and are fetched by an explicit
  `python -m allice_core.voice.prefetch` step; the sidecar boots to `/health` and `/voice/status`
  with `HF_HUB_OFFLINE=1`, and a missing model is a status error that leaves the mic, the VAD and
  the three triggers working.
- Files touched:
  - core/allice_core/voice/stt.py — NEW: `load_whisper` ladder (int8 → int8_float16 → float16 →
    CPU, every rung proven with a warmup inference), `SttBackend`/`Transcription`, `WhisperStt`
    (vad_filter, beam 2, no condition_on_previous_text, auto language, serialised with a lock),
    `register_cuda_libraries`, `PartialGate`, `SttSpeechPipeline`
  - core/allice_core/voice/prefetch.py — NEW: build-time download (`snapshot_download` into a flat
    `local_dir`), `--check`/`--force`/`--dir`, `is_prefetched`
  - core/allice_core/voice/loop.py — `FrameProcessor` emits `speech_pause` with a snapshot of the
    growing utterance; `VoiceLoop` queues only the newest snapshot, publishes `transcript.partial`,
    cancels a partial when the utterance closes, mints one `turnId` per utterance and passes it to
    `_run_turn`; `SpeechPipeline.transcribe_partial`; reducer untouched
  - core/allice_core/voice/assets.py — `stt`/`stt_present` on `VoiceAssets` (VAD gate unchanged),
    whisper dir in `signature`, `models_root`/`stt_model_dir`, `ALLICE_MODELS_DIR`
  - core/allice_core/voice/runtime.py — `LoadedModels.stt`/`stt_error`, whisper in `load_models`
    (soft failure), `_build_pipeline`, `_stt_error` reported after the capture tick, four new
    `VoiceStatus` fields
  - core/allice_core/app.py — `sttReady`/`sttModel`/`sttDevice`/`sttComputeType` on `/voice/status`
  - core/allice_core/ipc/events.py — `transcript.partial` catalogued and documented as produced
  - core/pyproject.toml — `faster-whisper`, `nvidia-cublas-cu12`/`nvidia-cudnn-cu12` (win32),
    `gpu` marker + `addopts = "-ra -m \"not gpu\" --strict-markers"`, mypy overrides for
    faster_whisper/ctranslate2; core/uv.lock regenerated
  - core/tests/voice/test_stt.py — NEW, 36 tests (partial gate/processor/publication, ladder,
    transcribe policy, prefetch, soft status); 3 of them `@pytest.mark.gpu`
  - core/tests/voice/test_loop.py, test_voice_api.py — protocol/status updates
  - core/tests/voice/fixtures/{speech_es,utterance_pauses_en}.wav + README.md — new fixtures and
    provenance
  - core/README.md, assets/README.md, README.md — prefetch command, model locations, STT/partials,
    gate counts (~~252 tests~~ **249 tests + 3 `gpu`**, 46 source files — corrected 2026-10-25
    17:30 after the `gpu` default-deselect landed), `-m gpu`
- Decisions:
  - **A rung is proven, not constructed.** On this machine `WhisperModel(device="cuda")` built
    fine and the first `encode` died with `Library cublas64_12.dll is not found or cannot be
    loaded`, so `load_whisper` runs a 0.5 s inference on every candidate before accepting it. That
    is the difference between a reported fallback and a broken first turn, and it is covered by a
    test that fails the first inference of int8 and int8_float16.
  - The CUDA runtime is a declared dependency, not a wiki page: ctranslate2 links cuBLAS 12/cuDNN 9
    and Windows does not search `site-packages`, so `stt.py` prepends the `nvidia-*/bin` dirs to
    `PATH` and calls `os.add_dll_directory` (both, because which one ctranslate2 honours is an
    implementation detail) before the import. Verified: the same call path fails without it.
  - Weights live in `%APPDATA%\Allice\models\faster-whisper\medium` (1.5 GB must not enter git),
    overridable with `ALLICE_MODELS_DIR`, and the directory is part of `assets.signature`: running
    the prefetch while the app is open is picked up on the next tick instead of needing a restart.
  - Missing/broken recognition is a *soft* error held in its own `_stt_error`, reported after the
    capture tick (otherwise "listening on …" would overwrite it) and never raised out of
    `load_models` — the VAD, the microphone and all three triggers keep working. `assets_complete`
    now includes the whisper dir, while loading the VAD still gates on `VoiceAssets.complete` only.
  - The partial decision is a pure gate on the audio clock (`PartialGate`), like `VadGate`, so the
    ≥600 ms and ≤3 Hz rules are testable without a model; the frame processor only *emits* a
    snapshot. The constructor refuses `pause_ms >= EOU_SILENCE_MS`, because that configuration
    would silently disable partials — the usable window is the 600→700 ms band and a longer pause
    is the end of the utterance (its final covers the text).
  - One snapshot, newest wins: a slow transcription is replaced rather than queued, so overlapping
    big windows cannot pile up on the GPU. Publication is gated on `state == "listening"` *and* the
    utterance id, which is what makes "the final replaces the partials" true even when a pass
    finishes after the close.
  - One id per utterance (minted on entering `LISTEN`) is reused by the partials and the final, so
    the payload stays exactly `{turnId, text}` — additive-compatible with what the frontend and
    SP-4/SP-5 expect — while correlation becomes unambiguous.
  - `speech_pause` is a new *internal* `VoiceEventKind`; the reducer ignores it, so no transition,
    no event name and no reducer structure changed. `SpeechPipeline` gained
    `transcribe_partial`; `SttSpeechPipeline.respond/speak` stay no-ops because nodes 4.1/4.2 own
    playback and the chat turn (a recognised utterance is published, then the turn ends).
  - GPU tests are deselected through `addopts`, so `uv run pytest -q` is unchanged as the gate and
    needs neither a GPU nor the weights; `-m gpu` overrides it (the last `-m` wins).
- Verified (real command output from this working tree, `core/` unless noted):
  - `uv run ruff check .` → All checks passed. `uv run ruff format --check .` → 48 files already
    formatted. `uv run mypy .` → no issues in 46 source files. `uv sync --locked` → exit 0.
  - `uv run pytest -q` → ~~**252 passed in 39 s** (was 216)~~ **249 passed, 3 deselected in 20 s**
    (was 216) — corrected 2026-10-25 17:28: the 252 count came from a run *before* the `gpu` marker
    went into `addopts`, i.e. with the three CUDA tests still executing by default. That is exactly
    what the brief asked to stop, so the gate number is the deselected one.
    `uv run pytest -q -m gpu` → **3 passed, 249 deselected in 25 s**.
  - `pnpm biome check .` → 37 files, no fixes. `pnpm exec tsc --noEmit` → exit 0.
    `pnpm vitest run` → 10 files / 162 tests. `cargo clippy --all-targets -- -D warnings` → exit 0.
    `cargo test` → 40 passed.
  - `uv run python -m allice_core.voice.prefetch` → `whisper medium:
    C:\Users\Luis\AppData\Roaming\Allice\models\faster-whisper\medium (1460 MiB, model.bin
    present)`; `--check` → exit 1 before, exit 0 afterwards.
  - Real model on the RTX 3060 (`load_whisper`, driver **621.01** — the sub-plan/brief quote 616.92,
    `nvidia-smi` reports 621.01 on this machine; either way the CUDA-12 wheels load):
    `whisper medium int8 on cuda`, load+warmup 6.87 s cold (warmup 535–548 ms), `int8` won on the
    first rung — no fallback, no CPU.
  - `nvidia-smi --query-gpu=memory.used,memory.total` → idle **649–681 MiB** → with the model
    resident **1741–1782 MiB** of 12288 (+~1.06 GB for STT; the §1 budget is 5.5 GB for the whole
    voice stack).
  - Fixture transcriptions (auto-detect, `beam_size=2`, `vad_filter=True`):
    - `speech_en.wav` (3.9 s) → 995 ms, lang `en` p=0.996, text
      `He is Alice, a companion who lives on your computer.` (Whisper spells the name "Alice";
      the fixture says "Allice" — expected, it is not an English word)
    - `speech_es.wav` (3.1 s) → 1019 ms, lang `es` p=0.995, text
      `Hola, esto es una prueba de reconocimiento de voz en español.`
    - `utterance_pauses_en.wav` (6.4 s) → 1288 ms, lang `en` p=0.997, text
      `This is a longer test utterance. Please remember the red folder. Then close the window.`
    - growing buffer truncated at 2.4 s → `This is a longer test utterance.` (a partial does not
      see the future)
  - Standalone sidecar (`%TEMP%` APPDATA, `ALLICE_MODELS_DIR` pointed at the real cache,
    **`HF_HUB_OFFLINE=1`**): one stdout line `ALICE_PORT=53011` after 2.81 s, nothing else on
    stdout; `/health` 200; `/voice/status` after 9.4 s → `mode: ready`, `detail: "voice: listening
    on the default microphone"`, `vadReady: true`, `sttReady: true`, `sttModel: medium`,
    `sttDevice: cuda`, `sttComputeType: int8`, `captureRunning: true`, `assetsComplete: true`;
    `POST /voice/listen` → `{"state":"listening"}`; `POST /voice/cancel` → `{"state":"idle"}`;
    CTRL_BREAK → `allice-core stopped` (exit 3, the documented uvicorn/SIGBREAK code).
  - Same sidecar with an empty models cache: `mode: error`, `detail: "voice: speech recognition is
    not installed (…\faster-whisper\medium has no weights): run `uv run python -m
    allice_core.voice.prefetch`"`, `vadReady: true`, `sttReady: false`, `captureRunning: true`,
    `assetsComplete: false`, `POST /voice/listen` → 200 listening.
  - Partial proof, real graph + real model through the real `FrameProcessor`/`VoiceLoop`, fixture
    replayed at 32 ms per frame (mic pace), bus captured: `transcript.partial`
    `{turnId: ebe965…, text: "This is a longer test utterance."}` at 4.30 s, second partial
    `"… Please remember the red folder."` at 7.57 s (gap 3268 ms), then `transcript.final` with the
    full three sentences and the **same** `turnId` at 11.71 s. The third pause's partial was
    cancelled because the EOU closed the utterance ~~700 ms~~ **~100 ms** later — corrected
    2026-10-25 17:21: the partial fires at 600 ms of silence and the EOU at 704 ms, so the interval
    is one tenth of a second, not the whole EOU window — by design (see Issues 2).
  - Frame-level (CPU, no GPU) on the same fixture: exactly 3 `speech_pause` events at 2336, 4480
    and 6208 ms before the single `end_of_utterance` at 6304 ms; buffers strictly growing
    (~~23 552 → 34 304 → 43 520 samples~~ **37 376 → 71 680 → 99 328 samples** — corrected
    2026-10-25 17:20: the first numbers were an estimate written before the replay, these are the
    measured sizes from the real graph) and event spacing ≥333 ms; the shipped Silero run reports
    silence runs of 672 ms and 608 ms for the fixture's pauses, i.e. inside the 600–700 ms window.
- Issues:
  - The partial window is structurally narrow: EOU closes an utterance at 700 ms of silence, so only
    pauses in [600, 700) ms produce a partial; a speaker who pauses longer gets a `transcript.final`
    instead (nothing is lost, but nothing is provisional either). The plan's numbers make this
    unavoidable without moving EOU, which node 2.3 owns; if partials should cover longer pauses,
    EOU and `PARTIAL_PAUSE_MS` have to move together.
  - A partial still in the model when the utterance closes is dropped, so in the real-audio run 2 of
    the 3 pauses reached the bus (~~the third would have landed ~700 ms before an identical final~~
    the third would have been published after the close, while the final was still transcribing, and
    would have shown the same text one moment before the final replaced it — corrected 2026-10-25
    17:22 for accuracy). Deliberate, but it means "one partial per pause" is only guaranteed for
    pauses followed by more speech.
  - STT latency measured 995–1288 ms per utterance (0.25–0.31× real time) on this 3060. That alone
    breaks SP-5's ≤800 ms after-final-word target, so SP-5 must either measure from VAD-stop to the
    first TTS sample with transcription already in flight, drop `beam_size` to 1, or accept a
    smaller model — recorded here because it is the number the latency budget has to fit.
  - New dependency weight: `faster-whisper` + `ctranslate2` + `av` + the two NVIDIA wheels (~1.5 GB
    of CUDA libraries on Windows, pulled by `uv sync` even on a machine without an NVIDIA GPU; such
    a machine still runs, on the reported CPU fallback).
  - faster-whisper logs `Processing audio with duration …` / `VAD filter removed …` at INFO for
    every pass, including the warmup and each partial. Left as the library default (stderr, and the
    fastest way to see what the model was handed), but it is noisy for a desktop log.
  - `voice.stt` is still an unused `"auto"` field: the model is fixed to `medium`, and there is no
    picker or per-language override in this node.
  - The Spanish fixture is synthetic Piper speech. It proves the es path (language detection,
    tokenizer, text), not human-accent accuracy — that is the tester's hardware pass, together with
    the real microphone.
  - `assetsComplete` on `/voice/status` now also requires the whisper weights. The Voice tab parses
    the field already, so no TS change was needed, but a VAD-only install shows
    `assetsComplete: false` — intended, and `detail` names the command that fixes it.


## [2026-10-25 18:05] builder - 4.1, 4.2, 5.1: Kokoro streaming synthesis, speak-the-turn, barge-in cancellation
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE (with the CPU-latency ISSUE below)
- Summary: Kokoro-82M speaks a reply while it is still streaming. `voice/tts.py` is the synthesis
  half (sentence chunker, voice catalogue + resolution, `create_stream`, callback-paced device
  playback, 20 Hz RMS metering), `voice/speech.py` is the pipeline that turns `reply.delta` into
  sentences and sentences into audio, and the loop's barge-in path now silences the device before
  it unwinds the turn. Voice selection is wired through `voice.ttsVoice` / `ttsVoiceEn` /
  `ttsVoiceEs`, the Voice tab has a language-grouped picker built from `kokoro.get_voices()` plus a
  Preview button, and the Kokoro graph is a build-time prefetch next to whisper. Barge-in measured
  **1 ms** to silence on the real device (budget 300 ms).
- Files touched:
  - core/allice_core/voice/tts.py - new: `SentenceChunker`, `KokoroTts`/`load_kokoro`, voice
    catalogue (`voice_language`, `group_voices`, `resolve_voice`), `PlaybackSink`,
    `SoundDeviceSink`, `SpeechPlayer` (`tts.start/chunk/rms/end`)
  - core/allice_core/voice/speech.py - new: `VoiceSpeechPipeline` (STT + `ChatAgent` + player),
    `SilentPlayer` (no-model fallback), `TurnFailed`, per-turn sessions, 8-message history
  - core/allice_core/voice/loop.py - `_cancel_work` aborts playback before awaiting tasks (5.1)
  - core/allice_core/voice/runtime.py - Kokoro in `LoadedModels`/`load_models` (soft `tts_error`),
    pipeline + player + sink wiring, `voices()`, `preview()`, tts status fields, sink re-point on
    an output-device change
  - core/allice_core/voice/assets.py - `kokoro_model_dir`, `KOKORO_*`, `VoiceAssets.tts`/
    `tts_present`, signature
  - core/allice_core/voice/prefetch.py - `--kind {all,stt,tts}`, `--tts-dir`, Kokoro download
    (streamed to `.part`, then renamed)
  - core/allice_core/voice/capture.py - `resolve_output_index` (shared resolver), public
    `import_sounddevice`
  - core/allice_core/voice/__init__.py - package map updated
  - core/allice_core/config.py - `voice.ttsVoice` (default `af_heart`), `ttsVoiceEn`, `ttsVoiceEs`
  - core/allice_core/ipc/events.py - `TtsStart`/`TtsChunk`/`TtsRms`/`TtsEnd` payload types
  - core/allice_core/app.py - `GET /voice/voices`, `POST /voice/preview`, tts status fields,
    `agent=` injected into the runtime
  - core/pyproject.toml (+ uv.lock) - `kokoro-onnx>=0.6.1`, `misaki>=0.9.4`, mypy overrides for
    `misaki`/`phonemizer`; core/README.md, assets/README.md
  - core/tests/voice/{test_tts,test_speak,test_barge_in}.py - new (32 + 14 + 7 tests);
    test_voice_runtime.py (+7), test_voice_api.py (+8), test_voice_settings.py (+10),
    test_stt.py (2 prefetch/status touch-ups)
  - src/shared/settings.ts, src/pages/settings/voiceApi.ts, tabs/voice.ts (+ tests),
    settings.ui.test.ts - tts fields, picker + preview, catalogue parsing
- Decisions:
  - Sentence = streaming unit. `create_stream` yields one batch per phoneme batch and those batches
    are sentences, so the chunker (3 words / 24 chars at `. ! ? ...` newline, 220-char hard cut)
    is what makes playback start early; measured 3 chunks for a 3-sentence reply, 4 deltas (the
    mood-tag delta produced no chunk).
  - Two tasks, one bounded queue (`PLAYBACK_QUEUE_CHUNKS = 2`): synthesis of sentence n+1 overlaps
    playback of n, and nothing is awaited *between* the generator's yields except a queue put. Live:
    7.00 s of audio played in 7.06 s of wall clock (no gaps) on CPU.
  - RMS comes from the device callback, not from the write path: fixed 50 ms block, one reading per
    block, published from one task. Live: 141 readings for 7.00 s (20.1 Hz), mean interval 50.0 ms
    (min 46.9, max 53.2). Cheap enough to always emit, which is what SP-4 will consume.
  - `tts.rms.t` counts audio played since `tts.start` (not wall clock), so a lip-sync consumer has
    a clock that cannot drift from the audio.
  - Barge-in order changed in the loop: `_cancel_work` calls `stop_speaking()` *before* awaiting the
    cancelled tasks, because the 300 ms budget is measured on the audio. `ECHO_BARGE_IN_THRESHOLD`
    (0.8), `ECHO_TAIL_MS` (250) and every reducer trigger are untouched.
  - `SoundDeviceSink.abort()` clears the queue and lets the in-flight 50 ms block finish: worst-case
    residual audio is one device block (~50 ms), which is inside the budget by construction.
  - Voice resolution = per-language override, then `ttsVoice`, then the per-language default
    (`af_heart`/`ef_dora`). Two fallbacks carry a visible note: an id the model does not ship, and a
    voice that cannot speak the turn's language (an English voice reading Spanish phonemes is
    noise). The turn language comes from Whisper's own detection, so a Spanish question is answered
    in the Spanish voice without a setting.
  - `respond()` returns on the first queued sentence, never on `reply.done`: that is what keeps
    `THINK -> SPEAK` from waiting for the whole generation. `speak()` waits for the drain, so the
    loop leaves `SPEAK` only when the audio is over.
  - Mood tags are filtered twice: deltas pass through the existing `MoodStreamFilter` before the
    chunker sees them (a tag split across deltas cannot be half-spoken), and the chunker drops a
    stray tag as a second line of defence. Markdown emphasis is stripped before synthesis.
  - `misaki` has no `[es]` pip extra - the Spanish path is `misaki.espeak.EspeakG2P("es")` (generic,
    espeak-ng backed) fed to `create_stream(..., is_phonemes=True)`. The brief's `misaki[es]` is
    that code path, not a package extra.
  - The Kokoro graph comes from the kokoro-onnx `model-files-v1.1` release over plain HTTPS (the
    Kokoro-82M Hub repo carries only PyTorch weights). It is not a Hugging Face download, so the
    prefetch stays usable with `HF_HUB_OFFLINE=1` on the whisper path.
  - A missing Kokoro graph is a soft error: `/voice/status` shows `mode: error` with the prefetch
    command, recognition and triggers keep working, and `SilentPlayer` drains the sentences so a
    spoken turn still becomes a chat turn - it just is not read out. `/voice/preview` answers 409.
  - `/voice/preview` awaits the sample: the answer is "this voice spoke", so a missing model or a
    busy device must surface as an HTTP error instead of a detached task nobody observes.
- Verified (real command output from this working tree, `core/` unless noted):
  - `uv run ruff check .` -> All checks passed. `uv run ruff format --check .` -> 53 files already
    formatted. `uv run mypy .` -> no issues in 51 source files. `uv sync --locked` -> exit 0.
  - `uv run pytest -q` -> ~~**316 passed, 5 deselected in 22 s**~~ (was 249) - corrected
    2026-10-25 18:40: **328 passed, 5 deselected in 22 s**, after the last two tests landed (a
    playback-device failure and the settings contract for the three voice fields). `uv run pytest
    -q -m gpu` -> **5 passed, 328 deselected in 35 s** (was 3; +2 real Kokoro tests).
  - `pnpm biome check .` -> 37 files, no fixes. `pnpm exec tsc --noEmit` -> exit 0.
    `pnpm vitest run` -> 10 files / **178 tests** (was 162). `cargo clippy --all-targets -- -D
    warnings` -> exit 0. `cargo test` -> 40 passed.
  - `uv run python -m allice_core.voice.prefetch --kind tts --check` -> exit 1 before, exit 0 after;
    `--kind tts` -> `kokoro: C:\Users\Luis\AppData\Roaming\Allice\models\kokoro (337 MiB, kokoro
    voices present)`. Files: `kokoro-v1.0.onnx` (325 505 369 B) + `voices-v1.0.bin` (28 214 398 B),
    kokoro-onnx **0.6.1**, misaki **0.9.4**, onnxruntime **1.31.0**, Python 3.13.16.
  - Live sidecar (temp APPDATA + `ALLICE_MODELS_DIR` at the real cache, `HF_HUB_OFFLINE=1`):
    `ALICE_PORT` after 2.28 s; `/voice/status` -> `mode: ready`, `sttDevice: cuda`,
    `sttComputeType: int8`, `ttsReady: true`, `ttsModel: "82m"`, `ttsVoices: 54`,
    `ttsVoice: "af_heart"`, `ttsDetail: "kokoro 82m (54 voices, CPUExecutionProvider)"`; log
    `kokoro loaded from C:\Users\Luis\AppData\Roaming\Allice\models\kokoro in 3910 ms`.
    `/voice/voices` -> 9 groups: English (American) 20, English (British) 8, Spanish 3, French 1,
    Hindi 4, Italian 2, Japanese 5, Portuguese (Brazilian) 3, Chinese 8; effective
    `af_heart`/`af_heart`/`ef_dora`.
  - Live playback timeline (`POST /voice/preview`, events captured from `/events`, default
    speakers): English `af_heart` 2.41 s of audio, 1 chunk, **49 `tts.rms` over 2.47 s** (mean
    50.0 ms, min 46.9, max 53.2), first series `0.0, 0.005, 0.046, 0.094, 0.089, 0.091, 0.068,
    0.026, 0.101, 0.121`, peak 0.150; Spanish `ef_dora` 2.13 s, 43 readings (48.9-51.1 ms), peak
    0.148; `em_alex` 2.18 s, 44 readings, peak 0.134; unknown id -> HTTP 200 with
    `{"voice":"af_heart","note":"voice 'af_does_not_exist' is not installed; using af_heart"}`.
  - Intelligibility (synthesise -> transcribe back with the same whisper medium int8):
    - `af_heart`, EN: heard `Hi, I'm Alice. The red folder is on the desk next to the keyboard.`
      from `Hi, I'm Allice. The red folder is on the desk next to the keyboard.` (only the
      non-word "Allice" is respelled)
    - `ef_dora`, ES: heard `Hola, soy Allise. La carpeta roja está sobre el escritorio junto al
      teclado.` from `Hola, soy Allice. La carpeta roja está sobre el escritorio, junto al teclado.`
    - `em_alex`, ES: same sentence, heard `Hola, soy Ayise. La carpeta roja está sobre el
      escritorio junto al teclado.`
    - Spanish phonemes for that sentence (misaki espeak `es`):
      `ˈola, sˈoɪ aʎˈiθe. la kaɾpˈeta rˈoxa estˈa sˌoβɾe el ˌeskɾitˈoɾjo, xˈunto al teklˈaðo.`
    - -> the `[es]` G2P path renders intelligible Spanish; Chatterbox plan B is **not** needed.
  - End-to-end turn (real loop, real whisper on `speech_es.wav`, scripted chat model, real Kokoro,
    real speakers): `transcript.final: "Hola, esto es una prueba de reconocimiento de voz en
    español."`, states `listening -> thinking -> speaking -> idle`, **3 `tts.chunk` for 3 sentences,
    141 `tts.rms`, 7.00 s of audio played in 7.06 s** (no underrun), mood-tag delta produced no
    chunk. First delta -> first audio 2043-2363 ms; trigger -> first audio 3482-3851 ms (includes
    ~1.1 s STT and ~2 s CPU synthesis of sentence 1).
  - Barge-in on the real device, mid-playback (21 RMS readings already played): `speech_start` at
    VAD 0.95 -> **silence and state `listening` after 1 ms**; the agent task was cancelled (unit
    test), no chunk followed, state sequence `... speaking -> listening`. In the offline suite the
    same path is asserted at <=300 ms with `pytest`.
  - VRAM (`nvidia-smi --query-gpu=memory.used`): idle 665-836 MiB; whisper medium int8 + Kokoro
    resident **1930-1961 MiB of 12288** (+~1.1 GB for whisper). Kokoro runs on the ONNX CPU
    provider, so its 337 MB is host RAM, not VRAM; the 5.5 GB voice-stack budget is met with a wide
    margin either way.
  - Soft-fail path, same live harness with an empty models cache: `mode: error`, detail names both
    `uv run python -m allice_core.voice.prefetch` and `--kind tts`, `vadReady: true`,
    `captureRunning: true`, `/voice/preview` -> 409 with the same command.
- Issues:
  - **CPU synthesis is slower than the 800 ms after-final-word target.** Kokoro-82M on this Ryzen 5
    3400G (onnxruntime CPU EP) runs at RTF 0.65-0.94, and `create_stream` yields one chunk per
    sentence, so first audio lands 1.4-1.9 s after the first sentence exists (measured on a real
    sentence: 1408 ms ES / 1864 ms EN). Playback itself keeps up (7.00 s of audio in 7.06 s) because
    the next sentence is synthesized while the current one plays, but the *start* is late. Options
    for SP-5/SP-8, in order of preference: (a) move Kokoro to CUDA with `onnxruntime-gpu` (+
    `nvidia-cuda-runtime-cu12`, then `register_cuda_libraries` must add its `bin` too - installing
    both `onnxruntime` and `onnxruntime-gpu` in one venv silently keeps the CPU build, so the plain
    one has to be replaced); (b) send shorter first chunks (clause boundary for the first sentence);
    (c) keep STT-to-TTS overlap as is and accept a ~3.5 s trigger-to-voice total. The `int8` ONNX
    export is *worse* here (RTF 5.03 - this CPU has no VNNI), and `fp16` is CPU-hostile.
  - `voice-outputDevice` is honoured, but a device change mid-turn aborts what is playing (the sink
    is re-pointed on the reconcile tick). Acceptable, and the picker is not usually touched while
    Allice talks.
  - Non-English languages other than Spanish are wired generically through `EspeakG2P(<lang>)`; only
    `es` was verified. Japanese/Chinese need misaki's dedicated G2P (`[ja]`/`[zh]` extras) and
    `kokoro-v1.1-zh` for real quality - the picker lists them because the model reports them, so a
    user can select a voice that will sound wrong. Recorded for SP-8 to gate or label.
  - A barge-in leaves at most one 50 ms device block of audio (the block already handed to
    PortAudio). The measurement above is "queued audio dropped" (1 ms); the hardware tail is inherent
    to a callback stream and inside the 300 ms budget.
  - The live turn used a scripted chat model (no subscription key in this environment); the real
    `ChatAgent` path is covered offline (`test_speak.py` drives the real bus + real
    `MoodStreamFilter`). The end-to-end *spoken* turn with the live LLM is the tester's L3 item.
  - The `gpu` marker now means "needs the prefetched Kokoro graph" for two tests that run on CPU
    (they are still deselected by default, which is the point: a CI-less machine has no weights).
  - `/voice/preview` blocks for the length of the sample (~4-5 s with CPU synthesis) because it
    reports success only after the audio played; the tab treats it as fire-and-forget with a toast.

## [2026-10-26 08:53] builder — 5.2: latency instrumentation (EOU/STT/LLM/TTS/total, rolling p50/p95, backend.latency)
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE (the ≤800 ms target is NOT met by the built pipeline — measured below, not estimated)
- Summary: Every spoken turn is now measured at the five boundaries the sub-plan names, on the real
  pipeline, and reported twice: one `backend.latency` bus event plus one structured log line per
  turn, and one bounded rolling window that `GET /voice/latency` serves as nearest-rank p50/p95 per
  metric plus the last N records. `voice/latency.py` holds the stopwatch/record/aggregator (pure,
  injected clock); the marks are taken by the frame processor (EOU), the loop (STT + transcript
  boundary), the speak pipeline (first `reply.delta`) and the player (first synthesised chunk, and
  first audible block *from the PortAudio callback*). Nothing in the reducer, the thresholds, the
  triggers, the audio path or the existing event contracts changed.
- Files touched:
  - core/allice_core/voice/latency.py — NEW: `TurnStopwatch`, `TurnLatency` (+`payload()`/`describe()`/
    `metric()`), `MetricStats`, `LatencyStats`, `LatencyRecorder` (50-turn `deque(maxlen)`,
    `threading.RLock`, `begin/mark/finish/finish_all/stats`), `percentile` (nearest-rank)
  - core/allice_core/voice/loop.py — `VoiceEvent.created_at`/`voiced_at` (wall-clock stamps from
    `FrameProcessor`, whose ctor gained `clock`); `VoiceLoop(latency=...)` opens the stopwatch on
    `run_turn`, marks `stt_done`/`final`, closes it on `speak_done`/`think_failed`/`cancel`/barge-in
    and publishes+logs the record; `stop()` finishes an in-flight turn as cancelled
  - core/allice_core/voice/speech.py — `VoiceSpeechPipeline(latency=...)`, `llm_first` stamped on the
    first `reply.delta` of the turn
  - core/allice_core/voice/tts.py — `SpeechPlayer(latency=...)`, `tts_synth` on the first chunk queued
    and `tts_first` in the device callback (on_level, once per `speak`)
  - core/allice_core/voice/runtime.py — one `LatencyRecorder` per process, passed to loop + pipeline +
    player; `latency(limit)` accessor
  - core/allice_core/ipc/events.py — `BACKEND_LATENCY = "backend.latency"` (+ `EVENT_NAMES`),
    `LatencyStatus`, `LatencyMetricName`, `BackendLatency` TypedDict; every existing name byte-identical
  - core/allice_core/app.py — `GET /voice/latency` (+ `VoiceLatencyResponse`,
    `LatencyMetricModel`, `LatencyTurnModel`, `?limit=` 1..50)
  - core/tests/voice/test_latency.py — NEW, 27 tests (stopwatch/percentiles/window/threads, the
    FrameProcessor EOU stamp, and the four turn exits through the real loop+pipeline+player)
  - core/tests/voice/test_voice_api.py — `FakeRuntime.latency()`, 6 route tests (exact p50/p95 in JSON)
  - core/tests/voice/test_voice_runtime.py — one-recorder wiring + endpoint-while-disabled
  - core/allice_core/voice/__init__.py, core/README.md — module map, endpoint row, events paragraph,
    "Latency (measured)" section
- Decisions:
  - `eou_ms` is stamped by the frame processor as `created_at - voiced_at` on the wall clock, not
    derived from the 700 ms constant: the decision lands 704 ms after the last voiced frame (22 ×
    32 ms) and a stalled processor shows up here. Both stamps ride the existing `VoiceEvent` as
    additive fields, so the reducer never sees them and no transition changed.
  - `total_ms` is anchored on the last voiced frame (not on the turn start and not on `transcript.final`),
    so `total_ms ≈ eou_ms + stt_ms + tts_first_ms` reads down the table and the end-of-utterance wait is
    inside the budget, as the blueprint demands.
  - `tts_first_ms` is measured from `transcript.final` (documented in the module docstring) and stamped in
    the sink's level callback — i.e. when a non-silent block is handed to PortAudio, not when the chunk was
    queued (`tts.chunk` would have been up to one 50 ms block early). This is the one place the recorder is
    written from a non-loop thread, which is why it has a lock; `tts_synth_ms` and `playback_start_ms`
    split the TTS half so a synth regression and a device regression are distinguishable.
  - One recorder instance per process, shared by loop/pipeline/player and read by the route, keyed by the
    `turnId` that already exists — no second registry, no protocol signature changes for STT/TTS, and a
    mark for a turn that is not open (typed chat, `/voice/preview`, a late callback after barge-in) is a
    silent no-op.
  - Percentiles are **nearest-rank** over `ok` turns only, per metric, with records missing that mark
    excluded from that metric (not counted as 0). `failed`/`cancelled`/`barged-in` turns are recorded and
    listed with their status and are visible in `status` counts and in `recorded`, so an interrupted turn is
    never silently missing — and never skews p50/p95. `total_ms` of a barged-in turn is still filled in
    (the first audio did play) but excluded from the series.
  - The window is `deque(maxlen=50)`: bounded memory for the life of the process. `count` is the
    percentile denominator, `recorded` is everything in the window, `turns` is newest-first and capped by
    `?limit=`.
  - `backend.latency` is additive; the WebView drops event names it does not know (`api.ts` filters on
    `CHAT_EVENT_NAMES`), so no TS change was needed and nothing existing was altered.
  - Excluded from this node on purpose (measure first, decide later): no `onnxruntime-gpu`, no
    `beam_size` change, no chunk tuning, no `FrameProcessor` threshold change.
- Verified (real command output from this working tree, `core/` unless noted):
  - `uv run ruff check .` -> All checks passed. `uv run ruff format --check .` -> 55 files already
    formatted. `uv run mypy .` -> no issues in 53 source files (was 51). `uv run pytest -q` ->
    **364 passed, 5 deselected in 22 s** (was 328). `uv run pytest -q -m gpu` -> **5 passed, 364
    deselected in 31 s**.
  - Root: `pnpm biome check .` -> Checked 37 files, no fixes. `pnpm exec tsc --noEmit` -> exit 0.
    `pnpm vitest run` -> 10 files / **178 passed**. `src-tauri/`: `cargo clippy --all-targets -- -D
    warnings` -> exit 0; `cargo test` -> **40 passed**.
  - Live handshake (scratch APPDATA, real models cache, `HF_HUB_OFFLINE=1`,
    `python -m allice_core.main`): first stdout line `ALICE_PORT=53785` after **2112 ms**, nothing else
    on stdout, `/health` 200, `/voice/status` `mode=ready sttReady=True ttsReady=True sttDevice=cuda`,
    `/voice/latency` -> 200 `count=0 recorded=0 window=50`, exit code 3 (documented CTRL_BREAK).
  - Live measured turns (`%TEMP%` harness, NOT committed): the real FastAPI app + the real
    `VoiceRuntime` — real Silero VAD, real whisper medium int8 on the 3060, real Kokoro, real speakers —
    with the **microphone replaced by a WAV replay** (`speech_en.wav` + 12 s silence, looped) and the
    chat model replaced by an `EchoRunner` stub that publishes real `reply.start`/`reply.delta`/
    `reply.done` on the real bus after a scripted 200 ms "think". Turns were opened by the VAD alone
    (open-mic), so the EOU stamp, transcription, bus, synthesis and playback are all the shipped path.
    3 turns + 1 repeatability turn, every one `status=ok`, `tts.chunk=2`, `tts.rms=67` per turn, all
    hearing `'He is Alice, a companion who lives on your computer.'`:

    | turn | eou_ms | stt_ms | llm_first_ms | tts_first_ms | total_ms | tts_synth_ms | playback_start_ms |
    | --- | --- | --- | --- | --- | --- | --- | --- |
    | 1 (90ee7a5b) | 717.1 | 1932.3 | 215.1 | 2144.8 | **4794.3** | 1369.2 | 560.5 |
    | 2 (25e15993) | 682.0 | 1774.7 | 207.7 | 1499.7 | **3956.4** | 1246.9 | 45.1 |
    | 3 (ea1503a4) | 684.0 | 1840.9 | 208.3 | 1574.8 | **4099.7** | 1354.7 | 11.9 |
    | 4 (05ac540c) | 731.9 | 1681.6 | 211.0 | 2012.1 | **4425.7** | 1315.5 | 485.7 |

    `GET /voice/latency` over HTTP for turns 1-3: `count=3 recorded=3 window=50 status={"ok":3}`,
    `total_ms p50=4099.7 p95=4794.3 (min 3956.4, max 4794.3)`, `eou_ms p50=684.0 p95=717.1`,
    `stt_ms p50=1840.9 p95=1932.3`, `llm_first_ms p50=208.3 p95=215.1`, `tts_first_ms p50=1574.8
    p95=2144.8`, `tts_synth_ms p50=1354.7`, `playback_start_ms p50=45.1` — nearest-rank verified by hand
    against the three records.
  - Structured log line (same harness, logging at INFO): `INFO allice_core.voice.loop: voice turn
    05ac540cafc742d8b0662c7992afaa51 latency: status=ok eou_ms=731.9 stt_ms=1681.6 llm_first_ms=211.0
    tts_first_ms=2012.1 total_ms=4425.7 tts_synth_ms=1315.5 playback_start_ms=485.7`.
  - `nvidia-smi --query-gpu=memory.used --format=csv`: **650 MiB** before the run (idle) and **1785 MiB**
    after the measured turns (whisper medium int8 resident; Kokoro runs on the CPU provider); the harness
    process exits afterwards and the machine returns to 650 MiB.
- Not witnessed / limits of the live run:
  - The chat model was the stub above — this environment has no `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`, so
    `llm_first_ms` proves the wiring (a 200 ms scripted think + bus/pipeline overhead comes back as
    208-215 ms) and **not** a real model's time-to-first-token. The `reply.delta` boundary is the real
    one; the producer is not.
  - No microphone was used: turns came from a replayed WAV through the real capture/processor threads.
    The real-mic path is the tester's L3 item.
  - The 3-turn `p95` is the slowest of three turns; it is a smoke number, not the 10-turn p95 the
    success criterion asks for.
- Issues:
  - **The ≤800 ms target is not met: measured p50 4099.7 ms / p95 4794.3 ms from the last word to the
    first audible sample.** The breakdown is unambiguous on this machine: EOU 682-732 ms (by design),
    whisper medium int8 1682-1932 ms, scripted "LLM" 208-215 ms, first-sentence Kokoro synthesis
    1247-1369 ms on the CPU provider, device handoff 12-560 ms. STT + TTS alone are ~3-3.3 s, so no
    measurement error can close the gap; the pipeline is simply ~5× over the target as built.
  - `stt_ms` here (1682-1932 ms) is higher than the 995-1288 ms recorded for node 3.1 on a bare fixture
    call. Same model, same GPU, same audio content: the real path adds the pre-roll in the utterance and
    shares the GPU with a live capture thread; this is a measurement, not a regression introduced by
    instrumentation (no model or transcribe parameter was touched).
  - The first turn paid **560 ms of `playback_start_ms`** vs 12-45 ms on later turns: that is the output
    stream opening on the first utterance. Pre-opening the sink at boot would remove it (recommendation,
    not applied — it changes the audio path).
  - `phonemizer` logs `WARNING phonemizer: words count mismatch on 100.0% of the lines (1/1)` for English
    sentences. Proven pre-existing: a probe that only calls `load_kokoro` + `synthesise` (no latency code
    in the path) prints the same warning. Third-party misaki/espeak noise on an untouched path.
  - Recommendations from the measurement (deliberately NOT applied in this pass): (a) move Kokoro to
    `onnxruntime-gpu` to attack the 1.25-1.37 s synthesis; (b) `beam_size=1` or a smaller/distilled
    whisper to attack the 1.7-1.9 s transcription; (c) clause-level first chunk to start audio earlier;
    (d) pre-open the output stream at boot (560 ms on turn 1 only). Every one of them is now measurable
    through this endpoint.

## [2026-10-26 09:45] builder — 5.3: the four measured levers (Kokoro on CUDA, beam 1, clause first chunk, pre-opened stream)
- Sub-plan: SP-3 (allice-voice-loop)
- Status: PARTIAL — all four levers are implemented and the user-facing gate is met (`total_ms` p95
  2858.5 / 2954.9 over two 10-turn runs, gate 3200), but one component gate misses:
  `stt_ms.p95` 1659.3 / 1736.8 against the 1600 ms gate. Reported straight, node left for the
  orchestrator to mark `[!]` (no EOU retune, no smaller whisper — both are R-004 amendments).
- Summary: Kokoro's session now runs on `CUDAExecutionProvider` (onnxruntime-gpu 1.26 via uv
  `exclude-dependencies`, CUDA DLL dirs extended for the EP, explicit provider list +
  `Kokoro.from_session`), whisper decodes greedily (`BEAM_SIZE = 1`), the chunker releases a
  clause-sized *first* chunk, and the runtime pre-opens the output stream once at boot. Measured on
  the node 5.2 harness: synthesis 1247-1369 -> 255-349 ms, transcription 1682-1932 -> 1512-1737 ms,
  turn 1 playback handoff 560.5 -> 43.4 ms, `total_ms` p50 4099.7 -> 2768.2/2838.4 and p95 4794.3 ->
  2858.5/2954.9. VRAM peak 4855 MiB of 12288 with both models resident.
- Files touched:
  - core/pyproject.toml — `onnxruntime>=1.31.0` -> `onnxruntime-gpu[cuda,cudnn]>=1.26,<1.27`;
    `[tool.uv] exclude-dependencies = ["onnxruntime"]` (uv then names onnxruntime-gpu alone); uv.lock
    regenerated (`uv sync --locked` exit 0; adds cuda-runtime/cufft/curand/nvjitlink, drops
    onnxruntime 1.31.0)
  - core/allice_core/voice/stt.py — `BEAM_SIZE: Final = 1` (used by `WhisperStt.transcribe`, still
    `vad_filter=True`, `condition_on_previous_text=False`); `_CUDA_DLL_SUBDIRS` extended with
    cuda_runtime/cufft/curand (the CUDA EP needs them; ctranslate2 did not) — `register_cuda_libraries`
    keeps its idempotence and return value
  - core/allice_core/voice/tts.py — `KOKORO_PROVIDERS`, `default_kokoro_factory` builds the session
    itself and uses `Kokoro.from_session`, falling back to the library constructor when the provider
    is absent or the session cannot be built (warning, degraded, never a hard failure);
    `SentenceChunker` gained `CLAUSE_MIN_WORDS`/`CLAUSE_MIN_CHARS`, `_CLAUSE_ENDS`, the `_released`
    counter, `_clause_boundary`/`_clause_worth_speaking` (first segment only, never across a sentence
    end); injectable `clause_min_words`/`clause_min_chars`
  - core/allice_core/voice/runtime.py — `register_cuda_libraries()` before `load_kokoro`;
    `_warm_sink()` from `reconcile` after the settings are applied (`_sink_warm` guard, best effort);
    `_sink_warm` reset when the device is re-pointed and when the sink is closed; disabling voice now
    closes the pre-opened sink
  - core/tests/voice/test_tts.py — 9 clause-rule tests (all four marks, short-clause fallback, first
    chunk only, no crossing a sentence end, injectable limits) + 4 factory tests (CUDA chosen,
    CPU-only build, session that cannot start, provider silently dropped)
  - core/tests/voice/test_stt.py — beam policy asserted through `BEAM_SIZE` + a pinned
    `BEAM_SIZE == 1` test
  - core/tests/voice/test_voice_runtime.py — 3 sink pre-open tests (once per device, none without a
    synthesis model, an unopenable speaker does not stop boot); `FakeSink.starts`; the disable test
    now asserts the stream is closed
  - core/README.md — beam size, the `onnxruntime-gpu`/factory/provider story, the clause first chunk,
    and the measured 5.3 numbers
- Decisions:
  - The provider list is named explicitly instead of letting kokoro-onnx resolve it: 0.6.1's own
    `resolve_providers()` uses *every* available provider, which on this wheel means
    `TensorrtExecutionProvider` first (engine building, cold-start cost). `CUDAExecutionProvider` then
    `CPUExecutionProvider` is the plan's intent and the CPU entry is what makes ORT drop CUDA
    gracefully instead of failing the turn.
  - A CUDA session that cannot initialise degrades, it does not lose synthesis: ORT drops a provider
    it cannot load, so the factory reuses that CPU session (no second 337 MB load) and
    `/voice/status` `ttsDetail` shows `CPUExecutionProvider` — the same evidence the gate reads, so a
    silent CPU run cannot be mistaken for a GPU one.
  - `_warm_sink` runs *after* `_apply_settings` (not immediately after `_ensure_models`), so the
    stream it opens is the device the settings just selected; the plan's "once, after the models are
    ready" still holds. It is skipped when no Kokoro graph is loaded — the speakers belong to the
    synthesis path, and that also keeps the offline suite hardware-free.
  - CLAUSE_MIN_WORDS=5 / CLAUSE_MIN_CHARS=32 (not the sentence rule's 3/24): the existing chunker
    tests (e.g. "That is **great** news, really good to hear." and "Hello there, this is Allice")
    pin that a 4-word/22-char first clause must *not* be chopped, and a first chunk that sounds
    clipped is a worse regression than 100 ms. The clause scan stops at the first sentence end, so
    it can never pull text across a sentence the sentence rule is about to release.
  - The clause rule is tracked by `_released` inside the chunker (not by the speak pipeline): the
    boundary decision belongs with the other boundary rules, and every later chunk keeps today's
    sentence rule exactly.
  - Sink warm-up is "attempt once", not "retry until it works": a broken device is reported by the
    turn that tries to speak, and re-opening it every 1 s tick would be audible work for nothing.
- Verified (real output from this working tree; `core/` unless noted):
  - `uv run python -c "import onnxruntime as rt; print(rt.__version__, rt.get_available_providers())"`
    -> `1.26.0 ['TensorrtExecutionProvider', 'CUDAExecutionProvider', 'CPUExecutionProvider']`;
    `uv sync --locked` -> exit 0.
  - Kokoro: `/voice/status` `ttsDetail` = `'kokoro 82m (54 voices, CUDAExecutionProvider,
    CPUExecutionProvider)'`; `load_kokoro` boot 3.2-3.3 s (was 3.9 s on CPU).
  - CPU fallback (scratch probe: the factory's CUDA branch forced off + `ONNX_PROVIDER=CPUExecutionProvider`,
    real `load_models` on the real cache): `vad: h_c`, `stt: whisper medium int8 on cuda`,
    `tts: kokoro 82m (54 voices, CPUExecutionProvider)`, `tts_error: None` — synthesis still loads on
    the CPU, warmup passes, and the degraded provider is what `/voice/status` reports. No hard
    failure path.
  - `uv run ruff check .` -> All checks passed. `ruff format --check .` -> 55 files already formatted.
    `mypy .` -> no issues in 53 source files. `pytest -q` -> ~~**381 passed**~~ **382 passed**, 5
    deselected in 22.8 s (was 364 — corrected 2026-10-26 09:53: one test was added after this entry
    was first written, the `9:30` clause guard below). `pytest -q -m gpu` -> **5 passed, ~~381~~
    382 deselected in 30.5 s**.
  - Root: `pnpm biome check .` -> 37 files, no fixes. `pnpm exec tsc --noEmit` -> exit 0.
    `pnpm vitest run` -> 10 files / 178 passed. `src-tauri/`: `cargo clippy --all-targets -D warnings`
    -> exit 0; `cargo test` -> 40 passed.
  - Handshake (scratch %APPDATA%, real models cache, `HF_HUB_OFFLINE=1`, `python -m allice_core.main`):
    exactly one stdout line `ALICE_PORT=56981` after 3318 ms, nothing else on stdout, `/health` 200,
    `/voice/status` `mode=ready sttReady=True ttsReady=True sttDevice=cuda tts=82m voices=54
    trigger=open-mic`, `/voice/latency` 200 `count=0`, CTRL_BREAK -> exit code 3.
  - **10-turn scripted run** (the node 5.2 harness, `%TEMP%`, uncommitted; real FastAPI app + real
    `VoiceRuntime`, real Silero VAD, real whisper medium int8 on CUDA, real Kokoro on CUDA, real
    speakers, WAV replay for the microphone, scripted 200 ms chat stub; open-mic turns):

    | turn (run 2) | eou_ms | stt_ms | llm_first_ms | tts_synth_ms | playback_start_ms | total_ms |
    | --- | --- | --- | --- | --- | --- | --- |
    | 1 a36f78b2 | 738.3 | 1565.3 | 213.4 | 312.4 | 43.4 | 2872.8 |
    | 2 c69c2568 | 691.4 | 1674.4 | 202.6 | 263.6 | 48.2 | 2880.3 |
    | 3 10ba8a5c | 710.5 | 1577.1 | 215.7 | 349.2 | 32.7 | 2885.2 |
    | 4 012b196d | 693.4 | 1661.8 | 212.1 | 262.2 | 8.8 | 2838.4 |
    | 5 d26fe745 | 722.7 | 1512.0 | 213.0 | 266.1 | 25.1 | 2738.9 |
    | 6 50d5bb2c | 708.2 | 1602.9 | 209.1 | 261.7 | 41.0 | 2822.9 |
    | 7 e8c42f97 | 709.6 | 1724.0 | 216.5 | 266.9 | 4.1 | 2921.1 |
    | 8 3b9e27f0 | 706.1 | 1594.4 | 206.8 | 272.1 | 33.8 | 2813.2 |
    | 9 b464a8d4 | 691.7 | 1736.8 | 215.1 | 267.0 | 44.3 | 2954.9 |
    | 10 163a6280 | 706.5 | 1564.8 | 202.7 | 263.3 | 18.9 | 2756.3 |

    `GET /voice/latency` -> `count=10 recorded=10 status={"ok":10} window=50`; `total_ms` **p50 2838.4 /
    p95 2954.9 (min 2738.9)**, `eou_ms` p50 706.5 / p95 738.3, `stt_ms` p50 1594.4 / p95 1736.8,
    `llm_first_ms` p50 212.1 / p95 216.5, `tts_first_ms` p50 511.7 / p95 597.6, `tts_synth_ms`
    p50 266.1 / p95 349.2, `playback_start_ms` p50 32.7 / p95 48.2. An earlier 10-turn run of the
    same harness gave `total_ms` p50 2768.2 / p95 2858.5, `stt_ms` p50 1584.4 / p95 1659.3,
    `tts_synth_ms` p50 260.2 / p95 292.6, `playback_start_ms` p50 13.7 / p95 44.7, `eou_ms`
    p50 707.2 / p95 724.9 — same verdicts on every gate.
  - Accuracy guard, `beam_size=1` vs the pre-change `beam_size=2` text (same model, same fixtures,
    two passes each, `language=None`): all three fixtures came back **byte-identical** —
    `speech_en.wav` `'He is Alice, a companion who lives on your computer.'` (832.9/797.5 ms ->
    696.3/703.6 ms), `speech_es.wav` `'Hola, esto es una prueba de reconocimiento de voz en español.'`
    (836.0/841.3 -> 748.9/747.7 ms), `utterance_pauses_en.wav` `'This is a longer test utterance.
    Please remember the red folder. Then close the window.'` (1063.8/1083.2 -> 955.8/978.0 ms).
    Zero word-level differences: no punctuation, casing or word change.
  - Lever-by-lever effect (node 5.2 baseline -> this pass): Kokoro CUDA `tts_synth_ms`
    1246.9-1369.2 -> 254.7-349.2 (first-clause first chunk included; a 41-char clause synthesises in
    ~106-114 ms vs ~385 ms for the whole 89-char sentence); `beam_size=1` `stt_ms` 1681.6-1932.3 ->
    1512.0-1736.8 (~10-12% on the live path, ~10-15% on a bare fixture call); pre-opened stream
    `playback_start_ms` 560.5 on turn 1 -> 43.4, warm turns 2.1-48.2 (unchanged from 11.9-45.1, i.e.
    the lever only ever fixed turn 1, exactly as the projection said).
  - `nvidia-smi --query-gpu=memory.used,memory.total` sampled every 5 s during the run: 4133 -> 4855
    MiB of 12288 (whisper medium int8 + Kokoro on CUDA resident); idle before the run ~730 MiB.
- Issues:
  - **`stt_ms.p95` misses its component gate: 1659.3 and 1736.8 against 1600.** The lever works
    (beam 2 -> 1 on the live path: 1682-1932 -> 1512-1737) but delivers ~10-12%, not the ~17% the
    node's projection assumed, so p50 sits at ~1590 and the slowest of ten turns crosses 1600. The
    remaining levers are the ones R-004 keeps out of this node: whisper `small` int8 (~-40% of
    `stt_ms`) or EOU 600-650 ms (~-100 ms); both need a new amendment. The user-facing gate is met
    with 245-341 ms of headroom, so this is a component-gate miss, not a turn-latency miss.
  - `eou_ms.p95` (738.3) and `tts_synth_ms.p95` (349.2, gate 350) are inside their gates by 11.7 and
    0.8 ms in run 2 — the machine is a noisy desktop and both are one noisy turn away from a miss.
    They are the measurement (EOU) and a synthesis pass whose length the reply itself decides, so
    neither can be tuned here without an amendment.
  - The CUDA EP's arena grows with use: VRAM 4133 -> 4855 MiB across ten turns (and 1369 -> 1925 MiB
    in a synthesis-only probe). Still under the 5.5 GB budget, but "bounded over hours" is not
    proven; capping it means arena options in the session, which this node does not own.
  - Kokoro's first `create_stream` after boot costs ~1.5-2x a warm one (396 ms vs 106-114 ms for the
    same clause in a probe; `KokoroTts.warmup()` exercises `create`, not the streaming path). It
    shows up as ~43 ms of `playback_start`/`tts_synth` jitter on turn 1 and is inside the gates, so
    it was left alone rather than adding a fifth change to the audio path.
  - `-D warnings`-clean and ~~381~~ **382**-passing (corrected 2026-10-26 09:53, same reason as
    above), but `test_barge_in.py::test_the_echo_tail_still_guards_the_open_microphone`
    timed out once in a full-suite run (a 3 s wall-clock wait on asyncio task scheduling) and passed
    on the next two runs including the final one: a pre-existing timing flake under load, not a
    behaviour change — no assertion of it was touched.
  - The three `gpu`-marked Kokoro tests now exercise the CUDA provider on this machine (they still
    skip on a CPU-only install); they passed in 27.6 s including the CUDA session build.
  - The scripted chat stub stands in for a real model (`llm_first_ms` 202.6-216.5 proves the bus and
    pipeline path, not a model's TTFT) — unchanged from 5.2, and the gate configuration is the same
    one Success Criterion 4 was amended to name.
  - Post-measurement edit (2026-10-26 09:53): the clause scan also skips a colon between digits, so
    `9:30` is never cut in half like a clause colon (one test added, hence 382). This landed after
    both 10-turn runs; the scripted reply those runs spoke contains no colon, so every number above
    is unaffected — the gates were re-run green afterwards (ruff, mypy, 382 passed, `-m gpu` 5
    passed).

## [2026-10-26 10:21] tester — 6.1: offline unit tests
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE
- Summary: Node 6.1 **PASS** (offline suite). The four files in `how:` do not all exist: `test_state_machine.py`
  and `test_vad.py` do; there is no `test_triggers.py` and no `test_tts_chunker.py` — those areas are covered
  by `test_loop.py` + `test_barge_in.py` + `test_voice_api.py` (trigger gating, PTT/open-mic, echo tail,
  barge-in, `/voice/listen`, `/voice/cancel`) and `test_tts.py` (sentence/clause chunker including mood-tag
  stripping). The default suite is hardware-, network- and model-load-free and every gate is green, twice.
- Files touched: none
- Decisions: none
- Verified (this run, real output):
  - `uv run pytest -q` -> **382 passed, 5 deselected in 25.42 s**, then again **382 passed, 5 deselected in
    30.41 s**; `uv run pytest -q --collect-only` -> `382/387 tests collected (5 deselected)`. The 5 are the
    `gpu` tests (3 `test_stt.py`, 2 `test_tts.py`), deselected by `addopts = "-ra -m \"not gpu\"
    --strict-markers"` (core/pyproject.toml:99).
  - `uv run pytest -q -m gpu` -> **5 passed, 382 deselected in 38.36 s** (RTX 3060, driver 621.01,
    onnxruntime 1.26.0 listing `CUDAExecutionProvider`) — the only run that needs the GPU/weights.
  - `uv run ruff check .` -> `All checks passed!`; `uv run mypy .` -> `Success: no issues found in 53 source
    files`; `pnpm biome check .` -> `Checked 37 files in 87ms. No fixes applied.`; `pnpm exec tsc --noEmit` ->
    exit 0; `pnpm vitest run` -> `10 passed (10) / 178 passed (178)`; `cargo fmt --check` -> exit 0;
    `cargo clippy --all-targets -- -D warnings` -> `Finished dev profile ... in 1.96s`, exit 0;
    `cargo test` -> `40 passed; 0 failed`, exit 0.
  - Removal proof: `rg -n -g '!src-tauri/target/**' "openwakeword|wakeword|WAKE_|wake_|allice\.onnx|
    hey_jarvis" core src src-tauri assets` -> no output, exit 1; `uv run python -c "... find_spec
    ('openwakeword')"` -> `openwakeword spec: None`; no `openwakeword`/`wakeword` match in core/pyproject.toml
    or core/uv.lock; `assets/` holds only `icons/` + `vad/silero_vad.onnx`.
  - Offline seams: `core/tests/conftest.py:17` closes pydantic-ai's model gate autouse
    (`override_allow_model_requests(False)`); no test calls `sounddevice`/`InputStream`/`OutputStream` (grep
    empty), `SoundDeviceSink` is built and its `_callback` called directly (test_tts.py:816-846); runtime/loop
    tests inject `source_factory`, `model_loader`, `assets_provider`, `FakeSink`/`LiveSink`, `FakeKokoro`,
    `FakeWhisper`; only `test_entrypoint.py` uses a socket and it is `127.0.0.1` on a child with hermetic
    `APPDATA` (voice disabled, captureRunning false). Writes in the suite go to `tmp_path`; no test writes to
    the real `%APPDATA%`. Proof by construction: with `ALLICE_MODELS_DIR=<empty temp dir>` +
    `HF_HUB_OFFLINE=1` the suite still ran **381 passed, 5 deselected, 1 failed**, and the single failure was
    the path check below, not a model load.
  - Sidecar contract (hermetic APPDATA child): exactly **one** `ALICE_PORT=59437` line; `/health` 200
    `{"ok":true,"version":"0.1.0","models":{"chat":...,"vision":...,"utility":...}}`; `/voice/latency` 200
    (`count:0, recorded:0, window:50`, all seven metrics present, `turns:[]`); `/voice/status` 200 disabled;
    `/audio/devices` 200 — `/voice/latency` disturbed none of them.
  - Area mapping (evidence): state machine IDLE→LISTEN→THINK→SPEAK→IDLE `test_state_machine.py:27`; EOU 700 ms
    `test_vad.py:69`; max-utterance 10 s `test_vad.py:104` + `utterance_overflow`
    `test_state_machine.py:127`; VAD gate/hysteresis `test_vad.py:32-128`; trigger gating
    `test_state_machine.py:57/69/78/188`, `test_loop.py:180/202/224/237/255/265/293`, `/voice/listen` +
    `/voice/cancel` `test_voice_api.py:281-327`, hotkey normaliser + request bytes + loopback round-trip
    `src-tauri/src/triggers.rs:515-668`, tray Listen item/check `src-tauri/src/tray.rs:112` +
    `triggers.rs:658`; chunker + mood tags `test_tts.py:198-350` (tag at :263); `PartialGate`
    `test_stt.py:230-261`; whisper ladder `test_stt.py:486-543`; Kokoro provider selection
    `test_tts.py:489-616`; percentiles + `GET /voice/latency` `test_latency.py:227-336`,
    `test_voice_api.py:420-520`.
- Issues:
  - One default-suite test is not hermetic w.r.t. the model cache: `test_stt.py::test_the_prefetch_check_reports_presence_without_the_network`
    asserts `prefetch_main(["--check","--dir",<tmp>]) == 0` while `--check` also reports Kokoro from the real
    cache, so on a machine that never prefetched Kokoro it fails `assert 1 == 0` (repro: point
    `ALLICE_MODELS_DIR` at an empty dir, run that test). It does not load a model and does not affect this
    machine's green run — fix is `--kind stt` (or `--tts-dir <tmp>`), which belongs to the builder.
  - Latent flake, not observed: `test_barge_in.py::test_the_echo_tail_still_guards_the_open_microphone` waits
    a real `asyncio.sleep(ECHO_TAIL_MS/1000)` (=250 ms) against the loop's real monotonic clock, unlike the
    injected-`FakeClock` version in `test_loop.py:237`; 10/10 isolated runs green here, but the builder logged
    one timeout in a loaded full run.
  - The named `test_triggers.py` / `test_tts_chunker.py` were never created; the coverage exists under other
    names (see mapping), so this is recorded as a naming divergence from `how:`, not a gap.

## [2026-10-26 10:45] tester — 6.2: live hardware exit check (real app, real mic, real mimo-v2.6-flash)
- Sub-plan: SP-3 (allice-voice-loop)
- Status: PARTIAL — the loop ran end to end on real hardware with a real `mimo-v2.6-flash` turn, but the
  **binding latency gate FAILS** (`total_ms` p95 **6750.0 ms** against 3200 over ten `status=ok` turns) and the
  **60 s echo test self-triggered twice**. Node 6.2 is **not** met; see Issues 1 and 3 for the two hard misses.
- Summary: Launched the real app (`pnpm tauri dev`, cargo dev build `target\debug\allice.exe`) with its own
  sidecar; a live catalog sync put 38 ids in `opencode.catalog.models`, `models.chat` was set to
  `mimo-v2.6-flash`, and all **25** `reply.start` events of the session named that model. Because no human was at
  the machine, the "user" was synthetic speech played out of the USB speakers into the **real webcam
  microphone** the app captures from (acoustic loop, not an injected frame source): ten turns transcribed,
  answered and spoken, two of them Spanish (`ef_dora`). Every step is classified below as witnessed / driven
  programmatically / not run.
- Files touched: none (this entry only; the repository is byte-identical to the start, `git status --short`
  unchanged; `%APPDATA%\Allice\settings.json` was backed up and restored — hash match verified).

- Hardware and routing (all names from `GET /audio/devices`):
  - input `MME::Microphone (2- GENERAL WEBCAM)` — the app's own capture device at 16 kHz
    (`captureRunning: true`, `droppedFrames: 0`, `capturedFrames: 2349` at the first status read).
  - output for the ten turns `MME::SteelSeries Sonar - Gaming (Ste` (headphone device; the mic does not hear it,
    measured: `speech_en.wav` through it gave peak 0.05 / rms 0.009 flat and uncorrelated with the clip).
  - output for the "user" voice, the echo test and the Spanish check `MME::Speakers (USB  AUDIO  )` — audible to
    the mic: playing `speech_en.wav` (peak 0.824 / rms 0.078) gave **peak 0.341 / rms 0.041 and 144 20-ms frames
    above 0.01** (of 300 in the 6 s probe) at the mic, envelope-correlated with the clip. Probed seven input
    devices first; the webcam mic was the only one that heard the room.
  - GPU: RTX 3060 12 GB, driver 621.01, `onnxruntime 1.26.0` with `CUDAExecutionProvider`.

- Per-step record (criterion → result → what actually ran):

| # | Step / criterion | Result | How it was driven |
|---|---|---|---|
| 1 | Real app boots; handshake; `/health`; `/voice/status` (`sttDevice: cuda`, `CUDAExecutionProvider`); models resident | PASS, handshake **indirect** | `pnpm tauri dev` → `allice.exe` + one sidecar tree (`python.exe` 18396 → uv `python.exe` 23400), one listening socket on 127.0.0.1:**60277**; `/health` 200 `{"ok":true,...,"models":{"chat":"mimo-v2.6-flash",...}}`; status `mode ready sttDevice cuda sttComputeType int8 ttsDetail "kokoro 82m (54 voices, CUDAExecutionProvider, CPUExecutionProvider)" captureRunning true triggerMode open-mic`. The `ALICE_PORT=` line itself is owned by the Rust supervisor (piped stdout) and is **not observable** in an app run — the handshake is witnessed only through the app reaching `/health` on the port it learned. Models were resident before the first turn (turn 1: `playback_start_ms 2.4`, `stt_ms 1309.8` — no load in the turn; the pre-opened sink is the R-004 lever working). |
| 2 | Ten real turns, real model, `count ≥ 10 ok`, per-mark breakdown | Count **PASS (10/10 ok)**; gate **FAIL** | Ten WAVs (8 English SAPI questions + `speech_es.wav` ×2) played into the USB speakers; the app's open-mic VAD opened every turn with **no keyboard input and no trigger call**. ~~`/voice/latency` after the block: `count 10 recorded 10 status {"ok": 10}`~~ — **corrected 2026-10-26 10:55** from the saved payload: after the block `/voice/latency` read `count 11 recorded 12 status {"ok": 11, "failed": 1} window 50` (the ten protocol turns plus one earlier smoke turn and one startup `failed` turn); the ten protocol turns are the gate window and are tabulated below. |
| 2b | Spanish utterance; Spanish voice speaks Spanish | PASS | Both `speech_es.wav` turns: `transcript.final "Hola, esto es una prueba de reconocimiento de voz en español."`, Spanish reply deltas, `tts.start voice "ef_dora"`. Audible proof: the 60 s echo capture (Spanish previews, `ef_dora`) transcribed back by whisper as `Hola soy allice, así suena mi voz` — the voice speaks Spanish. |
| 3a | Global hotkey while the app is **not** focused | PASS — **driven programmatically** (real OS input, no human hand) | Notepad forced foreground (`SetForegroundWindow`, title verified `Untitled - Notepad`), then `keybd_event` Ctrl+Shift+Space (the Win32 input path `RegisterHotKey` sees). `/voice/status` `idle → listening`; foreground stayed Notepad; `POST /voice/cancel` returned `{"state":"idle"}`. Not a human keypress and no spoken turn was attached to it. |
| 3b | Tray "Listening" toggle | **NOT RUN as a click** — equivalent command only | UI Automation exposes no tray element for the app: the `Shell_TrayWnd` tree holds 10 panes with an **empty** `User Promoted Notification Area`, no "Notification Chevron", and the hidden `NotifyIconOverflowWindow` (hwnd 65832, `visible=False`) has no `ToolbarWindow32` child. A blind click on the taskbar raised no flyout, so no icon could be right-clicked. Instead the exact command the tray handler calls: `POST /voice/listen` → `{"state":"listening"}` → `POST /voice/cancel` → `{"state":"idle"}`. **This is not a tray click.** |
| 3c | One hands-free open-mic turn, no keyboard input | PASS | All ten turns; `pushToTalk:false`, `triggerMode:"open-mic"`, `voice.state listening` preceded every `transcript.final`, and the injecting script only plays audio (no keyboard, no `/voice/listen`). |
| 4 | 60 s of TTS on speakers, open-mic active → **no self-turn** | **FAIL** | Output switched to the USB speakers (documented toggle), 24 × `POST /voice/preview` over 59.5 s (the Spanish sample, `ef_dora`, ~2.4 s each ≈ continuous audio), mic recorded the whole window at peak **0.208** / rms 0.034 with **2295 of 2999** 20-ms frames > 0.01 — the mic really heard Allice. `/voice/latency` `recorded 12 → 14`: **two self-triggered turns**, `transcript.final "Habréis entendido que... Hola, soy Aguilte, así suena mi voz. Hola, soy Aguilte, así suena mi voz. ..."` and `"Hola soy Agyce, así suena mi voz."` — Allice transcribed herself (whisper's own mishearing of her name is irrelevant; the sentences are her preview text). The cascade continued after the window (two more turns recorded `barged-in` at VAD 0.97/0.84 from her own playback). |
| 5 | Barge-in: speak over a long reply → playback stops, turn `barged-in`, ≤300 ms, no residual audio | Functional **PASS**, timing **FAIL** (0.54 / 0.58 s measured acoustically) | Allice on the headphone device (inaudible to the mic), the interrupting voice on the USB speakers, so the trigger is unambiguously the user. Run 1 (q7): `speaking` 10:39:18.855 → user clip starts → last `tts.rms` 10:39:20.409, `tts.end` + `voice.state listening` 10:39:20.419 → record `status "barged-in"`, `detail "barge-in at vad 1.00"`; **0.539 s** from the play call to the state flip. Run 2 (q9): **0.579 s**, `vad 0.99`, `barged-in`. No `tts.rms`/`tts.chunk` after `tts.end` for either turn (no residual audio); the next turn started cleanly. The internal stop is 10 ms after the last device block; the 0.54-0.58 s is dominated by MME capture buffering + the 96 ms VAD start gate + 50 ms polling, i.e. **not** the ≤300 ms the criterion asks for as a user-perceived number on this device pair. |
| 6 | VRAM ≤5.5 GB with whisper + Kokoro resident | PASS | `nvidia-smi --query-gpu=memory.used,memory.total`: **3092-3102 MiB of 12288** idle with both models resident; **3829 MiB** peak sampled every second during a turn (Kokoro on `CUDAExecutionProvider`). |
| 7 | Cleanup, no orphans, repo unchanged | PASS | `taskkill /T` on the app (graceful Quit was not used — no human to click it); afterwards `allice.exe`/`python.exe`/`node.exe`/`cargo.exe`: **none**, 127.0.0.1:60277 only `TIME_WAIT`, GPU back to **760 MiB**. `git status --short` identical to the pre-run list. |

- Ten-turn latency table (`GET /voice/latency`, nearest-rank p50/p95 over the ten `status=ok` turns):

| turn | clip | status | eou_ms | stt_ms | llm_first_ms | tts_synth_ms | playback_start_ms | total_ms |
|---|---|---|---|---|---|---|---|---|
| 1 | q2 (en) | ok | 728.1 | 1532.4 | 2656.3 | 635.5 | 25.5 | 5577.8 |
| 2 | q3 (en) | ok | 836.0 | 1139.5 | 1941.8 | 625.5 | 29.0 | 4571.9 |
| 3 | q4 (en) | ok | 819.5 | 1306.0 | 1555.9 | 341.7 | 31.9 | 4054.9 |
| 4 | speech_es (es) | ok | 743.9 | 1723.9 | 1817.8 | 1616.3 | 29.1 | 5931.0 |
| 5 | q5 (en) | ok | 838.7 | 1310.0 | 2440.3 | 1161.9 | 5.0 | 5755.9 |
| 6 | q6 (en) | ok | 803.9 | 1345.2 | 1667.4 | 343.9 | 27.2 | 4187.7 |
| 7 | q7 (en) | ok | 792.0 | 1469.0 | 1688.2 | 758.9 | 31.1 | 4739.2 |
| 8 | q8 (en) | ok | 806.5 | 1389.9 | 3903.9 | 624.3 | 25.4 | 6750.0 |
| 9 | q1 (en) | ok | 852.7 | 1413.3 | 1495.0 | 413.1 | 2.6 | 4176.8 |
| 10 | speech_es (es) | ok | 825.1 | 1728.8 | 2930.5 | 1219.8 | 20.3 | 6724.5 |

  p50 / p95: `eou` 806.5 / **852.7** (gate 800 — **breach +52.7**), `stt` 1389.9 / **1728.8** (gate 1850 —
  pass), `llm_first` 1817.8 / 3903.9 (real model, reported beside the gate), `tts_synth` 625.5 / **1616.3**
  (gate 500 — **breach**), `playback_start` 25.5 / **31.9** (gate 80 — pass), `total` 4739.2 / **6750.0**
  (gate 3200 — **miss by 3550 ms**). Arithmetic checks per turn (`total ≈ eou + stt + tts_first`; e.g. turn 9
  852.7+1413.3+1910.7 = 4176.7 vs 4176.8) — the marks are coherent, so this is not an instrumentation artefact.
  Counterfactual for R-004's gate configuration (replace each turn's real `llm_first` with a 200 ms scripted
  think, everything else unchanged): **p95 4313.2 / p50 3046.1 — still over 3200**, because real model prose
  makes `tts_synth` 1616 ms and the acoustic EOU 853 ms. Node 5.3's 2954.9 was therefore specific to its fixed
  scripted reply, not a property of the pipeline with live text.
  The endpoint's own final reading over its whole window (16 `ok` turns, newest-first) is **`total` p95 9075.9 /
  p50 5755.9**, `eou` p95 926.7, `stt` p95 8571.6 (that maximum is a `preview`-cancelled turn, which is why the
  ten-turn block above is the cleaner gate window), `tts_synth` p95 1616.3, `playback_start` p95 34.2 — same
  verdict either way.
- Session turn counts (`/voice/latency`, `recorded 32`): `ok 16`, `failed 11`, `barged-in 4`, `cancelled 1`.
  The 11 `failed` were open-mic turns with `detail "no speech recognised"` triggered by room audio between
  planned steps (roughly one every 30-60 s), plus one `cancelled` from a `/voice/listen` I issued while a turn
  was already speaking.
- Issues:
  1. **The binding gate is not met on real model output: `total_ms` p95 6750.0 ms vs 3200.** R-004's four
     levers are in and the two per-mark regressions are not them: `stt` 1728.8 (≤1850) and
     `playback_start` 31.9 (≤80) hold. The two that break are the **real model's TTFT** (`llm_first` 1495-3904 ms,
     median 1818) and **`tts_synth` 1616 ms p95 against the 500 ms diagnostic** — the Spanish `ef_dora` turns
     (1219.8, 1616.3) and long English sentences (1161.9, 758.9) mostly fall back to a whole-sentence first
     chunk, because `_clause_worth_speaking` needs the text before the first `, ; : —` to clear
     `CLAUSE_MIN_CHARS 32` **or** `CLAUSE_MIN_WORDS 5` (a 3-word clause like "De nada," does not) and a
     sentence with no such mark has no clause boundary at all. With
     the scripted 200 ms think the same turns give p95 4313.2, so **even in the gate configuration this run
     misses 3200** — node 5.3's green does not transfer to real text. Node 6.2 must stay `[!]`; re-sizing the
     gate or moving EOU/tts thresholds is a planner amendment, not a tester action.
  2. **`eou_ms` p95 852.7 breaches the 800 ms diagnostic** (builder 738.3, measured with no capture device in
     the path). The acoustic route adds input buffering plus a room reverb tail, which stretches the observed
     "700 ms of silence". Per R-005 this is an ISSUE, not a node failure, but it is a second, independent signal
     that the EOU constant does not survive a real microphone.
  3. **The echo guard does not cover audio played outside `SPEAK`: 2 self-triggered turns in 60 s on speakers.**
     `/voice/preview` plays while the loop is `idle`, so neither `ECHO_TAIL_MS` (post-speak) nor
     `ECHO_BARGE_IN_THRESHOLD` (during speak) applies, and open-mic VAD turns her own voice into a user message.
     With speakers the same guard also self-barges during `SPEAK`: two turns finished `barged-in` at VAD
     0.97/0.84 with no user present. The plan's mitigation is "headphones recommended" plus PTT as fallback —
     all ten measured turns were run that way (output on the headphone device) for exactly this reason. Real
     speaker users will loop.
  4. **Barge-in is functionally right (status `barged-in`, audio stops on the next device block, no residual) but
     the user-perceived latency measured 0.539 s / 0.579 s, not ≤300 ms.** The loop's own cancel path is ~1 ms
     (audio stops 10 ms before the state flip); the rest is the 96 ms VAD start gate plus MME capture buffering
     and the 50 ms status poll. Measured end-to-end, as a user would feel it, the 300 ms criterion is missed on
     this device pair (WASAPI would not open the webcam mic at 16 kHz — `Invalid sample rate`, so MME is the only
     working route here).
  5. **Open-mic false turns**: 11 `failed` turns with `no speech recognised` in ~20 minutes of idle listening,
     plus one turn that transcribed unrelated room speech (`"It's fine, it's fine. That's what some of you guys
     are doing."`). No wake word means room audio is unfiltered (the R-003 risk), and the cheapest fix (a
     confidence/length floor before starting `THINK`) is not in this node.
  6. **`POST /voice/preview {"voice":"ef_dora"}` returned `af_heart` with
     `note "voice 'ef_dora' cannot speak en; using af_heart"`** after an English turn had set the pipeline
     language — the preview ignores the requested voice's own language and resolves against the last spoken
     language. The Voice tab's "Preview this voice" is therefore wrong right after a turn in another language.
     (Turn-time voice routing is correct: both Spanish turns used `ef_dora` from Whisper's detected language.)
  7. ~~One turn's reply carried a mojibake delta `"dY?dY?? "` (turn 1, `mimo-v2.6-flash`) that reached the
     sentence chunker; the mood tag was still stripped (`reply.mood happy 0.6`). Model/gateway encoding noise,
     not reproducible in the other 24 turns — recorded because it was spoken.~~ **Not an issue — withdrawn
     2026-10-26 10:52**: the delta was the 🇫🇷 flag emoji (`"🇫🇷 "`, bytes `f0 9f 87 ab f0 9f 87 b7`) in the
     answer "Paris is the capital of France 🇫🇷"; only the Windows console rendered it as `dY?dY??`. Read back as
     UTF-8 from the event log, every Spanish transcript and every delta is clean (`español`, `así`, `Habréis`).
     No encoding defect, and nothing spurious was spoken: the mood tag was stripped and `reply.mood happy 0.6`
     was published separately. The same console rendering made the Spanish quotes in this entry look corrupted
     until they were re-read from the log bytes (corrected above).
  8. Not witnessed at all (no human at the machine): a human keypress, a human speaking, a tray click, and
     "hear the reply" by ear. The app's output ran into the headphone device for the latency block, so the
     replies were not audible to the microphone and no recording of them exists; the evidence for "audio left
     the device" is the `tts.rms` stream from the PortAudio callback (50 ms cadence) and the audible Spanish
     previews captured in the echo test. The tray item is the one acceptance step this run could not drive even
     programmatically.
  9. The `ALICE_PORT=` handshake line is not observable in an app run (the supervisor pipes the child's stdout),
     so step 1's handshake evidence is indirect. A standalone sidecar run would be needed for the literal line;
     not run here to avoid a second process on the microphone.

## [2026-10-26 12:10] builder — 5.4: live-hardware defect fixes from the 6.2 run
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE — all five fixes are in with unit coverage and the **live re-measurement passes the amended
  gate**: `pipeline_ms` p95 **3138.1 ms** / p50 2792.5 against ≤3600 over ten `status=ok` turns with real
  `mimo-v2.6-flash` reply text and the machine's own microphone. The 60 s speaker echo test with previews
  inside the window left `recorded` **unchanged** (0 self-turns), the preview answered
  `{"voice":"ef_dora","language":"es","note":null}`, and the loop-owned barge-in measured **46 ms**.
- Summary: Implemented the five fixes node 5.4 prescribes (`SpeechPlayer.on_playback` → `VoiceRuntime` →
  `VoiceLoop.note_playback`; preview resolved against the requested voice's own language; Spanish G2P warm-up
  + a bounded phoneme cache; first-clause/first-soft-cut shaping; `PROCESSOR_BATCH_FRAMES` 1 + the hysteresis
  dead band counting toward EOU silence), then re-ran the 6.2 protocol on real hardware. The live run found one
  further first-chunk defect the `accept:` catches but the `how:` does not name — a short opening sentence
  ("¡Hola!") hid the next sentence's comma, so the first chunk fell through to the 60-char soft cut and still
  cost 3.1 s of audio in one synthesis pass — so `_clause_boundary` now skips sentence ends that are too short
  to speak. That refinement is what took the Spanish `tts_synth` from 1106.4/1246.3 (run 1) to 370.5/551.5
  (run 2; 6.2 measured 1219.8/1616.3).
- Files touched:
  - `core/allice_core/voice/tts.py` — `SpeechPlayer.__init__(on_playback=...)` + `"start"`/`"end"` reporting
    (`end` after `sink.abort`, so `preview` inherits it); `FIRST_CLAUSE_MIN_WORDS/CHARS`,
    `FIRST_CHUNK_SOFT_CHARS`, `PHONEME_CACHE_ENTRIES`; `SentenceChunker` first-chunk cap and clause scan;
    `KokoroTts.phonemes` `OrderedDict` cache; `KokoroTts.warmup` builds and exercises the `es` G2P.
  - `core/allice_core/voice/loop.py` — `note_playback(kind)`, `_playback_active`/`_playback_ended_at`,
    rewritten `_is_echo`, module/docstrings.
  - `core/allice_core/voice/runtime.py` — `on_playback=self._note_playback` in `_build_pipeline`,
    `VoiceRuntime._note_playback`, `PROCESSOR_BATCH_FRAMES` 8 → 1 with the comment.
  - `core/allice_core/voice/vad.py` — `DEADBAND_WEIGHT = 0.5` and the dead-band accumulation in `VadGate.process`
    (`SPEECH_END_SILENCE_MS` 256 and `EOU_SILENCE_MS` 700 untouched).
  - `core/allice_core/voice/speech.py` — `preview` → `_preview_voice` resolving
    `resolve_voice(default=requested, spoken_language=voice_language(requested), ...)`; `_resolve_voice()` no
    longer takes a voice; no-arg preview resolves the configured voice with `spoken_language=None`.
  - `core/tests/voice/{test_tts,test_loop,test_speak,test_vad,test_voice_runtime}.py` — new/extended cases
    (see "unit coverage" below).

- **What changed, per defect (unit coverage named):**
  1. **Echo, every playback path.** `SpeechPlayer` reports `"start"`/`"end"` on `on_playback` for `speak` and
     therefore `preview`; `VoiceRuntime._note_playback` forwards to the loop, which looks the driver up at call
     time (the loop is built after the pipeline). New `test_loop.py::test_a_preview_playing_swallows_an_open_mic_start`,
     `…::test_the_tail_after_a_preview_drops_echo_then_hears_the_user`,
     `…::test_reported_playback_does_not_swallow_a_barge_in`; `test_tts.py::test_every_playback_path_reports_its_boundaries_to_the_listener`,
     `…::test_a_stopped_playback_still_reports_its_end`; `test_voice_runtime.py::test_the_player_reports_playback_to_the_running_loop`.
  2. **Preview language.** `test_speak.py::test_preview_speaks_without_a_turn_and_reports_the_fallback` now
     covers the "English turn, then `ef_dora`" case (its old expectation was the bug: an unavailable Spanish
     voice fell back to the English default).
  3. **Warm G2P + cache.** `test_tts.py::test_loading_warms_the_spanish_g2p_once`,
     `…::test_a_machine_without_espeak_still_loads`, `…::test_one_g2p_per_language_and_a_cache_in_front_of_it`,
     `…::test_the_phoneme_cache_is_bounded_and_keeps_the_newest`.
  4. **First-chunk shaping.** `test_tts.py::test_a_short_first_clause_starts_audio_now` ("De nada,"),
     `…::test_a_short_opening_sentence_does_not_hide_the_next_clause` (the real 6.2 "¡Hola! Perfecto, …"),
     `…::test_an_unpunctuated_first_sentence_is_cut_before_it_grows_long`, `…::test_a_short_unpunctuated_text_still_waits_for_its_sentence`,
     `…::test_the_soft_cut_is_the_first_chunk_only`, `…::test_a_real_62_first_sentence_stays_short` (Paris/🇫🇷).
  5. **EOU on a real microphone.** `test_vad.py::test_the_hysteresis_band_counts_toward_the_eou_silence` replaces
     the old "freezes the silence timer" pin (10 frames × 32 ms × 0.5 = 160 ms; `speech_end` at 512 ms of wall
     time, `end_of_utterance` at 1408 ms, i.e. 704 ms of weighted silence).

- **Local gates (quoted, final tree):**
  - `core/`: `uv run ruff check .` → `All checks passed!`; `uv run mypy .` → `Success: no issues found in 53 source files`;
    `uv run pytest -q` → `398 passed, 5 deselected in 22.97s`; `uv run pytest -q -m gpu` → `5 passed, 398 deselected in 27.55s`
    (the real Kokoro warm-up now builds and exercises the real `EspeakG2P("es")` — it passes).
  - root: `pnpm biome check .` exit 0; `pnpm exec tsc --noEmit` exit 0; `pnpm vitest run` → `10 passed (10)` files,
    `178 passed (178)`.
  - `src-tauri/`: `cargo fmt --check` exit 0; `cargo clippy --all-targets -- -D warnings` exit 0;
    `cargo test` → `40 passed; 0 failed`.

- **Live re-measure — setup.** Standalone sidecar this time (`uv run python -m allice_core.main` from `core/`,
  settings read from `%APPDATA%\Allice\settings.json`, scratch harness in `%TEMP%` only), so the literal handshake
  was observable: stdout carried exactly one `ALICE_PORT=49457` line (the 6.2 run's issue 9 left this indirect).
  A live catalog sync (same endpoint the app's sync action uses) returned HTTP 200 / 38 ids with
  `mimo-v2.6-flash` present; `models.chat` was set to it and **all 13 `reply.start` events of the session named
  `mimo-v2.6-flash`**. `/voice/status`: `mode ready`, `sttDevice cuda`, `sttComputeType int8`,
  `ttsDetail "kokoro 82m (54 voices, CUDAExecutionProvider, CPUExecutionProvider)"`, `triggerMode open-mic`,
  input `MME::Microphone (2- GENERAL WEBCAM)`. Kokoro + whisper resident before the first turn
  (`kokoro loaded … in 3557 ms`, which now includes the ~1.3 s `es` G2P warm-up).
  Method as in 6.2: ten SAPI questions (8 en + 2 × `speech_es.wav`) played out of the USB speakers into the
  webcam microphone; Allice's own output on the `MME::SteelSeries Sonar - Gaming` headphone device so her voice
  does not re-enter the mic. **Why not the room speakers for the ten turns:** open-air playback during `SPEAK`
  still self-barges above `ECHO_BARGE_IN_THRESHOLD` (no AEC — R-006 defers it), and 5.4 does not change that
  rule; the speakers are exercised by the echo acceptance below, which is the criterion that owns them.

- **Live re-measure — the ten `status=ok` turns** (`allice_turns_run2.json` / `allice54_latency_10turns.json`;
  the block read `count 10 / recorded 10 / {"ok": 10}` the moment it finished; the snapshot a minute later read
  `count 10 / recorded 12 / {"ok": 10, "failed": 2}` — the two `failed` are ambient-noise turns that arrived
  after the block and are not part of the window):

  | turn | clip | status | eou_ms | stt_ms | llm_first_ms | tts_synth_ms | playback_start_ms | total_ms | pipeline_ms |
  |---|---|---|---|---|---|---|---|---|---|
  | 1 | q2 (en) | ok | 726.7 | 1630.9 | 3734.9 | 614.0 | 39.6 | 6746.2 | 3011.3 |
  | 2 | q3 (en) | ok | 789.9 | 1297.2 | 1373.7 | 363.6 | 15.4 | 3839.9 | 2466.2 |
  | 3 | q4 (en) | ok | 798.7 | 1412.2 | 1851.9 | 366.1 | 33.3 | 4462.3 | 2610.4 |
  | 4 | speech_es | ok | 790.6 | 1829.5 | 3789.2 | 370.5 | 41.9 | 6821.7 | 3032.5 |
  | 5 | q5 (en) | ok | 792.6 | 1525.8 | 1857.3 | 295.2 | 29.3 | 4500.2 | 2642.9 |
  | 6 | q6 (en) | ok | 804.7 | 1533.2 | 3033.8 | 305.3 | 16.4 | 5693.5 | 2659.7 |
  | 7 | q7 (en) | ok | 791.8 | 1559.7 | 1895.3 | 547.3 | 38.7 | 4832.9 | 2937.6 |
  | 8 | q8 (en) | ok | 801.2 | 1617.6 | 4905.9 | 611.4 | 51.3 | 7987.5 | 3081.6 |
  | 9 | q1 (en) | ok | 762.1 | 1525.7 | 2750.0 | 484.0 | 20.7 | 5542.5 | 2792.5 |
  | 10 | speech_es | ok | 835.2 | 1728.9 | 6398.3 | 551.5 | 22.6 | 9536.4 | 3138.1 |

  p50 / p95 (nearest rank, n = 10): `pipeline_ms` **2792.5 / 3138.1** (gate ≤3600 — **PASS**, 462 ms / 13% under);
  `total_ms` 5542.5 / 9536.4 (product context only); `llm_first_ms` **2750.0 / 6398.3** (reported beside the gate,
  never inside it — see ISSUE 2); `eou_ms` 791.8 / **835.2** (diagnostic ≤850 — pass, 14.8 ms of headroom);
  `stt_ms` 1533.2 / **1829.5** (≤1850 — pass); `tts_synth_ms` 370.5 / **614.0** (≤900 — pass; 6.2 measured
  625.5 / 1616.3 and the two Spanish turns were its p95); `playback_start_ms` 29.3 / **51.3** (≤80 — pass).
  The two Spanish turns' `tts_synth` are 370.5 and 551.5, i.e. the cold `EspeakG2P` term is gone (run 1, same
  code except the clause-scan refinement, still measured 1106.4 and 1246.3 on them; 6.2 measured 1219.8/1616.3).

- **First-chunk evidence on the ten real replies.** Replaying the logged `reply.delta` streams through the shipped
  `SentenceChunker` gives these first segments (chars): 43 ("I can't check your local weather from here,"),
  16 ("Lavender, amber,"), 16 ("Four — easy one."), 16 ("¡Hola! Perfecto,"), 13 ("Hello there —"),
  37 ("Thursday — the best one for momentum,"), 29 ("Try 25 minutes of deep focus,"),
  58 ("Jupiter — it's so big that all the other planets could fit"), 22 ("Paris — city of light,"),
  27 ("¡Hola! Te escucho perfecto,") — **max 58 ≤ `FIRST_CHUNK_SOFT_CHARS` 60**, and every later segment is on
  the unchanged sentence rule.

- **Echo — criterion 5a, the exact 6.2 failing case.** Output switched to `MME::Speakers (USB  AUDIO  )`,
  open-mic active, 21 × `POST /voice/preview` over **59.5 s** (continuous audio, no errors), microphone recorded
  for the whole window: peak **0.1970**, rms **0.0318**, **2710 of 2999** 20-ms frames above 0.01 — she was
  plainly audible. `/voice/latency`: `recordedBefore 12 → recordedAfter 12`, `newTurns []`. **Zero turns started
  by her own playback**, where 6.2 recorded two (`recorded 12 → 14`) plus two later `barged-in` turns.
  (Two `failed` ambient-noise turns had been recorded before the window; none inside it.)

- **Preview language — live.** After the English turns, `POST /voice/preview {"voice":"ef_dora"}` returned
  `{'voice': 'ef_dora', 'language': 'es', 'note': None}` twice (2642.4 ms and 2398.8 ms wall, i.e. the ~2.4 s
  Spanish sample), and the no-arg preview returned `{'voice': 'af_heart', 'language': 'en-us', 'note': None}`.
  6.2 returned `af_heart` with `note "voice 'ef_dora' cannot speak en; using af_heart"` for the same request.

- **Barge-in — criterion 5b (loop-owned) and 5c (reported).** Allice on the headphone device, a question played
  into the room speakers, the user clip 1 s into `speaking`: last `tts.rms` at monotonic 14527.425 →
  `tts.end` 14527.471 = **46 ms** (≤300), no `tts.rms`/`tts.chunk` afterwards for that turn (0 events after
  `tts.end`), turn `barged-in`, `detail "barge-in at vad 0.98"`. User-perceived (clip start → `voice.state
  listening`) **0.627 s**, recorded as 5c and not gated — it is MME input buffering + the 96 ms VAD start gate +
  the 50 ms status poll, which R-006 assigns to device latency.

- **VRAM.** `nvidia-smi --query-gpu=memory.used,memory.total`: **3012 MiB / 12288** with whisper + Kokoro
  resident and idle; **3140 MiB** peak over 80 samples (~0.5 s cadence) across a full turn (the 6.2 run's 1 s
  cadence saw 3829 MiB) — both ≤5.5 GB. After shutdown the GPU returned to **758 MiB**.

- **Cleanup.** Settings were backed up before the run and restored afterwards (source and destination **SHA-256
  match**, `voice.enabled:false`, original device pair, `models.chat` back to `glm-5.3-flash`, catalog empty);
  sidecar, SSE recorder and the scratch samplers were stopped, and afterwards no `python`/`uv`/`node`/`allice`
  process remains and neither test port (49457, 65177) is listening; `git status --short` is identical to the
  pre-run list (no file outside `core/allice_core/voice/` and `core/tests/voice/` changed).

- **Decisions:**
  - **Echo guard discrimination rule (justified because it is timing-sensitive).** A `speech_start` is dropped
    when the **player** says audio is leaving the device *and* the loop is not `speaking`, **or** when it lands
    within `ECHO_TAIL_MS` (250 ms) of the last playback end (the later of the player's `end` and `speak_done`,
    the latter kept for the silent pipeline). In `speaking` the reducer's `ECHO_BARGE_IN_THRESHOLD` still owns
    the decision, so a person above 0.8 still barges in (live: 46 ms at vad 0.98 while the player reported
    playback). The guard cannot swallow a legitimate turn: the window is bounded (250 ms) and starts at the
    device's actual silence; manual triggers are never dropped. Residual, stated: a user who starts speaking
    *during* playback is ignored (no AEC — R-006), and if they are still speaking when the tail expires no new
    `speech_start` fires (the VAD is already in speech), which is the same pre-existing behaviour as the 2.2.5
    tail.
  - **`_clause_boundary` skips a sentence end that is not worth speaking.** The `how:` says the clause scan
    stops at the first sentence end; measured, that hid the comma after "¡Hola!" and left the first chunk on the
    60-char soft cut (3136 ms of audio in one synthesis pass, `tts_synth` 1106.4). The `accept:` requires
    `tts_synth_ms p95 ≤900`, so the scan now continues past a short sentence end (the one the sentence rule is
    *not* going to release anyway). Later segments are untouched.
  - **The first-chunk cap wins over a boundary beyond it.** A sentence end past `FIRST_CHUNK_SOFT_CHARS` does
    not release a longer first segment; otherwise a single-delta long sentence could never satisfy
    `first segment ≤ 60` (measured on the Paris/🇫🇷 reply). Clauses/sentence ends *inside* the cap keep priority.
  - **Warm-up failure is logged, not swallowed.** Instead of a bare `contextlib.suppress(Exception)` the warm-up
    uses `try/except Exception: logger.warning(...)`: espeak-less machines still load (English unaffected) and
    the failure stays visible at boot, which is the parenthetical's intent.
  - **Legacy constants kept.** `CLAUSE_MIN_WORDS/CHARS` (5/32) stay exported with a comment marking them
    superseded, so the 5.3 pins keep their meaning; `SentenceChunker`'s injectable `clause_min_*` args now
    default to `FIRST_CLAUSE_MIN_*`, and `first_chunk_soft_chars` is validated (`>= min_chars`).
  - **Unit tests updated where the node's own change contradicts old pins.** The first-clause bar necessarily
    changes two chunker expectations (a comma now ends the first chunk) and one preview test that had encoded
    the bug; the dead-band test replaces the old "freezes the clock" pin. Everything else in `tests/voice` is
    byte-identical.

- **Issues:**
  1. **The room was not quiet for the whole session.** Between 11:44 and 11:48 the webcam mic carried real
     speech (a Spanish sentence was transcribed: "está al menos 40 minutos…"), so the first pass recorded two
     `barged-in` turns at VAD 0.81/0.86 with no injected clip and several `failed` ambient turns. Run 2 (the
     table above) ran in a quiet stretch and every one of its ten turns is `ok`; two `failed` ambient turns
     arrived after the block, before the echo window. The tester should still start the 60 s echo window in a
     quiet room — an unrelated voice would fail 5a for reasons the guard cannot control.
  2. **`llm_first_ms` p50 2750.0 / p95 6398.3, above the R-006 observation band (p50 ≤2500 / p95 ≤5000).**
     One turn (turn 10, Spanish) is 6398.3 ms; model id `mimo-v2.6-flash`, hosted TTFT, non-binding per R-006 —
     recorded as this ISSUE, not a gate failure. It is also why `total_ms` p95 is 9536.4 while `pipeline_ms`
     p95 is 3138.1: the split is doing its job.
  3. **`eou_ms` p95 835.2 is inside ≤850 by 14.8 ms.** The dead band at half weight is the lever (the 650 ms
     threshold stays an R-006 option and was not touched); a room with a longer tail could breach again.
  4. **VRAM peak sampling is cadence-bound.** 3140 MiB at ~0.5 s intervals here vs 3829 MiB at 1 s intervals in
     6.2; both are under the 5.5 GB ceiling, but the figure is a sample, not an allocation trace.
  5. **Barge-in user-perceived latency (5c) is 0.627 s on this MME-only webcam mic**, ~46 ms of which is the
     loop. WASAPI/WDM-KS capture remains the named, deferred option.
  6. **The guard does not fix self-barge-in during an open-air `SPEAK`** (a real speaker user can still cut her
     off at VAD ≥0.8, as 6.2 saw at 0.97/0.84). R-006 keeps true AEC / half-duplex ducking explicitly out of
     scope; the echo acceptance is about *started* turns, which now holds.

## [2026-10-26 12:45] tester — 6.2: live hardware exit check, re-run after the node 5.4 fixes (PASS)
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE — **both binding criteria are met on real hardware**: `pipeline_ms` p95 **3182.9 ms** against
  ≤3600 over ten `status=ok` turns with real `mimo-v2.6-flash` text (all ten `reply.start` name it), and the
  preview-inclusive 60 s speaker window left `recorded` **0 → 0** (21 previews, `ef_dora` and `af_heart`, mic
  peak 0.2115). Loop-owned barge-in **37 ms** (≤300), perceived 0.565 s reported separately. Two
  diagnostic/observation ISSUEs (see below), neither of which can fail 6.2 under R-006.
- Summary: `pnpm tauri dev` booted the real app (two instances: the first exited unexpectedly mid-session, see
  ISSUE 3); a live catalog sync put 38 ids in `opencode.catalog.models`, `models.chat` was set to
  `mimo-v2.6-flash`, and **every one of the 25 `reply.start` events of the session named that model**. Ten
  WAV questions (8 en SAPI + `speech_es.wav` ×2) were played out of the USB speakers into the webcam
  microphone the app captures from — an acoustic loop, not an injected frame source, and no human hand. All
  ten turns are `ok` with `count 10 / recorded 10`; two used `ef_dora` for Spanish. The echo check's first
  window was invalidated by live human Spanish speech in the room (the same pollution the 6.2 brief warned
  about) and was re-run in a quiet stretch after the user confirmed they would hold; the clean window is the
  one judged. Steps below are labelled `driven programmatically` (mechanism named) or `not run`; **nothing is
  `witnessed`** — no human watched or heard any step of this run.
- Files touched: none (this entry only; `git status --short` is identical to the pre-run list, `HEAD`
  `0acc4f2`, and `%APPDATA%\Allice\settings.json` was restored with a SHA-256 match, `804D3656…`).

- **Ten `status=ok` turns** (`GET /voice/latency` at 12:13:41 on instance 1 read `count 10 / recorded 10 /
  {"ok": 10} / window 50`; saved payload `%TEMP%\allice_turns.json`):

  | turn | clip | status | eou_ms | stt_ms | llm_first_ms | tts_synth_ms | playback_start_ms | total_ms | pipeline_ms |
  |---|---|---|---|---|---|---|---|---|---|
  | 1 | q2 (en) | ok | 837.7 | 1590.9 | 3331.9 | 691.8 | 6.9 | 6459.4 | 3127.5 |
  | 2 | q3 (en) | ok | 729.2 | 1279.6 | 1949.1 | 321.7 | 33.8 | 4313.4 | 2364.3 |
  | 3 | q4 (en) | ok | 791.4 | 1237.4 | 1497.9 | 479.8 | 26.1 | 4032.5 | 2534.6 |
  | 4 | speech_es (es) | ok | 761.9 | 1583.7 | 2111.5 | 597.0 | 37.3 | 5091.4 | 2979.9 |
  | 5 | q5 (en) | ok | 818.9 | 1498.0 | 2174.6 | 297.8 | 42.1 | 4831.3 | 2656.7 |
  | 6 | q6 (en) | ok | 757.7 | 1436.9 | 1607.5 | 365.2 | 8.1 | 4175.4 | 2567.9 |
  | 7 | q7 (en) | ok | 804.6 | 1506.1 | 5128.8 | 583.8 | 39.6 | 8063.0 | 2934.2 |
  | 8 | q8 (en) | ok | 791.2 | 1433.2 | 5382.3 | 931.8 | 26.7 | 8565.2 | 3182.9 |
  | 9 | q1 (en) | ok | 837.6 | 1397.9 | 4462.4 | 482.0 | 58.6 | 7238.5 | 2776.1 |
  | 10 | speech_es (es) | ok | 804.5 | 1712.6 | 1652.5 | 365.0 | 7.3 | 4541.9 | 2889.4 |

  `pipeline_ms = total_ms − llm_first_ms` per turn. Nearest-rank p50 / p95 (n = 10): **`pipeline_ms`
  2776.1 / 3182.9** (gate ≤3600 — **PASS**, 417.1 ms / 11.6% under); `eou` 791.4 / **837.7** (≤850 — pass,
  12.3 ms headroom); `stt` 1436.9 / **1712.6** (≤1850 — pass); `tts_synth` 479.8 / **931.8** (≤900 —
  **ISSUE 1**, diagnostic only); `playback_start` 26.7 / **58.6** (≤80 — pass); `llm_first` 2111.5 / 5382.3
  (beside the gate, never inside it — **ISSUE 2**); `total` 4831.3 / 8565.2 (context only).
  A later English turn (11, used for the preview-language check) measured `pipeline_ms` 2566.3; with it the
  newest-10 window is turns 2–11 and the gate reads p50 2656.7 / p95 **3182.9** — same verdict. Excluded from
  every series: `failed` (ambient room noise, `no speech recognised`), `cancelled`, `barged-in` — none of them
  falls inside the ten-turn block, which is 10/10 `ok`.
  Coherence check on the marks: turn 9 `total 7238.5 ≈ eou 837.6 + stt 1397.9 + tts_first 5003.0` — the
  endpoint's own arithmetic, not a test-side reconstruction.

- **Per-step record** (criterion → result → how it was driven):

  | # | Step / criterion | Result | How it was driven |
  |---|---|---|---|
  | 1 | `pnpm tauri dev` boots the real app; `sttDevice: cuda`; `CUDAExecutionProvider`; models resident before the first turn | **PASS** | App at 12:10:11 (`target\debug\allice.exe`), one sidecar tree (`uv`→`python`), listening on 127.0.0.1:**50961**. `/health` 200 with `"chat":"mimo-v2.6-flash"`; `/voice/status` at 12:10:45 (before any turn): `mode ready`, `sttDevice cuda`, `sttComputeType int8`, `ttsDetail "kokoro 82m (54 voices, CUDAExecutionProvider, CPUExecutionProvider)"`, `captureRunning true`, `triggerMode open-mic`, input `MME::Microphone (2- GENERAL WEBCAM)`. Turn 1 then measured `playback_start_ms 6.9` and `stt_ms 1590.9` — no model load inside the turn. The literal `ALICE_PORT=` line is **not run** in an app run (the supervisor pipes the child's stdout), as in 6.2. |
  | 2 | ≥10 real `mimo-v2.6-flash` turns, incl. Spanish + hands-free; gate + per-mark table | **PASS** (gate 3182.9 ≤ 3600; diagnostics: eou/stt/playback pass, `tts_synth` ISSUE) | Live catalog sync (`GET …/v1/models` → HTTP 200, 38 ids, `mimo-v2.6-flash` present) → catalog written to settings → ten WAVs played to the USB speakers, webcam mic as the capture route. Every `reply.start` of instance 1 (22) and instance 2 (3) named `mimo-v2.6-flash`. **Driven programmatically** (acoustic WAV replay; no human). |
  | 2b | Spanish utterance answered in a Spanish voice | **PASS** | Turns 4 and 10: `transcript.final "Hola, esto es una prueba de reconocimiento de voz en español."`, `tts.start voice "ef_dora"` both times. Turn-time route, not the preview path. |
  | 2c | Hands-free open-mic turn, no keyboard, no `/voice/listen` | **PASS** | All ten: `pushToTalk false`, `triggerMode open-mic`, `voice.state listening` immediately before every `transcript.final`; the injector only plays audio. |
  | 3a | Global hotkey while the app is unfocused | **PASS — driven programmatically** (synthetic OS input, no human) | Notepad forced foreground (`Untitled - Notepad` verified), then `keybd_event` Ctrl+Shift+Space. `/voice/status` `idle → listening`; foreground stayed Notepad; `POST /voice/cancel` → `{"state":"idle"}`. Not a human keypress. |
  | 3b | Tray "Listening" item | **driven programmatically — the app's own tray menu, not the taskbar icon** | UI Automation exposes **no** app element in the notification area: `Shell_TrayWnd` has 10 descendants, only `User Promoted Notification Area` (`ToolbarWindow32`) and no Allice entry; `NotifyIconOverflowWindow` is not reachable as a UIA element. So the menu was opened by posting the shell's tray message (`WM_USER_TRAYICON` = 6002, `lParam` `WM_RBUTTONUP`) to the app's `tray_icon_app` window (hwnd 199200): the real menu appeared with **Open chat / Listening / Settings / Quit** (screenshot `%TEMP%\allice62_tray_menu.png`). A synthetic mouse click (`mouse_event`) at the item's rect (514,261) took `/voice/status` **idle → listening**; a second click produced the `idle` transition at 12:25:06.029 (a turn re-opened 0.21 s later from room speech). **No mouse ever touched the taskbar icon.** |
  | 4 | 60 s speaker playback incl. `POST /voice/preview` → no self-turn (criterion 5a) | **PASS** on the clean window; the first window was invalidated by the room | Clean run, instance 2, 12:38:18–12:39:18: 21 previews (14 `af_heart`, 7 `ef_dora`) over **59.5 s**, `recorded` **0 → 0**, `count` 0 → 0, no `newTurns`; microphone peak **0.2115**, rms **0.0305**, **2028 of 2999** 20 ms frames >0.01 — she was plainly audible. The app produced **no** turn at all until 12:39:37 (19 s after the last preview), so the stop was hers, not the VAD. First run (instance 1) is recorded below as the room-noise story; it is **not** a guard result. |
  | 5 | Barge-in: loop-owned ≤300 ms + perceived reported | **PASS** (loop 37 ms; perceived 0.565 s reported as 5c) | Allice on `MME::SteelSeries Sonar - Gaming`, the "user" clip (`speech_en.wav`) on the USB speakers 1 s into `speaking`. Last `tts.rms` 16871.042 → `tts.end` 16871.079 = **37 ms**; **0** `tts.rms`/`tts.chunk` after `tts.end`; `voice.state listening` 2 ms later; record `status "barged-in"`, `detail "barge-in at vad 0.99"`. Perceived: clip start → state flip **0.565 s** (5c, never gated). Note: the loop's internal `speech_start` is not published on the bus, so the loop-owned figure is measured from the last audible block to `tts.end` — exactly the method 6.2's own entry used (10 ms there). |
  | 6 | VRAM ≤5.5 GB with whisper + Kokoro resident | **PASS** | `nvidia-smi --query-gpu=memory.used`: **3008 MiB** idle (3 samples, models resident) / **3136 MiB** peak across 40 samples at 0.3 s during a full turn; 724 MiB after shutdown. |
  | 7 | `POST /voice/preview` language (node 5.4 claim, live) | **PASS** | After the Spanish turn: `{"voice":"af_heart"}` → `{"voice":"af_heart","language":"en-us","note":null}`, no-arg → same; after an English turn: `{"voice":"ef_dora"}` → `{"voice":"ef_dora","language":"es","note":null}` (2.6 s), no-arg → `af_heart/en-us`. The 6.2 bug returned `af_heart` with a note for the same request. |
  | 8 | First chunk of real replies stays ≤60 chars (node 5.4 claim) | **PASS** | Replaying the logged `reply.delta` streams of turns 1–10 through the shipped `SentenceChunker`: first segments 56, 12, 5, 54, 12, 37, 27, **58**, 31, 31 chars — max 58 ≤ `FIRST_CHUNK_SOFT_CHARS` 60, every later segment on the unchanged sentence rule. |
  | 9 | Failed-turn count | **Reported** | Ten-turn block: **0 failed**. Instance 1 as a whole (recorded 45 at the end): `ok 16 / failed 22 / cancelled 2 / barged-in 5` — all failures `no speech recognised` from live room noise while the room was in use. Instance 2: 5 recorded (`ok 2 / failed 2 / barged-in 1`), both failures 19 s and 27 s **after** the clean echo window. |
  | 10 | Cleanup, no orphans, repo unchanged | **PASS** | `taskkill /T` on the dev cmd and the SSE recorder; afterwards **no** `allice`/`python`/`uv`/`cargo`/`node` process, neither port (50961, 54368) listening, GPU back to **724 MiB**. Settings restored from the pre-run copy (SHA-256 `804D3656C996E749058CC826305C6EFFA1636B00883402D6A3CE948B3C877D13`), catalog empty and `models.chat` back to `glm-5.3-flash`. `git status --short` is byte-for-byte the pre-run list; `HEAD 0acc4f2`; note that this entry is the only file I wrote. |

- **Echo, attempt 1 — invalidated by live human speech (recorded so the reader can see why it is not the
  verdict).** Instance 1, output switched to `MME::Speakers (USB  AUDIO  )`, 22 previews over 59.5 s:
  `recorded` **14 → 15**. The new turn (`2689cd38…`, `ok`) transcribed **her own preview text** — "Hi, I'm
  Alice, this is how I stand. … Hola, soy Agife, así suena un go. …". It **started at 12:16:04.247**, i.e.
  **622 ms before the first preview of the window began** (`tts.start` 12:16:04.869), so the start was room
  noise, not playback; her audio then filled the open utterance. That the room was the cause is not
  inference: three ambient `failed` turns landed in the 15 s before the window, and at 12:17:40 the mic
  transcribed a real Spanish conversation ("Reinicie el perfil óptico. Ah, eso, ¿verdad? Sí, sí, sí. ¿Hay
  una parte más o menos?") which the app then answered. Two more `barged-in` records (vad 0.86 / 1.00) came
  from **her own reply on the speakers** after the window — the known open-air `SPEAK` residual in ISSUE 5.
  A person was at the machine; I asked them to hold quiet and re-ran. The clean retry (row 4 above) is the
  criterion 5a evidence: **zero turns started from any playback path in the preview-inclusive window**.

- **Issues:**
  1. **`tts_synth_ms` p95 931.8 breaches the 900 ms diagnostic by 31.8 ms** — turn 8, whose first chunk is
     **58 chars** ("Jupiter is the largest planet in our solar system by quite"), inside the 60-char cap but
     long enough to cost 931.8 ms in one synthesis pass. The cap is doing its job; the size of the cap is
     what the diagnostic is now pointing at. Per R-006 this is an ISSUE, not a node failure, and it is the
     only remaining diagnostic breach (6.2 measured 1616.3, node 5.4's own run 614.0).
  2. **`llm_first_ms` p95 5382.3 is above the R-006 observation band (p50 ≤2500 / p95 ≤5000)** — p50 2111.5
     is inside it; three turns are above 5 s (turn 7 5128.8, turn 8 5382.3, and the later English turn 6743.3),
     all model id `mimo-v2.6-flash`. Hosted TTFT, non-binding; recorded as this ISSUE, never as a gate.
  3. **The app exited unexpectedly at 12:26:37**, ~1 h into the session, with
     `ERROR:ui\gfx\win\window_impl.cc:172] Failed to unregister class Chrome_WidgetWin_0. Error = 1412` and
     `[ELIFECYCLE] Command failed with exit code -` in the dev log; no `Application Error`/WER entry was
     written. Cause not established (an open tray menu had been used minutes earlier, so a manual Quit is one
     candidate). The ten-turn gate evidence predates the exit and is saved; a second instance was started at
     12:37:18 and carried the echo retry, preview checks, barge-in and VRAM. Worth a builder look, because a
     mid-session exit with the microphone open is not acceptable in the product.
  4. **The room was not quiet for much of the session** — real Spanish speech and 22 ambient `failed` turns on
     instance 1. That is what invalidated echo attempt 1 and what the brief's quiet-room requirement is for;
     `pushToTalk:false` leaves the mic open and there is no wake gate (R-003), so a busy room produces
     `no speech recognised` turns. Nothing here says the guard is wrong; it says the acoustic acceptance needs
     a quiet room.
  5. **Self-barge during an open-air `SPEAK` remains** (R-006 defers AEC): with the reply on the USB speakers
     the VAD reached 0.86–1.00 on her own voice, cut her off, and the next utterance transcribed her own words
     ("Good luck.") as a user turn. The amended criterion 5a only binds *started* turns and the clean window
     satisfies it; a speaker user still loops on a long reply, and the Voice tab's headphone recommendation is
     doing the real work.
  6. **After a barge-in the continuing utterance becomes a new turn** — the barge left the loop listening with
     the user's speech still in the buffer and it transcribed the tail ("easily."). That is the tap-to-talk
     design (the user keeps speaking), not a defect in the 300 ms budget, but it is visible to a reader of the
     turn log.
  7. **`eou_ms` p95 837.7 is inside ≤850 by 12.3 ms** and `playback_start_ms` p95 58.6 inside ≤80 by 21.4 ms;
     both are single-direction headroom on this MME-only webcam mic, not a margin to build on.
  8. **Not witnessed at all**: no human keypress, no human-spoken turn, no taskbar tray click, no "heard the
     reply by ear". Every step above is `driven programmatically` or `not run`; the acoustic path is real
     (USB speakers → webcam mic → real VAD → whisper cuda → Kokoro cuda) but no person validated it.
  9. The `ALICE_PORT=` handshake line stays unobservable in an app run (`not run`); the health/status evidence
     is what the run has, as in 6.2.

- **Verdict for node 6.2: PASS** — `pipeline_ms` p95 3182.9 ≤3600 (binding), preview-inclusive 60 s window
  `recorded` unchanged (binding, criterion 5a), loop-owned barge-in 37 ms ≤300 (binding), perceived 0.565 s
  reported (5c). Node 6.2 can leave `[!]`; the two open diagnostics (`tts_synth` 931.8, `llm_first` p95
  5382.3) and the mid-session app exit are ISSUEs for the builder/planner, not node failures under R-006.
## [2026-10-26 13:05] builder - housekeeping: SP-3 milestone commit bc2c625
- Sub-plan: SP-3 (allice-voice-loop)
- Status: DONE
- Summary: One milestone commit landed on `main` containing the whole SP-3 body of work since `0acc4f2`: the `allice_core/voice` package and its 295 tests plus fixtures, the shell's triggers/tray/settings wiring and the global-shortcut dependency, the Voice tab and the shared settings contract, the shipped Silero VAD graph, and the plan/ruling/worklog state (R-003...R-006, GR-004/GR-005, all SP-3 nodes `[x]` including 5.4). `bc2c6256fa170d9d3ee3d426c9973523a396f7ea`, 66 files, +19060/-136, parent `0acc4f2`. Nothing pushed, nothing tagged, no earlier commit rewritten.
- Files touched: `.aiw/worklogs/allice-voice-loop.md` (this entry only). It is written after the commit, so by construction it is the single file the commit cannot contain; everything else in the tree is in `bc2c625`.
- Validation (real output, re-run on the committed tree): staging was deliberate - 66 entries in `git status --porcelain -uall` before, 66 in `git diff --cached --name-only` after, no `git add -A`; the artifact guard over the staged list (`node_modules|/dist/|src-tauri/target|src-tauri/gen|.venv|__pycache__|.pytest_cache|.mypy_cache|.ruff_cache|.json|.log|.tmp`) returned nothing, and the six binaries staged are `assets/vad/silero_vad.onnx` plus the five documented synthetic fixture WAVs. Secret audit over the staged diff: no API key, bearer token, subscription-key value, settings dump, session capture or `%APPDATA%` JSON/WAV artifact; the only credential-adjacent string is the committer e-mail already carried by every commit's Author field, inside the SP-2 identity journal entry that this commit carries (authored elsewhere, not a secret). Gates in `core/`: `uv run ruff check .` -> `All checks passed!`; `uv run mypy .` -> `Success: no issues found in 53 source files`; `uv run pytest -q` -> `398 passed, 5 deselected in 22.26s`. At the root: `pnpm biome check .` -> `Checked 37 files in 71ms. No fixes applied.`; `pnpm exec tsc --noEmit` -> exit 0, no output; `pnpm vitest run` -> `Test Files 10 passed (10)` / `Tests 178 passed (178)`. In `src-tauri/`: `cargo clippy --all-targets -- -D warnings` -> `Finished ``dev`` profile [unoptimized + debuginfo] target(s) in 0.91s`, exit 0; `cargo test` -> `test result: ok. 40 passed; 0 failed`. Completeness: `git status --short` empty, `git diff HEAD` empty (working tree identical to `HEAD`), `git log --oneline -3` = `bc2c625 feat(voice): land SP-3 voice loop with triggers, whisper STT and Kokoro TTS` / `0acc4f2 docs(journal): record SP-1/SP-2 worklog entries and GR-003` / `e7a15b7 feat(core): land SP-2 streaming sidecar and chat wiring`; `git show --stat HEAD` = 66 files changed, 19060 insertions(+), 136 deletions(-).
- Decisions: (1) **One commit, not a split** - the diff is a single milestone (voice loop code, shell wiring, UI tab, plan/rulings, journal); the only arguably separate hunk was the SP-2 identity journal entry, and that entry itself asks to be carried into the next milestone commit, so splitting would have created an artificial "journal-only" commit. (2) **Explicit pathspecs, never `git add -A`** - each of the 66 entries was matched against `git status -uall` and the staged list was re-counted after staging. (3) **Fixture WAVs committed, capture artifacts not** - `core/tests/voice/fixtures/*.wav` are documented synthetic clips (SAPI/Piper TTS + numpy silence and seeded noise, per their README) that the offline suite needs, whereas the live-session captures from 6.2 stayed in `%TEMP%` and are absent from the tree. (4) **Ignored by `.gitignore` rather than unstaged by hand** - `git check-ignore` covers `node_modules`, `dist`, `src-tauri/target`, `src-tauri/gen`, `core/.venv` and the four Python caches, so nothing artifact-shaped ever entered the index. (5) **Commit identity from global config** - `git var GIT_AUTHOR_IDENT` is `Luis Sandoval <...>` with no per-invocation override and no `git config` write in this session.
- Issues: (1) **Amended own message, disclosed** - the first commit object was `a5054b6` and its subject carried a UTF-8 BOM (`EF BB BF`) because the message file was written by PowerShell 5.1 `Set-Content -Encoding utf8`; `a5054b6` was replaced by `bc2c625` with **the identical tree** `082668fc80caeaae2177f115b9d16d5803effc57` and the identical parent `0acc4f2`, and the only message delta is those three bytes (1990 -> 1987 bytes of `%B`, no line changed). No other commit was touched. (2) `src-tauri/src/triggers.rs` carries double-encoded em dashes in 6 places in **doc comments only** (lines 4, 316, 342, 344, 469: `C3 A2 E2 82 AC E2 80 9D` where `E2 80 94` was meant) - valid UTF-8, compiles, clippy-clean, no string literal affected; left as authored rather than fixed, because this node was scoped to commit, not to edit. (3) SP-3's six success criteria checkboxes are still `- [ ]` in the plan even though every node is `[x]` and 6.2 is PASS, while SP-2's criteria are `[x]` in `0acc4f2`; flipping them is a plan edit the orchestrator owns, so they were committed as written. (4) `README.md` gate counts are one milestone stale (`152` vitest / `27` cargo / `46` mypy files / `249` pytest vs the measured 178 / 40 / 53 / 398) and two lines still describe wake-word machinery (line 152 "while a wake-word model warms up" and line 397 "Voice loop - wake word, STT, TTS, barge-in"); a documenter pass should correct them. (5) The wake-word removal proof is case-sensitive: case-insensitively the only remaining mention under `core src src-tauri assets` is the Silero VAD provenance URL in `assets/README.md` (the graph is fetched from the `dscripka/openWakeWord` releases), which is a source citation, not a dependency. (6) Deliberately left uncommitted: this entry alone; every other path in the tree is in `bc2c625`, and the ignored build/cache directories stay on disk untouched. (7) Machine-specific paths reviewed and kept, named here for the record: earlier entries of this journal already quote three host paths - `C:\Users\Luis\AppData\Roaming\Allice\models\faster-whisper\medium`, the Kokoro cache path on the same profile, and `C:/Users/Luis/.gitconfig` in the SP-2 identity entry this commit carries. They are measurement evidence, not credentials; no code, test, fixture or shipped README depends on them; the remote is private; and redacting another agent's quoted evidence would break the journal rule - so they are committed verbatim and disclosed here rather than silently dropped.
## [2026-10-26 13:13] builder - housekeeping: SP-3 close-out commit 7218e68 pushed
- Sub-plan: SP-3 (allice-voice-loop) · Status: DONE · Summary: close-out commit `7218e68` `chore(plan): close SP-3 voice loop - criteria signed off, status Done` (parent `bc2c625`, 2 files: the SP-3 plan with all six criteria `[x]` and header Status: Done, plus this journal's `bc2c625` entry) pushed to `origin/main` as a fast-forward `0acc4f2..7218e68` - no tags, no other branches, no history rewrite; remote tip equals local HEAD `7218e68b06aae157163458613c200b9a3cdcfbb2` (`git ls-remote origin refs/heads/main`); working tree clean except for this line, which is appended after the commit by construction.