"""Voice preview stays usable in CI without audio hardware or model downloads."""
import json
from queue import Queue
from threading import Event, Thread
from types import SimpleNamespace

import numpy as np
import pytest

from ai.src.voice import preview
from ai.src.voice.audio.capture import AudioFrame
from ai.src.voice.commands import COMMANDS, CommandFilter, Decision
from ai.src.voice.recognition import SttResult
from ai.src.voice.recognition.vosk_stt import VoskProvider
from ai.src.voice.schemas import SttMetrics


def result(text, at=700, **kwargs):
    return SttResult(text, text.lower(), SttMetrics(**kwargs), at)


@pytest.mark.parametrize("cmd", COMMANDS)
def test_command(cmd):
    event = result(cmd.upper().replace(" ", "-") + ".")
    assert CommandFilter("whisper").check(event, 100, 400).command == cmd


@pytest.mark.parametrize("text", ["please do not click", "do not click", "click click",
                                  "click [unk]", "head", "", "pause and resume"])
def test_no_substring_match(text):
    assert not CommandFilter("whisper").check(result(text), 100, 400).command


def test_filters_and_release():
    policy = CommandFilter("whisper")
    assert policy.check(result("hold"), 100, 400).command == "hold"
    assert policy.check(result("hold"), 100, 400).reason == "stale"
    assert policy.check(result("hold", 900), 500, 800).reason == "duplicate"
    assert policy.check(result("release", 1200), 850, 1100).command == "release"
    assert policy.check(result("click", 5000), 1500, 1800).reason == "stale"
    assert policy.check(result("click", 7000), 2000, 6500).reason == "too long"


@pytest.mark.parametrize("engine,metrics", [
    ("whisper", dict(avg_logprob=-1.1)), ("whisper", dict(no_speech_prob=.9)),
    ("whisper", dict(avg_logprob=float("nan"))), ("vosk", dict(min_token_prob=.5))])
def test_reject_low_confidence(engine, metrics):
    assert not CommandFilter(engine).check(result("click", **metrics), 100, 400).command


def test_vosk_pcm_and_weakest_word(monkeypatch, tmp_path):
    class Decoder:
        def __init__(self, model, rate, grammar):
            assert rate == 16000 and "[unk]" in json.loads(grammar)

        def SetWords(self, enabled):
            assert enabled

        def AcceptWaveform(self, data):
            assert np.frombuffer(data, dtype="<i2").tolist() == [-32767, 0, 32767]

        def FinalResult(self):
            return '{"text":"right click","result":[{"conf":0.95},{"conf":0.72}]}'

    monkeypatch.setitem(__import__("sys").modules, "vosk",
                        SimpleNamespace(Model=str, KaldiRecognizer=Decoder))
    (tmp_path / "am").mkdir()
    (tmp_path / "am/final.mdl").touch()
    provider = VoskProvider(tmp_path)
    assert provider.transcribe([-2, 0, 2], 1).metrics.min_token_prob == .72
    provider.close()


def test_scoring_counts_misses_duplicates_and_negative_controls():
    trial = preview.Trial(100, ["a", "b"])
    click = Decision("click", "", 310, 45)
    trial.record("a", 99, click)
    trial.record("a", 100, click)
    trial.record("a", trial.end - 1, click)
    trial.record("a", trial.end, click)
    trial.record("b", 100, click)
    trial.record("b", 500, click)
    report = trial.summary()
    assert report["a"]["correct"] == report["a"]["false_activations"] == 1
    assert report["b"]["correct"] == report["b"]["false_activations"] == 0
    assert report["a"]["prompts"] == len(COMMANDS)
    assert report["a"]["median_latency_ms"] == 310


def test_compare_same_audio_and_cleanup(monkeypatch):
    stop, events, closed, waveforms = Event(), Queue(), [], []

    class Capture:
        device_name = "test"
        index = 0

        def start(self):
            return True

        def check_callback_health(self):
            return True, ""

        def pop_frame(self):
            self.index += 1
            if self.index > 20:
                stop.wait(.01)
                return None
            return AudioFrame(np.ones(512, dtype=np.float32), 16000, 32*self.index, self.index)

        def stop(self):
            closed.append("mic")

    class Provider:
        def transcribe(self, wave, duration):
            waveforms.append(wave)
            return result("Click", min_token_prob=.96)

        def close(self):
            closed.append("stt")

    def assess(frame):
        speech = 4 <= frame.frame_index < 10
        return SimpleNamespace(speech_probability=float(speech), suppressed_by_tts=False,
                               is_speech_onset_candidate=speech, is_speech_continuing=speech)

    monkeypatch.setattr(preview, "AudioCapture", lambda *a, **k: Capture())
    monkeypatch.setattr(preview, "SileroVadDetector",
                        lambda: SimpleNamespace(using_onnx=True, evaluate_frame=assess))
    monkeypatch.setattr(preview, "VoskProvider", lambda path: Provider())
    monkeypatch.setattr(preview, "FasterWhisperSttProvider", lambda cfg: Provider())
    args = SimpleNamespace(engines=["vosk", "whisper"], device=None, vosk_model="", model="base.en")
    thread = Thread(target=preview.listen, args=(args, stop, events), daemon=True)
    thread.start()
    found = {}
    try:
        while len(found) < 2:
            event = events.get(timeout=3)
            assert event[0] != "error", event
            if event[0] == "result":
                found[event[1]] = event[-1].command
    finally:
        stop.set()
        thread.join(2)
    assert found == {"vosk": "click", "whisper": "click"}
    assert waveforms[0] is waveforms[1]
    assert closed == ["mic", "stt", "stt"]


def test_report_distinguishes_slow_weak_incorrect_and_missing():
    trial = preview.Trial(0, ["whisper"])
    policy = CommandFilter("whisper")
    for i, (text, delay, prob) in enumerate([
            ("click", 1600, -.3), ("double click", 480, -1.2),
            ("hold", 400, -.1), ("private conversation", 300, -.3)]):
        start = i * preview.SLOT
        end = start + 400
        event = result(text, end + delay, avg_logprob=prob)
        trial.record("whisper", start, policy.check(event, start, end))
    report = trial.summary()["whisper"]
    assert report["correct"] == 0
    assert report["matched_before_filters"] == 2
    assert report["median_decode_end_to_end_ms"] == 440
    assert report["rejection_counts"] == {"stale": 1, "weak speech evidence": 1, "unknown": 1}
    assert report["diagnostics"]["right click"][0]["candidate"] == "hold"
    assert report["no_event"] == list(COMMANDS[4:])
    assert "private conversation" not in json.dumps(report)


def test_preview_uses_single_pass_without_changing_general_stt():
    seen = []

    class Model:
        def transcribe(self, wave, **options):
            seen.append(options)
            return [], None

    for short in (True, False):
        provider = preview.FasterWhisperSttProvider(
            preview.SttConfig(short_commands=short), model_instance=Model())
        provider.transcribe(np.ones(512), 32)
    assert seen[0]["temperature"] == 0.0
    assert seen[0]["without_timestamps"]
    assert not seen[0]["condition_on_previous_text"]
    assert "temperature" not in seen[1]


def test_vosk_default_cached_model_and_failure(monkeypatch):
    from ai.src.voice.recognition.vosk_stt import DEFAULT_MODEL
    module = SimpleNamespace(Model=lambda model_name: model_name, KaldiRecognizer=object)
    monkeypatch.setitem(__import__("sys").modules, "vosk", module)
    assert VoskProvider(None).model == DEFAULT_MODEL

    def unavailable(model_name):
        raise SystemExit(1)

    module.Model = unavailable
    with pytest.raises(RuntimeError, match="Vosk model unavailable"):
        VoskProvider(None)
