from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import phase0_profile as bench


def test_nearest_rank_and_empty_data():
    assert bench.distribution([]) is None
    assert bench.distribution(range(100, 0, -1)) == dict(n=100, p50=50, p95=95, p99=99)
    with pytest.raises(ValueError):
        bench.profile("synthetic", 0)


def test_synthetic_excludes_camera_and_inference(monkeypatch):
    monkeypatch.setattr(bench, "HybridTracker", Mock(side_effect=AssertionError))
    data = bench.profile("synthetic", 60)
    assert data["hand_frames"] == 60 and data["face_frames"] == 0
    assert set(data["ms"]) == {"logic", "iteration"}
    assert data["ms"]["logic"]["n"] == 60
    assert data["iterations_per_s"] > 0


@pytest.mark.parametrize("mode", ["blank", "camera"])
def test_stage_counts_and_teardown(monkeypatch, mode):
    tracker = Mock()
    tracker.cap.read.return_value = (True, object())

    def image(frame):
        tracker.hands.process(frame)
        tracker.face_mesh.process(frame)
        return bench.TrackerFrame(None, 640, 480, 1.0)

    tracker.process_image.side_effect = image
    monkeypatch.setattr(bench, "HybridTracker", lambda **kwargs: tracker)
    result = bench.profile(mode, 3)
    for stage in ("hand", "face", "logic", "iteration"):
        assert result["ms"][stage]["n"] == 3
    assert ("capture" in result["ms"]) == (mode == "camera")
    tracker.stop.assert_called_once()


def test_failed_camera_does_not_fabricate_samples(monkeypatch):
    tracker = SimpleNamespace(start=lambda: False, hands=None, face_mesh=None, stop=Mock())
    monkeypatch.setattr(bench, "HybridTracker", lambda **kwargs: tracker)
    with pytest.raises(RuntimeError, match="Camera unavailable"):
        bench.profile("camera", 1)
    tracker.stop.assert_called_once()
