"""Synthetic landmarks and a mocked webcam exercise the virtual hand lab."""
from dataclasses import asdict, replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import hand_preview as lab
from hand_tracking import HandPointer, MODES, Settings, reference
from tracker import LandmarkPoint, TrackerFrame


def frame(t, dx=0, dy=0, side="Right", pinch=False, depth=0.):
    pts = [(300, 340), (260, 310), (240, 280), (230, 250), (220, 220),
           (260, 250), (260, 215), (260, 185), (260, 155),
           (300, 240), (300, 200), (300, 170), (300, 130),
           (330, 250), (330, 210), (330, 180), (330, 155),
           (360, 260), (360, 235), (360, 212), (360, 190)]
    if pinch:
        pts[4] = (255, 160)
    lm = [LandmarkPoint((x+dx)/640, (y+dy)/480) for x, y in pts]
    lm[4].z = depth
    return TrackerFrame(None, 640, 480, t, lm, side)


def drive(p, i, fps=15, **kwargs):
    f = frame(i/fps, **kwargs)
    p.update(f, f.capture_t)
    return p.clicked


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("fps", [15, 30, 60])
def test_still_diagonal_and_clutch(mode, fps):
    p = HandPointer(mode)
    for i in range(2*fps):
        drive(p, i, fps, dx=(-1)**i)
    assert p.state == "tracking"
    assert p.xy == pytest.approx((.5, .5), abs=.008)
    for i in range(2*fps, 3*fps):
        prev = np.array(p.xy)
        offset = (i/fps-2)*80
        drive(p, i, fps, dx=offset, dy=-offset)
        assert np.linalg.norm(prev-p.xy) <= .100001
    assert p.xy[0] > .72 and p.xy[1] < .24
    held = p.xy
    p.update(frame(3), 3, clutch=True)
    assert p.state == "clutch"
    for i in range(3*fps+1, 4*fps):
        drive(p, i, fps)
    assert p.xy == held
    p.reset(center=True)
    assert p.xy == (.5, .5)


def test_weighted_and_palm():
    pts = np.arange(63).reshape(21, 3)
    assert reference(pts, "weighted") == pytest.approx([21.9, 22.9])
    assert reference(pts, "palm") == pytest.approx([26.4, 27.4])


@pytest.mark.parametrize("fault", ["side", "missing", "jump", "stale", "repeat", "nan", "tiny", "border"])
def test_freeze_and_reacquisition(fault):
    p = HandPointer()
    for i in range(15):
        drive(p, i)
    bad = frame(1)
    if fault == "side":
        bad.hand_ness = "Left"
    elif fault == "missing":
        bad.hand_landmarks = None
    elif fault == "jump":
        bad = frame(1, dx=190)
    elif fault == "repeat":
        bad.capture_t = 14/15
    elif fault == "nan":
        bad.hand_landmarks[8].x = float("nan")
    elif fault == "tiny":
        bad.hand_landmarks = [bad.hand_landmarks[0]]*21
    elif fault == "border":
        bad.hand_landmarks[6].x = 1.01
    p.update(bad, 1.2 if fault == "stale" else 1)
    assert p.state == "lost"
    drive(p, 19, dx=70)
    assert p.xy == (.5, .5)
    p.update(frame(2, side="Left"), 2)
    assert p.state == "calibrating" and p.xy == (.5, .5)


def test_pinch_depth_hold_release_and_loss():
    p = HandPointer()
    for i in range(20):
        drive(p, i)
    assert not any([drive(p, i, pinch=True, depth=.1) for i in range(20, 30)])
    assert sum(drive(p, i, pinch=True) for i in range(30, 50)) == 1
    p.update(TrackerFrame(None, 640, 480, 50/15), 50/15)
    assert not any([drive(p, i, pinch=True) for i in range(51, 61)])
    for i in range(61, 71):
        drive(p, i)
    assert sum(drive(p, i, pinch=True) for i in range(71, 85)) == 1


def test_guided_pinch_counts():
    trial = lab.PinchTrial(0.)
    for t in [1, 2, 2.5, 5, 8, 14]:
        assert not trial.sample(t, True, True)
    assert trial.sample(15, True, False)
    result = trial.summary()
    assert result["extras"] == result["unprompted"] == result["missed"] == 1
    assert result["exactly_once_pct"] == 60


@pytest.mark.parametrize("kwargs", [dict(sensitivity=0), dict(dead_zone=-1),
                                    dict(smoothing_ms=float("nan")), dict(pinch_ratio=1)])
def test_settings(kwargs):
    with pytest.raises(ValueError):
        Settings(**kwargs)


def test_preview_lifecycle(tmp_path, monkeypatch):
    tracker = Mock()
    clock = [0.]
    def read(**kwargs):
        clock[0] += .1
        f = frame(clock[0])
        f.frame_bgr = np.zeros((480, 640, 3), dtype=np.uint8)
        return f
    tracker.read_with_status.side_effect = read
    factory = Mock(return_value=tracker)
    monkeypatch.setattr(lab, "HybridTracker", factory)
    monkeypatch.setattr(lab, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    for attr in ("namedWindow", "resizeWindow", "imshow", "getWindowProperty", "destroyAllWindows"):
        monkeypatch.setattr(lab.cv2, attr, Mock(return_value=1))
    keys = iter([-1]*9 + [ord("j")] + [-1]*102 + list(map(ord, "m12345c+r  q")))
    monkeypatch.setattr(lab.cv2, "waitKey", lambda _: next(keys))
    lab.run(SimpleNamespace(mode="weighted", camera=0, results_dir=tmp_path, **asdict(Settings())))
    factory.assert_called_once_with(camera_index=0, enable_face=False, enable_hands=True, max_hands=1, hand_edge_padding=True)
    tracker.stop.assert_called_once()
    report = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert report["reports"][0]["rms_jitter_px"] == 0
    assert (tmp_path / report["trace"]).exists()


def test_precision_reduces_movement():
    normal, fine = HandPointer(), HandPointer()
    fine.precision = True
    for i in range(30):
        for p in (normal, fine):
            drive(p, i, dx=max(0, i-14)*3)
    assert .5 < fine.xy[0] < normal.xy[0]


def test_pip_default_and_hold_stays_anchored():
    p = HandPointer()
    assert p.mode == "pip"
    for i in range(20):
        drive(p, i)
    assert sum(drive(p, i, pinch=True) for i in range(20, 30)) == 1
    held = p.xy
    for i in range(30, 40):
        assert not drive(p, i, pinch=True, dx=(i-30)*2)
        assert p.xy == held
    for i in range(40, 50):
        drive(p, i, dx=18)
    assert p.pinch.state == "ready"
    assert p.xy == pytest.approx(held, abs=.005)


def test_pinch_at_15fps_and_single_frame_noise():
    from hand_tracking import Pinch
    detector = Pinch()
    ratios = [.7, .7, .7, .2, .7, .26, .29, .2, .2]
    events = [detector.update(i/15, r, True, .28) for i, r in enumerate(ratios)]
    assert [i for i, v in enumerate(events) if v] == [6]


@pytest.mark.parametrize("closed,blocked,expected", [(.24, "", .30), (.5, "", None),
                                                       (.2, "depth", None)])
def test_personal_threshold(closed, blocked, expected):
    trial = lab.PinchCalibration(0.)
    for i in range(60):
        p = SimpleNamespace(state="tracking", distance=.8 if i < 30 else closed, blocker=blocked)
        assert not trial.sample(i/15, p)
    assert trial.sample(4., p)
    assert trial.summary()["threshold"] == expected


def test_diagnostics_per_prompt():
    trial = lab.PinchTrial(0.)
    p = SimpleNamespace(distance=.22, blocker="depth", pinch=SimpleNamespace(state="ready"))
    trial.sample(2., True, False, p)
    report = trial.summary()["diagnostics"]
    assert report[0]["blocked"] == {"depth": 1}
    assert report[0]["min_ratio"] == .22
    assert not report[1]["blocked"]


@pytest.mark.parametrize("dx", [310, -247])
def test_pip_keeps_moving_with_clipped_peripheral_fingers(dx):
    p = HandPointer()
    for i in range(20):
        drive(p, i, dx=dx)
    assert p.state == "tracking"
    for i in range(20, 30):
        drive(p, i, dx=dx, dy=-(i-20)*3)
        assert p.state == "tracking"
    assert p.xy[1] < .42


def test_clipped_tip_cancels_pinch_but_pip_remains_valid():
    p = HandPointer()
    for i in range(20):
        drive(p, i)
    for i in range(20, 30):
        f = frame(i/15, pinch=True)
        f.hand_landmarks[8].x = 1.01
        p.update(f, f.capture_t)
        assert p.state == "tracking" and not p.clicked
        assert p.pinch.state == "open to arm"
    assert not any(drive(p, i, pinch=True) for i in range(30, 40))


def test_padded_hand_coordinates():
    from tracker import HybridTracker
    tracker = HybridTracker.__new__(HybridTracker)
    tracker.hand_edge_padding = True
    tracker.face_mesh = None
    tracker.hands = Mock()
    lm = LandmarkPoint(.9, .4, -.1)
    tracker.hands.process.return_value = SimpleNamespace(
        multi_hand_landmarks=[SimpleNamespace(landmark=[lm]*21)], multi_handedness=None)
    result = tracker.process_image(np.zeros((480, 640, 3), np.uint8))
    assert tracker.hands.process.call_args.args[0].shape == (480, 742, 3)
    assert result.frame_w == 640
    assert result.hand_landmarks[6].x == pytest.approx((.9*742-51)/640)
    assert result.hand_landmarks[6].z == pytest.approx(-.1*742/640)


def interact(p, board, i, gesture="open", dx=0, fps=15):
    f = frame(i/fps, dx=dx, pinch=gesture=="left")
    if gesture == "right":
        f.hand_landmarks[4] = replace(f.hand_landmarks[12])
        f.hand_landmarks[8].x -= .05
    if gesture == "lost":
        f.hand_landmarks = None
    p.update(f, f.capture_t, clutch=gesture=="clutch")
    board.update(p)
    return p.action


@pytest.mark.parametrize("fps", [15, 30, 60])
def test_drag_card_then_release_once(fps):
    p, board = HandPointer(), lab.DragBoard()
    actions = []
    for i in range(4*fps):
        t = i/fps
        before = p.xy
        event = interact(p, board, i, "left" if 1 <= t < 3 else "open",
                         min(90, max(0, (t-1.5)*90)), fps)
        if event:
            actions.append(event)
        if event in ("press", "drag_start", "drop"):
            assert p.xy == before
    assert actions == ["press", "drag_start", "drop"]
    assert board.centers[0][0] > 650
    assert board.grab is None and p.button is None


@pytest.mark.parametrize("gesture", ["lost", "clutch"])
def test_drag_cancel_and_closed_reentry(gesture):
    p, board = HandPointer(), lab.DragBoard()
    original = board.centers[0]
    for i in range(40):
        interact(p, board, i, "open" if i < 15 else "left", max(0, i-21)*5)
    assert p.dragging and board.centers[0] != original
    assert not interact(p, board, 40, gesture)
    assert board.centers[0] == original and board.grab is None and p.button is None
    for i in range(41, 70):
        assert not interact(p, board, i, "left", 90)


@pytest.mark.parametrize("gesture,expected", [("left", "left_click"), ("right", "right_click")])
def test_single_click_and_no_repeat(gesture, expected):
    p, board = HandPointer(), lab.DragBoard()
    actions = [interact(p, board, i, gesture if 15 <= i < 35 else "open")
               for i in range(50)]
    assert [a for a in actions if a] == ["press" if gesture == "left" else "right_press", expected]
    assert board.selected == 0
    assert board.colors[0] == int(gesture == "right")


def test_short_left_click_and_clipped_drag_cancellation():
    p, board = HandPointer(), lab.DragBoard()
    events = [interact(p, board, i, "left" if 15 <= i < 18 else "open") for i in range(28)]
    assert [event for event in events if event] == ["press", "left_click"]
    for i in range(28, 52):
        interact(p, board, i, "left", max(0, i-34)*5)
    assert p.dragging
    f = frame(52/15, dx=85, pinch=True)
    f.hand_landmarks[4].x = 1.02
    p.update(f, f.capture_t)
    board.update(p)
    assert p.state == "tracking" and not p.action and p.button is None
    assert board.grab is None and board.centers[0] == (480, 270)


@pytest.mark.parametrize("gesture,end,expected", [
    ("left", "open", "left"), ("right", "open", "right"),
    ("left", "lost", "left"), ("left", "center", "left"),
    ("left", "pause", "left"), ("tap", "open", "left"),
    ("disabled", "open", None)])
def test_desktop_gesture_sequence(monkeypatch, gesture, end, expected):
    import hand_desktop_controller as native
    from input_client import CursorInfo
    client = Mock()
    client.paused = False
    client.query_cursor.return_value = CursorInfo(ok=True, fresh=True)
    client.query_health.return_value = dict(backend_ready=True, bridge_epoch=5,
        bridge_active=True, bridge_center=False, hand_mode=True, hand_buttons=bool(expected), voice_controls=True)
    controller = native.DesktopHand(client, clicks=bool(expected))
    clock = [0.]
    monkeypatch.setattr(native, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    for i in range(54):
        clock[0] = i/15
        closed = 15 <= i < (18 if gesture == "tap" else 40)
        dx = min(90, max(0, i-21)*5) if gesture in ("left", "disabled") else 0
        f = frame(clock[0], dx=dx, pinch=closed and gesture != "right")
        if gesture == "right" and closed:
            f.hand_landmarks[4] = replace(f.hand_landmarks[12])
            f.hand_landmarks[8].x -= .05
        if i == 39 and gesture == "left":
            assert controller.down and controller.status == "dragging"
            assert client.move.called
        if i >= 40 and end == "lost":
            f.hand_landmarks = None
        if i == 40 and end == "pause":
            client.query_health.return_value.update(bridge_epoch=8, bridge_active=False)
        controller.step(f, center=i == 40 and end == "center")
    assert not controller.down
    if expected:
        client.set_button.assert_called_once_with(native.MouseButton(expected), True,
                                                  source="hand-5", timeout=.35)
        client.release_all.assert_called_once()
    else:
        client.set_button.assert_not_called()


@pytest.mark.parametrize("direction", [1, -1])
def test_two_finger_scroll_freezes_pointer_and_stops(monkeypatch, direction):
    import hand_desktop_controller as desktop
    from input_client import CursorInfo
    client = Mock(paused=False)
    client.query_cursor.return_value = CursorInfo(ok=True, fresh=True)
    client.query_health.return_value = dict(backend_ready=True, bridge_epoch=5,
        bridge_active=True, bridge_center=False, hand_mode=True, hand_buttons=True,
        voice_controls=True)
    c = desktop.DesktopHand(client, clicks=True)
    monkeypatch.setattr(desktop, "time", SimpleNamespace(perf_counter=lambda: t))
    for i in range(45):
        t = i/15
        f = frame(t)
        if direction == -1:
            for pt in f.hand_landmarks:
                pt.y = 1 - pt.y
        if 15 <= i < 39:
            for idx in (16, 20):
                f.hand_landmarks[idx].y = (300 if direction == 1 else 180)/480
        if i == 32:
            c.stop_scroll()
            count = client.scroll.call_count
            assert 2 <= count <= 6
        c.step(f)
        if i < 17:
            client.scroll.assert_not_called()
    assert client.scroll.call_count == count
    for tick in client.scroll.call_args_list:
        assert tick.kwargs == dict(vertical=direction, source="voice-5", timeout=.35)
    assert c.wheel == "NEUTRAL"
    client.move.assert_not_called()
    client.set_button.assert_not_called()


def test_reuse_noise_estimate_without_carrying_a_grip():
    p = HandPointer("pip")
    for i in range(20):
        drive(p, i)
    old = p.xy
    p.reset()
    assert not drive(p, 32, dx=40, pinch=True)
    assert p.state == "tracking" and p.xy == old and not p.button
    p.reset()
    drive(p, 34, side="Left")
    assert p.state == "calibrating"


def test_voice_calibration_cancels_pending_pinch_and_remeasures(monkeypatch):
    import unified_control
    import hand_desktop_controller
    from input_client import CursorInfo
    client = Mock(paused=False)
    client.query_health.return_value = dict(bridge_epoch=5, bridge_active=True, bridge_center=False,
        backend_ready=True, hand_mode=True, hand_buttons=True, voice_controls=True)
    client.query_cursor.return_value = CursorInfo(x=.7, y=.3, ok=True, fresh=True)
    c = unified_control.UnifiedControl(client, "hand")
    t = [10.]
    timer = SimpleNamespace(perf_counter=lambda: t[0])
    monkeypatch.setattr(unified_control, "time", timer)
    monkeypatch.setattr(hand_desktop_controller, "time", timer)
    c.step(frame(10.), 10000)
    p = c.hand.pointer
    p.button = "left"
    p.calibration = ("Right", 100., .045)
    c.command("calibrate", 10100, 10500)
    assert p.button is None and p.calibration is None
    assert c.message == "Calibrating"
    updates = []
    for i in range(11):
        t[0] = 10.6 + i/15
        updates.append(c.step(frame(t[0]), round(t[0]*1000)))
    assert updates.count("Calibrated") == 1
    assert p.calibration and p.calibration[2] != .045 and p.xy == (.5, .5)
    client.set_button.assert_not_called()
    client.move.assert_called_once()
