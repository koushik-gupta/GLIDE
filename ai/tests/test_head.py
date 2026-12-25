"""All tests run offline and use a virtual pointer only."""
from dataclasses import replace
from math import dist, inf, nan
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import head_preview as preview
from head.motion import Pointer, Settings
from head.pose import Pose, estimate
from head_benchmark import compare, project
from tracker import FrameStatus


def pose(t, yaw=0., pitch=0.):
    return Pose(t, yaw, pitch, 0., .9, .5, .5)


def arm(pointer):
    for i in range(5):
        assert pointer.update(pose(i / 10), i / 10) == (.5, .5)
    assert pointer.state == "tracking"


@pytest.mark.parametrize("size", [(320, 240), (640, 480), (1280, 720)])
@pytest.mark.parametrize("angles", [(0, 0, 0), (-16, 8, 5), (12, -9, -11)])
def test_axes_and_translation(size, angles):
    p = estimate(project(1., *angles, size=size))
    shifted = estimate(project(1., *angles, shift=40., size=size))
    assert p.confidence > .99
    for sample in (p, shifted):
        assert (sample.yaw, sample.pitch, sample.roll) == pytest.approx(angles, abs=.001)
    assert shifted.center_x > p.center_x


def test_reject_bad_frames():
    frame = project(0)
    for landmarks in (None, [], frame.face_landmarks[:100]):
        assert estimate(replace(frame, face_landmarks=landmarks)) is None
    assert estimate(replace(frame, status=FrameStatus.CAMERA_DISCONNECTED)) is None
    assert estimate(project(0, yaw=70)) is None
    assert estimate(project(0, size=(120, 90))) is None
    with pytest.raises(ValueError):
        estimate(frame, focal_px=0)
    for value in (nan, inf, -.1, 1.1, .95):
        frame.face_landmarks[1].x = value
        assert estimate(frame) is None


@pytest.mark.parametrize("mode", ["absolute", "relative"])
@pytest.mark.parametrize("kind", ["clutch", "lost", "low", "stale", "gap", "repeat",
                                  "backwards", "future", "nan", "recenter", "spike"])
def test_hold_and_rearm_without_jump(mode, kind):
    pointer = Pointer(mode)
    arm(pointer)
    old = pointer.update(pose(.5, 6), .5)
    assert old[0] > .5
    sample = dict(lost=None, low=replace(pose(.6), confidence=.01),
                  stale=pose(.6), gap=pose(.81), repeat=pose(.5),
                  backwards=pose(.49), future=pose(.9), nan=pose(.6, nan),
                  spike=pose(.51, 28)).get(kind, pose(.6))
    now = {"stale": .8, "gap": .81}.get(kind, .6)
    if kind == "recenter":
        pointer.recenter()
    assert pointer.update(sample, now, kind == "clutch") == old
    assert pointer.state != "tracking"
    for i in range(10):
        t = 1 + i / 20
        assert pointer.update(pose(t, -14), t) == old
    assert pointer.state == "tracking"


@pytest.mark.parametrize("mode", ["absolute", "relative"])
def test_deadband_roll_and_bounds(mode):
    pointer = Pointer(mode)
    arm(pointer)
    for i in range(500):
        t = .5 + i / 30
        p = replace(pose(t, (-1)**i * .25), roll=10.)
        assert pointer.update(p, t) == (.5, .5)
    for i in range(200):
        t += 1 / 30
        old = pointer.xy
        xy = pointer.update(pose(t, min(45, i), min(34, i)), t)
        assert all(0 <= x <= 1 for x in xy)
        assert dist(old, xy) <= .09 + 1e-9
    assert xy == (1., 1.)


@pytest.mark.parametrize("kwargs", [dict(sensitivity=nan), dict(dead_zone=-1),
                                    dict(max_gap=0), dict(acceleration=inf)])
def test_invalid_settings(kwargs):
    with pytest.raises(ValueError):
        Settings(**kwargs)


@pytest.mark.parametrize("fps", [15, 30, 60])
def test_noisy_trace(fps):
    report = compare(fps)
    assert report["yaw_mae_deg"] < .5
    for mode in ("absolute", "relative"):
        assert report[mode]["rest_peak"] < .01
        assert report[mode]["recovery_step"] == 0
        assert report[mode]["turn_peak_x"] > .75
        assert report[mode]["return_error"] < .03


def test_target_scoring_counts_lost_frames():
    trial = preview.Trial(0)
    for i, target in enumerate(preview.TARGETS):
        assert not trial.sample(3*i + 1, (0., 0.))
        assert not trial.sample(3*i + 2, target)
        assert not trial.sample(3*i + 2.5, None)
        assert trial.sample(3*i + 3, None) == (i == 8)
    assert trial.summary() == dict(scored_frames=18, valid=9, hits=9, median_error_px=0.)


def test_head_only_preview_lifecycle(monkeypatch, tmp_path):
    tracker = Mock()
    tracker.read_with_status.return_value = project(0)
    factory = Mock(return_value=tracker)
    monkeypatch.setattr(preview, "HybridTracker", factory)
    keys = iter(map(ord, "m+r  q"))
    for name in ("namedWindow", "imshow", "destroyWindow", "getWindowProperty"):
        monkeypatch.setattr(preview.cv2, name, Mock(return_value=1))
    monkeypatch.setattr(preview.cv2, "waitKey", lambda _: next(keys))
    trace = tmp_path / "pose.csv"
    args = SimpleNamespace(camera=0, mode="absolute", compare_gaze=False, sensitivity=1.,
                           smoothing_ms=65., dead_zone=.45, acceleration=.65,
                           focal_px=None, trace=trace)
    preview.run(args)
    factory.assert_called_once_with(camera_index=0, enable_hands=False, refine_landmarks=False)
    tracker.stop.assert_called_once()
    assert len(trace.read_text().splitlines()) == 7
    with pytest.raises(FileExistsError):
        preview.run(args)
