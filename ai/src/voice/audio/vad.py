"""Silero ONNX VAD with bounded streaming state and TTS lockout."""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from ..schemas import now_monotonic_ms
from .capture import AudioFrame

log = logging.getLogger("glide.voice.vad")


@dataclass
class VadConfig:
    sample_rate_hz: int = 16000
    onset_threshold: float = 0.50
    offset_threshold: float = 0.35
    default_tts_tail_guard_ms: int = 250
    onnx_model_path: Optional[str] = None
    allow_energy_fallback: bool = False


@dataclass(frozen=True)
class VadFrameAssessment:
    speech_probability: float
    is_speech_onset_candidate: bool
    is_speech_continuing: bool
    suppressed_by_tts: bool
    evaluated_monotonic_ms: int
    inference_latency_ms: float


def _fixed_shape(metadata, fallback):
    """Resolve ONNX metadata dimensions, substituting safe fallback values for dynamic axes."""
    raw = getattr(metadata, "shape", None)
    if not raw:
        return tuple(fallback)
    resolved = []
    for index, dimension in enumerate(raw):
        if isinstance(dimension, int) and dimension > 0:
            resolved.append(dimension)
        else:
            resolved.append(fallback[index] if index < len(fallback) else 1)
    return tuple(resolved)


class SileroVadDetector:
    FRAME_SAMPLES = 512

    def __init__(self, config: Optional[VadConfig] = None):
        self._cfg = config or VadConfig()
        if not (0.0 <= self._cfg.offset_threshold <= self._cfg.onset_threshold <= 1.0):
            raise ValueError("VAD thresholds must satisfy 0 <= offset <= onset <= 1")
        self._lock = threading.RLock()
        self._session = None
        self._using_onnx = False
        self._backend_error = ""
        self._input_names = []
        self._output_names = []
        self._input_shapes = {}
        self._state_shape = (2, 1, 128)
        self._h_shape = (2, 1, 64)
        self._c_shape = (2, 1, 64)
        self._context_size = 0
        self._tts_speaking = False
        self._tts_lockout_until_ms = 0
        self._state = None
        self._h = None
        self._c = None
        self._context = np.zeros((1, 0), dtype=np.float32)
        self._init_backend()

    @property
    def using_onnx(self):
        return self._using_onnx

    @property
    def backend_error(self):
        return self._backend_error

    def _resolve_onnx_path(self):
        # An explicit path is authoritative: do not silently substitute a different model.
        if self._cfg.onnx_model_path:
            explicit = Path(self._cfg.onnx_model_path)
            return explicit if explicit.is_file() else None

        env_path = os.environ.get("GLIDE_SILERO_VAD_ONNX_PATH", "").strip()
        if env_path:
            configured = Path(env_path)
            return configured if configured.is_file() else None

        paths = []
        try:
            import faster_whisper
            assets = Path(faster_whisper.__file__).resolve().parent / "assets"
            paths.extend([assets / "silero_vad_v6.onnx", assets / "silero_vad.onnx"])
        except Exception:
            pass
        paths.append(Path(__file__).resolve().parents[3] / "models" / "silero_vad.onnx")
        return next((path for path in paths if path.is_file()), None)

    def _init_backend(self):
        path = self._resolve_onnx_path()
        if path:
            try:
                import onnxruntime as ort

                options = ort.SessionOptions()
                options.intra_op_num_threads = 1
                options.inter_op_num_threads = 1
                self._session = ort.InferenceSession(
                    str(path),
                    sess_options=options,
                    providers=["CPUExecutionProvider"],
                )
                inputs = self._session.get_inputs()
                outputs = self._session.get_outputs()
                self._input_names = [item.name for item in inputs]
                self._output_names = [item.name for item in outputs]
                self._input_shapes = {
                    item.name: tuple(getattr(item, "shape", None) or ())
                    for item in inputs
                }
                if "state" in self._input_names:
                    self._state_shape = _fixed_shape(
                        next(item for item in inputs if item.name == "state"),
                        (2, 1, 128),
                    )
                else:
                    input_by_name = {item.name: item for item in inputs}
                    if "h" in input_by_name:
                        self._h_shape = _fixed_shape(input_by_name["h"], (2, 1, 64))
                    if "c" in input_by_name:
                        self._c_shape = _fixed_shape(input_by_name["c"], (2, 1, 64))

                input_shape = self._input_shapes.get("input") or (1, self.FRAME_SAMPLES)
                model_samples = (
                    input_shape[-1]
                    if input_shape and isinstance(input_shape[-1], int)
                    else self.FRAME_SAMPLES
                )
                if model_samples > self.FRAME_SAMPLES:
                    self._context_size = model_samples - self.FRAME_SAMPLES
                self._reset_states_locked()
                self._using_onnx = True
                return
            except Exception as exc:
                log.warning("Silero ONNX initialization failed: %s", exc)
                self._session = None

        self._backend_error = (
            "Silero VAD ONNX model unavailable; set GLIDE_SILERO_VAD_ONNX_PATH "
            "or install compatible model assets"
        )
        if self._cfg.allow_energy_fallback:
            log.warning("%s; explicitly enabled energy fallback is active", self._backend_error)
        else:
            # Keep the supervised worker alive and report degraded health. The
            # inference path below fails closed (zero speech probability).
            log.error("%s; speech detection is disabled", self._backend_error)

    def _reset_states_locked(self):
        self._state = np.zeros(self._state_shape, dtype=np.float32)
        self._h = np.zeros(self._h_shape, dtype=np.float32)
        self._c = np.zeros(self._c_shape, dtype=np.float32)
        self._context = np.zeros((1, self._context_size), dtype=np.float32)

    def reset_states(self):
        with self._lock:
            self._reset_states_locked()

    def set_tts_lockout(self, speaking: bool, tail_guard_ms: Optional[int] = None):
        now = now_monotonic_ms()
        guard = (
            self._cfg.default_tts_tail_guard_ms
            if tail_guard_ms is None
            else max(0, int(tail_guard_ms))
        )
        with self._lock:
            was_speaking = self._tts_speaking
            self._tts_speaking = bool(speaking)
            if speaking:
                self._tts_lockout_until_ms = now + 60_000
            elif was_speaking:
                self._tts_lockout_until_ms = now + guard
            self._reset_states_locked()

    def is_tts_locked_out(self, now_ms=None):
        now = now_monotonic_ms() if now_ms is None else int(now_ms)
        with self._lock:
            return self._tts_speaking or now < self._tts_lockout_until_ms

    def evaluate_frame(self, frame: AudioFrame):
        started = time.perf_counter()
        now = now_monotonic_ms()
        with self._lock:
            locked = (
                self._tts_speaking
                or frame.captured_monotonic_ms < self._tts_lockout_until_ms
                or now < self._tts_lockout_until_ms
            )
            if locked:
                self._reset_states_locked()
                probability = 0.0
            else:
                probability = self._infer_locked(frame.samples)
        return VadFrameAssessment(
            probability,
            probability >= self._cfg.onset_threshold,
            probability >= self._cfg.offset_threshold,
            locked,
            now_monotonic_ms(),
            (time.perf_counter() - started) * 1000,
        )

    def _sample_rate_tensor(self):
        if "sr" not in self._input_names:
            return None
        shape = self._input_shapes.get("sr", ())
        if not shape:
            return np.asarray(self._cfg.sample_rate_hz, dtype=np.int64)
        resolved_shape = tuple(
            dimension if isinstance(dimension, int) and dimension > 0 else 1
            for dimension in shape
        )
        return np.full(resolved_shape, self._cfg.sample_rate_hz, dtype=np.int64)

    def _infer_locked(self, samples):
        audio = np.asarray(samples, dtype=np.float32).reshape(1, -1)
        if audio.shape[1] < self.FRAME_SAMPLES:
            audio = np.pad(audio, ((0, 0), (0, self.FRAME_SAMPLES - audio.shape[1])))
        elif audio.shape[1] > self.FRAME_SAMPLES:
            audio = audio[:, :self.FRAME_SAMPLES]

        if not self._using_onnx:
            if not self._cfg.allow_energy_fallback:
                return 0.0
            rms = float(np.sqrt(np.mean(np.square(audio))))
            return float(np.clip((rms - 0.015) / 0.085, 0.0, 1.0))

        try:
            model_audio = (
                np.concatenate([self._context, audio], axis=1)
                if self._context_size
                else audio
            )
            feeds = {"input": model_audio}
            if "state" in self._input_names:
                feeds["state"] = self._state
            else:
                if "h" in self._input_names:
                    feeds["h"] = self._h
                if "c" in self._input_names:
                    feeds["c"] = self._c
            sample_rate = self._sample_rate_tensor()
            if sample_rate is not None:
                feeds["sr"] = sample_rate

            values = self._session.run(None, feeds)
            by_name = dict(zip(self._output_names, values))
            probability_output = by_name.get("output", by_name.get("prob", values[0]))
            probability = float(np.clip(np.asarray(probability_output).squeeze(), 0.0, 1.0))

            if "state" in self._input_names:
                state_output = by_name.get("stateN", values[1] if len(values) > 1 else self._state)
                self._state = state_output
            else:
                if "hn" in by_name:
                    self._h = by_name["hn"]
                elif "new_h" in by_name:
                    self._h = by_name["new_h"]
                elif len(values) > 1:
                    self._h = values[1]
                if "cn" in by_name:
                    self._c = by_name["cn"]
                elif "new_c" in by_name:
                    self._c = by_name["new_c"]
                elif len(values) > 2:
                    self._c = values[2]

            if self._context_size:
                self._context = audio[:, -self._context_size:].copy()
            return probability
        except Exception:
            log.exception("Silero ONNX inference failed closed")
            self._reset_states_locked()
            return 0.0
