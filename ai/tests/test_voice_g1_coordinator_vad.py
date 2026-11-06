"""Coordinator, VAD and segmentation contract tests for Voice V1-G1."""
import numpy as np
import pytest

from ai.src.voice.audio.capture import AudioFrame
from ai.src.voice.audio.utterance_manager import UtteranceConfig, UtteranceManager
from ai.src.voice.audio.vad import SileroVadDetector, VadConfig
from ai.src.voice.coordinator import VoiceCoordinator
from ai.src.voice.schemas import (
    ListeningState, SchemaValidationError, SpeechStartAnchor, SttMetrics,
    VoiceControlEnvelope, VoiceControlType, VoiceEventEnvelope, VoiceEventType,
)


def _event(kind, seq, **kwargs):
    return VoiceEventEnvelope(event_type=kind, sequence=seq, **kwargs)


def _frame(index, timestamp, amplitude=.2):
    return AudioFrame(np.full(512, amplitude, dtype=np.float32), 16000, timestamp, index)


class Anchor:
    def __init__(self):
        self.calls = []
    def snapshot_speech_start_anchor(self, utterance_id, timestamp):
        self.calls.append((utterance_id, timestamp))
        return SpeechStartAnchor(utterance_id, timestamp, timestamp + 1,
                                 "primary", 12, 34, "IDLE", "UNKNOWN",
                                 True, False, "OPEN")


def test_external_mute_does_not_optimistically_change_worker_reported_state():
    sent = []
    coordinator = VoiceCoordinator(
        manage_worker_process=False,
        control_request_callback=lambda envelope: sent.append(envelope) or True,
    )
    assert coordinator.set_software_mute(True)
    assert coordinator.status().software_muted is False
    assert sent[0].command_type == VoiceControlType.SET_MUTE
    assert sent[0].muted is True
    coordinator.handle_event(_event(VoiceEventType.MUTE_STATE, 1,
                                    listening_state=ListeningState.MUTED,
                                    software_muted=True))
    assert coordinator.status().software_muted is True
    coordinator.stop()


def test_external_control_without_callback_fails_safely():
    coordinator = VoiceCoordinator(manage_worker_process=False)
    assert coordinator.set_software_mute(True) is False
    assert coordinator.notify_tts_playback(True) is False
    coordinator.stop()


def test_external_tts_control_is_bounded_and_forwarded():
    sent = []
    coordinator = VoiceCoordinator(manage_worker_process=False,
        control_request_callback=lambda envelope: sent.append(envelope) or True)
    assert coordinator.notify_tts_playback(True, 9000)
    assert sent[0].tail_guard_ms == 5000
    assert sent[0].tts_speaking is True
    coordinator.stop()


def test_transcript_is_observation_only_and_anchor_is_consumed_once():
    provider = Anchor()
    callbacks = []
    coordinator = VoiceCoordinator(anchor_provider=provider,
        manage_worker_process=False, on_observation=callbacks.append)
    coordinator.handle_event(_event(VoiceEventType.SPEECH_START, 1,
        utterance_id="u1", t_speech_start_monotonic_ms=1000))
    coordinator.handle_event(_event(VoiceEventType.TRANSCRIPT, 2,
        utterance_id="u1", t_speech_start_monotonic_ms=1000,
        t_speech_end_monotonic_ms=1400, t_stt_complete_monotonic_ms=1500,
        transcript_raw="Open Settings", transcript_normalized="open settings",
        stt_metrics=SttMetrics()))
    observation = coordinator.observations[-1]
    assert provider.calls == [("u1", 1000)]
    assert observation.anchor is not None
    assert observation.observation_only is True
    assert observation.dispatched_action is None
    assert coordinator.get_anchor("u1") is None
    assert callbacks == [observation]
    coordinator.stop()


def test_anchor_cache_is_bounded_to_64_entries():
    coordinator = VoiceCoordinator(manage_worker_process=False)
    for seq in range(1, 70):
        coordinator.handle_event(_event(VoiceEventType.SPEECH_START, seq,
            utterance_id=f"u{seq}", t_speech_start_monotonic_ms=seq))
    assert coordinator.get_anchor("u1") is None
    assert coordinator.get_anchor("u69") is not None
    assert len(coordinator._anchors) == 64
    coordinator.stop()


def test_new_worker_pid_resets_sequence_epoch_and_anchor_state():
    coordinator = VoiceCoordinator(manage_worker_process=False)
    coordinator.handle_event(_event(VoiceEventType.WORKER_READY, 10, worker_pid=100))
    coordinator.handle_event(_event(VoiceEventType.WORKER_READY, 1, worker_pid=200))
    assert coordinator.status().worker_ready
    assert coordinator.malformed_events_rejected == 0
    coordinator.stop()


def test_duplicate_or_out_of_order_sequence_is_rejected():
    coordinator = VoiceCoordinator(manage_worker_process=False)
    coordinator.handle_event(_event(VoiceEventType.HEALTH, 2))
    coordinator.handle_event(_event(VoiceEventType.HEALTH, 2))
    coordinator.handle_event(_event(VoiceEventType.HEALTH, 1))
    assert coordinator.malformed_events_rejected == 2
    coordinator.stop()


def test_malformed_wire_line_is_counted_and_does_not_raise():
    coordinator = VoiceCoordinator(manage_worker_process=False)
    assert coordinator.ingest_event_line("GLIDE_VOICE_EVENT {broken") is None
    assert coordinator.malformed_events_rejected == 1
    coordinator.stop()


def test_worker_shutdown_clears_ready_alive_and_anchor_state():
    coordinator = VoiceCoordinator(manage_worker_process=False)
    coordinator.handle_event(_event(VoiceEventType.WORKER_READY, 1))
    coordinator.handle_event(_event(VoiceEventType.SPEECH_START, 2,
        utterance_id="u", t_speech_start_monotonic_ms=100))
    coordinator.handle_event(_event(VoiceEventType.WORKER_SHUTDOWN, 3))
    status = coordinator.status()
    assert not status.worker_alive and not status.worker_ready
    assert coordinator.get_anchor("u") is None
    coordinator.stop()


def test_restart_budget_latches_after_three_restarts():
    coordinator = VoiceCoordinator(manage_worker_process=False,
        backoff_delays=(0, 0, 0), max_restarts=3)
    assert coordinator._record_crash_and_allow_restart()
    assert coordinator._record_crash_and_allow_restart()
    assert coordinator._record_crash_and_allow_restart()
    assert not coordinator._record_crash_and_allow_restart()
    status = coordinator.status()
    assert status.fault_latched
    assert status.last_error_code == "VOICE_DISABLED_FAULT"
    assert status.restart_count == 3
    coordinator.stop()


def test_disabled_coordinator_refuses_start():
    coordinator = VoiceCoordinator(enabled=False, manage_worker_process=False)
    assert coordinator.start() is False
    assert coordinator.status().listening_state == ListeningState.STOPPED.value
    coordinator.stop()


def test_vad_threshold_hysteresis_and_fail_closed_without_model():
    detector = SileroVadDetector(VadConfig(
        onnx_model_path="/missing/glide-vad.onnx", allow_energy_fallback=False))
    assessment = detector.evaluate_frame(_frame(1, 1000, .99))
    assert detector.using_onnx is False
    assert assessment.speech_probability == 0
    assert assessment.is_speech_onset_candidate is False
    assert assessment.is_speech_continuing is False
    with pytest.raises(ValueError):
        SileroVadDetector(VadConfig(onset_threshold=.3, offset_threshold=.4,
                                    onnx_model_path="/missing"))


def test_energy_fallback_is_used_only_when_explicitly_enabled():
    detector = SileroVadDetector(VadConfig(
        onnx_model_path="/missing/glide-vad.onnx", allow_energy_fallback=True))
    loud = detector.evaluate_frame(_frame(1, 1000, .5))
    quiet = detector.evaluate_frame(_frame(2, 1032, 0))
    assert loud.speech_probability > quiet.speech_probability
    assert loud.is_speech_onset_candidate


def test_vad_tts_lockout_suppresses_audio_and_resets_inference_state(monkeypatch):
    import ai.src.voice.audio.vad as module
    clock = {"now": 1000}
    monkeypatch.setattr(module, "now_monotonic_ms", lambda: clock["now"])
    detector = SileroVadDetector(VadConfig(
        onnx_model_path="/missing/glide-vad.onnx", allow_energy_fallback=True))
    detector.set_tts_lockout(True)
    during = detector.evaluate_frame(_frame(1, 1000, .9))
    assert during.suppressed_by_tts and during.speech_probability == 0
    detector.set_tts_lockout(False, tail_guard_ms=200)
    clock["now"] = 1100
    during_tail = detector.evaluate_frame(_frame(2, 1050, .9))
    assert during_tail.suppressed_by_tts
    clock["now"] = 1300
    after_tail = detector.evaluate_frame(_frame(3, 1300, .9))
    assert not after_tail.suppressed_by_tts


def test_utterance_discards_short_noise_and_emits_no_completion():
    manager = UtteranceManager(UtteranceConfig(
        onset_confirm_frames=1, min_speech_duration_ms=100,
        min_silence_duration_ms=32))
    speech = type("A", (), {"suppressed_by_tts": False,
        "is_speech_onset_candidate": True, "is_speech_continuing": True})()
    quiet = type("A", (), {"suppressed_by_tts": False,
        "is_speech_onset_candidate": False, "is_speech_continuing": False})()
    manager.process_frame(_frame(1, 1000), speech)
    _, completed = manager.process_frame(_frame(2, 1032, 0), quiet)
    assert completed is None
    assert manager.in_speech is False


def test_utterance_tts_suppression_resets_candidate_and_active_state():
    manager = UtteranceManager(UtteranceConfig(onset_confirm_frames=1))
    speech = type("A", (), {"suppressed_by_tts": False,
        "is_speech_onset_candidate": True, "is_speech_continuing": True})()
    suppressed = type("A", (), {"suppressed_by_tts": True,
        "is_speech_onset_candidate": False, "is_speech_continuing": False})()
    manager.process_frame(_frame(1, 1000), speech)
    assert manager.in_speech
    manager.process_frame(_frame(2, 1032), suppressed)
    assert not manager.in_speech
    assert manager.active_utterance_id == ""


def test_utterance_enforces_maximum_duration():
    manager = UtteranceManager(UtteranceConfig(
        onset_confirm_frames=1, min_speech_duration_ms=32,
        min_silence_duration_ms=10000, max_utterance_seconds=.064))
    speech = type("A", (), {"suppressed_by_tts": False,
        "is_speech_onset_candidate": True, "is_speech_continuing": True})()
    continuing = type("A", (), {"suppressed_by_tts": False,
        "is_speech_onset_candidate": False, "is_speech_continuing": True})()
    manager.process_frame(_frame(1, 1000), speech)
    _, completed = manager.process_frame(_frame(2, 1032), continuing)
    assert completed is not None
    assert completed.t_speech_start_monotonic_ms == 1000
    assert completed.t_speech_end_monotonic_ms >= 1000


def test_runtime_mute_preference_is_used_for_restarted_worker_command(monkeypatch):
    import io
    from types import SimpleNamespace

    commands = []
    class FakeProcess:
        def __init__(self, command):
            commands.append(command)
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")
            self.stdin = io.StringIO()
            self.pid = 4321
        def wait(self, timeout=None):
            return 0
        def poll(self):
            return 0
        def kill(self):
            pass

    monkeypatch.setattr("ai.src.voice.coordinator.subprocess.Popen",
                        lambda command, **_kwargs: FakeProcess(command))
    coordinator = VoiceCoordinator(start_muted=False, manage_worker_process=True,
                                    backoff_delays=(0.0,), max_restarts=0)
    coordinator._software_muted = True
    coordinator._supervise_worker_loop()

    assert commands
    assert "--start-muted" in commands[0]
