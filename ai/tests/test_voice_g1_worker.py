"""Worker-runtime tests with fake capture, VAD, STT and protocol streams.

No microphone, ONNX model, Whisper download, or child process is required.
"""
import io
import numpy as np

from ai.src.voice.audio.capture import AudioFrame
from ai.src.voice.schemas import (
    HardwareMuteStatus, ListeningState, SttMetrics, VoiceControlEnvelope,
    VoiceControlType, VoiceEventType, decode_voice_event_line,
)
from ai.src.voice.recognition.base import SttResult

from ai.src.voice.transport import VoiceEventStreamWriter
from ai.src.voice.worker_main import VoiceWorkerRuntime


class FakeCapture:
    def __init__(self, muted=False, start_ok=True):
        self.software_muted = muted
        self.stream_active = not muted
        self.device_name = "fake-mic"
        self.last_error = ("", "")
        self.start_ok = start_ok
        self.stopped = False
        self.frames = []
    def start(self):
        self.stream_active = self.start_ok
        return self.start_ok
    def stop(self):
        self.stopped = True
        self.stream_active = False
    def set_software_mute(self, muted):
        self.software_muted = bool(muted)
        self.stream_active = not muted
        return True
    def check_callback_health(self):
        return True, ""
    def pop_frame(self, _timeout):
        return self.frames.pop(0) if self.frames else None


class FakeVad:
    backend_error = ""
    _cfg = type("Cfg", (), {"allow_energy_fallback": False})()
    def __init__(self):
        self.lockouts = []
        self.resets = 0
        self.assessment = None
    def evaluate_frame(self, frame):
        return self.assessment
    def set_tts_lockout(self, speaking, tail_guard_ms):
        self.lockouts.append((speaking, tail_guard_ms))
    def reset_states(self):
        self.resets += 1


class FakeUtteranceManager:
    def __init__(self):
        self.resets = 0
        self.result = (None, None)
    def reset(self):
        self.resets += 1
    def process_frame(self, frame, assessment):
        return self.result


class FakeStt:
    startup_error = ""
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls, self.closed = result, error, [], False
    def transcribe(self, samples, duration):
        self.calls.append((samples, duration))
        if self.error:
            raise self.error
        return self.result
    def close(self):
        self.closed = True


def _runtime(capture=None, vad=None, manager=None, stt=None, sink=None):
    sink = sink or io.StringIO()
    writer = VoiceEventStreamWriter(sink)
    holder = {}
    class StopAfterReadyWriter:
        def emit(self, event):
            result = writer.emit(event)
            if event.event_type == VoiceEventType.WORKER_READY:
                holder["runtime"]._stop_event.set()
            return result
        def close(self):
            writer.close()
    runtime = VoiceWorkerRuntime(
        capture=capture or FakeCapture(), vad=vad or FakeVad(),
        utterance_mgr=manager or FakeUtteranceManager(),
        stt=stt or FakeStt(), event_writer=StopAfterReadyWriter(),
        ctrl_in_stream=io.StringIO(""), health_interval_s=3600,
        hardware_mute_probe=lambda: HardwareMuteStatus.UNKNOWN,
    )
    holder["runtime"] = runtime
    return runtime, sink


def _events(sink):
    return [decode_voice_event_line(line) for line in sink.getvalue().splitlines()]


def test_worker_run_emits_ready_then_shutdown_and_closes_resources():
    capture, stt = FakeCapture(), FakeStt()
    runtime, sink = _runtime(capture=capture, stt=stt)
    assert runtime.run() == 0
    kinds = [event.event_type for event in _events(sink)]
    assert VoiceEventType.WORKER_READY in kinds
    assert kinds[-1] == VoiceEventType.WORKER_SHUTDOWN
    assert capture.stopped and stt.closed


def test_worker_starts_muted_without_opening_capture():
    capture = FakeCapture(muted=True)
    runtime, sink = _runtime(capture=capture)
    runtime.run()
    ready = next(e for e in _events(sink) if e.event_type == VoiceEventType.WORKER_READY)
    assert ready.listening_state == ListeningState.MUTED
    assert ready.software_muted


def test_worker_reports_audio_open_failure_as_degraded():
    capture = FakeCapture(start_ok=False)
    capture.stream_active = False
    capture.last_error = ("AUDIO_DEVICE_OPEN_FAILED", "no device")
    runtime, sink = _runtime(capture=capture)
    runtime.run()
    events = _events(sink)
    assert any(e.event_type == VoiceEventType.AUDIO_DEVICE_FAILURE for e in events)
    ready = next(e for e in events if e.event_type == VoiceEventType.WORKER_READY)
    assert ready.listening_state == ListeningState.DEGRADED_NO_MIC


def test_mute_and_unmute_controls_reset_audio_pipeline():
    capture, vad, manager = FakeCapture(), FakeVad(), FakeUtteranceManager()
    runtime, sink = _runtime(capture=capture, vad=vad, manager=manager)
    runtime.handle_control_envelope(VoiceControlEnvelope(
        command_type=VoiceControlType.SET_MUTE, muted=True))
    assert capture.software_muted
    assert runtime._state == ListeningState.MUTED
    runtime.handle_control_envelope(VoiceControlEnvelope(
        command_type=VoiceControlType.SET_MUTE, muted=False))
    assert not capture.software_muted
    assert runtime._state == ListeningState.LISTENING
    assert manager.resets == 2 and vad.resets == 2
    assert [e.event_type for e in _events(sink)].count(VoiceEventType.MUTE_STATE) == 2


def test_tts_lockout_is_forwarded_and_clears_active_utterance():
    vad, manager = FakeVad(), FakeUtteranceManager()
    runtime, sink = _runtime(vad=vad, manager=manager)
    runtime.handle_control_envelope(VoiceControlEnvelope(
        command_type=VoiceControlType.TTS_LOCKOUT, tts_speaking=True, tail_guard_ms=400))
    assert vad.lockouts == [(True, 400)]
    assert manager.resets == 1
    assert runtime._state == ListeningState.TTS_LOCKOUT
    runtime.handle_control_envelope(VoiceControlEnvelope(
        command_type=VoiceControlType.TTS_LOCKOUT, tts_speaking=False, tail_guard_ms=400))
    assert vad.lockouts[-1] == (False, 400)


def test_shutdown_control_stops_worker_loop():
    runtime, _ = _runtime()
    runtime.handle_control_envelope(VoiceControlEnvelope(
        command_type=VoiceControlType.SHUTDOWN, reason="test"))
    assert runtime._stop_event.is_set()
    assert runtime._shutdown_reason == "test"


def test_ping_control_emits_health():
    runtime, sink = _runtime()
    runtime.handle_control_envelope(VoiceControlEnvelope(command_type=VoiceControlType.PING))
    assert _events(sink)[-1].event_type == VoiceEventType.HEALTH


def test_successful_transcription_emits_ordered_speech_and_transcript_events():
    from ai.src.voice.audio.utterance_manager import CompletedUtterance
    utterance = CompletedUtterance("utt-1", np.ones(1024, dtype=np.float32),
                                   16000, 1000, 1064, 64)
    manager = FakeUtteranceManager()
    manager.result = (None, utterance)
    result = SttResult("Open settings", "open settings", SttMetrics(),
                       1100)
    stt = FakeStt(result=result)
    runtime, sink = _runtime(manager=manager, stt=stt)
    runtime.process_audio_frame(AudioFrame(np.ones(512, dtype=np.float32), 16000, 1064, 1))
    events = _events(sink)
    assert [e.event_type for e in events] == [
        VoiceEventType.SPEECH_END, VoiceEventType.TRANSCRIPT]
    assert events[-1].t_speech_start_monotonic_ms == 1000
    assert events[-1].t_stt_complete_monotonic_ms == 1100
    assert len(stt.calls) == 1


def test_stt_exception_emits_recognition_error_not_worker_crash():
    from ai.src.voice.audio.utterance_manager import CompletedUtterance
    utterance = CompletedUtterance("utt-2", np.ones(1024, dtype=np.float32),
                                   16000, 1000, 1064, 64)
    manager = FakeUtteranceManager()
    manager.result = (None, utterance)
    runtime, sink = _runtime(manager=manager, stt=FakeStt(error=RuntimeError("model failed")))
    runtime.process_audio_frame(AudioFrame(np.ones(512, dtype=np.float32), 16000, 1064, 1))
    error = _events(sink)[-1]
    assert error.event_type == VoiceEventType.RECOGNITION_ERROR
    assert error.error_code == "STT_INFERENCE_ERROR"
    assert runtime._state == ListeningState.LISTENING


def test_speech_onset_event_uses_first_audio_timestamp():
    onset = type("Onset", (), {"utterance_id": "utt-onset",
                               "t_speech_start_monotonic_ms": 777})()
    manager = FakeUtteranceManager()
    manager.result = (onset, None)
    runtime, sink = _runtime(manager=manager)
    runtime.process_audio_frame(AudioFrame(np.ones(512, dtype=np.float32), 16000, 900, 1))
    event = _events(sink)[-1]
    assert event.event_type == VoiceEventType.SPEECH_START
    assert event.t_speech_start_monotonic_ms == 777


def test_observation_worker_has_no_input_client_or_action_dispatch_imports():
    import ast
    from pathlib import Path
    source = Path(__file__).parents[1] / "src" / "voice" / "worker_main.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imported_names = set()
    referenced_names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported_names.add(node.module or "")
            imported_names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Name):
            referenced_names.add(node.id)
        elif isinstance(node, ast.Attribute):
            referenced_names.add(node.attr)
    forbidden = {"InputClient", "dispatch_action", "dispatch_input_action"}
    assert not (forbidden & imported_names)
    assert not (forbidden & referenced_names)


def test_worker_ready_stays_degraded_when_models_missing_with_active_microphone():
    capture = FakeCapture()
    vad = FakeVad()
    vad.backend_error = "Silero model unavailable"
    stt = FakeStt()
    stt.startup_error = "Whisper model unavailable"
    runtime, sink = _runtime(capture=capture, vad=vad, stt=stt)

    # The fake microphone is active before run(); the ready event snapshots
    # the state before run()'s finally block shuts the capture down.
    assert capture.stream_active is True
    assert runtime.run() == 0

    events = _events(sink)
    ready = next(e for e in events if e.event_type == VoiceEventType.WORKER_READY)
    assert ready.listening_state == ListeningState.DEGRADED_NO_MIC
    assert capture.stopped is True



def test_successful_unmute_clears_device_fault_report_latch():
    runtime, _ = _runtime(capture=FakeCapture())
    runtime._device_fault_reported = True

    runtime.handle_control_envelope(VoiceControlEnvelope(
        command_type=VoiceControlType.SET_MUTE, muted=False))

    assert runtime._capture.stream_active is True
    assert runtime._device_fault_reported is False


def test_worker_shutdown_event_preserves_unmuted_preference():
    capture = FakeCapture(muted=False)
    runtime, sink = _runtime(capture=capture)

    runtime.shutdown("test_shutdown")

    event = _events(sink)[-1]
    assert event.event_type == VoiceEventType.WORKER_SHUTDOWN
    assert event.software_muted is False
    assert capture.stopped is True
