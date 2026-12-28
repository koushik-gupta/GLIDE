"""GLIDE owns recognition and word revisions. GLIDE owns microphone privacy and dispatch."""
from dataclasses import dataclass
from time import perf_counter

import numpy as np

from glide_native import Worker
from .base import normalize_transcript
from ..schemas import now_monotonic_ms


@dataclass(frozen=True)
class NativeMetrics:
    inference_latency_ms: float
    # transcribe.cpp does not provide Whisper log probabilities.
    avg_logprob: None = None
    no_speech_prob: None = None


@dataclass(frozen=True)
class NativeResult:
    transcript_raw: str
    transcript_normalized: str
    metrics: NativeMetrics
    t_stt_complete_monotonic_ms: int
    native: bool = True
    task_status: bool = False


class RustSpeech:
    def __init__(self, model, vulkan=False):
        self.worker = Worker("voice", model, "vulkan" if vulkan else "cpu")
        self.turn = None
        self.sent = 0
        self.sequence = 0

    def transcribe(self, wave, duration, *, turn=None, final=True):
        # The existing single decoder executor serializes partials and finals.
        started = perf_counter()
        if turn is None or turn != self.turn:
            self.sequence += 1
            self.turn, self.sent = turn, 0
        if not self.sent <= wave.size <= 272000:
            raise ValueError("Invalid speech window")
        delta = np.asarray(wave[self.sent:], dtype="<f4")
        data = self.worker.call(dict(id=self.sequence, samples=delta.size, final=final),
                                delta.tobytes(), timeout=6)
        if data.get("id") != self.sequence or data.get("final") is not final:
            raise RuntimeError("Mismatched speech turn")
        self.sent = wave.size
        if final:
            self.turn, self.sent = None, 0
        text = data["text"]
        if not isinstance(text, str) or len(text) > 1024:
            raise ValueError("Invalid transcript")
        return NativeResult(text, normalize_transcript(text),
                            NativeMetrics((perf_counter()-started)*1000), now_monotonic_ms(),
                            task_status=final and data.get("status") is True)

    def reset(self):
        # Serialized behind any outstanding decode when the microphone is muted.
        self.turn, self.sent = None, 0
        if self.worker.call({"reset": True}, timeout=2).get("cleared") is not True:
            raise RuntimeError("Could not clear the native speech buffer")

    def close(self):
        self.worker.close()
