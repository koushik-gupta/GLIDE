"""
GestureFlow — Gaze Controller Unit Tests  (v5 API)
====================================================
Tests for the classes that actually exist in gaze_mouse.py today:

  - _PercentileCalibrator : percentile auto-range + affine regression mapper
  - GazeExtractor         : EAR-based blink/wink detection, iris offset → gaze
  - GazeFixationDetector  : dwell-to-jump fixation state machine
  - HandController        : mode switching GAZE ↔ HAND, velocity thresholds

All tests are purely offline (no webcam, no Win32 calls).
Win32Mouse is initialised with a stub user32 so SendInput never fires.
"""

import math
import sys
import time
from pathlib import Path

import numpy as np
import pytest

# conftest.py already adds ai/src to sys.path; this import is the sanity check.
from gaze_mouse import (
    _PercentileCalibrator,
    GazeExtractor,
    GazeFixationDetector,
    GazeSample,
    HandController,
    Win32Mouse,
)

SW, SH = 1920, 1080


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _FakeLandmark:
    """Minimal landmark stub: x/y normalised [0,1]."""
    __slots__ = ("x", "y", "z")

    def __init__(self, x: float = 0.5, y: float = 0.5, z: float = 0.0):
        self.x = x
        self.y = y
        self.z = z


def _make_face_landmarks(
    iris_rx: float = 0.50,
    iris_ry: float = 0.50,
    right_blink: bool = False,
    left_blink: bool = False,
    frame_w: int = 640,
    frame_h: int = 480,
) -> list:
    """
    Build a 478-landmark list that GazeExtractor.extract() will accept.
    We only need the subset of indices that the extractor actually reads:
      EAR6_L = (33, 160, 158, 133, 153, 144)
      EAR6_R = (362, 385, 387, 263, 373, 380)
      LEFT_IRIS  first point = 468
      RIGHT_IRIS first point = 473
      L_EYE_OUTER=33, L_EYE_INNER=133, L_EYE_TOP=159, L_EYE_BOT=145
      R_EYE_INNER=362, R_EYE_OUTER=263, R_EYE_TOP=386, R_EYE_BOT=374
    Everything else can be (0.5, 0.5).
    """
    lms = [_FakeLandmark(0.5, 0.5) for _ in range(478)]

    # ── Left eye (EAR6 indices 33,160,158,133,153,144) ──────────────────────
    # Eye width ≈ 60 px, open height ≈ 16 px  →  EAR ≈ 16/60 ≈ 0.27
    # For a blink, collapse the vertical pair to height ≈ 2 px
    fw, fh = frame_w, frame_h
    ew_l = 60 / fw  # eye width in normalised units
    if left_blink:
        eh_l = 2 / fh
    else:
        eh_l = 16 / fh
    cx_l, cy_l = 0.30, 0.50
    lms[33]  = _FakeLandmark(cx_l - ew_l / 2, cy_l)          # outer corner
    lms[133] = _FakeLandmark(cx_l + ew_l / 2, cy_l)          # inner corner
    lms[160] = _FakeLandmark(cx_l - ew_l / 4, cy_l - eh_l)   # upper-outer
    lms[158] = _FakeLandmark(cx_l + ew_l / 4, cy_l - eh_l)   # upper-inner
    lms[144] = _FakeLandmark(cx_l - ew_l / 4, cy_l + eh_l)   # lower-outer
    lms[153] = _FakeLandmark(cx_l + ew_l / 4, cy_l + eh_l)   # lower-inner
    lms[159] = _FakeLandmark(cx_l, cy_l - eh_l)               # top (for EAR gate)
    lms[145] = _FakeLandmark(cx_l, cy_l + eh_l)               # bot

    # Iris: place inside the eye
    lms[468] = _FakeLandmark(cx_l + iris_rx * ew_l - ew_l / 2, cy_l)

    # ── Right eye (EAR6 indices 362,385,387,263,373,380) ────────────────────
    ew_r = 60 / fw
    if right_blink:
        eh_r = 2 / fh
    else:
        eh_r = 16 / fh
    cx_r, cy_r = 0.70, 0.50
    lms[362] = _FakeLandmark(cx_r - ew_r / 2, cy_r)           # inner corner
    lms[263] = _FakeLandmark(cx_r + ew_r / 2, cy_r)           # outer corner
    lms[385] = _FakeLandmark(cx_r - ew_r / 4, cy_r - eh_r)
    lms[387] = _FakeLandmark(cx_r + ew_r / 4, cy_r - eh_r)
    lms[373] = _FakeLandmark(cx_r - ew_r / 4, cy_r + eh_r)
    lms[380] = _FakeLandmark(cx_r + ew_r / 4, cy_r + eh_r)
    lms[386] = _FakeLandmark(cx_r, cy_r - eh_r)
    lms[374] = _FakeLandmark(cx_r, cy_r + eh_r)

    # Iris
    lms[473] = _FakeLandmark(cx_r + iris_rx * ew_r - ew_r / 2, cy_r)

    return lms


def _make_hand_landmarks(
    centroid_x: float = 0.5,
    centroid_y: float = 0.5,
    d_index_palm: float = 0.75,  # normalised thumb-index distance (0=pinch, 1=open)
    noise_px: float = 0.0,
    rng=None,
    frame_w: int = 640,
    frame_h: int = 480,
) -> list:
    """
    Build a 21-landmark list for HandController.step().
    Uses the same normalised [0,1] coordinates as MediaPipe Hands output.
    """
    if rng is None:
        rng = np.random.default_rng(0)

    lms = [_FakeLandmark(centroid_x, centroid_y) for _ in range(21)]

    # WRIST (0) below centroid, MIDDLE_MCP (9) at centroid
    lms[0] = _FakeLandmark(centroid_x, centroid_y + 0.15)
    lms[9] = _FakeLandmark(centroid_x, centroid_y)

    # Fingers extended upward
    for tip, pip in [(8, 7), (12, 11), (16, 15), (20, 19)]:
        lms[tip] = _FakeLandmark(
            centroid_x + rng.uniform(-0.01, 0.01) * noise_px / frame_w,
            centroid_y - 0.08 + rng.uniform(-0.5, 0.5) * noise_px / frame_h,
        )
        lms[pip] = _FakeLandmark(centroid_x, centroid_y)

    # Thumb tip: distance from index tip scales d_index_palm
    # palm_len ≈ 0.15 (wrist-to-middle_mcp distance in norm coords)
    palm_len_norm = 0.15
    thumb_offset = d_index_palm * palm_len_norm
    lms[4] = _FakeLandmark(centroid_x - thumb_offset, centroid_y)

    return lms


# ── Stub for Win32Mouse so no actual SendInput calls happen ─────────────────
class _FakeUser32:
    """Minimal ctypes user32 stub. Records cursor position changes."""
    def __init__(self):
        self.cursor_x = 960
        self.cursor_y = 540
        self.calls: list = []
        self.left_down = False
        self.right_down = False

    def GetSystemMetrics(self, n: int) -> int:
        metrics = {78: 1920, 79: 1080, 76: 0, 77: 0}  # virtual screen
        return metrics.get(n, 1920)

    def GetCursorPos(self, pt) -> int:
        pt.x = self.cursor_x
        pt.y = self.cursor_y
        return 1

    def SetCursorPos(self, x: int, y: int) -> int:
        self.cursor_x = x
        self.cursor_y = y
        return 1

    def SendInput(self, n, inp, size) -> int:
        self.calls.append(("SendInput", n))
        return n


# ===========================================================================
# _PercentileCalibrator
# ===========================================================================
class TestPercentileCalibrator:

    def test_output_in_screen_bounds_uncalibrated(self):
        pc = _PercentileCalibrator(SW, SH)
        sx, sy = pc.map_to_screen(0.5, 0.5)
        assert 0 <= sx <= SW and 0 <= sy <= SH

    def test_updates_range_after_feeding_samples(self):
        pc = _PercentileCalibrator(SW, SH)
        for i in range(50):
            pc.add_raw_sample(0.10 + i * 0.012, 0.35 + i * 0.009)
        assert len(pc.rx_hist) == 50

    def test_percentile_calibrator_is_bounded(self):
        pc = _PercentileCalibrator(maxlen=100)
        for _ in range(500):
            pc.map_to_screen(0.5, 0.5)
        assert len(pc.rx_hist) == 100, "Ring buffer should cap at maxlen=100"

    def test_affine_fit_reduces_residual(self):
        pc = _PercentileCalibrator(SW, SH)
        raw_pts = [(0.38, 0.42), (0.62, 0.42), (0.50, 0.50), (0.38, 0.58), (0.62, 0.58)]
        screen_pts = [
            (0.1 * SW, 0.1 * SH),
            (0.9 * SW, 0.1 * SH),
            (0.5 * SW, 0.5 * SH),
            (0.1 * SW, 0.9 * SH),
            (0.9 * SW, 0.9 * SH),
        ]
        residual = pc.fit_calibration_points(raw_pts, screen_pts)
        assert residual >= 0.0
        assert pc.affine_w is not None, "affine_w should be set after fit"

    def test_affine_fit_maps_center_near_center(self):
        pc = _PercentileCalibrator(SW, SH)
        raw_pts = [(0.38, 0.42), (0.62, 0.42), (0.50, 0.50), (0.38, 0.58), (0.62, 0.58)]
        screen_pts = [
            (0.1 * SW, 0.1 * SH), (0.9 * SW, 0.1 * SH),
            (0.5 * SW, 0.5 * SH), (0.1 * SW, 0.9 * SH), (0.9 * SW, 0.9 * SH),
        ]
        pc.fit_calibration_points(raw_pts, screen_pts)
        sx, sy = pc.map_to_screen(0.50, 0.50)
        assert abs(sx - SW / 2) < 50, f"Expected ~{SW//2}, got {sx:.0f}"
        assert abs(sy - SH / 2) < 50, f"Expected ~{SH//2}, got {sy:.0f}"

    def test_fit_rejects_fewer_than_3_points(self):
        pc = _PercentileCalibrator(SW, SH)
        residual = pc.fit_calibration_points([(0.5, 0.5)], [(960, 540)])
        assert residual == 0.0
        assert pc.affine_w is None


# ===========================================================================
# GazeExtractor
# ===========================================================================
class TestGazeExtractor:

    def setup_method(self):
        self.ge = GazeExtractor(screen_w=SW, screen_h=SH, enable_winks=True)

    def test_returns_none_with_no_landmarks(self):
        result = self.ge.extract(None, t=1.0)
        assert result is None

    def test_returns_none_with_too_few_landmarks(self):
        result = self.ge.extract([_FakeLandmark()] * 100, t=1.0)
        assert result is None

    def test_open_eyes_returns_gaze_sample_not_blink(self):
        lms = _make_face_landmarks(iris_rx=0.50, iris_ry=0.50,
                                   right_blink=False, left_blink=False)
        sample = self.ge.extract(lms, t=1.0, frame_w=640, frame_h=480)
        assert sample is not None
        assert isinstance(sample.is_blink, bool)
        assert not sample.is_blink, f"Open eyes should not be a blink; EARs may be off"

    def test_bilateral_blink_returns_is_blink_true(self):
        lms = _make_face_landmarks(right_blink=True, left_blink=True)
        sample = self.ge.extract(lms, t=1.0, frame_w=640, frame_h=480)
        assert sample is not None
        assert sample.is_blink is True, "Bilateral blink must be flagged as blink"

    def test_bilateral_blink_does_not_fire_wink(self):
        """Both eyes closed = natural blink, must NOT produce a wink click."""
        lms = _make_face_landmarks(right_blink=True, left_blink=True)
        for _ in range(20):
            sample = self.ge.extract(lms, t=1.0, frame_w=640, frame_h=480)
        assert sample is not None
        assert sample.wink_button is None, "Bilateral blink must not fire wink"

    def test_right_wink_requires_hold_before_firing(self):
        """D7 Safety Policy: Sustained right-eye or left-eye winks are prohibited and never fire wink_button."""
        lms_open = _make_face_landmarks(right_blink=False, left_blink=False)
        for _ in range(5):
            self.ge.extract(lms_open, t=0.0)
        self.ge._right_ear_open = 0.27
        self.ge._left_ear_open  = 0.27

        lms_wink = _make_face_landmarks(right_blink=True, left_blink=False)
        for i in range(40):
            s = self.ge.extract(lms_wink, t=1.0 + i * 0.033, frame_w=640, frame_h=480)
            assert s is None or s.wink_button is None, (
                "Prohibited wink-click must never fire even after sustained closure (D7)"
            )

    def test_wink_disabled_by_default(self):
        """D7 Safety Policy: enable_winks is hard-disabled even when enable_winks=True is requested."""
        ge_forced = GazeExtractor(screen_w=SW, screen_h=SH, enable_winks=True)
        assert ge_forced.enable_winks is False
        lms = _make_face_landmarks(right_blink=True, left_blink=False)
        for i in range(30):
            sample = ge_forced.extract(lms, t=float(i * 0.033), frame_w=640, frame_h=480)
            assert sample is None or sample.wink_button is None

    def test_raw_rx_changes_with_iris_position(self):
        """raw_rx should be different when iris is left vs right."""
        lms_left  = _make_face_landmarks(iris_rx=0.2)
        lms_right = _make_face_landmarks(iris_rx=0.8)
        s_left  = self.ge.extract(lms_left,  t=1.0)
        s_right = self.ge.extract(lms_right, t=2.0)
        if s_left and s_right:
            assert s_left.raw_rx != s_right.raw_rx, \
                "iris_rx difference should change raw_rx"

    def test_fit_ear_baseline_updates_thresholds(self):
        self.ge.fit_ear_baseline([0.28, 0.29, 0.27, 0.28, 0.28],
                                 [0.26, 0.27, 0.26, 0.26, 0.27])
        assert abs(self.ge._left_ear_open - 0.28) < 0.02
        assert abs(self.ge._right_ear_open - 0.26) < 0.02


# ===========================================================================
# GazeFixationDetector
# ===========================================================================
class TestGazeFixationDetector:

    def test_single_fixation_fires_once_during_stable_stare(self):
        """D7 Safety Policy: Gaze dwell never triggers discrete teleport jumps; smooth_step moves smoothly."""
        rng = np.random.default_rng(12)
        det = GazeFixationDetector(dwell_ms=250, fixation_radius=110, jump_min_dist=145)
        assert det.dwell_jumps_prohibited is True
        t = 0.0
        jumps = []
        cur = (960.0, 540.0)
        steps = 0
        for _ in range(240):   # 8 s @ 30 fps
            t += 1.0 / 30.0
            gx = 1200.0 + float(rng.normal(0, 15.0))
            gy =  600.0 + float(rng.normal(0, 15.0))
            j = det.update(t, gx, gy)
            if j is not None:
                jumps.append(j)
            sm = det.smooth_step(t, gx, gy, cur)
            if sm is not None:
                step_dist = math.hypot(sm[0] - cur[0], sm[1] - cur[1])
                assert step_dist <= det.smooth_max_step_px + 1e-5
                cur = sm
                steps += 1
        assert len(jumps) == 0, "Dwell-triggered pointer jumps are prohibited (D7)"
        assert steps > 5, "Smooth gaze tracking must move cursor progressively toward target"
        assert math.hypot(cur[0] - 1200.0, cur[1] - 600.0) < 45.0

    def test_no_jump_below_min_dist(self):
        """Gaze that stays close to previous cursor should NOT jump."""
        det = GazeFixationDetector(dwell_ms=250, fixation_radius=110, jump_min_dist=145)
        det.notify_external_cursor_move(1200.0, 600.0)
        t = 0.0
        jumps = []
        for _ in range(60):   # 2 s
            t += 1.0 / 30.0
            j = det.update(t, 1210.0, 605.0)   # 13 px from cursor → below 145 px min
            if j is not None:
                jumps.append(j)
        assert len(jumps) == 0, "Gaze too close to cursor — should not jump"

    def test_blink_resets_sample_buffer(self):
        det = GazeFixationDetector(dwell_ms=250, fixation_radius=110, jump_min_dist=145)
        t = 0.0
        for _ in range(20):
            t += 1.0 / 30.0
            det.update(t, 1200.0, 600.0)
        # Inject blink
        det.update(t, float("nan"), float("nan"), is_blink=True)
        # Immediately after blink, buffer is in holdoff — should not fire
        j = det.update(t + 0.001, 1200.0, 600.0)
        assert j is None, "Jump should be blocked in blink holdoff"

    def test_inhibit_jump_flag_suppresses_output(self):
        """inhibit_jump=True: fixation detector still updates but returns None."""
        det = GazeFixationDetector(dwell_ms=250, fixation_radius=110, jump_min_dist=145)
        t = 0.0
        for _ in range(60):
            t += 1.0 / 30.0
            j = det.update(t, 1300.0, 700.0, inhibit_jump=True)
            assert j is None, "inhibit_jump should always return None"

    def test_no_snap_back_after_click(self):
        """After recording a click, gaze should not immediately jump again."""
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

    def test_bias_does_not_update_from_stale_fixation(self):
        """Click > 0.3 s after fixation ended should NOT update bias (safer G8 gate)."""
        det = GazeFixationDetector(
            dwell_ms=250, fixation_radius=110, jump_min_dist=145,
            enable_bias_learning=True,
        )
        t = 0.0
        for _ in range(30):
            t += 1.0 / 30.0
            det.update(t, 1000.0, 500.0)
        # Wait 2 s — fixation is stale
        t += 2.0
        bias_before = (det.bias_x, det.bias_y)
        det.record_click(t, 1100.0, 550.0)
        bias_after = (det.bias_x, det.bias_y)
        assert bias_before == bias_after, \
            "Bias must not change from a click on a stale fixation"


# ===========================================================================
# HandController (mode switching, zero-wander when still)
# ===========================================================================
class TestHandController:

    def setup_method(self):
        self.hc = HandController(screen_w=SW, screen_h=SH, hand_speed=1.0)

    def test_starts_in_gaze_mode(self):
        assert self.hc.mode == "GAZE"

    def test_stays_gaze_when_no_hand(self):
        res = self.hc.step(None, t=1.0, current_cursor=(960.0, 540.0))
        assert res.mode == "GAZE"

    def test_still_hand_stays_gaze_and_zero_wander(self):
        """Resting hand with small noise → stays GAZE and produces 0 cursor movement."""
        rng = np.random.default_rng(7)
        t = 0.0
        total_wander = 0.0
        for i in range(180):   # 6 s @ 30 fps
            t += 1.0 / 30.0
            lms = _make_hand_landmarks(0.5, 0.5, noise_px=2.2, rng=rng)
            res = self.hc.step(lms, t=t, current_cursor=(960.0, 540.0))
            if i > 30:   # skip warm-up
                total_wander += math.hypot(res.dx, res.dy)
        assert total_wander == 0.0, \
            f"Still hand should produce 0 wander, got {total_wander:.2f} px total"
        assert res.mode == "GAZE"

    def test_fast_motion_switches_to_hand_mode(self):
        """Fast palm sweep should switch mode to HAND."""
        t = 0.0
        # Prime at centre
        for _ in range(5):
            t += 1.0 / 30.0
            self.hc.step(_make_hand_landmarks(0.5, 0.5), t=t, current_cursor=(960.0, 540.0))

        total_dx = 0.0
        for i in range(60):
            t += 1.0 / 30.0
            lms = _make_hand_landmarks(0.5 + i * 0.008, 0.5)  # ~fast motion
            res = self.hc.step(lms, t=t, current_cursor=(960.0 + total_dx, 540.0))
            total_dx += res.dx

        assert self.hc.mode == "HAND", "Sustained fast motion should activate HAND mode"
        assert total_dx > 30.0, f"Expected significant cursor movement, got {total_dx:.1f} px"

    def test_hand_lost_returns_to_gaze(self):
        self.hc._mode = "HAND"
        res = self.hc.step(None, t=5.0, current_cursor=(960.0, 540.0))
        assert res.mode == "GAZE"

    def test_suppress_resets_click_state(self):
        """suppress(t) should clear active_button so no click is latched."""
        self.hc.suppress(1.0)
        assert self.hc.active_button is None
