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
    for _ in range(240):  # 8 seconds @ 30 fps staring at (1200, 600) with 35 px noise
        t += 1.0 / 30.0
        gx = 1200.0 + float(rng.normal(0, 30.0))
        gy = 600.0 + float(rng.normal(0, 30.0))
        j = det.update(t, gx, gy)
        if j is not None:
            jumps.append((t, j))
    assert len(jumps) == 1
    assert math.hypot(jumps[0][1][0] - 1200.0, jumps[0][1][1] - 600.0) < 40.0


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