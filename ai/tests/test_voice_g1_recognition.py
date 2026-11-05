"""Local speech-recognition adapter tests; model inference is fully mocked."""
from types import SimpleNamespace

import numpy as np
import pytest

from ai.src.voice.recognition.base import normalize_transcript, SttConfig
from ai.src.voice.recognition.faster_whisper_stt import FasterWhisperSttProvider


def test_normalization_is_lowercase_and_collapses_whitespace_and_punctuation():
    assert normalize_transcript("  OPEN,\tThe   WINDOW! ") == "open the window"
    assert normalize_transcript("") == ""


def test_provider_uses_cpu_int8_and_configured_language():
    calls = {}
    class Model:
        def transcribe(self, waveform, **kwargs):
            calls["waveform"] = waveform.copy()
            calls["kwargs"] = kwargs
            return ([SimpleNamespace(text=" Hello ", avg_logprob=-.2,
                                      no_speech_prob=.1)], SimpleNamespace())
    config = SttConfig(model_name="tiny.en", compute_type="int8",
                       cpu_threads=2, beam_size=3, language="en")
    provider = FasterWhisperSttProvider(config, model_instance=Model())
    result = provider.transcribe(np.ones(16000), 1000)
    assert calls["kwargs"]["language"] == "en"
    assert calls["kwargs"]["beam_size"] == 3
    assert calls["kwargs"]["vad_filter"] is False
    assert result.transcript_raw == "Hello"
    assert result.transcript_normalized == "hello"
    assert result.metrics.model_name == "tiny.en"
    assert result.metrics.compute_type == "int8"
    assert result.metrics.audio_duration_ms == 1000
    assert result.metrics.avg_logprob == pytest.approx(-.2)


def test_empty_waveform_is_rejected():
    provider = FasterWhisperSttProvider(model_instance=object())
    with pytest.raises(ValueError, match="empty"):
        provider.transcribe(np.array([], dtype=np.float32), 0)


def test_closed_provider_rejects_transcription():
    provider = FasterWhisperSttProvider(model_instance=object())
    provider.close()
    with pytest.raises(RuntimeError, match="closed"):
        provider.transcribe(np.ones(16, dtype=np.float32), 1)


def test_empty_recognition_result_has_neutral_metrics():
    class Model:
        def transcribe(self, *_args, **_kwargs):
            return ([], SimpleNamespace())
    provider = FasterWhisperSttProvider(model_instance=Model())
    result = provider.transcribe(np.ones(16000, dtype=np.float32), 1000)
    assert result.transcript_raw == ""
    assert result.transcript_normalized == ""
    assert result.metrics.avg_logprob == 0
    assert result.metrics.no_speech_prob == 0
    assert result.metrics.min_token_prob == 0
