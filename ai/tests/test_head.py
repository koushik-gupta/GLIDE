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
    if kind == "gap" and mode == "absolute":
        assert pointer.state == "tracking" and pointer.reference == (0., 0.)
    else:
        assert pointer.state != "tracking"
    # A prolonged absence requires a fresh calibration.
    for i in range(10):
        t = 2 + i / 20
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
    keys = iter(map(ord, "bbm+r  q"))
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
    import csv
    with trace.open() as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 8
    assert [r["mode"] for r in rows[:4]] == ["absolute", "bridge", "absolute", "relative"]
    assert float(rows[1]["eye_span_px"]) > 32 and None not in rows[1]
    with pytest.raises(FileExistsError):
        preview.run(args)


@pytest.mark.parametrize("kwargs", [dict(gain_x=0), dict(gain_x=6), dict(gain_y=-1),
                                    dict(min_confidence=-.1), dict(min_confidence=1.1)])
def test_extended_settings_validation(kwargs):
    with pytest.raises(ValueError):
        Settings(**kwargs)


def test_gain_xy_and_min_confidence():
    p_low_conf = Pointer("absolute", Settings(min_confidence=0.8))
    arm_pose = Pose(0., 0., 0., 0., .7, .5, .5)
    assert p_low_conf.update(arm_pose, 0.) == (.5, .5)
    assert p_low_conf.state == "lost"

    p_gain = Pointer("absolute", Settings(gain_x=2.0, gain_y=0.5, dead_zone=0., smoothing_ms=0.))
    arm(p_gain)
    xy = p_gain.update(pose(.5, 1.8, 1.2), .5)
    assert xy[0] > .5 and xy[1] > .5
    assert (xy[0] - .5) > (xy[1] - .5)


def test_trial_target_vs_frame_hit_rate():
    trial = preview.Trial(0)
    # Target 0: hit perfectly during scoring window
    for t_off, pt in [(0.5, (0., 0.)), (2.2, preview.TARGETS[0]), (2.7, preview.TARGETS[0]), (3.0, preview.TARGETS[0])]:
        trial.sample(t_off, pt)
    # Remaining targets: miss completely
    for i in range(1, len(preview.TARGETS)):
        assert not trial.sample(3 * i + 2.2, (0., 0.))
        done = trial.sample(3 * i + 3.0, (0., 0.))
    assert done
    rep = trial.detailed_summary()
    assert rep["total_targets"] == 9
    assert rep["target_hits"] == 1
    assert rep["target_hit_rate_pct"] == pytest.approx(11.1, abs=0.1)
    assert rep["frame_hit_rate_pct"] == pytest.approx(20.0, abs=0.1)
    assert rep["target_hit_rate_pct"] != rep["frame_hit_rate_pct"]
    assert rep["targets"][0]["hit"] is True
    assert rep["targets"][1]["hit"] is False
    assert rep["targets"][0]["distance_error_px"] == 0.0


def test_jitter_test_metrics():
    jt = preview.JitterTest(0., duration_s=1.0)
    assert not jt.sample(0.2, (.5, .5), pose(0.2, 0.0, 0.0))
    assert not jt.sample(0.5, None, None)
    assert jt.sample(1.0, (.5, .5), pose(1.0, 0.2, -0.1))
    rep = jt.summary()
    assert rep["total_frames"] == 3
    assert rep["valid_frames"] == 2
    assert rep["lost_frames"] == 1
    assert rep["tracking_availability_pct"] == pytest.approx(66.7, abs=0.1)
    assert rep["rms_jitter_px"] == 0.0
    assert rep["yaw_std_deg"] is not None


def test_unique_path_no_overwrite(tmp_path):
    p1 = preview.unique_path(tmp_path, "session", ".json")
    p1.write_text("{}")
    p2 = preview.unique_path(tmp_path, "session", ".json")
    assert p1 != p2
    assert not p2.exists()


@pytest.mark.parametrize("key, expected", [("[", .9), ("]", 1.1), ("+", 1.)])
def test_debug_mode_lifecycle_and_outputs(monkeypatch, tmp_path, key, expected):
    import json
    import numpy as np

    frame = project(0)
    frame = replace(frame, frame_bgr=np.zeros((480, 640, 3), dtype=np.uint8))
    tracker = Mock()
    tracker.read_with_status.return_value = frame
    factory = Mock(return_value=tracker)
    monkeypatch.setattr(preview, "HybridTracker", factory)
    shown = []
    monkeypatch.setattr(preview.cv2, "namedWindow", Mock())
    monkeypatch.setattr(preview.cv2, "destroyWindow", Mock())
    monkeypatch.setattr(preview.cv2, "getWindowProperty", Mock(return_value=1))
    monkeypatch.setattr(preview.cv2, "imshow", lambda _t, img: shown.append(img.shape))
    keys = iter(map(ord, key + "q"))
    monkeypatch.setattr(preview.cv2, "waitKey", lambda _: next(keys))

    args = SimpleNamespace(
        camera=0, mode="absolute", compare_gaze=False, debug=True,
        sensitivity=1., gain_x=1., gain_y=1., dead_zone=.45,
        smoothing_ms=65., acceleration=.65, calibration_s=.20,
        min_confidence=.40, focal_px=None, trace=None,
        results_dir=str(tmp_path),
    )
    preview.run(args)
    tracker.stop.assert_called_once()
    assert len(shown) == 2
    assert shown[0][0] == preview.H and shown[0][1] > preview.W
    summaries = list(tmp_path.glob("head_summary_*.json"))
    traces = list(tmp_path.glob("head_session_*.csv"))
    assert len(summaries) == 1 and len(traces) == 1
    data = json.loads(summaries[0].read_text())
    assert "performance" in data and "settings" in data
    assert data["settings"]["gain_y"] == expected
    assert data["settings"]["gain_x"] == 1.
    assert data["settings"]["sensitivity"] == (1.1 if key == "+" else 1.)
    assert data["canvas_px"] == [preview.W, preview.H]


@pytest.mark.parametrize("mode", ["absolute", "relative"])
@pytest.mark.parametrize("fps", [15, 30, 60])
def test_off_center_hold_then_fine_move(mode, fps):
    p = Pointer(mode)
    arm(p)
    points = []
    for i in range(4 * fps):
        t = .5 + i / fps
        noise = .35 * (-1)**i
        ramp = min(1., i / fps)
        points.append(p.update(pose(t, 7 * ramp + noise, -3 * ramp - noise), t))
    x, y = points[-1]
    assert x > .6 and y < .4
    assert max(dist(pt, points[-1]) for pt in points[-fps:]) < .002
    for i in range(fps):
        t = 4.5 + i / fps
        p.update(pose(t, 7 + 1.5 * i / fps, -3), t)
    assert p.xy[0] > x + .015
    assert abs(p.xy[1] - y) < .002


@pytest.mark.parametrize("sign", [-1, 1])
def test_vertical_reach_and_neutral_return(sign):
    p = Pointer()
    arm(p)
    for i in range(60):
        t = .5 + i / 30
        x, y = p.update(pose(t, sign * 8, sign * 8), t)
    assert .45 < sign * (y - .5) <= .5
    assert .18 < sign * (x - .5) < .23
    for i in range(60):
        t = 2.5 + i / 30
        p.update(pose(t, sign * max(0, 8-i), sign * max(0, 8-i)), t)
    assert dist(p.xy, (.5, .5)) < .001


def test_noisy_off_center_jitter_at_default_vertical_gain():
    import numpy as np

    rng = np.random.default_rng(82)
    p = Pointer()
    test = preview.JitterTest(2.)
    for i in range(360):
        t = i / 30
        ramp = min(1., max(0., t - .5))
        yaw, pitch = np.array([7., -3.]) * ramp + rng.normal(0, .35, 2)
        xy = p.update(pose(t, yaw, pitch), t)
        if t >= 2:
            test.sample(t, xy if p.state == "tracking" else None)
    report = test.summary()
    assert report["valid_frames"] == 300
    assert report["rms_jitter_px"] < 3


def test_short_loss_preserves_absolute_neutral_at_15fps():
    p = Pointer()
    arm(p)
    for i in range(15):
        t = .5 + i / 15
        p.update(pose(t, 6), t)
    held = p.xy
    for i in range(1, 10):
        assert p.update(None, t + i / 15) == held
    t += 10 / 15
    assert p.update(pose(t, 12), t) == held
    assert p.reference == (0., 0.)
    for i in range(1, 31):
        now = t + i / 15
        old = p.xy
        p.update(pose(now, max(0, 12 - i)), now)
        assert dist(old, p.xy) <= .090001
    assert dist(p.xy, (.5, .5)) < .001


def test_quality_gate_has_hysteresis_and_lower_cutoff_works():
    frame = project(0)
    frame.face_landmarks[1].x += 55 / 640
    assert estimate(frame) is None
    sample = estimate(frame, min_confidence=.3)
    assert .3 < sample.confidence < .4
    p = Pointer(settings=Settings(min_confidence=.3))
    p.update(sample, 0.)
    assert p.state == "calibrating"
    p = Pointer()
    arm(p)
    for t, quality, expected in [(.5, .37, "tracking"), (.6, .34, "lost"),
                                 (.7, .37, "lost"), (.8, .41, "tracking")]:
        p.update(replace(pose(t), confidence=quality), t)
        assert p.state == expected


@pytest.mark.parametrize("size", [(640, 480), (1280, 960)])
def test_bridge_translation_without_rotation(size):
    bridge, absolute = Pointer("bridge"), Pointer()
    for i in range(45):
        t = i / 15
        frame = project(t, shift=min(12, max(0, i - 8)), size=size)
        sample = estimate(frame)
        assert sample.bridge_x_px == pytest.approx(frame.face_landmarks[168].x * size[0])
        assert sample.bridge_y_px == pytest.approx(frame.face_landmarks[168].y * size[1])
        bridge.update(sample, t)
        absolute.update(sample, t)
    assert .80 < bridge.xy[0] < .85
    assert bridge.xy[1] == pytest.approx(.5)
    assert absolute.xy == pytest.approx((.5, .5))


def test_bridge_uses_fixed_scale_and_recovers():
    p = Pointer("bridge")
    def point(t, y=200., span=100.):
        return replace(pose(t, yaw=10*t), bridge_x_px=300., bridge_y_px=y, eye_span_px=span)

    for i in range(10):
        t = i / 15
        p.update(point(t), t)
    for i in range(10, 30):
        t = i / 15
        p.update(point(t, 206., 80.), t)
    held = p.xy
    assert held[0] == .5 and .72 < held[1] < .76
    assert p.update(pose(2.), 2.) == held and p.state == "lost"
    assert p.update(point(2.3), 2.3) == held
    for i in range(36, 55):
        t = i / 15
        p.update(point(t), t)
    assert p.xy == pytest.approx((.5, .5), abs=.001)
    before = p.xy
    assert p.update(point(3.7), 3.7, clutch=True) == before
    assert p.reference is None


def test_motion_range_uses_tracked_frames_only():
    trial = preview.Trial(0.)
    for i in range(11):
        sample = replace(pose(i / 10, i, -2*i), eye_span_px=100.,
                         bridge_x_px=300+i, bridge_y_px=200.)
        trial.sample(i / 10, (.5, .5), sample)
    trial.sample(1.5, None, replace(sample, yaw=55))
    assert trial.detailed_summary()["motion_range_p05_p95"] == {
        "yaw_deg": 9., "pitch_deg": 18., "bridge_x_px": 9., "bridge_y_px": 0.}


@pytest.mark.parametrize("key", ["c", "C"])
def test_center_key_returns_bridge_pointer_from_corner(monkeypatch, tmp_path, key):
    import csv

    tracker = Mock()
    clock = [0.]

    def read(**kwargs):
        t = clock[0] = clock[0] + .066
        sample = project(t)
        offset = min(1., max(0., t - .5))
        for lm in sample.face_landmarks:
            lm.x += .05 * offset
            lm.y -= .04 * offset
        return sample

    tracker.read_with_status.side_effect = read
    monkeypatch.setattr(preview, "HybridTracker", Mock(return_value=tracker))
    monkeypatch.setattr(preview, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    for name in ("namedWindow", "imshow", "destroyWindow", "getWindowProperty"):
        monkeypatch.setattr(preview.cv2, name, Mock(return_value=1))
    keys = iter([-1] * 39 + [ord(key)] + [-1] * 10 + [ord("q")])
    monkeypatch.setattr(preview.cv2, "waitKey", lambda _: next(keys))
    trace = tmp_path / "center.csv"
    preview.run(SimpleNamespace(camera=0, mode="bridge", compare_gaze=False, sensitivity=1.2,
                                smoothing_ms=65., dead_zone=.45, acceleration=.65,
                                focal_px=None, trace=trace))
    with trace.open() as fh:
        rows = list(csv.DictReader(fh))
    assert (float(rows[39]["x"]), float(rows[39]["y"])) == (1., 0.)
    for row in rows[40:]:
        assert row["mode"] == "bridge" and float(row["sensitivity"]) == 1.2
        assert (float(row["x"]), float(row["y"])) == (.5, .5)
    assert rows[-1]["state"] == "tracking"
