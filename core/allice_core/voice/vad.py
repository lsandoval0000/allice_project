"""Silero VAD: the ONNX model plus the hysteresis gate that turns probabilities into events.

Two layers, on purpose:

* :class:`SileroVad` is the model — ``onnxruntime`` on the CPU, one 512-sample frame in, one
  speech probability out, with the recurrent state carried across calls. It is the only class
  here that touches a model file.
* :class:`VadGate` is the decision logic — thresholds, hysteresis, timers — and it is pure: feed
  it probabilities and timestamps and it returns signals. That is what the tests pin down, so
  the timing contract is provable without a model, a microphone or a clock.

Timing contract (from the sub-plan, with the numbers made explicit):

* **speech start** after 96 ms of voiced audio (three frames), which rejects clicks and key
  taps without adding audible latency;
* **speech end** at 256 ms of silence — deliberately below the 300 ms requirement so that the
  event lands *within* 300 ms of the last voiced frame even after frame quantisation;
* **end of utterance (EOU)** at 700 ms of silence, the turn boundary the state machine waits
  for; a mid-sentence pause shorter than that keeps the utterance open;
* **hard cap** at 10 s, published as ``utterance_overflow`` so a stuck-open microphone cannot
  grow an utterance without bound.

Hysteresis: a frame only counts as silence below the *stop* threshold, so probability jitter
around the start threshold does not chop a sentence into pieces.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol

import numpy as np

from allice_core.voice.audio import FRAME_MS, SAMPLE_RATE, Float32Array

__all__ = [
    "EOU_SILENCE_MS",
    "MAX_UTTERANCE_MS",
    "MIN_SPEECH_MS",
    "SPEECH_END_SILENCE_MS",
    "START_THRESHOLD",
    "STOP_THRESHOLD",
    "SileroVad",
    "StreamingVad",
    "VadGate",
    "VadSignal",
    "VadSignalKind",
    "VadStream",
]

#: Start threshold: a frame at or above this is voiced.
START_THRESHOLD: Final = 0.5

#: Stop threshold: only a frame strictly below this counts towards silence.
STOP_THRESHOLD: Final = 0.35

#: Minimum voiced audio before ``speech_start`` is reported.
MIN_SPEECH_MS: Final = 96.0

#: Silence after the last voiced frame that closes the voiced part of an utterance.
SPEECH_END_SILENCE_MS: Final = 256.0

#: Silence that ends the utterance (the turn boundary).
EOU_SILENCE_MS: Final = 700.0

#: Weight of a frame inside the hysteresis band (``stop_threshold`` .. ``start_threshold``) towards
#: the silence clock. Such a frame is not voiced, but it is also not quiet — a room's reverb tail
#: sits here — and pausing the clock for it added ~150 ms to ``eou_ms`` on a real microphone
#: (node 5.4). It counts at half weight: the tail ends the utterance sooner, without letting a
#: genuinely noisy room close it as if it were silence.
DEADBAND_WEIGHT: Final = 0.5

#: Longest single utterance, counted from ``speech_start``.
MAX_UTTERANCE_MS: Final = 10_000.0

VadSignalKind = Literal["speech_start", "speech_end", "end_of_utterance", "utterance_overflow"]


@dataclass(frozen=True, slots=True)
class VadSignal:
    """One decision of the gate, timestamped on the audio clock."""

    kind: VadSignalKind
    timestamp_ms: float
    probability: float
    last_voiced_ms: float | None = None


class VadModelError(RuntimeError):
    """The Silero graph could not be loaded or does not expose the expected inputs."""


class SileroVad:
    """Silero VAD v4/v5 on CPU.

    The published ONNX graph exists in two shapes: the v5 graph takes a single ``state`` tensor
    of ``(2, 1, 128)`` and the v4 graph takes ``h``/``c`` of ``(2, 1, 64)``. Both are detected
    from the model's own input metadata, so swapping the file does not need a code change.
    """

    def __init__(self, model_path: Path | str, *, sample_rate: int = SAMPLE_RATE) -> None:
        if sample_rate != SAMPLE_RATE:
            raise VadModelError(f"Silero VAD here is wired for {SAMPLE_RATE} Hz, not {sample_rate}")
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise VadModelError(f"onnxruntime is not installed ({exc})") from exc

        options = ort.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 1
        options.log_severity_level = 3
        try:
            self._session: Any = ort.InferenceSession(
                str(model_path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except Exception as exc:
            raise VadModelError(f"Silero VAD could not be loaded from {model_path}: {exc}") from exc

        inputs = {item.name: item for item in self._session.get_inputs()}
        if "input" not in inputs or "sr" not in inputs:
            raise VadModelError("the Silero graph does not expose 'input' and 'sr'")

        self._mode: Literal["state", "h_c"]
        if "state" in inputs:
            self._mode = "state"
            self._state: Float32Array = self._zeros(inputs["state"].shape)
            self._c: Float32Array | None = None
        elif "h" in inputs and "c" in inputs:
            self._mode = "h_c"
            self._state = self._zeros(inputs["h"].shape)
            self._c = self._zeros(inputs["c"].shape)
        else:
            raise VadModelError("the Silero graph exposes neither 'state' nor 'h'/'c'")

        self._sr = np.array(sample_rate, dtype=np.int64)

    @staticmethod
    def _zeros(shape: list[Any]) -> Float32Array:
        """Build the recurrent state from the graph's declared shape (symbolic dims → 1)."""
        dims = [dim if isinstance(dim, int) else 1 for dim in shape]
        return np.zeros(dims, dtype=np.float32)

    @property
    def mode(self) -> Literal["state", "h_c"]:
        """Which recurrent-state layout the loaded graph uses."""
        return self._mode

    def reset(self) -> None:
        """Forget the recurrent state (a new utterance must not inherit old context)."""
        self._state = np.zeros_like(self._state)
        if self._c is not None:
            self._c = np.zeros_like(self._c)

    def probability(self, frame: Float32Array) -> float:
        """Speech probability for one 512-sample frame at 16 kHz."""
        if frame.size != 512:
            raise ValueError(f"Silero VAD expects 512 samples per frame, got {frame.size}")

        window = np.asarray(frame, dtype=np.float32)[None, :]
        if self._mode == "state":
            outputs = self._session.run(
                None, {"input": window, "state": self._state, "sr": self._sr}
            )
            self._state = outputs[1]
        else:
            assert self._c is not None  # set together with the mode
            outputs = self._session.run(
                None, {"input": window, "h": self._state, "c": self._c, "sr": self._sr}
            )
            self._state = outputs[1]
            self._c = outputs[2]
        return float(np.ravel(outputs[0])[0])


class VadGate:
    """Turns a stream of speech probabilities into start / end / EOU signals.

    Stateless with respect to wall-clock time: callers pass the audio timestamp of the frame, so
    the same fixture always produces the same events.
    """

    def __init__(
        self,
        *,
        start_threshold: float = START_THRESHOLD,
        stop_threshold: float = STOP_THRESHOLD,
        min_speech_ms: float = MIN_SPEECH_MS,
        end_silence_ms: float = SPEECH_END_SILENCE_MS,
        eou_silence_ms: float = EOU_SILENCE_MS,
        max_utterance_ms: float = MAX_UTTERANCE_MS,
        frame_ms: float = FRAME_MS,
    ) -> None:
        if not 0.0 < stop_threshold <= start_threshold < 1.0:
            raise ValueError("thresholds must satisfy 0 < stop <= start < 1")
        if end_silence_ms > eou_silence_ms:
            raise ValueError("end_silence_ms must not exceed eou_silence_ms")
        self.start_threshold = start_threshold
        self.stop_threshold = stop_threshold
        self.min_speech_ms = min_speech_ms
        self.end_silence_ms = end_silence_ms
        self.eou_silence_ms = eou_silence_ms
        self.max_utterance_ms = max_utterance_ms
        self.frame_ms = frame_ms
        self._in_speech: bool = False
        self._candidate_ms: float = 0.0
        self._silence_ms: float = 0.0
        self._speech_started_ms: float | None = None
        self._end_sent: bool = False
        self._last_voiced_ms: float | None = None

    @property
    def in_speech(self) -> bool:
        """True between ``speech_start`` and the end of the utterance."""
        return self._in_speech

    @property
    def silence_ms(self) -> float:
        """Silence accumulated since the last voiced frame."""
        return self._silence_ms

    @property
    def last_voiced_ms(self) -> float | None:
        """Timestamp of the most recent voiced frame."""
        return self._last_voiced_ms

    def reset(self) -> None:
        """Forget the current utterance and the last voiced frame."""
        self._reset_utterance()
        self._last_voiced_ms = None

    def process(self, probability: float, *, timestamp_ms: float) -> tuple[VadSignal, ...]:
        """Feed one frame's probability (timestamped at the frame's end) and collect signals."""
        signals: list[VadSignal] = []
        voiced = probability >= self.start_threshold

        if not self._in_speech:
            if voiced:
                self._last_voiced_ms = timestamp_ms
                self._candidate_ms += self.frame_ms
                if self._candidate_ms >= self.min_speech_ms:
                    self._in_speech = True
                    self._speech_started_ms = timestamp_ms - self._candidate_ms
                    self._end_sent = False
                    signals.append(self._signal("speech_start", timestamp_ms, probability))
            else:
                self._candidate_ms = 0.0
            return tuple(signals)

        if voiced:
            self._last_voiced_ms = timestamp_ms
            self._silence_ms = 0.0
            self._end_sent = False
        elif probability < self.stop_threshold:
            self._silence_ms += self.frame_ms
        else:
            # The hysteresis band: not voiced, but not below the stop threshold either. It used to
            # freeze the silence clock — a room's reverb tail lives here, and that pause is the
            # systematic term behind the real-microphone EOU shortfall. Half weight is enough to
            # let the tail run out without mistaking steady room noise for silence.
            self._silence_ms += self.frame_ms * DEADBAND_WEIGHT

        started_ms = self._speech_started_ms
        if started_ms is not None and timestamp_ms - started_ms >= self.max_utterance_ms:
            signals.append(self._signal("utterance_overflow", timestamp_ms, probability))
            self._reset_utterance()
            return tuple(signals)

        if self._silence_ms > 0.0:
            if not self._end_sent and self._silence_ms >= self.end_silence_ms:
                self._end_sent = True
                signals.append(self._signal("speech_end", timestamp_ms, probability))
            if self._silence_ms >= self.eou_silence_ms:
                signals.append(self._signal("end_of_utterance", timestamp_ms, probability))
                self._reset_utterance()

        return tuple(signals)

    def _signal(self, kind: VadSignalKind, timestamp_ms: float, probability: float) -> VadSignal:
        return VadSignal(
            kind=kind,
            timestamp_ms=timestamp_ms,
            probability=probability,
            last_voiced_ms=self._last_voiced_ms,
        )

    def _reset_utterance(self) -> None:
        self._in_speech = False
        self._candidate_ms = 0.0
        self._silence_ms = 0.0
        self._speech_started_ms = None
        self._end_sent = False


class VadStream(Protocol):
    """What the frame processor needs from a VAD (seam for scripted/test streams)."""

    @property
    def gate(self) -> VadGate:
        """The decision gate behind the stream."""
        ...

    @property
    def ready(self) -> bool:
        """Whether a model is loaded."""
        ...

    def reset(self) -> None:
        """Forget model and gate state."""
        ...

    def push(
        self, frame: Float32Array, *, timestamp_ms: float
    ) -> tuple[float, tuple[VadSignal, ...]]:
        """Score one frame and return the signals it produced."""
        ...


class StreamingVad:
    """Model + gate: one frame in, (probability, signals) out."""

    def __init__(self, model: SileroVad | None, gate: VadGate | None = None) -> None:
        self._model = model
        self._gate = gate if gate is not None else VadGate()

    @property
    def gate(self) -> VadGate:
        """The gate, exposed so callers can read ``in_speech``/``last_voiced_ms``."""
        return self._gate

    @property
    def ready(self) -> bool:
        """True when a model is loaded (the gate alone cannot detect speech)."""
        return self._model is not None

    def reset(self) -> None:
        """Reset both the model's recurrent state and the gate."""
        if self._model is not None:
            self._model.reset()
        self._gate.reset()

    def push(
        self, frame: Float32Array, *, timestamp_ms: float
    ) -> tuple[float, tuple[VadSignal, ...]]:
        """Score one frame and advance the gate."""
        probability = 0.0 if self._model is None else self._model.probability(frame)
        return probability, self._gate.process(probability, timestamp_ms=timestamp_ms)
