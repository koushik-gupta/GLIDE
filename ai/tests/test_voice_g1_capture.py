"""Deterministic unit tests for the V1-G1 microphone capture boundary.

These tests replace PortAudio with fakes; they never require a physical microphone.
"""
import numpy as np
import pytest

from ai.src.voice.audio.capture import AudioCapture, AudioCaptureConfig


def _capture(**kwargs):
    return AudioCapture(AudioCaptureConfig(**kwargs), start_stream=False)


def test_capture_rejects_non_16khz_and_invalid_buffer_configuration():
    with pytest.raises(ValueError, match="16 kHz"):
        _capture(sample_rate_hz=48000)
    with pytest.raises(ValueError):
        _capture(block_size_samples=0)
    with pytest.raises(ValueError):
        _capture(ring_buffer_seconds=0)


def test_callback_copies_input_and_assigns_monotonic_frame_indices(monkeypatch):
    import ai.src.voice.audio.capture as module
    ticks = iter((100, 132))
    monkeypatch.setattr(module, "now_monotonic_ms", lambda: next(ticks))
    capture = _capture()
    source = np.ones((512, 1), dtype=np.float32)
    capture._on_audio_callback(source, 512)
    source[:] = 0
    capture._on_audio_callback(np.full((512, 1), .5, dtype=np.float32), 512)
    first = capture.pop_frame(0)
    second = capture.pop_frame(0)
    assert first.frame_index == 1 and second.frame_index == 2
    assert first.captured_monotonic_ms == 100
    assert np.all(first.samples == 1)
    assert second.captured_monotonic_ms == 132


def test_ring_buffer_is_bounded_and_drops_oldest_frames():
    capture = _capture(block_size_samples=512, ring_buffer_seconds=512 / 16000 * 2)
    for value in (.1, .2, .3):
        capture._on_audio_callback(np.full((512, 1), value, dtype=np.float32), 512)
    assert len(capture._ring) == 2
    assert np.isclose(capture.pop_frame(0).samples[0], .2)
    assert np.isclose(capture.pop_frame(0).samples[0], .3)


def test_empty_callback_does_not_enqueue_a_frame():
    capture = _capture()
    capture._on_audio_callback(np.empty((0, 1), dtype=np.float32), 0)
    assert capture.pop_frame(0) is None


def test_mute_purges_queue_and_rejects_future_callbacks_until_unmuted():
    capture = _capture()
    capture._on_audio_callback(np.ones((512, 1), dtype=np.float32), 512)
    assert capture.set_software_mute(True)
    capture._on_audio_callback(np.ones((512, 1), dtype=np.float32), 512)
    assert capture.pop_frame(0) is None
    assert capture.set_software_mute(False)
    capture._on_audio_callback(np.ones((512, 1), dtype=np.float32), 512)
    assert capture.pop_frame(0) is not None


def test_stop_is_terminal_and_purges_queued_audio():
    capture = _capture()
    capture._on_audio_callback(np.ones((512, 1), dtype=np.float32), 512)
    capture.stop()
    assert capture.pop_frame(0) is None
    assert capture.set_software_mute(False) is False
    assert capture.start() is False


def test_muting_closes_device_even_when_stop_raises():
    class BrokenStream:
        def __init__(self):
            self.closed = False
        def stop(self):
            raise RuntimeError("stop failed")
        def close(self):
            self.closed = True

    capture = _capture()
    stream = BrokenStream()
    capture._stream = stream
    capture._stream_active = True
    assert capture.set_software_mute(True) is False
    assert stream.closed
    assert capture.software_muted is True
    assert capture.stream_active is False
    assert capture.last_error[0] == "AUDIO_STREAM_STOP_FAILED"


def test_muted_capture_is_healthy_even_without_callback_activity():
    capture = _capture(start_muted=True)
    healthy, message = capture.check_callback_health(now_ms=10**9)
    assert healthy and message == ""


def test_callback_health_uses_stream_start_until_first_frame(monkeypatch):
    import ai.src.voice.audio.capture as module
    monkeypatch.setattr(module, "now_monotonic_ms", lambda: 1000)
    capture = _capture(callback_startup_timeout_ms=100)
    class FakeStream:
        device = "fake"
        def start(self): pass
        def stop(self): pass
        def close(self): pass
    class FakeSoundDevice:
        @staticmethod
        def InputStream(**kwargs):
            assert kwargs["device"] == 3
            return FakeStream()
        @staticmethod
        def query_devices(device=None, kind=None):
            assert kind == "input"
            if device is None:
                return {"index": 3}
            assert device == 3
            return {"name": "Fake input"}
    import sys
    monkeypatch.setitem(sys.modules, "sounddevice", FakeSoundDevice)
    assert capture.start()
    assert capture.check_callback_health(now_ms=1100) == (True, "")
    healthy, message = capture.check_callback_health(now_ms=1101)
    assert not healthy and "101 ms" in message
    capture.stop()
