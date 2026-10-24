# Voice test fixtures

Second-scale WAVs used by `core/tests/voice/`. All of them are **16 kHz, mono, 16-bit PCM**,
because the pipeline refuses anything else (no hidden resampling in the tests).

Provenance — everything here was produced locally, offline, and no personal audio was used:

| File | How it was made | Duration |
|---|---|---|
| `speech_en.wav` | Windows SAPI 5 (`Microsoft David Desktop`, rate 0) saying *"He is Allice, a companion who lives on your computer."* | 3.9 s |
| `speech_es.wav` | Piper (`rhasspy/piper`, MIT) `es_ES-davefx-medium` saying *"Hola, esto es una prueba de reconocimiento de voz en español."*, resampled 22.05 → 16 kHz with PyAV | 3.1 s |
| `utterance_pauses_en.wav` | Windows SAPI 5 (`Microsoft Zira Desktop`), three sentences — *"This is a longer test utterance." / "Please remember the red folder." / "Then close the window."* — trailing and leading silence trimmed, joined by an exact **576 ms of digital silence**, with 800 ms of silence at the end | 6.4 s |
| `silence_1s.wav` | Digital silence, generated with numpy (`np.zeros`) | 1.0 s |
| `noise_10s.wav` | Seeded white noise at −34 dBFS (`np.random.default_rng(20261025)`) | 10 s |

Regeneration, if the VAD model or the voice pipeline changes.

English clip, per sentence (one call per sentence, one WAV each):

```powershell
Add-Type -AssemblyName System.Speech
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
  16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
  [System.Speech.AudioFormat.AudioChannel]::Mono)
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SetOutputToWaveFile("$PWD\core\tests\voice\fixtures\speech_en.wav", $fmt)
$s.Speak("He is Allice, a companion who lives on your computer."); $s.Dispose()
```

Spanish clip (Piper release `2023.11.14-2` + the `es_ES-davefx-medium` voice from
`rhasspy/piper-voices`), then resampled and written as 16 kHz mono by ~15 lines of numpy/PyAV —
see the note below on why the pauses matter.

Long clip: the same SAPI recipe, one call per sentence with
`$s.SelectVoice("Microsoft Zira Desktop")`, then trimmed and concatenated with exactly 576 ms of
`np.zeros` between them and 800 ms at the end. The gap is a deliberate, measured number:
the VAD closes an utterance at 700 ms of silence, so the pauses in a *partial* fixture have to
stay under that while still crossing the 600 ms partial threshold. Measured on this machine, the
shipped graph reports silence runs of 672 ms and 608 ms for those two gaps — inside the window,
and stable.

What the fixtures actually prove, and what they do not:

* `speech_en.wav` and `speech_es.wav` are the accuracy fixtures for node 3.1: the `gpu`-marked
  tests load the real whisper model and assert the words. Auto-detection must report `en` and
  `es` respectively — that is the whole reason there are two.
* `utterance_pauses_en.wav` is the partial fixture for node 3.2: the real Silero graph sees one
  `speech_start`, three pauses ≥600 ms and one end-of-utterance, which the driver turns into
  `transcript.partial` events followed by the `transcript.final` that replaces them. It is also
  the fixture that proves a *short* pause (a comma, a breath) does not split a turn.
* `noise_10s.wav` and `silence_1s.wav` pin the negative cases: stationary room noise and digital
  silence must never open an utterance.
* There is no keyword fixture: entry into a turn is the shell's trigger (hotkey, tray, API) or
  open-mic VAD, never a wake phrase (R-003).
* The fixtures are synthetic speech. They are good enough to prove the path (grapheme → VAD →
  model → text) and to catch a broken compute type, but they are **not** evidence about a real
  microphone, room noise or a human accent — that is the tester's hardware pass.
