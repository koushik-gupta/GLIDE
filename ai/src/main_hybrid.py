# File: ai/src/main_hybrid.py
from __future__ import annotations

import argparse
import atexit
import csv
import math
import signal
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

# cv2 is only needed for the optional --show HUD window; imported lazily inside main().
# numpy is not used directly in this file.

# Support running both as `python ai/src/main_hybrid.py` and as a module import
_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from gaze_mouse import (  # noqa: E402
    GazeExtractor,
    GazeFixationDetector,
    HandController,
    HandStepResult,
)
from input_client import InputClient, MouseButton as _IpcButton  # noqa: E402
from gestures import StageTimer  # noqa: E402
from tracker import HybridTracker, TrackerFrame  # noqa: E402


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# IpcMouseAdapter
#
# Wraps InputClient and exposes the same interface as the old Win32Mouse class
# so that HybridOrchestrator does not need its call sites rewritten.
#
# Architecture Â§7 requirement: Python must NOT call any OS mouse/keyboard API.
# All pointer and key events go through InputClient â†’ C++ engine â†’ OS backend.
#
# Known limitations vs. Win32Mouse:
#   - get_cursor_pos() / sync_from_os() return the internally-tracked position
#     rather than querying the OS, because InputClient has no read-back channel.
#     This means the physical-mouse override detection (drift â‰¥ 6 px) will
#     always see zero drift â€” effectively disabled. The hand-stop gesture and
#     gaze inhibit logic are unaffected.
#   - Scroll unit mapping: Win32Mouse.scroll_units(n) sent n*WHEEL_DELTA.
#     IpcMouseAdapter sends n/4 notch-units to the C++ engine which applies
#     WHEEL_DELTA internally.  The scrolling feel is unchanged.
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

class IpcMouseAdapter:
    """Drop-in replacement for Win32Mouse that routes all input through InputClient."""

    def __init__(
        self,
        screen_w: int = 1920,
        screen_h: int = 1080,
        *,
        ipc_client: "Optional[InputClient]" = None,
    ) -> None:
        self._client: InputClient = ipc_client or InputClient()

        # Establish IPC connection at construction time (D1 fix).
        # IpcMouseAdapter must not be created if the engine is unavailable.
        if not self._client.connected:
            ok = self._client.connect(timeout=10.0)
            if not ok:
                raise RuntimeError(
                    "GLIDE native input engine is not available. "
                    "Start the C++ engine (gestureflow_engine) before the Python worker. "
                    "Input commands will NOT be delivered until the engine is running."
                )

        # Use display geometry reported by the server (D9 fix).
        # Falls back to the caller-supplied dimensions if the server has not yet
        # sent display.info (e.g. when a pre-connected client is injected in tests).
        srv_w, srv_h = self._client.display_size()
        self._sw: int = srv_w if srv_w > 0 else screen_w
        self._sh: int = srv_h if srv_h > 0 else screen_h

        # Internal cursor tracker (normalized); updated on every move.
        self._nx: float = 0.5
        self._ny: float = 0.5

    # â”€â”€ Interface â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @property
    def screen_size(self) -> Tuple[int, int]:
        return (self._sw, self._sh)

    def move_to(self, x_px: float, y_px: float) -> Tuple[int, int]:
        """Move cursor to absolute pixel position; return (x, y) as ints."""
        nx = float(x_px) / self._sw
        ny = float(y_px) / self._sh
        nx = max(0.0, min(1.0, nx))
        ny = max(0.0, min(1.0, ny))
        self._nx = nx
        self._ny = ny
        self._client.move(nx, ny)
        return (int(round(x_px)), int(round(y_px)))

    def move_by(self, dx: float, dy: float) -> Tuple[int, int]:
        """Move cursor by pixel delta; return new (x, y) as ints."""
        new_nx = max(0.0, min(1.0, self._nx + dx / self._sw))
        new_ny = max(0.0, min(1.0, self._ny + dy / self._sh))
        self._nx = new_nx
        self._ny = new_ny
        self._client.move(new_nx, new_ny)
        x_px = int(round(new_nx * self._sw))
        y_px = int(round(new_ny * self._sh))
        return (x_px, y_px)

    def press_at(
        self, button: str, x_px: float, y_px: float
    ) -> Tuple[int, int]:
        """Move to (x_px, y_px) and press button down; return new cursor pos."""
        pos = self.move_to(x_px, y_px)
        self._client.set_button(self._map_button(button), True)
        return pos

    def mouse_down(self, button: str) -> None:
        """Press button down at current cursor position."""
        self._client.set_button(self._map_button(button), True)

    def mouse_up(self, button: str) -> None:
        """Release button at current cursor position."""
        self._client.set_button(self._map_button(button), False)

    def scroll_units(self, ticks: int) -> None:
        """Scroll vertically by ticks (positive = up, negative = down).
        Win32Mouse used ticks * WHEEL_DELTA (120). InputClient sends notch
        units (1.0 = 1 notch); the C++ engine multiplies by WHEEL_DELTA.
        Mapping: ticks / 4 preserves the original scrolling feel.
        """
        if ticks == 0:
            return
        self._client.scroll(0.0, ticks / 4.0)

    def send_nav_swipe(self, action: str) -> None:
        """Send a navigation swipe as a semantic key chord."""
        if action in ("left", "browser_back"):
            self._client.key_chord("VirtualDesktopPrev")
        elif action in ("right", "browser_forward"):
            self._client.key_chord("VirtualDesktopNext")

    def get_cursor_pos(self) -> Tuple[int, int]:
        """Return last known cursor position in pixels.
        NOTE: Cannot query OS cursor without Win32; returns internally tracked
        position. Physical-mouse override detection is therefore disabled.
        """
        return (int(round(self._nx * self._sw)), int(round(self._ny * self._sh)))

    def sync_from_os(self) -> Tuple[int, int]:
        """Sync internal position from OS. Returns internal position (no OS query)."""
        return self.get_cursor_pos()

    def release_all(self) -> None:
        """Release all held buttons and keys via the C++ engine."""
        self._client.release_all()

    # â”€â”€ Internal helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

    @staticmethod
    def _map_button(button: str) -> "_IpcButton":
        b = button.lower()
        if b == "right":
            return _IpcButton.RIGHT
        if b == "middle":
            return _IpcButton.MIDDLE
        return _IpcButton.LEFT


class _DisabledMouseAdapter:
    """
    No-op mouse adapter used when the C++ engine is unavailable at startup.

    All input methods are no-ops. Vision and gesture tracking continue to run
    (camera, landmark detection, gaze estimation) but no pointer or key events
    are delivered to the OS. The UI can detect the disabled state via
    ``is_disabled``.
    """
    is_disabled = True

    @property
    def screen_size(self):
        return (1920, 1080)

    def move_to(self, x_px, y_px):
        return (int(x_px), int(y_px))

    def move_by(self, dx, dy):
        return (0, 0)

    def press_at(self, button, x_px, y_px):
        return (int(x_px), int(y_px))

    def mouse_down(self, button):
        pass

    def mouse_up(self, button):
        pass

    def scroll_units(self, ticks):
        pass

    def send_nav_swipe(self, action):
        pass

    def get_cursor_pos(self):
        return (960, 540)

    def sync_from_os(self):
        return (960, 540)

    def release_all(self):
        pass

class HybridOrchestrator:
    """
    Coordinates strict priority hierarchy:
      Priority 1 (MANUAL): Physical mouse movement (>= 6 px unexpected drift)
                           pauses vision control for 0.75 s, releases held buttons,
                           and ignores winks.
                           NOTE: with IpcMouseAdapter, OS cursor read-back is
                           unavailable, so drift detection always sees 0 px and
                           this priority is effectively disabled. Hand-stop and
                           gaze-inhibit logic are unaffected.
      Priority 2 (HAND):   Active hand movement, pinch clicks, two-finger scrolling,
                           and left/right swiping take exclusive control and lock out gaze.
      Priority 3 (GAZE):   Dwell-to-jump fixation controller when hand is absent or resting.
    """

    MOUSE_OVERRIDE_PX = 6.0
    MOUSE_OVERRIDE_HOLD_S = 0.75
    WINK_CLICK_HOLD_S = 0.040

    def __init__(
        self,
        mouse: "Optional[IpcMouseAdapter]" = None,
        hand_speed: float = 1.0,
        pinch_ratio: float = 0.30,
        dwell_ms: float = 250.0,
        fixation_radius: float = 110.0,
        jump_min_dist: float = 145.0,
        enable_gaze_bias: bool = True,
        enable_winks: bool = False,
        scroll_speed: float = 1.0,
        invert_scroll: bool = False,
        swipe_sensitivity: float = 1.0,
        invert_swipe: bool = False,
        enable_scroll: bool = True,
        enable_swipe: bool = False,
        trace_path: Optional[str] = None,
    ) -> None:
        if mouse is not None:
            self.mouse = mouse
        else:
            try:
                self.mouse = IpcMouseAdapter()
            except RuntimeError as exc:
                import logging as _logging
                _logging.getLogger("gestureflow.orchestrator").error(
                    "Native input engine unavailable: %s\n"
                    "Vision and gesture tracking will run but all pointer/key output is DISABLED.",
                    exc,
                )
                # Create adapter with a pre-connected fake client so the rest of
                # the orchestrator can construct without failing; input is disabled.
                self.mouse = _DisabledMouseAdapter()
        sw, sh = self.mouse.screen_size

        self.hand = HandController(
            screen_w=sw,
            screen_h=sh,
            hand_speed=hand_speed,
            pinch_ratio=pinch_ratio,
            scroll_speed=scroll_speed,
            invert_scroll=invert_scroll,
            swipe_sensitivity=swipe_sensitivity,
            invert_swipe=invert_swipe,
            enable_scroll=enable_scroll,
            enable_swipe=enable_swipe,
        )
        self.gaze_extractor = GazeExtractor(
            screen_w=sw, screen_h=sh, enable_winks=enable_winks,
        )
        self.gaze_detector = GazeFixationDetector(
            screen_w=sw,
            screen_h=sh,
            dwell_ms=dwell_ms,
            fixation_radius=fixation_radius,
            jump_min_dist=jump_min_dist,
            enable_bias_learning=enable_gaze_bias,
        )

        self.enable_winks = bool(enable_winks)
        self._expected_cursor: Tuple[int, int] = self.mouse.sync_from_os()
        self.gaze_detector.notify_external_cursor_move(
            self._expected_cursor[0], self._expected_cursor[1]
        )

        self._mouse_override_until: float = -1e9
        self._pending_wink_release: Optional[Tuple[float, str]] = None
        self._last_t: Optional[float] = None
        self._last_nav_banner: Tuple[float, str] = (-1e9, "")

        self._trace_file = None
        self._trace_writer = None
        if trace_path:
            p = Path(trace_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            self._trace_file = open(p, "w", newline="", encoding="utf-8")
            self._trace_writer = csv.writer(self._trace_file)
            self._trace_writer.writerow(
                [
                    "t",
                    "dt",
                    "mode",
                    "cursor_x",
                    "cursor_y",
                    "dx",
                    "dy",
                    "speed_palm_s",
                    "d_index",
                    "d_middle",
                    "pinch_state",
                    "scroll_ticks",
                    "swipe_action",
                    "gaze_x",
                    "gaze_y",
                    "jump_x",
                    "jump_y",
                    "blink",
                    "mouse_override",
                ]
            )

    def close(self) -> None:
        self.mouse.release_all()
        if self._trace_file is not None:
            self._trace_file.flush()
            self._trace_file.close()
            self._trace_file = None

    def step_frame(self, tf: TrackerFrame) -> dict:
        t = float(tf.capture_t)
        dt = 0.0 if self._last_t is None else max(0.0, t - self._last_t)
        self._last_t = t

        # 0. Complete any non-blocking wink button release
        if self._pending_wink_release is not None:
            rel_t, btn = self._pending_wink_release
            if t >= rel_t:
                self.mouse.mouse_up(btn)
                self._pending_wink_release = None

        # 1. Priority 1: Check for physical mouse movement (>= 6 px drift)
        actual_x, actual_y = self.mouse.get_cursor_pos()
        drift = math.hypot(
            actual_x - self._expected_cursor[0],
            actual_y - self._expected_cursor[1],
        )
        if drift >= self.MOUSE_OVERRIDE_PX:
            self._mouse_override_until = t + self.MOUSE_OVERRIDE_HOLD_S
            self.mouse.sync_from_os()
            self._expected_cursor = (actual_x, actual_y)
            self.mouse.release_all()
            self._pending_wink_release = None
            self.gaze_detector.notify_external_cursor_move(actual_x, actual_y)

        in_mouse_override = t < self._mouse_override_until

        # 2. Priority 2: Hand Tracking, Pinch Clicks, Two-Finger Scroll & Left/Right Swipe
        hand_res: HandStepResult = self.hand.step(
            tf.hand_landmarks,
            t=t,
            frame_w=tf.frame_w,
            frame_h=tf.frame_h,
            current_cursor=(
                float(self._expected_cursor[0]),
                float(self._expected_cursor[1]),
            ),
        )

        # Extract gaze sample (pass frame dimensions for pixel-space EAR/iris)
        gaze_sample = self.gaze_extractor.extract(
            tf.face_landmarks, t=t,
            frame_w=tf.frame_w, frame_h=tf.frame_h,
            hand_active=(self.hand.active_button is not None),
        )
        gaze_x = float("nan") if gaze_sample is None else gaze_sample.gaze_x
        gaze_y = float("nan") if gaze_sample is None else gaze_sample.gaze_y
        is_blink = False if gaze_sample is None else gaze_sample.is_blink
        jump_x = float("nan")
        jump_y = float("nan")

        if in_mouse_override:
            # Suppress hand state so it cannot latch active_button (fixes C8)
            self.hand.suppress(t)
            if gaze_sample is not None:
                self.gaze_detector.update(
                    t=t,
                    gaze_x=gaze_x,
                    gaze_y=gaze_y,
                    is_blink=is_blink,
                    inhibit_jump=True,
                )
            active_mode = "MOUSE_OVERRIDE"
            applied_dx, applied_dy = 0.0, 0.0
            scroll_ticks = 0
            swipe_action = ""
        else:
            applied_dx, applied_dy = hand_res.dx, hand_res.dy
            scroll_ticks = hand_res.scroll_ticks
            swipe_action = hand_res.swipe_action

            # Apply hand movement deltas if in HAND mode
            if hand_res.mode == "HAND" and (applied_dx != 0.0 or applied_dy != 0.0):
                self._expected_cursor = self.mouse.move_by(applied_dx, applied_dy)
                self.gaze_detector.notify_external_cursor_move(
                    self._expected_cursor[0], self._expected_cursor[1]
                )

            # Apply two-finger scroll (quarter-notch units from ScrollRate)
            if scroll_ticks != 0:
                self.mouse.scroll_units(scroll_ticks)

            # Apply discrete navigation swipe (Alt+Left / Alt+Right)
            if swipe_action:
                self.mouse.send_nav_swipe(swipe_action)
                self._last_nav_banner = (t, swipe_action)

            # Apply pinch click / drag edges with rollback
            if hand_res.left_down_edge:
                rx, ry = (
                    hand_res.rollback_pos
                    if hand_res.rollback_pos is not None
                    else (
                        float(self._expected_cursor[0]),
                        float(self._expected_cursor[1]),
                    )
                )
                self._expected_cursor = self.mouse.press_at("left", rx, ry)
                self.gaze_detector.record_click(
                    t, self._expected_cursor[0], self._expected_cursor[1]
                )
                self.gaze_detector.notify_external_cursor_move(
                    self._expected_cursor[0], self._expected_cursor[1]
                )
            elif hand_res.left_up_edge:
                self.mouse.mouse_up("left")

            if hand_res.right_down_edge:
                rx, ry = (
                    hand_res.rollback_pos
                    if hand_res.rollback_pos is not None
                    else (
                        float(self._expected_cursor[0]),
                        float(self._expected_cursor[1]),
                    )
                )
                self._expected_cursor = self.mouse.press_at("right", rx, ry)
                self.gaze_detector.record_click(
                    t, self._expected_cursor[0], self._expected_cursor[1]
                )
                self.gaze_detector.notify_external_cursor_move(
                    self._expected_cursor[0], self._expected_cursor[1]
                )
            elif hand_res.right_up_edge:
                self.mouse.mouse_up("right")

            # Non-blocking wink click (wink detection already gated by enable_winks
            # in GazeExtractor, and by hand_active flag; suppressed here during
            # mouse override or active pinch)
            if (
                gaze_sample is not None
                and gaze_sample.wink_button is not None
                and self.hand.active_button is None
                and self._pending_wink_release is None
            ):
                wbtn = gaze_sample.wink_button
                self.mouse.mouse_down(wbtn)
                self._pending_wink_release = (t + self.WINK_CLICK_HOLD_S, wbtn)
                self.gaze_detector.record_click(
                    t, self._expected_cursor[0], self._expected_cursor[1]
                )

            # 3. Priority 3: Gaze Dwell-to-Jump (locked out whenever hand inhibits gaze)
            if gaze_sample is not None:
                jump_target = self.gaze_detector.update(
                    t=t,
                    gaze_x=gaze_x,
                    gaze_y=gaze_y,
                    is_blink=is_blink,
                    inhibit_jump=hand_res.inhibit_gaze,
                )
                if jump_target is not None:
                    jump_x, jump_y = jump_target
                    self._expected_cursor = self.mouse.move_to(jump_x, jump_y)
                    self.hand.notify_gaze_jump(
                        t, self._expected_cursor[0], self._expected_cursor[1]
                    )

            active_mode = hand_res.mode

        if self._trace_writer is not None:
            self._trace_writer.writerow(
                [
                    f"{t:.6f}",
                    f"{dt:.6f}",
                    active_mode,
                    self._expected_cursor[0],
                    self._expected_cursor[1],
                    f"{applied_dx:.3f}",
                    f"{applied_dy:.3f}",
                    f"{hand_res.speed_palm_s:.4f}",
                    f"{hand_res.d_index:.4f}",
                    f"{hand_res.d_middle:.4f}",
                    hand_res.pinch_state,
                    scroll_ticks,
                    swipe_action,
                    "" if math.isnan(gaze_x) else f"{gaze_x:.2f}",
                    "" if math.isnan(gaze_y) else f"{gaze_y:.2f}",
                    "" if math.isnan(jump_x) else f"{jump_x:.2f}",
                    "" if math.isnan(jump_y) else f"{jump_y:.2f}",
                    int(is_blink),
                    int(in_mouse_override),
                ]
            )

        return {
            "t": t,
            "mode": active_mode,
            "cursor": self._expected_cursor,
            "dx": applied_dx,
            "dy": applied_dy,
            "speed_palm_s": hand_res.speed_palm_s,
            "d_index": hand_res.d_index,
            "d_middle": hand_res.d_middle,
            "pinch_state": hand_res.pinch_state,
            "scroll_ticks": scroll_ticks,
            "swipe_action": swipe_action,
            "gaze_x": gaze_x,
            "gaze_y": gaze_y,
            "jump_x": jump_x,
            "jump_y": jump_y,
        }


def run_calibration_routine(
    tracker: HybridTracker,
    orchestrator: HybridOrchestrator,
    timeout_per_point_s: float = 6.0,
) -> bool:
    """
    5-point screen calibration with timeout and ESC cancellation so it can never hang
    if a face is temporarily lost.
    """
    sw, sh = orchestrator.mouse.screen_size
    margin_x = int(0.12 * sw)
    margin_y = int(0.12 * sh)
    targets: List[Tuple[int, int]] = [
        (sw // 2, sh // 2),
        (margin_x, margin_y),
        (sw - margin_x, margin_y),
        (margin_x, sh - margin_y),
        (sw - margin_x, sh - margin_y),
    ]

    win_name = "GestureFlow Calibration (ESC to skip)"
    cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)
    cv2.setWindowProperty(win_name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)

    collected_raw: List[Tuple[float, float]] = []
    collected_screen: List[Tuple[float, float]] = []

    try:
        for idx, (tx, ty) in enumerate(targets):
            start_t = time.perf_counter()
            point_samples: List[Tuple[float, float]] = []

            while len(point_samples) < 20:
                if (time.perf_counter() - start_t) > timeout_per_point_s:
                    break

                tf = tracker.read(run_face=True)
                canvas = np.zeros((sh, sw, 3), dtype=np.uint8)
                cv2.circle(canvas, (tx, ty), 22, (0, 220, 180), 2)
                cv2.circle(canvas, (tx, ty), 6, (0, 255, 255), -1)
                cv2.putText(
                    canvas,
                    f"Look at target {idx + 1}/{len(targets)} (ESC to skip)",
                    (40, 50),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.9,
                    (220, 220, 220),
                    2,
                )

                if tf is not None and tf.face_landmarks is not None:
                    gs = orchestrator.gaze_extractor.extract(
                        tf.face_landmarks, tf.capture_t
                    )
                    if (
                        gs is not None
                        and not gs.is_blink
                        and (time.perf_counter() - start_t) > 0.45
                    ):
                        point_samples.append((gs.raw_rx, gs.raw_ry))

                cv2.imshow(win_name, canvas)
                key = cv2.waitKey(1) & 0xFF
                if key == 27:  # ESC
                    return False

            if len(point_samples) >= 5:
                med_rx = float(np.median([p[0] for p in point_samples]))
                med_ry = float(np.median([p[1] for p in point_samples]))
                collected_raw.append((med_rx, med_ry))
                collected_screen.append((float(tx), float(ty)))

        if len(collected_raw) >= 3:
            res = orchestrator.gaze_extractor.calibrator.fit_calibration_points(
                collected_raw, collected_screen
            )
            print(f"[Calibration] Complete. Mean residual: {res:.1f} px")
            return True
        print("[Calibration] Insufficient face samples; using adaptive percentile fallback.")
        return False
    finally:
        cv2.destroyWindow(win_name)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="GestureFlow v5 Hybrid Gaze + Hand Controller"
    )
    p.add_argument("--camera", type=int, default=0, help="Webcam device index")
    p.add_argument(
        "--hand-speed",
        type=float,
        default=1.0,
        help="Multiplier on hand ballistics gain curve (default: 1.0)",
    )
    p.add_argument(
        "--pinch-ratio",
        type=float,
        default=0.30,
        help="Pinch enter distance in palm lengths (default: 0.30)",
    )
    p.add_argument(
        "--dwell-ms",
        type=float,
        default=None,
        help="Minimum gaze fixation dwell in ms (default: 250)",
    )
    p.add_argument(
        "--dwell-frames",
        type=int,
        default=None,
        help="Deprecated v4 flag (converted at 30 fps)",
    )
    p.add_argument(
        "--fixation-radius",
        type=float,
        default=110.0,
        help="85th-percentile gaze scatter radius in px (default: 110)",
    )
    p.add_argument(
        "--jump-min-dist",
        type=float,
        default=145.0,
        help="Minimum gaze jump distance in px (default: 145)",
    )
    p.add_argument(
        "--no-gaze-bias",
        action="store_true",
        help="Disable online click-driven gaze bias learning",
    )
    p.add_argument(
        "--winks",
        action="store_true",
        help="Enable right-eye wink clicking (off by default)",
    )
    p.add_argument(
        "--scroll-speed",
        type=float,
        default=1.0,
        help="Two-finger scroll speed multiplier (default: 1.0)",
    )
    p.add_argument(
        "--invert-scroll",
        action="store_true",
        help="Invert two-finger vertical scroll direction",
    )
    p.add_argument(
        "--swipe-sensitivity",
        type=float,
        default=1.0,
        help="Horizontal swipe sensitivity multiplier (default: 1.0)",
    )
    p.add_argument(
        "--invert-swipe",
        action="store_true",
        help="Invert left/right swipe navigation direction",
    )
    p.add_argument(
        "--no-scroll", action="store_true", help="Disable two-finger scrolling"
    )
    p.add_argument(
        "--swipe",
        action="store_true",
        help="Enable open-palm Alt+Left/Right swipe navigation (off by default)",
    )
    p.add_argument(
        "--calibrate",
        action="store_true",
        help="Run 5-point gaze calibration on startup",
    )
    p.add_argument("--show", action="store_true", help="Show debug HUD window")
    p.add_argument(
        "--trace",
        type=str,
        default=None,
        metavar="FILE",
        help="Write per-frame CSV telemetry to FILE",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)

    if args.dwell_ms is not None:
        dwell_ms = float(args.dwell_ms)
    elif args.dwell_frames is not None:
        dwell_ms = float(args.dwell_frames) * (1000.0 / 30.0)
    else:
        dwell_ms = 250.0

    tracker = HybridTracker(camera_index=args.camera)
    if not tracker.start():
        print(f"[Error] Could not open camera index {args.camera}", file=sys.stderr)
        return 1

    orchestrator = HybridOrchestrator(
        hand_speed=args.hand_speed,
        pinch_ratio=args.pinch_ratio,
        dwell_ms=dwell_ms,
        fixation_radius=args.fixation_radius,
        jump_min_dist=args.jump_min_dist,
        enable_gaze_bias=not args.no_gaze_bias,
        enable_winks=args.winks,
        scroll_speed=args.scroll_speed,
        invert_scroll=args.invert_scroll,
        swipe_sensitivity=args.swipe_sensitivity,
        invert_swipe=args.invert_swipe,
        enable_scroll=not args.no_scroll,
        enable_swipe=args.swipe,
        trace_path=args.trace,
    )

    # Safety: release all held buttons on any exit path
    atexit.register(orchestrator.mouse.release_all)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: (orchestrator.mouse.release_all(), sys.exit(0)))

    perf_timer = StageTimer()

    try:
        if args.calibrate:
            run_calibration_routine(tracker, orchestrator)

        while True:
            t0 = time.perf_counter()
            tf = tracker.read(run_face=True)
            t1 = time.perf_counter()
            perf_timer.add("capture", t1 - t0)
            if tf is None:
                continue

            t2 = time.perf_counter()
            info = orchestrator.step_frame(tf)
            t3 = time.perf_counter()
            perf_timer.add("logic", t3 - t2)
            perf_timer.tick()

            if args.show and tf.frame_bgr is not None:
                import cv2 as _cv2   # lazy â€” only needed for HUD window
                hud = tf.frame_bgr.copy()
                _cv2.putText(
                    hud,
                    f"Mode: {info['mode']} | State: {info['pinch_state']} | d_idx: {info['d_index']:.2f}",
                    (12, 28),
                    _cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (0, 255, 180),
                    2,
                )
                _cv2.putText(
                    hud,
                    f"Speed: {info['speed_palm_s']:.2f} palm/s | Bias: ({orchestrator.gaze_detector.bias_x:+.0f}, {orchestrator.gaze_detector.bias_y:+.0f}) px",
                    (12, 56),
                    _cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (255, 220, 90),
                    1,
                )
                nav_t, nav_label = orchestrator._last_nav_banner
                if (info["t"] - nav_t) < 0.8 and nav_label:
                    _cv2.putText(
                        hud,
                        f"SWIPE: {nav_label}",
                        (12, 86),
                        _cv2.FONT_HERSHEY_SIMPLEX,
                        0.65,
                        (80, 180, 255),
                        2,
                    )
                _cv2.imshow("GestureFlow v5 HUD (Q/ESC: quit, R: recalibrate)", hud)
                key = _cv2.waitKey(1) & 0xFF
                if key in (27, ord("q"), ord("Q")):
                    break
                if key in (ord("r"), ord("R")):
                    run_calibration_routine(tracker, orchestrator)
    except KeyboardInterrupt:
        pass
    finally:
        orchestrator.close()
        tracker.stop()
        if args.show:
            import cv2 as _cv2
            _cv2.destroyAllWindows()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

