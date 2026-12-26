"""One Vosk decoder per segmented utterance, with a shared local model."""
import json
from pathlib import Path
import time

import numpy as np

from ..commands import VOCABULARY
from ..schemas import SttMetrics, now_monotonic_ms
from .base import SttProvider, SttResult, normalize_transcript


DEFAULT_MODEL = "vosk-model-small-en-us-0.15"


class VoskProvider(SttProvider):
    def __init__(self, directory, *, wake=False):
        if directory is not None and not (Path(directory) / "am/final.mdl").is_file():
            raise ValueError("Pass --vosk-model pointing to the extracted small English model folder")
        from vosk import KaldiRecognizer, Model
        try:
            self.model = Model(str(directory)) if directory else Model(model_name=DEFAULT_MODEL)
        except SystemExit as exc:
            raise RuntimeError("Vosk model unavailable. Supply --vosk-model PATH.") from exc
        self.decoder = KaldiRecognizer
        self.grammar = json.dumps([*VOCABULARY, *(["hey glide"] if wake else []), "no", "not", "do not", "never", "[unk]"])

    def transcribe(self, audio_samples_16k, audio_duration_ms):
        start = time.perf_counter()
        wave = np.asarray(audio_samples_16k, dtype=np.float32).reshape(-1)
        if not wave.size or self.model is None:
            raise ValueError("Missing waveform or closed Vosk provider")
        decoder = self.decoder(self.model, 16000, self.grammar)
        decoder.SetWords(True)
        decoder.AcceptWaveform((np.clip(wave, -1, 1) * 32767).astype("<i2").tobytes())
        data = json.loads(decoder.FinalResult())
        raw = data.get("text", "")
        words = data.get("result", [])
        confidence = min((word.get("conf", 0.) for word in words), default=0.)
        metrics = SttMetrics(model_name="vosk", compute_type="cpu",
                             min_token_prob=confidence if len(words) == len(raw.split()) else 0.,
                             inference_latency_ms=(time.perf_counter() - start) * 1000,
                             audio_duration_ms=audio_duration_ms)
        return SttResult(raw, normalize_transcript(raw), metrics, now_monotonic_ms())

    def close(self):
        self.model = None
