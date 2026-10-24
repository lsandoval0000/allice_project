# Voice model assets

These files are resolved by `core/allice_core/voice/assets.py`, which looks in
`%APPDATA%\Allice\assets` first so a replacement model can be dropped in without touching the
install, and falls back to this directory (shipped with the repository so the sidecar never
downloads anything at runtime — the sub-plan's `# PATTERN` rule).

| Path | Graph | Source (build time) |
| --- | --- | --- |
| `vad/silero_vad.onnx` | Silero VAD (16 kHz, 512-sample frames, v4-style `h`/`c` state) | `https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/silero_vad.onnx` |

The speech-recognition model is **not** in this directory: its weights are ~1.5 GB and do not
belong in git, so they live in the per-user models cache
(`%APPDATA%\Allice\models\faster-whisper\medium`, relocatable with `ALLICE_MODELS_DIR`) and are
fetched once, explicitly, at build time:

| Path | Model | Source (build time) |
| --- | --- | --- |
| `<models>/faster-whisper/medium/` | faster-whisper `medium` (CTranslate2, run as int8 on CUDA) | `uv run python -m allice_core.voice.prefetch` → `Systran/faster-whisper-medium` on the Hugging Face Hub |
| `<models>/kokoro/` | Kokoro-82M ONNX (`kokoro-v1.0.onnx` + `voices-v1.0.bin`, 54 voices) | `uv run python -m allice_core.voice.prefetch --kind tts` → the kokoro-onnx `model-files-v1.1` release |

Entry into a turn is the shell's trigger (global push-to-talk hotkey, tray toggle,
`POST /voice/listen`) or, in open-mic mode, the VAD itself (R-003): no keyword spotter and no
extra graph is loaded or shipped.

## Licensing

Silero VAD is MIT, but the *pretrained model file* is distributed separately from the code
licence. Whisper's weights are MIT (OpenAI), converted to CTranslate2 by Systran, and Kokoro-82M
is Apache-2.0. Verify the terms of each model file before shipping a commercial build; the code
path here is unchanged by swapping any of them.
