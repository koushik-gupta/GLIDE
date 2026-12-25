import numpy as np
import pytest

from ai.src.voice.audio.capture import AudioCapture, AudioCaptureConfig, AudioFrame
from ai.src.voice.audio.vad import SileroVadDetector, VadConfig
from ai.src.voice.audio.utterance_manager import UtteranceConfig, UtteranceManager


def frame(index, t_ms, amp=0.2):
    return AudioFrame(
        samples=np.full(512, amp, dtype=np.float32),
        sample_rate_hz=16000,
        captured_monotonic_ms=t_ms,
        frame_index=index,
    )


def test_software_mute_purges_buffer_and_prevents_frame_delivery():
    capture = AudioCapture(AudioCaptureConfig(start_muted=True), start_stream=False)
    capture._on_audio_callback(np.ones((512, 1), dtype=np.float32), 512, None, None)
    assert capture.pop_frame(timeout_s=0) is None
    assert capture.set_software_mute(False)
    capture._on_audio_callback(np.ones((512, 1), dtype=np.float32), 512, None, None)
    assert capture.pop_frame(timeout_s=0) is not None
    assert capture.set_software_mute(True)
    assert capture.pop_frame(timeout_s=0) is None


def test_vad_fails_closed_without_model_unless_test_fallback_explicit():
    vad = SileroVadDetector(VadConfig(onnx_model_path="/definitely/missing/model.onnx"))
    assert vad.using_onnx is False
    assert "ONNX model unavailable" in vad.backend_error
    assessment = vad.evaluate_frame(frame(1, 1000))
    assert assessment.speech_probability == 0.0
    assert assessment.is_speech_onset_candidate is False

    fallback_vad = SileroVadDetector(VadConfig(
        onnx_model_path="/definitely/missing/model.onnx", allow_energy_fallback=True))
    fallback_vad.set_tts_lockout(True)
    assessment = fallback_vad.evaluate_frame(frame(1, 1000))
    assert assessment.suppressed_by_tts
    assert assessment.speech_probability == 0.0


def test_utterance_preserves_first_onset_timestamp_and_endpoints():
    vad = SileroVadDetector(VadConfig(
        onnx_model_path="/definitely/missing/model.onnx", allow_energy_fallback=True
    ))
    manager = UtteranceManager(UtteranceConfig(onset_confirm_frames=2,
                                                min_speech_duration_ms=32,
                                                min_silence_duration_ms=64,
                                                pre_roll_frames=2))
    onset = None
    for i, t in enumerate((1000, 1032), 1):
        onset, _ = manager.process_frame(frame(i, t), vad.evaluate_frame(frame(i, t)))
    assert onset is not None
    assert onset.t_speech_start_monotonic_ms == 1000
    completed = None
    for i, t in enumerate((1064, 1096, 1128), 3):
        quiet = frame(i, t, amp=0.0)
        _, completed = manager.process_frame(
            quiet,
            type("Assessment", (), {"suppressed_by_tts": False,
                                     "is_speech_onset_candidate": False,
                                     "is_speech_continuing": False})(),
        )
        if completed:
            break
    assert completed is not None
    assert completed.t_speech_start_monotonic_ms == 1000


def test_coordinator_records_transcript_as_observation_only_without_dispatch():
    from ai.src.voice.coordinator import VoiceCoordinator
    from ai.src.voice.schemas import SttMetrics, VoiceEventEnvelope, VoiceEventType
    coordinator = VoiceCoordinator(manage_worker_process=False)
    coordinator.handle_event(VoiceEventEnvelope(
        event_type=VoiceEventType.SPEECH_START, sequence=1, utterance_id="u-test",
        t_speech_start_monotonic_ms=1000))
    coordinator.handle_event(VoiceEventEnvelope(
        event_type=VoiceEventType.TRANSCRIPT, sequence=2, utterance_id="u-test",
        t_speech_start_monotonic_ms=1000, t_speech_end_monotonic_ms=1400,
        t_stt_complete_monotonic_ms=1500, transcript_raw="Click the button",
        transcript_normalized="click the button", stt_metrics=SttMetrics()))
    obs = coordinator.observations[-1]
    assert obs.observation_only is True
    assert obs.dispatched_action is None
    assert obs.anchor is not None
    assert obs.t_speech_start_monotonic_ms == 1000
    coordinator.stop()


def test_hybrid_orchestrator_can_attach_observation_only_voice_without_spawning():
    from ai.src.main_hybrid import HybridOrchestrator
    orchestrator = HybridOrchestrator(vision_only=True, enable_voice=True,
                                      voice_supervised_external=True)
    try:
        assert orchestrator.voice_coordinator is not None
        assert orchestrator.voice_coordinator.OBSERVATION_ONLY_G1 is True
    finally:
        orchestrator.close()


def test_coordinator_accepts_new_sequence_epoch_after_worker_restart():
    from ai.src.voice.coordinator import VoiceCoordinator
    from ai.src.voice.schemas import VoiceEventEnvelope, VoiceEventType
    coordinator = VoiceCoordinator(manage_worker_process=False)
    coordinator.handle_event(VoiceEventEnvelope(event_type=VoiceEventType.WORKER_READY,
                                                sequence=5, worker_pid=101))
    coordinator.handle_event(VoiceEventEnvelope(event_type=VoiceEventType.WORKER_READY,
                                                sequence=1, worker_pid=202))
    assert coordinator.status().worker_ready
    assert coordinator.malformed_events_rejected == 0
    coordinator.stop()


def test_voice_config_defaults_are_isolated_between_instances():
    from ai.src.config import Config, DEFAULT_CONFIG
    first = Config()
    second = Config()
    first._data["voice"]["start_muted"] = True
    assert second.get("voice")["start_muted"] is False
    assert DEFAULT_CONFIG["voice"]["start_muted"] is False


def test_transcript_normalization_collapses_whitespace_and_punctuation():
    from ai.src.voice.recognition.base import normalize_transcript

    assert normalize_transcript("  CLICK,   The BUTTON! ") == "click the button"


def test_callback_health_detects_stream_with_no_first_frame(monkeypatch):
    import sys
    from ai.src.voice.audio import capture as capture_module

    class FakeStream:
        device = "test-microphone"
        def start(self):
            pass
        def stop(self):
            pass
        def close(self):
            pass

    class FakeSoundDevice:
        @staticmethod
        def query_devices(device=None, kind=None):
            return {"index": 4, "name": "Fake input"}

        @staticmethod
        def InputStream(**_kwargs):
            assert _kwargs["device"] == 4
            return FakeStream()

    monkeypatch.setitem(sys.modules, "sounddevice", FakeSoundDevice)
    clock = {"now": 1000}
    monkeypatch.setattr(capture_module, "now_monotonic_ms", lambda: clock["now"])
    capture = AudioCapture(AudioCaptureConfig(callback_stall_ms=500), start_stream=False)
    assert capture.start()
    assert capture.check_callback_health(now_ms=6000) == (True, "")
    clock["now"] = 6001

    healthy, message = capture.check_callback_health()

    assert healthy is False
    assert message == "Audio callback did not start within 5001 ms"
    capture.stop()


def test_silero_v6_onnx_uses_128_state_and_64_sample_context(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from ai.src.voice.audio import vad as vad_module

    model_path = tmp_path / "silero_vad_v6.onnx"
    model_path.write_bytes(b"fake model")

    class FakeSession:
        def __init__(self):
            self.calls = []

        def get_inputs(self):
            return [
                SimpleNamespace(name="input", shape=[1, 576]),
                SimpleNamespace(name="h", shape=[1, 1, 128]),
                SimpleNamespace(name="c", shape=[1, 1, 128]),
            ]

        def get_outputs(self):
            return [
                SimpleNamespace(name="output"),
                SimpleNamespace(name="hn"),
                SimpleNamespace(name="cn"),
            ]

        def run(self, _outputs, feeds):
            self.calls.append({key: value.copy() for key, value in feeds.items()})
            assert feeds["input"].shape == (1, 576)
            assert feeds["h"].shape == (1, 1, 128)
            assert feeds["c"].shape == (1, 1, 128)
            return (
                np.array([[0.9]], dtype=np.float32),
                np.ones((1, 1, 128), dtype=np.float32),
                np.ones((1, 1, 128), dtype=np.float32),
            )

    fake_session = FakeSession()

    class FakeOrt:
        class SessionOptions:
            def __init__(self):
                self.intra_op_num_threads = 0
                self.inter_op_num_threads = 0

        @staticmethod
        def InferenceSession(*_args, **_kwargs):
            return fake_session

    monkeypatch.setitem(sys.modules, "onnxruntime", FakeOrt)
    monkeypatch.setattr(vad_module, "now_monotonic_ms", lambda: 10_000)
    detector = SileroVadDetector(VadConfig(onnx_model_path=str(model_path)))

    detector._infer_locked(np.full(512, 0.25, dtype=np.float32))
    detector._infer_locked(np.full(512, 0.50, dtype=np.float32))

    assert fake_session.calls[0]["input"].shape == (1, 576)
    assert np.all(fake_session.calls[0]["input"][:, :64] == 0.0)
    assert np.all(fake_session.calls[1]["input"][:, :64] == 0.25)
    assert np.all(fake_session.calls[1]["input"][:, 64:] == 0.50)


def test_explicit_missing_vad_model_does_not_auto_discover_other_models(tmp_path, monkeypatch):
    import sys
    from ai.src.voice.audio.vad import SileroVadDetector, VadConfig

    package_dir = tmp_path / "faster_whisper"
    assets_dir = package_dir / "assets"
    assets_dir.mkdir(parents=True)
    (assets_dir / "silero_vad_v6.onnx").write_bytes(b"other model")
    package = type(sys)("faster_whisper")
    package.__file__ = str(package_dir / "__init__.py")
    monkeypatch.setitem(sys.modules, "faster_whisper", package)

    detector = SileroVadDetector(VadConfig(
        onnx_model_path=str(tmp_path / "explicitly-missing.onnx")
    ))
    assert detector.using_onnx is False
    assert "ONNX model unavailable" in detector.backend_error
    assessment = detector.evaluate_frame(frame(1, 1000))
    assert assessment.speech_probability == 0.0


def test_stalled_stream_can_be_closed_and_reopened_without_changing_mute_preference(monkeypatch):
    import sys
    from ai.src.voice.audio.capture import AudioCapture, AudioCaptureConfig

    streams = []

    class FakeStream:
        device = "test-microphone"
        def __init__(self):
            self.started = False
            self.stopped = False
            self.closed = False
        def start(self):
            self.started = True
        def stop(self):
            self.stopped = True
        def close(self):
            self.closed = True

    class FakeSoundDevice:
        @staticmethod
        def query_devices(device=None, kind=None):
            return {"index": 4, "name": "Fake input"}

        @staticmethod
        def InputStream(**_kwargs):
            assert _kwargs["device"] == 4
            stream = FakeStream()
            streams.append(stream)
            return stream

    monkeypatch.setitem(sys.modules, "sounddevice", FakeSoundDevice)
    capture = AudioCapture(AudioCaptureConfig(), start_stream=True)
    assert capture.stream_active

    capture.close_stalled_stream()

    assert not capture.stream_active
    assert capture.software_muted is False
    assert streams[0].stopped and streams[0].closed

    assert capture.set_software_mute(True)
    assert capture.set_software_mute(False)
    assert capture.stream_active
    assert len(streams) == 2
    capture.stop()


def test_capture_stop_blocks_audio_without_overwriting_software_mute_preference():
    capture = AudioCapture(AudioCaptureConfig(start_muted=False), start_stream=False)
    assert capture.software_muted is False

    capture.stop()

    assert capture.software_muted is False
    assert capture.stream_active is False
    assert capture.pop_frame(timeout_s=0) is None
