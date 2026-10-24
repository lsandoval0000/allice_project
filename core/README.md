# allice-core

Local-only FastAPI sidecar for Allice. The Tauri shell spawns it as a managed child process and
learns its port from the first stdout line.

## Commands (run inside `core/`)

```bash
uv sync                # create .venv and install runtime + dev dependencies
uv run python -m allice_core.voice.prefetch   # once: whisper (~1.5 GB) + Kokoro (~340 MB)
uv run ruff check .    # lint
uv run ruff format .   # format
uv run mypy .          # type-check (strict)
uv run pytest -q       # tests (no network required, GPU tests deselected)
uv run pytest -q -m gpu  # the real model on CUDA (needs the prefetch + an NVIDIA GPU)
uv run python -m allice_core.main                # sidecar entrypoint (prints ALICE_PORT=<n>)
uv run uvicorn allice_core.app:app --port 8765   # manual smoke test
```

`uv run python -m allice_core.voice.prefetch --check` reports whether the weights are in place
(exit 0/1); `--force` re-downloads. Nothing in the app ever downloads a model: the sidecar loads
from `%APPDATA%\Allice\models\faster-whisper\medium` (or `ALLICE_MODELS_DIR`) and boots to
`/health` with no network.

## IPC surface

REST for commands, server-sent events for everything that happens asynchronously.

| Endpoint | Behaviour |
| --- | --- |
| `GET /health` | `{ok, version, models: {chat, vision, utility}}` |
| `GET /events` | SSE; each frame is `event: <name>` + one JSON `data:` line that also carries `"event": <name>`. Replays the current `backend.status` on connect, then keeps the stream alive with `: keep-alive` comments. |
| `POST /chat` | `{message, history: [{role, content}]}` → `{turnId}` immediately; the reply streams on `/events`. |
| `GET /audio/devices` | `{inputs, outputs, defaultInput, defaultOutput, available, detail}`; ids are stable strings (`<host api>::<device name>`), never PortAudio indices. |
| `GET /voice/status` | Pipeline state: `enabled`, `mode` (`disabled`/`loading`/`ready`/`error`), conversational `state`, `pushToTalk`, `hotkey`, `triggerMode` (`push-to-talk`/`open-mic`), `vadReady`, `sttReady`, `sttModel`, `sttDevice`, `sttComputeType`, capture state, dropped-frame count. |
| `GET /voice/latency` | Rolling per-turn latency: `count` (turns the percentiles use), `recorded` (everything in the window), `window`, `status` counts, `metrics` (`eou_ms`, `stt_ms`, `llm_first_ms`, `tts_first_ms`, `total_ms`, `tts_synth_ms`, `playback_start_ms` — each with `p50`/`p95`/`min`/`max`/`count`), and the last `?limit=` turns (default 20, newest first). |
| `POST /voice/listen` | Manual trigger (global hotkey, tray toggle) → `{state}`; `409` while voice is disabled or not running. |
| `POST /voice/cancel` | Drop the turn in flight and return to `idle` → `{state}`; `409` on the same conditions as `/voice/listen`. |

Events: `reply.start {turnId, model}`, `reply.delta {turnId, text}`, `reply.done {turnId}`,
`reply.mood {turnId, mood, intensity}` (after `reply.done`), `reply.error {turnId, detail}`,
`backend.status {state, detail}` with `loading`/`ready`/`error`,
`transcript.partial {turnId, text}` and `transcript.final {turnId, text}` (same `turnId` per
utterance; the final replaces the partials), `voice.state {state, detail}` with
`idle`/`listening`/`thinking`/`speaking`, the `tts.start`/`tts.chunk`/`tts.rms`/`tts.end` audio
series, and `backend.latency` (once per finished turn, with the same payload `GET /voice/latency`
keeps in its window).

Chat text deltas never contain the `[mood:<name>:<intensity>]` tag: the agent strips it while
streaming and publishes the resolved mood separately.

The Tauri WebView is a cross-origin client, so the app answers CORS for an explicit allow-list
only (`ALLOWED_ORIGINS` in `app.py`: the Vite dev server and the Tauri production origins, never
a wildcard). A request from any other page gets no CORS headers.

## Voice loop

`allice_core/voice/` is the local audio path: a capture thread pushes 16 kHz mono float32 frames
into a bounded ring buffer, a processing thread runs Silero VAD on the CPU, and an asyncio state
machine (`IDLE → LISTEN → THINK → SPEAK`) drives the turn. A turn starts from the shell's trigger
(global push-to-talk hotkey, tray *Listening* toggle, `POST /voice/listen`) or — with
`voice.pushToTalk = false` — from VAD speech alone; there is no wake word (R-003). Nothing is sent
anywhere; the only network traffic in this package is still chat.

- Models load **after** the port handshake, in a worker thread, and announce themselves through
  `backend.status` (`loading` → `ready`, or `error` with an actionable detail). A missing model
  or an unplugged microphone never stops the sidecar.
- The settings document is re-read on every reconcile tick (1 s) and on every state transition,
  so device, trigger mode and enable/disable changes apply without a restart. `voice.hotkey` is
  reported here but registered by the Tauri shell, which owns the global binding.
- Model files live in `assets/vad/` (Silero VAD, shipped) and the models cache (whisper, fetched
  once by `python -m allice_core.voice.prefetch`); they are never downloaded at runtime.
- The open microphone is echo-guarded: an open-mic start is ignored for 250 ms after playback
  ends, and barging in while Allice speaks needs a VAD probability of at least 0.8 — her own
  voice through the speakers scores lower.

### Speech recognition

`voice/stt.py` loads `WhisperModel("medium", device="cuda", compute_type="int8")` once, in the
background at boot (`backend.status` `loading` → `ready`, detail naming the compute type that
won). ctranslate2 needs cuBLAS 12 + cuDNN 9, which Windows does not find in `site-packages`, so
the `nvidia-cublas-cu12`/`nvidia-cudnn-cu12` wheels are dependencies and `stt.py` registers their
`bin` directories before the first import. The loader then walks the documented ladder
`int8 → int8_float16 → float16 → CPU`, **proving each rung with a 0.5 s warmup inference** (a
model can construct fine and still fail its first encode on a missing DLL). Every rung change is
logged, and a CPU fallback is reported as degraded in `backend.status` and `/voice/status`.

- `transcribe()` uses `vad_filter=True`, `beam_size=BEAM_SIZE` (greedy: 1), and
  `condition_on_previous_text=False` with automatic language detection, so Spanish and English need
  no setting. The decoding width is a latency term — the es/en fixtures are re-transcribed and
  diffed whenever it changes, and at beam 1 they come back word-for-word identical to beam 2.
- Missing weights are a soft error: `mode: error` with the prefetch command in `detail`, while
  the VAD, the microphone and the triggers keep working.
- **Partials** (`transcript.partial`): faster-whisper has no streaming API, so a partial is a
  re-transcription of everything heard so far. `voice/stt.py::PartialGate` fires on the audio
  clock once the VAD has seen 600 ms of silence (≤3 Hz, once per pause) — the window between
  that and the 700 ms end-of-utterance is what makes a partial possible; a longer pause ends the
  turn and its `transcript.final` covers it. The driver keeps only the **newest** snapshot (no
  queue of overlapping windows), and a partial still in the model when the utterance closes is
  dropped, so nothing can land after the final.
- Playback and the chat turn live in `voice/speech.py` (see below): `VoiceSpeechPipeline` runs the
  same `ChatAgent` a typed turn uses, so a spoken question becomes a normal chat turn — and a
  missing Kokoro graph only means the reply is not read out.

### Speech synthesis

`voice/tts.py` loads Kokoro-82M (`kokoro-v1.0.onnx` + `voices-v1.0.bin`) once at boot, next to
whisper, and reports it as `kokoro 82m (54 voices, <provider>)` in `backend.status`. The project
depends on `onnxruntime-gpu` (1.26.x, the last CUDA-12 build on PyPI; `[tool.uv]
exclude-dependencies = ["onnxruntime"]` keeps kokoro-onnx's own `onnxruntime` requirement from
installing the CPU build on top). `default_kokoro_factory` names the provider list itself
(`CUDAExecutionProvider`, then `CPUExecutionProvider`) and builds the session with
`Kokoro.from_session`; if the CUDA provider cannot initialise, it falls back to the library's CPU
session with a warning and `ttsDetail` says so. The provider list is reported back from the live
session, which is the evidence the latency gate reads.

- **Sentence-level streaming, clause-level first chunk.** `SentenceChunker` holds reply deltas until
  a sentence-ending punctuation leaves at least 3 words or 24 characters behind it, so short
  fragments ("Yes.") merge into the next sentence and a stream with no punctuation at all is cut at
  220 characters. The **first** chunk may also end at a clause mark (`, ; : —`) once that clause
  carries 5 words / 32 characters of its own, so playback starts on a clause-sized synthesis pass
  while every later chunk keeps the sentence rule. Each completed chunk goes to `create_stream`.
- **Spanish** needs the misaki espeak G2P path: `EspeakG2P("es")` produces the phonemes and they
  are passed with `is_phonemes=True` (Kokoro's built-in tokenizer only covers en-us/en-gb). Voices
  are chosen by prefix (`af_*`/`bf_*` English, `ef_*`/`em_*` Spanish, …), `voice.ttsVoice` is the
  default and `voice.ttsVoiceEn`/`voice.ttsVoiceEs` override it per spoken language; an unknown id
  or a voice that cannot speak the turn's language falls back to the per-language default **with a
  visible note** instead of failing the turn.
- **Playback** is a callback-driven `sounddevice` stream with a 50 ms block: the device clock paces
  the audio, `tts.rms` is metered off that callback (~20 Hz, one reading per block, emitted even
  when no avatar is listening), and `abort` discards the queue in one block — which is what makes
  barge-in silent immediately.
- **Barge-in**: a VAD `speech_start` at ≥ 0.8 while `speaking` aborts the sink, cancels the chat
  turn task and stops synthesis before the loop returns to `LISTEN`; the echo tail (250 ms after
  playback) and the manual-trigger exemption are unchanged.

### Latency (measured)

`voice/latency.py` measures each turn on the running pipeline and reports it two ways: one
`backend.latency` event plus one structured log line per finished turn, and the rolling window
`GET /voice/latency` reads. The five marks the success criterion names, and where they come from:

| Mark | From → to |
| --- | --- |
| `eou_ms` | the last voiced frame → the VAD's end-of-utterance decision (~704 ms: the 700 ms silence rule plus one 32 ms frame). Stamped by `FrameProcessor`, so the end-of-utterance wait is **inside** the budget instead of assumed. |
| `stt_ms` | that decision → the transcription returned (includes the hop through the loop's event queue). |
| `llm_first_ms` | `transcript.final` published → the first `reply.delta` seen by the speak pipeline. |
| `tts_first_ms` | `transcript.final` published → the first non-silent block leaving the output device, stamped in the PortAudio callback (not when the chunk was queued). |
| `total_ms` | the last voiced frame → that first audible block. |

`tts_synth_ms` (first delta → first synthesised chunk) and `playback_start_ms` (queued → audible)
split the TTS half, so a synth regression and a device regression are distinguishable.

**Measured on the reference machine (10 scripted turns, node 5.3):** `eou_ms` p50 707.2 / p95 724.9,
`stt_ms` p50 1584.4 / p95 1659.3, `llm_first_ms` p50 203.1 / p95 214.7, `tts_synth_ms` p50 260.2 /
p95 292.6, `playback_start_ms` p50 13.7 / p95 44.7, `total_ms` p50 2768.2 / **p95 2858.5** (gate
3200). The four levers that got there, against the node 5.2 baseline (p50 4099.7 / p95 4794.3): Kokoro
on the CUDA execution provider (synthesis 1247–1369 ms → 255–293 ms), `beam_size=1` (transcription
1682–1932 ms → 1514–1659 ms), the clause-length first chunk, and the output stream pre-opened at
boot (turn 1's `playback_start_ms` 560.5 ms → 9.7 ms). The end-of-utterance wait and the whisper
model are unchanged on purpose: they are the measurement's anchors, not levers.

Turns end in one of four states and **only `ok`** turns feed the percentiles: `failed`,
`cancelled` and `barged-in` stay in the window with their status (and in the log) so an interrupted
turn is visible without skewing the p50/p95. The window is a 50-turn ring buffer (bounded memory),
percentiles are nearest-rank, and a metric a turn never reached is excluded from that metric's
series rather than counted as zero. `GET /voice/latency` answers with a well-formed empty series
before the first turn.

## Configuration

Auth is **only** `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`. The sidecar reads the settings document
written by `tauri-plugin-store` (`%APPDATA%\Allice\settings.json`) on every turn — never cached,
never written — and routes each modality to the model picked in Settings → Models. Models that
need an unsupported endpoint style fall back to the default chat model with a warning.

## Conventions

Python >= 3.11 (pinned to 3.13 via `.python-version`), ruff for lint+format, mypy in `strict`
mode, pytest + pytest-asyncio for tests (everything offline: fake models, no vendor calls). Tests
that need a CUDA device and the prefetched weights are marked `@pytest.mark.gpu` and deselected
by default (`addopts` carries `-m "not gpu"`); `uv run pytest -q -m gpu` runs exactly those.
