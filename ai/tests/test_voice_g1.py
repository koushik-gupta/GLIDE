"""Blueprint acceptance invariants for the integrated V1-G1 voice runtime."""
import io
import numpy as np
import pytest

from ai.src.voice.audio.capture import AudioCapture, AudioCaptureConfig, AudioFrame
from ai.src.voice.audio.utterance_manager import UtteranceConfig, UtteranceManager
from ai.src.voice.audio.vad import SileroVadDetector, VadConfig
from ai.src.voice.coordinator import VoiceCoordinator
from ai.src.voice.schemas import (
    MAX_EVENT_BYTES, SttMetrics, VoiceControlEnvelope, VoiceControlType,
    VoiceEventEnvelope, VoiceEventType, SchemaValidationError,
    encode_voice_control_line, decode_voice_event_line,
)
from ai.src.voice.transport import ParentProcessWatchdog, read_bounded_line


def _frame(index, stamp, amplitude=0.0):
    return AudioFrame(np.full(512, amplitude, dtype=np.float32), 16000, stamp, index)


def test_protocol_v1_event_prefix_and_schema():
    event = VoiceEventEnvelope(event_type=VoiceEventType.WORKER_READY, sequence=1)
    assert decode_voice_event_line("GLIDE_VOICE_EVENT " + __import__("json").dumps(event.to_dict()))


def test_protocol_rejects_oversized_event():
    with pytest.raises(SchemaValidationError):
        VoiceEventEnvelope(event_type=VoiceEventType.HEALTH, sequence=1,
                           error_message="x" * (MAX_EVENT_BYTES + 1)).to_dict()


def test_protocol_rejects_invalid_transcript_timestamp_order():
    event = VoiceEventEnvelope(event_type=VoiceEventType.TRANSCRIPT, sequence=1,
        utterance_id="u1", t_speech_start_monotonic_ms=100,
        t_speech_end_monotonic_ms=200, t_stt_complete_monotonic_ms=199,
        stt_metrics=SttMetrics())
    with pytest.raises(SchemaValidationError):
        event.validate()


def test_control_mute_is_schema_bounded_and_versioned():
    line = encode_voice_control_line(VoiceControlEnvelope(
        command_type=VoiceControlType.SET_MUTE, muted=True))
    assert line.startswith("GLIDE_VOICE_CTRL ")
    with pytest.raises(SchemaValidationError):
        VoiceControlEnvelope(command_type=VoiceControlType.TTS_LOCKOUT,
                             tail_guard_ms=5001).validate()


def test_audio_software_mute_stops_delivery_and_purges_ring():
    capture = AudioCapture(AudioCaptureConfig(start_muted=True), start_stream=False)
    capture._on_audio_callback(np.ones((512, 1), dtype=np.float32), 512, None, None)
    assert capture.pop_frame(0) is None
    assert capture.set_software_mute(False)
    capture._on_audio_callback(np.ones((512, 1), dtype=np.float32), 512, None, None)
    assert capture.pop_frame(0) is not None
    assert capture.set_software_mute(True)
    assert capture.pop_frame(0) is None


def test_vad_tts_lockout_fails_closed():
    vad = SileroVadDetector(VadConfig(
        onnx_model_path="/missing/silero.onnx", allow_energy_fallback=True))
    vad.set_tts_lockout(True)
    result = vad.evaluate_frame(_frame(1, 1000, .9))
    assert result.suppressed_by_tts and result.speech_probability == 0.0


def test_vad_threshold_contract():
    with pytest.raises(ValueError):
        SileroVadDetector(VadConfig(onset_threshold=.2, offset_threshold=.4,
                                    onnx_model_path="/missing", allow_energy_fallback=True))


def test_utterance_onset_uses_first_frame_not_confirmation_frame():
    manager = UtteranceManager(UtteranceConfig(onset_confirm_frames=2,
        min_speech_duration_ms=32, pre_roll_frames=6))
    speech = type("V", (), {"suppressed_by_tts": False,
        "is_speech_onset_candidate": True, "is_speech_continuing": True})()
    manager.process_frame(_frame(1, 1000, .2), speech)
    onset, _ = manager.process_frame(_frame(2, 1032, .2), speech)
    assert onset and onset.t_speech_start_monotonic_ms == 1000


def test_utterance_endpoint_timestamp_does_not_precede_onset():
    manager = UtteranceManager(UtteranceConfig(onset_confirm_frames=1,
        min_speech_duration_ms=32, min_silence_duration_ms=32))
    speech = type("V", (), {"suppressed_by_tts": False,
        "is_speech_onset_candidate": True, "is_speech_continuing": True})()
    onset, _ = manager.process_frame(_frame(1, 2000, .2), speech)
    quiet = type("V", (), {"suppressed_by_tts": False,
        "is_speech_onset_candidate": False, "is_speech_continuing": False})()
    _, completed = manager.process_frame(_frame(2, 2032), quiet)
    assert onset and completed
    assert completed.t_speech_end_monotonic_ms >= completed.t_speech_start_monotonic_ms


def test_coordinator_pairs_transcript_with_immutable_observation_only_anchor():
    coordinator = VoiceCoordinator(manage_worker_process=False)
    coordinator.handle_event(VoiceEventEnvelope(event_type=VoiceEventType.SPEECH_START,
        sequence=1, utterance_id="u", t_speech_start_monotonic_ms=1000))
    coordinator.handle_event(VoiceEventEnvelope(event_type=VoiceEventType.TRANSCRIPT,
        sequence=2, utterance_id="u", t_speech_start_monotonic_ms=1000,
        t_speech_end_monotonic_ms=1400, t_stt_complete_monotonic_ms=1500,
        transcript_raw="Open app", transcript_normalized="open app", stt_metrics=SttMetrics()))
    obs = coordinator.observations[-1]
    assert obs.anchor and obs.observation_only and obs.dispatched_action is None
    coordinator.stop()


def test_duplicate_event_sequence_is_rejected():
    coordinator = VoiceCoordinator(manage_worker_process=False)
    event = VoiceEventEnvelope(event_type=VoiceEventType.HEALTH, sequence=1)
    coordinator.handle_event(event)
    coordinator.handle_event(event)
    assert coordinator.malformed_events_rejected == 1
    coordinator.stop()


def test_worker_crash_backoff_and_fourth_failure_fault_latch():
    coordinator = VoiceCoordinator(manage_worker_process=False, backoff_delays=(0, 0, 0))
    assert coordinator._record_crash_and_allow_restart()
    assert coordinator._record_crash_and_allow_restart()
    assert coordinator._record_crash_and_allow_restart()
    assert not coordinator._record_crash_and_allow_restart()
    assert coordinator.status().fault_latched
    assert coordinator.status().last_error_code == "VOICE_DISABLED_FAULT"


def test_parent_watchdog_eof_is_idempotent():
    calls = []
    watchdog = ParentProcessWatchdog(None, calls.append)
    watchdog.notify_eof("control_stdin_eof")
    watchdog.notify_eof("duplicate")
    assert calls == ["control_stdin_eof"]


def test_bounded_transport_drains_oversized_frame():
    stream = io.StringIO("x" * (MAX_EVENT_BYTES + 10) + "\nok\n")
    assert read_bounded_line(stream) == ("", False, True)
    assert read_bounded_line(stream) == ("ok\n", False, False)


def test_worker_module_has_no_native_input_or_action_dispatch_dependency():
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
