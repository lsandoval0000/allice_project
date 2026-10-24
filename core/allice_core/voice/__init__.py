"""The local voice loop: capture, VAD, recognition, synthesis and the state machine.

Nothing is imported here on purpose — the package is a namespace, and the sidecar's import cost
is part of its startup budget. Import the module you need:

* :mod:`allice_core.voice.audio` — frame/buffer primitives;
* :mod:`allice_core.voice.capture` — devices, microphone sources, capture thread;
* :mod:`allice_core.voice.vad` — Silero VAD + the speech gate (CPU, always on);
* :mod:`allice_core.voice.stt` — faster-whisper on CUDA, the load ladder and the partial rule;
* :mod:`allice_core.voice.tts` — Kokoro-82M streaming synthesis, the sentence chunker, the voice
  catalogue and device playback with RMS metering;
* :mod:`allice_core.voice.speech` — the speak-the-turn pipeline (deltas → sentences → audio) and
  the barge-in cancellation it exposes to the loop;
* :mod:`allice_core.voice.latency` — the per-turn stopwatch, the ``backend.latency`` record and the
  bounded rolling p50/p95 window ``GET /voice/latency`` reads;
* :mod:`allice_core.voice.prefetch` — the build-time model download (never called at runtime);
* :mod:`allice_core.voice.loop` — the state machine, frame processor and async driver;
* :mod:`allice_core.voice.runtime` — lifecycle and settings reconciliation (what ``app.py``
  wires).

A turn starts from the shell's trigger (global push-to-talk hotkey, tray toggle,
``POST /voice/listen``) or, in open-mic mode, from the VAD alone — there is no wake word
(R-003). Everything runs locally: no audio leaves the machine, and no model is downloaded at
runtime (the VAD graph resolves from ``assets/``, whisper and Kokoro from the models cache — see
:mod:`allice_core.voice.assets`).
"""
