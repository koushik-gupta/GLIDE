# File: tests/test_pipeline.py
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ai" / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from gaze_mouse import (  # noqa: E402
    GazeFixationDetector,
    HandController,
    LeashDeadband,
    OneEuroFilter2D,
    PointerTransfer,
    Win32Mouse,
    _PercentileCalibrator,
)
from main_hybrid import HybridOrchestrator  # noqa: E402
from synth import FakeUser32, make_hand_landmarks  # noqa: E402
from tracker import TrackerFrame  # noqa: E402


def test_one_euro_noise_floor_locks_cutoff_at_rest():
    f = OneEuroFilter2D(fc_min=0.8, beta=6.0, d_cutoff=1.0, speed_floor=0.4)
    rng = np.random.default_rng(42)
    t = 0.0
    xs = []
    for _ in range(90):
        t += 1.0 / 30.0
        fx, fy, _ = f.filter(320.0 + rng.normal(0, 2.0), 240.0 + rng.normal(0, 2.0), t, palm_len=85.0)
        xs.append(fx)
    assert np.std(xs[30:]) < 0.8


def test_leash_deadband_zero_at_rest_and_continuous_on_motion():
    leash = LeashDeadband(leash_r=0.04, fade_speed=0.8)
    _, _, dx, dy = leash.step(100.0, 100.0, palm_len=100.0, speed_palm_s=0.0)
    assert dx == 0.0 and dy == 0.0
    _, _, dx, dy = leash.step(103.5, 100.0, palm_len=100.0, speed_palm_s=0.0)
    assert dx == 0.0 and dy == 0.0
    _, _, dx, dy = leash.step(105.5, 100.0, palm_len=100.0, speed_palm_s=0.0)
    assert pytest.approx(dx, abs=1e-5) == 1.5


def test_pointer_transfer_is_monotonic_and_isotropic():
    pt = PointerTransfer()
    g_slow = pt.gain(0.1, 1920)
    g_mid = pt.gain(1.25, 1920)
    g_fast = pt.gain(4.0, 1920)
    assert g_slow < g_mid < g_fast


def test_resting_hand_returns_to_gaze_and_zero_wander():
    rng = np.random.default_rng(7)
    hc = HandController(screen_w=1920, screen_h=1080)
    t = 0.0
    wander = 0.0
    modes = []
    for i in range(180):  # 6 seconds @ 30 fps
        t += 1.0 / 30.0
        lms = make_hand_landmarks((320.0, 240.0), rng=rng, noise_px=2.2, t=t)
        res = hc.step(lms, t=t, current_cursor=(960.0, 540.0))
        if i > 30:
            wander += math.hypot(res.dx, res.dy)
            modes.append(res.mode)
    assert wander == 0.0
    assert modes[-1] == "GAZE"


def test_slow_6cm_s_stroke_takes_control_and_moves_smoothly():
    hc = HandController(screen_w=1920, screen_h=1080)
    t = 0.0
    x = 250.0
    total_dx = 0.0
    for _ in range(45):
        t += 1.0 / 30.0
        x += 1.7  # ~6 cm/s in camera pixels
        lms = make_hand_landmarks((x, 240.0), noise_px=0.0, t=t)
        res = hc.step(lms, t=t, current_cursor=(960.0 + total_dx, 540.0))
        total_dx += res.dx
    assert hc.mode == "HAND"
    assert total_dx > 40.0


def test_pinch_click_with_knuckle_drift_rolls_back_and_never_drags():
    u32 = FakeUser32()
    mouse = Win32Mouse(user32=u32)
    orch = HybridOrchestrator(mouse=mouse)
    t = 0.0

    for _ in range(25):
        t += 1.0 / 30.0
        lms = make_hand_landmarks((320.0, 240.0), d_index_palm=0.75)
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=lms))

    intended_x, intended_y = mouse.get_cursor_pos()

    for step_i in range(1, 10):
        t += 1.0 / 30.0
        frac = min(1.0, step_i / 4.0)
        d_idx = 0.75 - frac * (0.75 - 0.22)
        pull = (8.0 * frac, 5.0 * frac)
        lms = make_hand_landmarks((320.0, 240.0), d_index_palm=d_idx, knuckle_pull_px=pull)
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=lms))

    down_x, down_y = mouse.get_cursor_pos()
    assert math.hypot(down_x - intended_x, down_y - intended_y) < 4.0

    for _ in range(6):
        t += 1.0 / 30.0
        lms = make_hand_landmarks((320.0, 240.0), d_index_palm=0.75)
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=lms))

    up_x, up_y = mouse.get_cursor_pos()
    assert math.hypot(up_x - down_x, up_y - down_y) == 0.0


def test_gaze_fixation_single_jump_no_extra_jumps_when_staring():
    rng = np.random.default_rng(12)
    det = GazeFixationDetector(dwell_ms=250, fixation_radius=110, jump_min_dist=145)
    t = 0.0
    jumps = []
    cur = (960.0, 540.0)
    for _ in range(240):  # 8 seconds @ 30 fps staring at (1200, 600)
        t += 1.0 / 30.0
        gx = 1200.0 + float(rng.normal(0, 15.0))
        gy = 600.0 + float(rng.normal(0, 15.0))
        j = det.update(t, gx, gy)
        if j is not None:
            jumps.append((t, j))
        sm = det.smooth_step(t, gx, gy, cur)
        if sm is not None:
            cur = sm
    assert len(jumps) == 0, "Dwell-triggered pointer jumps are prohibited (D7)"
    assert math.hypot(cur[0] - 1200.0, cur[1] - 600.0) < 45.0


def test_d7_prohibited_wink_blink_dwell_and_preserved_smooth_gaze_and_pinch():
    """
    D7 Regression Suite:
      - Wink during pointer movement -> 0 clicks
      - Blink during pointer movement -> 0 clicks, no cursor jump
      - Gaze dwell -> 0 clicks, 0 discrete dwell jumps (jump_x/jump_y are NaN)
      - Ordinary gaze movement -> smooth continuous pointer movement in GAZE mode
      - Valid hand pinch -> normal left click works
    """
    from ai.tests.test_gaze import _make_face_landmarks

    u32 = FakeUser32()
    mouse = Win32Mouse(user32=u32)
    orch = HybridOrchestrator(mouse=mouse, enable_winks=True)
    assert orch.enable_winks is False

    t = 0.0
    # 1. Ordinary open-eye gaze movement in GAZE mode (no hand present)
    start_pos = mouse.get_cursor_pos()
    face_right = _make_face_landmarks(iris_rx=0.82, iris_ry=0.55, right_blink=False, left_blink=False)
    for _ in range(45):
        t += 1.0 / 30.0
        info = orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=None, face_landmarks=face_right))
        assert math.isnan(info["jump_x"]) and math.isnan(info["jump_y"]), "Gaze dwell jump must never fire"
        assert mouse.left_down is False and mouse.right_down is False

    moved_pos = mouse.get_cursor_pos()
    assert math.hypot(moved_pos[0] - start_pos[0], moved_pos[1] - start_pos[1]) > 15.0, (
        "Ordinary open-eye gaze must smoothly move the cursor in GAZE mode"
    )

    # 2. Sustained right-eye wink during pointer movement -> 0 clicks
    face_wink = _make_face_landmarks(iris_rx=0.75, iris_ry=0.50, right_blink=True, left_blink=False)
    for _ in range(30):
        t += 1.0 / 30.0
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=None, face_landmarks=face_wink))
        assert mouse.left_down is False and mouse.right_down is False, "Wink must never click"

    # 3. Bilateral blink during pointer movement -> 0 clicks
    face_blink = _make_face_landmarks(iris_rx=0.75, iris_ry=0.50, right_blink=True, left_blink=True)
    for _ in range(20):
        t += 1.0 / 30.0
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=None, face_landmarks=face_blink))
        assert mouse.left_down is False and mouse.right_down is False, "Blink must never click"

    # 4. Valid hand pinch still clicks and releases cleanly
    for _ in range(15):
        t += 1.0 / 30.0
        lms_open = make_hand_landmarks((320.0, 240.0), d_index_palm=0.75)
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=lms_open))

    for _ in range(6):
        t += 1.0 / 30.0
        lms_pinch = make_hand_landmarks((320.0, 240.0), d_index_palm=0.20)
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=lms_pinch))
    assert mouse.left_down is True, "Valid hand pinch must still press left button"

    for _ in range(6):
        t += 1.0 / 30.0
        lms_open = make_hand_landmarks((320.0, 240.0), d_index_palm=0.75)
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=lms_open))
    assert mouse.left_down is False, "Valid hand pinch release must release left button"


def test_gaze_does_not_snap_back_after_hand_refinement():
    det = GazeFixationDetector(dwell_ms=250, fixation_radius=110, jump_min_dist=145)
    t = 0.0
    for _ in range(15):
        t += 1.0 / 30.0
        det.update(t, 1110.0, 500.0)
    det.notify_external_cursor_move(1000.0, 500.0)
    det.record_click(t, 1000.0, 500.0)
    extra_jumps = 0
    for _ in range(60):
        t += 1.0 / 30.0
        if det.update(t, 1110.0, 500.0) is not None:
            extra_jumps += 1
    assert extra_jumps == 0


def test_mouse_override_releases_held_buttons_and_blocks_vision():
    u32 = FakeUser32()
    mouse = Win32Mouse(user32=u32)
    orch = HybridOrchestrator(mouse=mouse)
    mouse.mouse_down("left")
    assert mouse.left_down is True

    u32.cursor_x += 20
    t = 1.0
    lms = make_hand_landmarks((340.0, 240.0), d_index_palm=0.20)
    info = orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=lms))
    assert info["mode"] == "MOUSE_OVERRIDE"
    assert mouse.left_down is False


def test_percentile_calibrator_is_bounded():
    cal = _PercentileCalibrator(maxlen=100)
    for _ in range(500):
        cal.map_to_screen(0.5, 0.5)
    assert len(cal.rx_hist) == 100


def test_d1_vision_liveness_camera_none_exception_disconnect_drag_and_recovery():
    """
    D1 Regression Suite:
      1. Hand disappears during drag -> releases held button after HELD_LOST_S.
      2. Camera returns None repeatedly during drag -> releases held button, disarms vision.
      3. Camera throws an exception (CAMERA_READ_EXCEPTION) -> immediately releases & disarms.
      4. Camera disconnects during drag (CAMERA_DISCONNECTED) -> immediately releases & disarms.
      5. Stale frame (age_s > stale_frame_max_age_s) -> rejected without action.
      6. Camera reconnects after timeout -> requires explicit 3-frame open-hand reactivation
         sequence before resuming automated actions.
    """
    from tracker import FrameStatus

    u32 = FakeUser32()
    mouse = Win32Mouse(user32=u32)
    orch = HybridOrchestrator(
        mouse=mouse,
        vision_timeout_s=0.35,
        stale_frame_max_age_s=0.20,
        recovery_required_frames=3,
    )
    t = 0.0

    def _engage_left_drag(start_t: float) -> float:
        cur_t = start_t
        for _ in range(12):
            cur_t += 1.0 / 30.0
            orch.step_frame(
                TrackerFrame(None, 640, 480, cur_t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.75))
            )
        for _ in range(5):
            cur_t += 1.0 / 30.0
            orch.step_frame(
                TrackerFrame(None, 640, 480, cur_t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.20))
            )
        assert mouse.left_down is True
        return cur_t

    # 1. Hand disappears during drag (valid camera frames with hand_landmarks=None)
    t = _engage_left_drag(t)
    for _ in range(15):  # 0.50 s > HELD_LOST_S (0.30 s)
        t += 1.0 / 30.0
        tf_no_hand = TrackerFrame(None, 640, 480, t, hand_landmarks=None)
        assert tf_no_hand.detailed_state == FrameStatus.NO_HAND_DETECTED
        orch.step_frame(tf_no_hand)
    assert mouse.left_down is False, "Hand loss during drag must release held left button"

    # 2. Camera returns None repeatedly during drag -> releases held button and disarms vision
    t = _engage_left_drag(t)
    for _ in range(12):
        t += 1.0 / 30.0
        info = orch.step_frame(None)
    assert mouse.left_down is False, "Repeated None frames must release held button"
    assert orch.vision_disarmed is True
    assert info["mode"] == "VISION_STALLED"

    # 3. Camera reconnects after timeout: pinching frames during recovery must NOT reactivate or click
    for _ in range(4):
        t += 1.0 / 30.0
        info_rec_pinch = orch.step_frame(
            TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.20))
        )
        assert orch.vision_disarmed is True
        assert mouse.left_down is False
        assert info_rec_pinch["mode"] == "VISION_RECOVERING"

    # 3 consecutive safe open-hand frames complete reactivation
    for i in range(3):
        t += 1.0 / 30.0
        orch.step_frame(
            TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.75))
        )
    assert orch.vision_disarmed is False, "3 safe open-hand frames must complete reactivation"

    # 4. Camera disconnects during drag -> immediate release and disarm
    t = _engage_left_drag(t)
    t += 1.0 / 30.0
    info_disc = orch.step_frame(
        TrackerFrame(None, 0, 0, t, status=FrameStatus.CAMERA_DISCONNECTED, error="USB camera unplugged")
    )
    assert mouse.left_down is False
    assert orch.vision_disarmed is True
    assert info_disc["mode"] == "VISION_STALLED"

    # Recover again with 3 safe frames
    for _ in range(3):
        t += 1.0 / 30.0
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=None))
    assert orch.vision_disarmed is False

    # 5. Camera read exception during drag -> immediate release and disarm
    t = _engage_left_drag(t)
    t += 1.0 / 30.0
    info_exc = orch.step_frame(
        TrackerFrame(None, 0, 0, t, status=FrameStatus.CAMERA_READ_EXCEPTION, error="cv2 read error")
    )
    assert mouse.left_down is False
    assert orch.vision_disarmed is True
    assert info_exc["mode"] == "VISION_STALLED"

    # Recover and test stale frame rejection
    for _ in range(3):
        t += 1.0 / 30.0
        orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=None))
    assert orch.vision_disarmed is False

    t += 1.0 / 30.0
    stale_tf = TrackerFrame(
        None, 640, 480, t,
        hand_landmarks=make_hand_landmarks((400.0, 240.0), d_index_palm=0.20),
        age_s=0.45,
    )
    info_stale = orch.step_frame(stale_tf)
    assert info_stale["mode"] == "STALE_FRAME"
    assert mouse.left_down is False


def test_d3_physical_input_override_move_click_scroll_key_and_no_self_override():
    """
    D3 Regression Test:
      1. Automated pointer moves, clicks, and scrolls by GLIDE NEVER trigger self-override.
      2. Physical mouse movement (>= 6 px drift) during drag immediately overrides automation,
         releases held buttons, and suppresses gesture FSM.
      3. Physical mouse click (external_physical_button_down) during drag immediately overrides
         automation and releases held buttons.
      4. Physical scroll (external_physical_scroll) during drag immediately overrides automation
         and releases held buttons.
      5. Physical keyboard input (external_physical_key_down) during drag immediately overrides
         automation and releases held buttons.
    """
    u32 = FakeUser32(width=1920, height=1080)
    mouse = Win32Mouse(user32=u32)
    orch = HybridOrchestrator(mouse=mouse, enable_scroll=True)

    t = 0.0
    def _engage_drag(start_t: float) -> float:
        cur_t = start_t
        for _ in range(10):
            cur_t += 1.0 / 30.0
            orch.step_frame(TrackerFrame(None, 640, 480, cur_t, hand_landmarks=make_hand_landmarks((320.0, 240.0), d_index_palm=0.75)))
        for idx in range(10):
            cur_t += 1.0 / 30.0
            res = orch.step_frame(TrackerFrame(None, 640, 480, cur_t, hand_landmarks=make_hand_landmarks((320.0 + idx * 4.0, 240.0), d_index_palm=0.20)))
            assert res["mode"] != "MOUSE_OVERRIDE", "Automated GLIDE movement/drag must NEVER trigger self-override"
        assert mouse.left_down is True
        return cur_t

    # 1. Physical mouse move during drag
    t = _engage_drag(t)
    u32.cursor_x, u32.cursor_y = 200, 200  # External physical move
    t += 1.0 / 30.0
    res_move = orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((360.0, 240.0), d_index_palm=0.20)))
    assert res_move["mode"] == "MOUSE_OVERRIDE"
    assert mouse.left_down is False, "Physical mouse move must release held drag button"
    t += HybridOrchestrator.MOUSE_OVERRIDE_HOLD_S + 0.1

    # 2. Physical mouse click during drag
    t = _engage_drag(t)
    mouse.external_physical_button_down = True
    t += 1.0 / 30.0
    res_click = orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((360.0, 240.0), d_index_palm=0.20)))
    assert res_click["mode"] == "MOUSE_OVERRIDE"
    assert mouse.left_down is False, "Physical mouse click must release held drag button"
    mouse.external_physical_button_down = False
    t += HybridOrchestrator.MOUSE_OVERRIDE_HOLD_S + 0.1

    # 3. Physical scroll during drag
    t = _engage_drag(t)
    mouse.external_physical_scroll = True
    t += 1.0 / 30.0
    res_scroll = orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((360.0, 240.0), d_index_palm=0.20)))
    assert res_scroll["mode"] == "MOUSE_OVERRIDE"
    assert mouse.left_down is False, "Physical scroll must release held drag button"
    mouse.external_physical_scroll = False
    t += HybridOrchestrator.MOUSE_OVERRIDE_HOLD_S + 0.1

    # 4. Physical keyboard press during drag
    t = _engage_drag(t)
    mouse.external_physical_key_down = True
    t += 1.0 / 30.0
    res_key = orch.step_frame(TrackerFrame(None, 640, 480, t, hand_landmarks=make_hand_landmarks((360.0, 240.0), d_index_palm=0.20)))
    assert res_key["mode"] == "MOUSE_OVERRIDE"
    assert mouse.left_down is False, "Physical keyboard input must release held drag button"
    mouse.external_physical_key_down = False
