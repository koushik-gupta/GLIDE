# File: ai/src/main_hybrid.py
from __future__ import annotations

import argparse
import atexit
import csv
import math
import signal
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional, Tuple

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from gaze_mouse import (  # noqa: E402
    GazeExtractor,
    GazeFixationDetector,
    HandController,
    HandStepResult,
)
from input_client import (  # noqa: E402
    CursorInfo,
    DisplayGeometry,
    InputClient,
    MouseButton as _IpcButton,
    handle_daemon_control_line,
)
from gestures import StageTimer  # noqa: E402
from tracker import HybridTracker, TrackerFrame  # noqa: E402


# ─────────────────────────────────────────────────────────────────────────────
# _VisionOnlyMouseAdapter (Explicit Development Mode Only — §7)
# ─────────────────────────────────────────────────────────────────────────────

class _VisionOnlyMouseAdapter:
    """
    No-op mouse adapter used ONLY when vision-only development mode is
    explicitly requested (--vision-only or vision_only=True).
    Never substituted silently in production mode.
    """

    def __init__(self, screen_w: int = 1920, screen_h: int = 1080) -> None:
        self._sw = int(screen_w)
        self._sh = int(screen_h)
        self._x = self._sw // 2
        self._y = self._sh // 2

    @property
    def screen_size(self) -> Tuple[int, int]:
        return (self._sw, self._sh)

    @property
    def has_valid_geometry(self) -> bool:
        return True

    def move_to(self, x_px: float, y_px: float) -> Tuple[int, int]:
        self._x = max(0, min(self._sw - 1, int(round(x_px))))
        self._y = max(0, min(self._sh - 1, int(round(y_px))))
        return (self._x, self._y)

    def move_by(self, dx: float, dy: float) -> Tuple[int, int]:
        return self.move_to(self._x + dx, self._y + dy)

    def press_at(self, _button: str, x_px: float, y_px: float) -> Tuple[int, int]:
        return self.move_to(x_px, y_px)

    def mouse_down(self, _button: str) -> None:
        pass

    def mouse_up(self, _button: str) -> None:
        pass

    def scroll_units(self, _ticks: int) -> None:
        pass

    def send_nav_swipe(self, _action: str) -> None:
        pass

    def get_cursor_pos(self) -> Tuple[int, int]:
        return (self._x, self._y)

    def sync_from_os(self) -> Tuple[int, int]:
        return (self._x, self._y)

    def pause(self) -> bool:
        return True

    def resume(self) -> bool:
        return True

    def release_all(self) -> None:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# IpcMouseAdapter (§4, §7, §10, §11, §12)
# ─────────────────────────────────────────────────────────────────────────────

class IpcMouseAdapter:
    """
    Production mouse & keyboard adapter routing all input intents through
    InputClient -> C++ Engine -> OS Backend.

    Features:
      - Consumes actual display geometry from display.info (refuses pointer
        movement if geometry is missing or stale).
      - Supports multi-display coordinate conversion across virtual desktop bounds.
      - Queries real OS cursor position via bounded-rate cursor.query telemetry
        for physical mouse override detection without blocking the camera loop.
      - Distinguishes expected automated cursor motion from unexpected external
        physical mouse movement.
    """

    CURSOR_POLL_INTERVAL_S = 0.025  # Max 40 Hz OS cursor query rate
    AUTOMATED_MOVE_GRACE_S = 0.080  # Window after automated move to settle

    def __init__(
        self,
        *,
        ipc_client: Optional[InputClient] = None,
        cursor_poll_interval_s: float = CURSOR_POLL_INTERVAL_S,
        wait_for_move_ack: bool = False,
    ) -> None:
        self._client: InputClient = ipc_client or InputClient()
        self._cursor_poll_interval_s = float(cursor_poll_interval_s)
        self._wait_for_move_ack = bool(wait_for_move_ack)

        self._displays: List[DisplayGeometry] = []
        self._v_left: float = 0.0
        self._v_top: float = 0.0
        self._v_width: int = 0
        self._v_height: int = 0
        self._geometry_valid: bool = False

        self._cur_x_px: int = 0
        self._cur_y_px: int = 0
        self._last_automated_move_t: float = -1e9
        self._last_cursor_poll_t: float = -1e9

        self.refresh_displays()
        if self._geometry_valid:
            self.sync_from_os()

    @property
    def client(self) -> InputClient:
        return self._client

    @property
    def has_valid_geometry(self) -> bool:
        if not self._geometry_valid:
            self.refresh_displays()
        return self._geometry_valid

    def refresh_displays(self) -> bool:
        """Consume display list from InputClient (display.info)."""
        displays = self._client.displays
        if not displays and self._client.connected:
            displays = self._client.query_displays(timeout=0.5)

        valid = [d for d in displays if d.width > 0.0 and d.height > 0.0]
        if not valid:
            self._displays = []
            self._geometry_valid = False
            return False

        self._displays = valid
        min_x = min(d.origin_x for d in valid)
        min_y = min(d.origin_y for d in valid)
        max_x = max(d.origin_x + d.width for d in valid)
        max_y = max(d.origin_y + d.height for d in valid)

        self._v_left = min_x
        self._v_top = min_y
        self._v_width = max(1, int(round(max_x - min_x)))
        self._v_height = max(1, int(round(max_y - min_y)))
        if not self._geometry_valid:
            primary = self._client.primary_display or valid[0]
            self._cur_x_px = int(round(primary.origin_x + primary.width * 0.5))
            self._cur_y_px = int(round(primary.origin_y + primary.height * 0.5))
        self._geometry_valid = True
        return True

    @property
    def screen_size(self) -> Tuple[int, int]:
        if not self._geometry_valid:
            self.refresh_displays()
        if not self._geometry_valid:
            return (0, 0)
        return (self._v_width, self._v_height)

    def _resolve_display_and_normalized(self, x_px: float, y_px: float) -> Optional[Tuple[str, float, float, int, int]]:
        if not self.has_valid_geometry or not self._displays:
            return None

        # 1. Find display containing (x_px, y_px)
        chosen: Optional[DisplayGeometry] = None
        for d in self._displays:
            if (d.origin_x <= x_px < d.origin_x + d.width) and (d.origin_y <= y_px < d.origin_y + d.height):
                chosen = d
                break

        # 2. If outside all displays, clamp to nearest display
        if chosen is None:
            def dist_sq_to_disp(d: DisplayGeometry) -> float:
                cx = max(d.origin_x, min(d.origin_x + d.width - 1.0, x_px))
                cy = max(d.origin_y, min(d.origin_y + d.height - 1.0, y_px))
                return (x_px - cx) ** 2 + (y_px - cy) ** 2

            chosen = min(self._displays, key=dist_sq_to_disp)

        clamped_x = max(chosen.origin_x, min(chosen.origin_x + chosen.width - 1.0, float(x_px)))
        clamped_y = max(chosen.origin_y, min(chosen.origin_y + chosen.height - 1.0, float(y_px)))

        denom_x = max(1.0, chosen.width - 1.0)
        denom_y = max(1.0, chosen.height - 1.0)
        nx = max(0.0, min(1.0, (clamped_x - chosen.origin_x) / denom_x))
        ny = max(0.0, min(1.0, (clamped_y - chosen.origin_y) / denom_y))
        return (chosen.id, nx, ny, int(round(clamped_x)), int(round(clamped_y)))

    def _cursor_info_to_pixels(self, info: CursorInfo) -> Optional[Tuple[int, int]]:
        if not info.ok or not info.fresh:
            return None
        if not self.has_valid_geometry:
            return None
        for d in self._displays:
            if d.id == info.display_id or (info.display_id == "primary" and d.primary):
                px = d.origin_x + max(0.0, min(1.0, info.x)) * max(1.0, d.width - 1.0)
                py = d.origin_y + max(0.0, min(1.0, info.y)) * max(1.0, d.height - 1.0)
                return (int(round(px)), int(round(py)))
        primary = self._displays[0]
        px = primary.origin_x + max(0.0, min(1.0, info.x)) * max(1.0, primary.width - 1.0)
        py = primary.origin_y + max(0.0, min(1.0, info.y)) * max(1.0, primary.height - 1.0)
        return (int(round(px)), int(round(py)))

    def move_to(self, x_px: float, y_px: float) -> Tuple[int, int]:
        """Move cursor to absolute pixel position; block if display contract is missing."""
        resolved = self._resolve_display_and_normalized(x_px, y_px)
        if resolved is None:
            return (self._cur_x_px, self._cur_y_px)

        disp_id, nx, ny, ix, iy = resolved
        ok = self._client.move(nx, ny, display_id=disp_id, wait=self._wait_for_move_ack)
        if ok:
            self._cur_x_px = ix
            self._cur_y_px = iy
            self._last_automated_move_t = time.monotonic()
        return (self._cur_x_px, self._cur_y_px)

    def move_by(self, dx: float, dy: float) -> Tuple[int, int]:
        """Move cursor by pixel delta; block if display contract is missing."""
        if not self.has_valid_geometry:
            return (self._cur_x_px, self._cur_y_px)
        if dx == 0.0 and dy == 0.0:
            return (self._cur_x_px, self._cur_y_px)
        return self.move_to(self._cur_x_px + dx, self._cur_y_px + dy)

    def press_at(self, button: str, x_px: float, y_px: float) -> Tuple[int, int]:
        """Move to (x_px, y_px) and press button down."""
        pos = self.move_to(x_px, y_px)
        self._client.set_button(self._map_button(button), True, wait=True)
        return pos

    def mouse_down(self, button: str) -> None:
        self._client.set_button(self._map_button(button), True, wait=True)

    def mouse_up(self, button: str) -> None:
        self._client.set_button(self._map_button(button), False, wait=True)

    def scroll_units(self, ticks: int) -> None:
        if ticks == 0:
            return
        self._client.scroll(0.0, ticks / 4.0, wait=False)

    def send_nav_swipe(self, action: str) -> None:
        """Send a navigation swipe as a semantic key chord."""
        act = action.upper()
        if act in ("LEFT", "SWIPE_LEFT", "BROWSER_BACK"):
            self._client.key_chord("Left", ["Alt"], wait=False)
        elif act in ("RIGHT", "SWIPE_RIGHT", "BROWSER_FORWARD"):
            self._client.key_chord("Right", ["Alt"], wait=False)

    def get_cursor_pos(self) -> Tuple[int, int]:
        """
        Return current OS cursor position in pixels using bounded-rate IPC telemetry.
        """
        if not self._client.connected or not self.has_valid_geometry:
            return (self._cur_x_px, self._cur_y_px)

        caps = self._client.capabilities
        if not caps.get("cursor_position_readback", True):
            return (self._cur_x_px, self._cur_y_px)

        now = time.monotonic()
        # Avoid querying immediately during the brief automated-move settle window
        if (now - self._last_automated_move_t) < self.AUTOMATED_MOVE_GRACE_S:
            return (self._cur_x_px, self._cur_y_px)

        info = self._client.query_cursor(max_age_s=self._cursor_poll_interval_s, timeout=0.1)
        self._last_cursor_poll_t = now
        if info is not None:
            px_pos = self._cursor_info_to_pixels(info)
            if px_pos is not None:
                return px_pos
        return (self._cur_x_px, self._cur_y_px)

    def sync_from_os(self) -> Tuple[int, int]:
        """Force a fresh OS cursor query and synchronize internal cursor coordinates."""
        if self._client.connected and self.has_valid_geometry:
            info = self._client.query_cursor(max_age_s=0.0, timeout=0.2)
            if info is not None:
                px_pos = self._cursor_info_to_pixels(info)
                if px_pos is not None:
                    self._cur_x_px, self._cur_y_px = px_pos
                    return px_pos
        return (self._cur_x_px, self._cur_y_px)

    def pause(self) -> bool:
        return self._client.pause(wait=True)

    def resume(self) -> bool:
        return self._client.resume(wait=True)

    def release_all(self) -> None:
        self._client.release_all(wait=True)

    @staticmethod
    def _map_button(button: str) -> "_IpcButton":
        b = button.lower()
        if b == "right":
            return _IpcButton.RIGHT
        if b == "middle":
            return _IpcButton.MIDDLE
        return _IpcButton.LEFT


class HybridOrchestrator:
    """
    Coordinates strict priority hierarchy:
      Priority 1 (MANUAL): Physical mouse movement (>= 6 px unexpected drift)
                           pauses native automation, releases held inputs,
                           synchronizes cursor state, and holds override for 0.75 s.
      Priority 2 (HAND):   Active hand movement, pinch clicks, two-finger scrolling,
                           and left/right swiping take exclusive control and lock out gaze.
      Priority 3 (GAZE):   Dwell-to-jump fixation controller when hand is absent or resting.
    """

    MOUSE_OVERRIDE_PX = 6.0
    MOUSE_OVERRIDE_HOLD_S = 0.75
    WINK_CLICK_HOLD_S = 0.040

    def __init__(
        self,
        mouse: Optional[object] = None,
        *,
        vision_only: bool = False,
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
        self.vision_only = bool(vision_only)
        if mouse is not None:
            self.mouse = mouse
        elif self.vision_only:
            self.mouse = _VisionOnlyMouseAdapter()
        else:
            client = InputClient()
            if not client.connect(timeout=5.0):
                raise RuntimeError(
                    "Production mode requires an active C++ native input engine IPC connection, "
                    "but connection failed. Use --vision-only only for isolated camera testing."
                )
            if not client.backend_ready:
                client.disconnect()
                raise RuntimeError(
                    f"Native input engine backend is not ready ({client.backend_error or 'permission denied'})."
                )
            self.mouse = IpcMouseAdapter(ipc_client=client)

        sw, sh = self.mouse.screen_size
        if sw <= 0 or sh <= 0:
            sw, sh = 1920, 1080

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
        self._in_override_paused: bool = False
        self._external_ui_paused: bool = False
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

    def set_external_pause(self, paused: bool) -> None:
        """Record explicit user/daemon pause or resume so camera frames respect it."""
        self._external_ui_paused = bool(paused)
        if paused:
            self._pending_wink_release = None
        else:
            self._expected_cursor = self.mouse.sync_from_os()
            self.gaze_detector.notify_external_cursor_move(
                self._expected_cursor[0], self._expected_cursor[1]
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

        # 1. Priority 1: Check for unexpected physical mouse movement (>= 6 px drift)
        actual_x, actual_y = self.mouse.get_cursor_pos()
        drift = math.hypot(
            actual_x - self._expected_cursor[0],
            actual_y - self._expected_cursor[1],
        )
        if drift >= self.MOUSE_OVERRIDE_PX:
            self._mouse_override_until = t + self.MOUSE_OVERRIDE_HOLD_S
            self.mouse.release_all()
            if hasattr(self.mouse, "pause"):
                self.mouse.pause()
            self._in_override_paused = True
            self.mouse.sync_from_os()
            self._expected_cursor = (actual_x, actual_y)
            self._pending_wink_release = None
            self.gaze_detector.notify_external_cursor_move(actual_x, actual_y)

        in_mouse_override = t < self._mouse_override_until
        if not in_mouse_override and self._in_override_paused:
            self._in_override_paused = False
            if not self._external_ui_paused and hasattr(self.mouse, "resume"):
                self.mouse.resume()
            self._expected_cursor = self.mouse.sync_from_os()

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

        if self._external_ui_paused or in_mouse_override:
            self.hand.suppress(t)
            if gaze_sample is not None:
                self.gaze_detector.update(
                    t=t,
                    gaze_x=gaze_x,
                    gaze_y=gaze_y,
                    is_blink=is_blink,
                    inhibit_jump=True,
                )
            active_mode = "PAUSED" if self._external_ui_paused else "MOUSE_OVERRIDE"
            applied_dx, applied_dy = 0.0, 0.0
            scroll_ticks = 0
            swipe_action = ""
        else:
            applied_dx, applied_dy = hand_res.dx, hand_res.dy
            scroll_ticks = hand_res.scroll_ticks
            swipe_action = hand_res.swipe_action

            if hand_res.mode == "HAND" and (applied_dx != 0.0 or applied_dy != 0.0):
                self._expected_cursor = self.mouse.move_by(applied_dx, applied_dy)
                self.gaze_detector.notify_external_cursor_move(
                    self._expected_cursor[0], self._expected_cursor[1]
                )

            if scroll_ticks != 0:
                self.mouse.scroll_units(scroll_ticks)

            if swipe_action:
                self.mouse.send_nav_swipe(swipe_action)
                self._last_nav_banner = (t, swipe_action)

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
    import cv2
    import numpy as np

    sw, sh = orchestrator.mouse.screen_size
    if sw <= 0 or sh <= 0:
        sw, sh = 1920, 1080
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
                if key == 27:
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


def start_daemon_control_listener(
    client: Optional[InputClient],
    orchestrator: Optional[HybridOrchestrator] = None,
    *,
    stdin_stream=None,
    stdout_stream=None,
) -> threading.Thread:
    """
    Start a background daemon thread consuming `GLIDE_CTRL_REQ {...}` lines from
    the Rust supervisor on stdin and writing correlated `GLIDE_CTRL_RESP {...}`
    responses to stdout after routing the command through the worker's active
    InputClient session (§4).
    """
    in_stream = stdin_stream if stdin_stream is not None else sys.stdin
    out_stream = stdout_stream if stdout_stream is not None else sys.stdout
    out_lock = threading.Lock()

    def _on_pause_changed(paused: bool) -> None:
        if orchestrator is not None:
            orchestrator.set_external_pause(paused)

    def _loop() -> None:
        if in_stream is None:
            return
        try:
            for raw_line in in_stream:
                if not raw_line:
                    break
                resp_line = handle_daemon_control_line(
                    raw_line,
                    client,
                    on_pause_state_changed=_on_pause_changed,
                )
                if resp_line is not None and out_stream is not None:
                    with out_lock:
                        out_stream.write(resp_line + "\n")
                        out_stream.flush()
        except Exception:
            pass

    th = threading.Thread(target=_loop, name="glide-daemon-ctrl-listener", daemon=True)
    th.start()
    return th


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="GestureFlow v5 Hybrid Gaze + Hand Controller"
    )
    p.add_argument("--camera", type=int, default=0, help="Webcam device index")
    p.add_argument(
        "--endpoint",
        type=str,
        default=None,
        help="Explicit native IPC endpoint path override",
    )
    p.add_argument(
        "--vision-only",
        action="store_true",
        help="Explicit development mode without native input injection",
    )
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

    # 1. Establish native IPC connection FIRST in production mode (§7, §13D)
    mouse_adapter: Optional[object] = None
    ipc_client: Optional[InputClient] = None
    if args.vision_only:
        print("GLIDE_WORKER_VISION_ONLY mode=vision_only", flush=True)
        mouse_adapter = _VisionOnlyMouseAdapter()
    else:
        ipc_client = InputClient(endpoint=args.endpoint)
        if not ipc_client.connect(timeout=10.0):
            print(
                "[Error] Failed to connect to C++ native input engine via local IPC.",
                file=sys.stderr,
                flush=True,
            )
            return 2
        if not ipc_client.backend_ready:
            print(
                f"[Error] Native input engine backend is not operational: {ipc_client.backend_error}",
                file=sys.stderr,
                flush=True,
            )
            ipc_client.disconnect()
            return 3
        mouse_adapter = IpcMouseAdapter(ipc_client=ipc_client)
        if not mouse_adapter.has_valid_geometry:
            print(
                "[Error] Native input engine did not provide valid display geometry.",
                file=sys.stderr,
                flush=True,
            )
            ipc_client.disconnect()
            return 4

    tracker = HybridTracker(camera_index=args.camera)
    if not tracker.start():
        print(f"[Error] Could not open camera index {args.camera}", file=sys.stderr, flush=True)
        if ipc_client is not None:
            ipc_client.disconnect()
        return 1

    orchestrator = HybridOrchestrator(
        mouse=mouse_adapter,
        vision_only=args.vision_only,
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

    if ipc_client is not None:
        start_daemon_control_listener(ipc_client, orchestrator)
        # Notify the Rust supervisor that the Python worker has established its
        # native IPC session and is safely paused and operational (§13D).
        print(
            f"GLIDE_WORKER_READY session_id={ipc_client.session_id} "
            f"backend={ipc_client.backend_name} state={ipc_client.session_state}",
            flush=True,
        )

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
                import cv2 as _cv2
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
        if ipc_client is not None:
            ipc_client.disconnect()
        if args.show:
            import cv2 as _cv2
            _cv2.destroyAllWindows()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())