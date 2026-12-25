# File: ai/src/gaze_mouse.py
from __future__ import annotations

import atexit
import ctypes
import math
import signal
import sys
from collections import deque
from dataclasses import dataclass
from typing import Deque, Optional, Sequence, Tuple

import numpy as np

from gestures import (
    PoseTracker,
    PinchFSM,
    ClickArmer,
    ScrollRate,
    classify_pose,
    finger_states,
    hand_ok,
    scroll_direction,
    StageTimer,
)

# ---------------------------------------------------------------------------
# Constants & Landmark Indices
# ---------------------------------------------------------------------------
GFLW_EXTRA_INFO = 0x47464C57  # "GFLW" signature for injected mouse events

# Wrist + 4 MCP knuckles for stable palm centroid
PALM_CENTROID_LM: Tuple[int, ...] = (0, 5, 9, 13, 17)

THUMB_TIP = 4
INDEX_MCP = 5
INDEX_PIP = 6
INDEX_TIP = 8
MIDDLE_MCP = 9
MIDDLE_PIP = 10
MIDDLE_TIP = 12
RING_MCP = 13
RING_PIP = 14
RING_TIP = 16
PINKY_MCP = 17
PINKY_PIP = 18
PINKY_TIP = 20

# MediaPipe FaceMesh with refine_landmarks=True
LEFT_IRIS = (468, 469, 470, 471, 472)
RIGHT_IRIS = (473, 474, 475, 476, 477)

# Eye corners and lids (MediaPipe canonical indices)
L_EYE_OUTER = 33
L_EYE_INNER = 133
L_EYE_TOP = 159
L_EYE_BOT = 145

R_EYE_INNER = 362
R_EYE_OUTER = 263
R_EYE_TOP = 386
R_EYE_BOT = 374

# 6-point EAR: (outer, upper1, upper2, inner, lower1, lower2)
# p1/p4 corners; (p2,p6) and (p3,p5) are vertical pairs
EAR6_L = (33, 160, 158, 133, 153, 144)
EAR6_R = (362, 385, 387, 263, 373, 380)


# ---------------------------------------------------------------------------
# Win32 SendInput & Virtual Desktop Interface
# ---------------------------------------------------------------------------
ULONG_PTR = ctypes.c_size_t
_LONG = ctypes.c_long
_DWORD = ctypes.c_ulong
_WORD = ctypes.c_ushort


class _POINT(ctypes.Structure):
    _fields_ = [("x", _LONG), ("y", _LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", _LONG),
        ("dy", _LONG),
        ("mouseData", _DWORD),
        ("dwFlags", _DWORD),
        ("time", _DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", _WORD),
        ("wScan", _WORD),
        ("dwFlags", _DWORD),
        ("time", _DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTunion(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", _DWORD), ("u", _INPUTunion)]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_KEYUP = 0x0002
VK_MENU = 0x12   # Alt key
VK_LEFT = 0x25   # Left arrow
VK_RIGHT = 0x27  # Right arrow
WHEEL_DELTA = 120

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


def enable_dpi_awareness() -> None:
    """No-op in shared vision layer; native C++ engine owns DPI awareness."""
    return


class Win32Mouse:
    """
    Offline/test mouse adapter retained solely for synthetic unit tests with FakeUser32.
    Production input must route exclusively through IpcMouseAdapter -> InputClient -> C++ Engine.
    Never calls OS user32 APIs directly when user32 is None.
    """

    def __init__(self, user32: Optional[object] = None) -> None:
        self.user32 = user32

        self.v_left = 0
        self.v_top = 0
        self.v_width = 1920
        self.v_height = 1080
        self.refresh_metrics()

        pos = self.get_cursor_pos()
        self.fx = float(pos[0])
        self.fy = float(pos[1])
        self.left_down = False
        self.right_down = False
        self.last_button_ok = True
        self.fail_button_down = False
        self.fail_button_up = False
        self.external_physical_button_down = False
        self.external_physical_scroll = False
        self.external_physical_key_down = False

    def refresh_metrics(self) -> None:
        if self.user32 is None:
            return
        try:
            vx = int(self.user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
            vy = int(self.user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
            vw = int(self.user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
            vh = int(self.user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
            if vw > 0 and vh > 0:
                self.v_left, self.v_top, self.v_width, self.v_height = vx, vy, vw, vh
            else:
                w = int(self.user32.GetSystemMetrics(0))
                h = int(self.user32.GetSystemMetrics(1))
                if w > 0 and h > 0:
                    self.v_left, self.v_top, self.v_width, self.v_height = 0, 0, w, h
        except Exception:
            pass

    @property
    def screen_size(self) -> Tuple[int, int]:
        return self.v_width, self.v_height

    def get_cursor_pos(self) -> Tuple[int, int]:
        if self.user32 is None:
            return int(round(self.fx)), int(round(self.fy))
        pt = _POINT()
        self.user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)

    def sync_from_os(self) -> Tuple[int, int]:
        x, y = self.get_cursor_pos()
        self.fx = float(x)
        self.fy = float(y)
        return x, y

    def _clamp(self, x: float, y: float) -> Tuple[float, float]:
        min_x = float(self.v_left)
        max_x = float(self.v_left + self.v_width - 1)
        min_y = float(self.v_top)
        max_y = float(self.v_top + self.v_height - 1)
        return (
            max(min_x, min(max_x, x)),
            max(min_y, min(max_y, y)),
        )

    def _to_normalized_abs(self, x_px: int, y_px: int) -> Tuple[int, int]:
        denom_x = max(1, self.v_width - 1)
        denom_y = max(1, self.v_height - 1)
        rel_x = max(0, min(denom_x, x_px - self.v_left))
        rel_y = max(0, min(denom_y, y_px - self.v_top))
        nx = int(round((rel_x * 65535.0) / denom_x))
        ny = int(round((rel_y * 65535.0) / denom_y))
        return nx, ny

    def _send_input(self, dx: int, dy: int, flags: int, mouse_data: int = 0) -> None:
        if self.user32 is None:
            return
        inp = INPUT(
            type=INPUT_MOUSE,
            u=_INPUTunion(
                mi=MOUSEINPUT(
                    dx=dx,
                    dy=dy,
                    mouseData=_DWORD(mouse_data & 0xFFFFFFFF),
                    dwFlags=flags,
                    time=0,
                    dwExtraInfo=GFLW_EXTRA_INFO,
                )
            ),
        )
        self.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def move_to(self, x: float, y: float) -> Tuple[int, int]:
        cx, cy = self._clamp(x, y)
        self.fx, self.fy = cx, cy
        ix, iy = int(round(cx)), int(round(cy))
        nx, ny = self._to_normalized_abs(ix, iy)
        self._send_input(
            nx,
            ny,
            MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        )
        return ix, iy

    def move_by(self, dx: float, dy: float) -> Tuple[int, int]:
        if dx == 0.0 and dy == 0.0:
            return int(round(self.fx)), int(round(self.fy))
        return self.move_to(self.fx + dx, self.fy + dy)

    def press_at(self, button: str, x: float, y: float) -> Tuple[int, int]:
        """Atomic cursor move + button down to guarantee click lands at rollback point."""
        cx, cy = self._clamp(x, y)
        self.fx, self.fy = cx, cy
        ix, iy = int(round(cx)), int(round(cy))
        if self.fail_button_down:
            self.last_button_ok = False
            return ix, iy
        self.last_button_ok = True
        nx, ny = self._to_normalized_abs(ix, iy)
        btn_flag = MOUSEEVENTF_LEFTDOWN if button == "left" else MOUSEEVENTF_RIGHTDOWN
        if button == "left":
            self.left_down = True
        else:
            self.right_down = True
        self._send_input(
            nx,
            ny,
            MOUSEEVENTF_MOVE
            | MOUSEEVENTF_ABSOLUTE
            | MOUSEEVENTF_VIRTUALDESK
            | btn_flag,
        )
        return ix, iy

    def mouse_down(self, button: str = "left") -> bool:
        if self.fail_button_down:
            self.last_button_ok = False
            return False
        self.last_button_ok = True
        if button == "left" and not self.left_down:
            self.left_down = True
            self._send_input(0, 0, MOUSEEVENTF_LEFTDOWN)
        elif button == "right" and not self.right_down:
            self.right_down = True
            self._send_input(0, 0, MOUSEEVENTF_RIGHTDOWN)
        return True

    def mouse_up(self, button: str = "left") -> bool:
        if self.fail_button_up:
            self.last_button_ok = False
            return False
        self.last_button_ok = True
        if button == "left" and self.left_down:
            self.left_down = False
            self._send_input(0, 0, MOUSEEVENTF_LEFTUP)
        elif button == "right" and self.right_down:
            self.right_down = False
            self._send_input(0, 0, MOUSEEVENTF_RIGHTUP)
        return True

    def has_physical_input(self) -> Tuple[bool, str]:
        if self.external_physical_button_down:
            return (True, "physical_button")
        if self.external_physical_scroll:
            return (True, "physical_scroll")
        if self.external_physical_key_down:
            return (True, "physical_key")
        return (False, "")

    def release_all(self) -> None:
        if self.left_down:
            self.mouse_up("left")
        if self.right_down:
            self.mouse_up("right")

    def scroll(self, ticks: int) -> None:
        if ticks == 0:
            return
        self._send_input(0, 0, MOUSEEVENTF_WHEEL, mouse_data=int(ticks) * WHEEL_DELTA)

    def scroll_units(self, units: int) -> None:
        """Send scroll in quarter-notch units (positive = scroll up). One notch = WHEEL_DELTA = 120."""
        if units:
            self._send_input(0, 0, MOUSEEVENTF_WHEEL, mouse_data=int(units) * (WHEEL_DELTA // 4))

    def send_nav_swipe(self, action: str) -> None:
        """Sends Alt+Left (BACK) or Alt+Right (FORWARD) keyboard shortcut."""
        if self.user32 is None or not hasattr(self.user32, "SendInput"):
            return
        vk_arrow = VK_LEFT if action == "SWIPE_LEFT" else VK_RIGHT
        for vk, flags in (
            (VK_MENU, 0),
            (vk_arrow, 0),
            (vk_arrow, KEYEVENTF_KEYUP),
            (VK_MENU, KEYEVENTF_KEYUP),
        ):
            inp = INPUT(
                type=INPUT_KEYBOARD,
                u=_INPUTunion(
                    ki=KEYBDINPUT(
                        wVk=vk,
                        wScan=0,
                        dwFlags=flags,
                        time=0,
                        dwExtraInfo=GFLW_EXTRA_INFO,
                    )
                ),
            )
            try:
                self.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Signal Processing Building Blocks (1€ Filter, Leash Deadband, Ballistics)
# ---------------------------------------------------------------------------
def _smoothing_factor(dt: float, cutoff_hz: float) -> float:
    if dt <= 0.0 or cutoff_hz <= 0.0:
        return 1.0
    tau = 1.0 / (2.0 * math.pi * cutoff_hz)
    return 1.0 / (1.0 + tau / dt)


class OneEuroFilter2D:
    """
    Isotropic 2-D 1€ Filter operating in palm-normalized velocity space.
    Uses a shared vector speed with a noise floor so resting hand tremor
    cannot inflate the cutoff frequency.
    """

    def __init__(
        self,
        fc_min: float = 0.8,
        beta: float = 6.0,
        d_cutoff: float = 1.0,
        speed_floor: float = 0.4,
    ) -> None:
        self.fc_min = float(fc_min)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self.speed_floor = float(speed_floor)

        self.x: Optional[float] = None
        self.y: Optional[float] = None
        self.dx_palm: float = 0.0
        self.dy_palm: float = 0.0
        self.last_t: Optional[float] = None
        self.last_speed_palm_s: float = 0.0

    def reset(self) -> None:
        self.x = None
        self.y = None
        self.dx_palm = 0.0
        self.dy_palm = 0.0
        self.last_t = None
        self.last_speed_palm_s = 0.0

    def reseed(self, x: float, y: float, t: Optional[float] = None) -> None:
        """Re-anchors position and zeroes velocity state so pinch release drift cannot leak."""
        self.x = float(x)
        self.y = float(y)
        self.dx_palm = 0.0
        self.dy_palm = 0.0
        self.last_speed_palm_s = 0.0
        if t is not None:
            self.last_t = float(t)

    def filter(
        self, x: float, y: float, t: float, palm_len: float = 1.0
    ) -> Tuple[float, float, float]:
        palm = max(1e-3, float(palm_len))
        if self.x is None or self.y is None or self.last_t is None:
            self.x = float(x)
            self.y = float(y)
            self.last_t = float(t)
            self.dx_palm = 0.0
            self.dy_palm = 0.0
            self.last_speed_palm_s = 0.0
            return self.x, self.y, 0.0

        dt = float(t - self.last_t)
        if dt <= 1e-6:
            dt = 1.0 / 60.0
        elif dt > 0.5:
            self.reseed(x, y, t)
            return float(x), float(y), 0.0
        self.last_t = float(t)

        vx_raw = (float(x) - self.x) / (palm * dt)
        vy_raw = (float(y) - self.y) / (palm * dt)

        a_d = _smoothing_factor(dt, self.d_cutoff)
        self.dx_palm = a_d * vx_raw + (1.0 - a_d) * self.dx_palm
        self.dy_palm = a_d * vy_raw + (1.0 - a_d) * self.dy_palm

        speed_palm_s = math.hypot(self.dx_palm, self.dy_palm)
        eff_speed = max(0.0, speed_palm_s - self.speed_floor)
        self.last_speed_palm_s = eff_speed

        cutoff = self.fc_min + self.beta * eff_speed
        a_x = _smoothing_factor(dt, cutoff)

        self.x = a_x * float(x) + (1.0 - a_x) * self.x
        self.y = a_x * float(y) + (1.0 - a_x) * self.y
        return self.x, self.y, speed_palm_s


class LeashDeadband:
    """
    Continuous 2-D radial leash deadband in palm units.
    At rest, suppresses tremor inside `leash_r * palm_len` completely.
    Above `fade_speed` (in palm/s), the leash radius fades smoothly to 0
    so active strokes suffer zero phase lag.
    """

    def __init__(self, leash_r: float = 0.04, fade_speed: float = 0.8) -> None:
        self.leash_r = float(leash_r)
        self.fade_speed = float(fade_speed)
        self.ax: Optional[float] = None
        self.ay: Optional[float] = None

    def reset(self, x: Optional[float] = None, y: Optional[float] = None) -> None:
        self.ax = None if x is None else float(x)
        self.ay = None if y is None else float(y)

    def step(
        self, x: float, y: float, palm_len: float, speed_palm_s: float
    ) -> Tuple[float, float, float, float]:
        """Returns (anchor_x, anchor_y, delta_x_px, delta_y_px)."""
        if self.ax is None or self.ay is None:
            self.ax = float(x)
            self.ay = float(y)
            return self.ax, self.ay, 0.0, 0.0

        fade = max(0.0, min(1.0, 1.0 - (speed_palm_s / max(1e-3, self.fade_speed))))
        r_px = self.leash_r * max(1.0, palm_len) * fade

        rx = float(x) - self.ax
        ry = float(y) - self.ay
        dist = math.hypot(rx, ry)

        if dist <= r_px or dist <= 1e-9:
            return self.ax, self.ay, 0.0, 0.0

        move = dist - r_px
        ux = rx / dist
        uy = ry / dist
        dx = ux * move
        dy = uy * move
        self.ax += dx
        self.ay += dy
        return self.ax, self.ay, dx, dy


class PointerTransfer:
    """
    Sigmoid pointer ballistics curve mapping hand speed (in palm/s)
    to screen pixels per palm-length of movement.
    """

    def __init__(
        self,
        g_min: float = 0.11,
        g_max: float = 0.60,
        v_inf: float = 1.25,
        lam: float = 3.2,
    ) -> None:
        self.g_min = float(g_min)
        self.g_max = float(g_max)
        self.v_inf = float(v_inf)
        self.lam = float(lam)

    def gain(self, speed_palm_s: float, screen_w: int, speed_mult: float = 1.0) -> float:
        z = max(-20.0, min(20.0, -self.lam * (speed_palm_s - self.v_inf)))
        sig = 1.0 / (1.0 + math.exp(z))
        norm_gain = self.g_min + (self.g_max - self.g_min) * sig
        return norm_gain * float(screen_w) * float(speed_mult)


# ---------------------------------------------------------------------------
# Hand Controller (Arbitration, Pinch Hysteresis, Anchor Freeze & Rollback)
# ---------------------------------------------------------------------------
@dataclass
class HandStepResult:
    mode: str  # "HAND" or "GAZE"
    dx: float
    dy: float
    speed_palm_s: float
    d_index: float
    d_middle: float
    pinch_state: str  # "OPEN", "APPROACH", "PINCH_LEFT", "DRAG_LEFT", "PINCH_RIGHT", "DRAG_RIGHT", "SCROLL", "SWIPE"
    scroll_ticks: int = 0
    swipe_action: str = ""
    left_down_edge: bool = False
    left_up_edge: bool = False
    right_down_edge: bool = False
    right_up_edge: bool = False
    rollback_pos: Optional[Tuple[float, float]] = None
    inhibit_gaze: bool = False


class HandController:
    """
    Full v5 Hand pipeline:
    - Isotropic palm centroid + palm scale extraction
    - 2-D 1€ filter + LeashDeadband + Sigmoid PointerTransfer
    - High-pass activity arbitration (HAND vs GAZE)
    - PoseTracker + PinchFSM: time-based, pose-gated, open-before-close click detection
    - ClickArmer: arming-delay gate for edges (C5, C8)
    - ScrollRate: finger-direction ramp-scroll replacing motion-based scroll
    - Optional open-palm horizontal swipe navigation
    """

    FC_MIN = 0.8
    BETA = 6.0
    D_CUTOFF = 1.0
    SPEED_FLOOR = 0.4
    LEASH_R = 0.04
    ACT_R = 0.05
    IDLE_R = 0.04
    IDLE_S = 0.6
    LOST_S = 0.10
    HELD_LOST_S = 0.30
    EXIT_K = 1.45
    # SCROLL state machine timing
    SCROLL_ENTER_S = 0.15
    SCROLL_EXIT_S  = 0.12

    def __init__(
        self,
        screen_w: int = 1920,
        screen_h: int = 1080,
        hand_speed: float = 1.0,
        pinch_ratio: float = 0.30,
        scroll_speed: float = 1.0,
        invert_scroll: bool = False,
        swipe_sensitivity: float = 1.0,
        invert_swipe: bool = False,
        enable_scroll: bool = True,
        enable_swipe: bool = False,
    ) -> None:
        self.screen_w = int(screen_w)
        self.screen_h = int(screen_h)
        self.hand_speed = float(hand_speed)
        self.pinch_enter = float(pinch_ratio)
        self.scroll_speed = float(scroll_speed)
        self.invert_scroll = bool(invert_scroll)
        self.swipe_sensitivity = max(0.2, float(swipe_sensitivity))
        self.invert_swipe = bool(invert_swipe)
        self.enable_scroll = bool(enable_scroll)
        self.enable_swipe = bool(enable_swipe)

        self.filter2d = OneEuroFilter2D(
            fc_min=self.FC_MIN,
            beta=self.BETA,
            d_cutoff=self.D_CUTOFF,
            speed_floor=self.SPEED_FLOOR,
        )
        self.leash = LeashDeadband(leash_r=self.LEASH_R, fade_speed=0.8)
        self.ballistics = PointerTransfer()

        self.mode: str = "GAZE"
        self._hand_present: bool = False
        self._last_seen_t: Optional[float] = None
        self._idle_since_t: Optional[float] = None
        self._idle_ref_palm: Optional[Tuple[float, float]] = None

        self._ma_hist: Deque[Tuple[float, float, float]] = deque()
        self._cursor_hist: Deque[Tuple[float, float, float]] = deque()
        self._last_gaze_jump_t: float = -1e9

        self.active_button: Optional[str] = None
        self.is_dragging: bool = False
        self._pinch_anchor_px: Optional[Tuple[float, float]] = None
        self._pinch_palm_len: float = 80.0
        self._smooth_palm_len: Optional[float] = None
        self._release_t: float = -1e9
        self._last_click_t: float = -1e9

        # Phase 1 gesture primitives
        self.pose_tracker = PoseTracker(hold_s=0.10)
        self.pinch = PinchFSM(enter=pinch_ratio, exit_k=self.EXIT_K)
        self.armer = ClickArmer()

        # Phase 2 scroll state
        self._scroll_state: str = "NEUTRAL"   # "SCROLL" or "NEUTRAL"
        self._scroll_pose_since: Optional[float] = None
        self._scroll_lost_since: Optional[float] = None
        self._scroll_dir_prev: str = "NEUTRAL"
        self.scroll_rate = ScrollRate(
            start=6.0, vmax=20.0, ramp_s=1.2,
            speed=scroll_speed, invert=invert_scroll
        )

        self._last_swipe_t: float = -1e9

    @property
    def pinch_exit(self) -> float:
        return self.pinch_enter * self.EXIT_K

    @property
    def approach_start(self) -> float:
        return max(self.pinch_enter + 0.08, self.pinch_enter * 1.70)

    def suppress(self, t: float) -> None:
        """Called on pause, override, vision stall, or rejected button op; clears any latched click/drag/scroll state (C8, D5)."""
        self.active_button = None
        self.is_dragging = False
        self._pinch_anchor_px = None
        self.pinch.button = None
        self.pinch.reset()
        self._scroll_state = "NEUTRAL"
        self._scroll_pose_since = None
        self._scroll_lost_since = None
        self._scroll_dir_prev = "NEUTRAL"
        self.armer.block(t, 0.25)

    def notify_gaze_jump(self, t: float, new_cursor_x: float, new_cursor_y: float) -> None:
        self._last_gaze_jump_t = float(t)
        self._cursor_hist.clear()
        self._cursor_hist.append((float(t), float(new_cursor_x), float(new_cursor_y)))

    def record_cursor_pos(self, t: float, cursor_x: float, cursor_y: float) -> None:
        self._cursor_hist.append((float(t), float(cursor_x), float(cursor_y)))
        cutoff_t = float(t) - 1.0
        while self._cursor_hist and self._cursor_hist[0][0] < cutoff_t:
            self._cursor_hist.popleft()

    def _lookup_rollback_pos(
        self, target_t: float, current_pos: Tuple[float, float]
    ) -> Tuple[float, float]:
        valid_t = max(target_t, self._last_gaze_jump_t + 1e-4)
        chosen = current_pos
        for t_hist, cx, cy in reversed(self._cursor_hist):
            if t_hist < self._last_gaze_jump_t:
                break
            chosen = (cx, cy)
            if t_hist <= valid_t:
                break

        max_rollback_px = 0.025 * float(self.screen_w)
        dx = chosen[0] - current_pos[0]
        dy = chosen[1] - current_pos[1]
        dist = math.hypot(dx, dy)
        if dist > max_rollback_px and dist > 1e-6:
            scale = max_rollback_px / dist
            chosen = (current_pos[0] + dx * scale, current_pos[1] + dy * scale)
        return chosen

    @staticmethod
    def _extract_metrics(
        landmarks: Sequence[object], frame_w: int, frame_h: int
    ) -> Tuple[float, float, float, float, float, bool, list]:
        """
        Returns (palm_x_px, palm_y_px, palm_len_px, d_index_palm, d_middle_palm,
                 is_open_palm_pose, pts_px)
        in isotropic camera pixels.
        All scroll-pose detection is now delegated to gestures.classify_pose / PoseTracker.
        is_open_palm_pose is still returned for swipe detection.
        pts_px is the full list of 21 (x,y) pixel tuples.
        """
        fw = float(max(1, frame_w))
        fh = float(max(1, frame_h))

        def pt(idx: int) -> Tuple[float, float]:
            lm = landmarks[idx]
            return float(lm.x) * fw, float(lm.y) * fh

        pts = [pt(i) for i in range(21)]

        palm_pts = [pts[i] for i in PALM_CENTROID_LM]
        cx = sum(p[0] for p in palm_pts) / len(palm_pts)
        cy = sum(p[1] for p in palm_pts) / len(palm_pts)

        w0 = pts[0]
        m9 = pts[MIDDLE_MCP]
        i5 = pts[INDEX_MCP]
        p17 = pts[PINKY_MCP]
        len_axial = math.hypot(m9[0] - w0[0], m9[1] - w0[1])
        len_span = math.hypot(p17[0] - i5[0], p17[1] - i5[1])
        palm_len = max(20.0, 0.65 * len_axial + 0.35 * len_span)

        thumb = pts[THUMB_TIP]
        idx_tip = pts[INDEX_TIP]
        mid_tip = pts[MIDDLE_TIP]

        d_index = math.hypot(idx_tip[0] - thumb[0], idx_tip[1] - thumb[1]) / palm_len
        d_middle = math.hypot(mid_tip[0] - thumb[0], mid_tip[1] - thumb[1]) / palm_len

        # Open palm check (for swipe; scroll-pose now handled by PoseTracker)
        p16 = pts[RING_TIP]
        p20 = pts[PINKY_TIP]
        idx_ext = math.hypot(idx_tip[0] - w0[0], idx_tip[1] - w0[1]) > 1.35 * palm_len
        mid_ext = math.hypot(mid_tip[0] - w0[0], mid_tip[1] - w0[1]) > 1.35 * palm_len
        ring_ext = math.hypot(p16[0] - w0[0], p16[1] - w0[1]) > 1.30 * palm_len
        pinky_ext = math.hypot(p20[0] - w0[0], p20[1] - w0[1]) > 1.20 * palm_len
        is_open_palm = idx_ext and mid_ext and ring_ext and pinky_ext

        return cx, cy, palm_len, d_index, d_middle, is_open_palm, pts

    def step(
        self,
        landmarks: Optional[Sequence[object]],
        t: float,
        frame_w: int = 640,
        frame_h: int = 480,
        current_cursor: Tuple[float, float] = (0.0, 0.0),
    ) -> HandStepResult:
        t = float(t)
        self.record_cursor_pos(t, current_cursor[0], current_cursor[1])

        if landmarks is None or len(landmarks) < 21:
            lost_limit = self.HELD_LOST_S if self.active_button is not None else self.LOST_S
            if self._last_seen_t is not None and (t - self._last_seen_t) <= lost_limit:
                p_state = (
                    f"DRAG_{self.active_button.upper()}"
                    if self.is_dragging and self.active_button
                    else (
                        f"PINCH_{self.active_button.upper()}"
                        if self.active_button
                        else "OPEN"
                    )
                )
                return HandStepResult(
                    mode=self.mode,
                    dx=0.0,
                    dy=0.0,
                    speed_palm_s=0.0,
                    d_index=1.0,
                    d_middle=1.0,
                    pinch_state=p_state,
                    inhibit_gaze=(self.mode == "HAND" or self.active_button is not None),
                )

            left_up = self.active_button == "left"
            right_up = self.active_button == "right"
            self.active_button = None
            self.is_dragging = False
            self.pinch.button = None
            self.pinch.reset()
            self._hand_present = False
            self._scroll_state = "NEUTRAL"
            self._scroll_pose_since = None
            self._scroll_lost_since = None
            self._scroll_dir_prev = "NEUTRAL"
            self.mode = "GAZE"
            self.filter2d.reset()
            self.leash.reset()
            self._ma_hist.clear()
            self._idle_since_t = None
            self._idle_ref_palm = None
            self._smooth_palm_len = None
            return HandStepResult(
                mode="GAZE",
                dx=0.0,
                dy=0.0,
                speed_palm_s=0.0,
                d_index=1.0,
                d_middle=1.0,
                pinch_state="OPEN",
                left_up_edge=left_up,
                right_up_edge=right_up,
                inhibit_gaze=False,
            )

        (
            raw_x,
            raw_y,
            palm_len,
            d_index,
            d_middle,
            is_open_palm,
            pts_px,
        ) = self._extract_metrics(landmarks, frame_w, frame_h)

        # Track whether the hand just appeared this frame (must be before pose check)
        just_appeared = not self._hand_present
        self._hand_present = True
        self._last_seen_t = t

        # Pose classification (time-based hysteresis, Phase 1)
        fs = finger_states(pts_px, palm_len)
        raw_pose = classify_pose(fs)
        pose = self.pose_tracker.update(raw_pose, t)
        # Block clicks whenever the hand just appeared or the pose class just changed
        if just_appeared or self.pose_tracker.changed_t == t:
            self.armer.block(t)
        # Also block when the hand is too close to the frame border or wrong size
        if not hand_ok(raw_x, raw_y, palm_len, frame_w, frame_h):
            self.armer.block(t)
        can_click = (
            pose == "NEUTRAL"
            and self.active_button is None  # gate only when idle; once held, PinchFSM handles release
            and self.armer.armed(t)
        ) or (self.active_button is not None)  # always allow release once engaged

        is_scroll_pose = pose == "SCROLL"

        if self._smooth_palm_len is None or just_appeared:
            self._smooth_palm_len = palm_len
        else:
            self._smooth_palm_len = 0.85 * self._smooth_palm_len + 0.15 * palm_len
        stable_palm = max(20.0, self._smooth_palm_len)

        fx, fy, speed_palm_s = self.filter2d.filter(raw_x, raw_y, t, palm_len=stable_palm)
        ax, ay, ldx_px, ldy_px = self.leash.step(fx, fy, stable_palm, speed_palm_s)

        self._ma_hist.append((t, ax, ay))
        while self._ma_hist and (t - self._ma_hist[0][0]) > 0.80:
            self._ma_hist.popleft()

        ma_x = sum(p[1] for p in self._ma_hist) / len(self._ma_hist)
        ma_y = sum(p[2] for p in self._ma_hist) / len(self._ma_hist)
        hp_disp = math.hypot(ax - ma_x, ay - ma_y) / stable_palm

        approaching = min(d_index, d_middle) < self.approach_start and can_click
        # Mode arbitration: HAND vs GAZE
        if just_appeared:
            self.mode = "HAND"
            self._idle_since_t = t
            self._idle_ref_palm = (ax, ay)
        elif self.mode == "GAZE":
            if hp_disp > self.ACT_R or self.active_button is not None or approaching:
                self.mode = "HAND"
                self._idle_since_t = t
                self._idle_ref_palm = (ax, ay)
        else:
            if self.active_button is not None or approaching:
                self._idle_since_t = t
                self._idle_ref_palm = (ax, ay)
            else:
                if self._idle_ref_palm is None:
                    self._idle_ref_palm = (ax, ay)
                    self._idle_since_t = t
                else:
                    drift_from_idle = (
                        math.hypot(
                            ax - self._idle_ref_palm[0],
                            ay - self._idle_ref_palm[1],
                        )
                        / stable_palm
                    )
                    if drift_from_idle > self.IDLE_R or hp_disp > self.ACT_R:
                        self._idle_ref_palm = (ax, ay)
                        self._idle_since_t = t
                    elif (
                        self._idle_since_t is not None
                        and (t - self._idle_since_t) >= self.IDLE_S
                    ):
                        self.mode = "GAZE"

        # -------------------------------------------------------------------
        # Fist = clutch: freeze cursor and re-seed filter (restore old behaviour)
        # Only clutch when no button is held (during drag, let hand move freely)
        # -------------------------------------------------------------------
        if self.active_button is None and pose == "FIST":
            self.filter2d.reseed(raw_x, raw_y, t)
            self.leash.reset(raw_x, raw_y)
            ldx_px = ldy_px = 0.0

        # -------------------------------------------------------------------
        # Pinch FSM (Phase 1: time-based, pose-gated, open-before-close)
        # -------------------------------------------------------------------
        left_down_edge = False
        left_up_edge = False
        right_down_edge = False
        right_up_edge = False
        rollback_pos: Optional[Tuple[float, float]] = None

        ev = self.pinch.update(t, d_index, d_middle, can_click)

        if ev in ("left_down", "right_down"):
            side = ev.split("_")[0]
            self.active_button = side
            self.is_dragging = False
            self._pinch_anchor_px = (fx, fy)
            self._pinch_palm_len = palm_len
            # Rollback: look for cursor position ~30 ms before the pinch onset
            onset_t = t - 0.030
            rollback_pos = self._lookup_rollback_pos(onset_t, current_cursor)
            if side == "left":
                left_down_edge = True
            else:
                right_down_edge = True
            self._last_click_t = t
            self.mode = "HAND"

        elif ev in ("left_up", "right_up"):
            if ev == "left_up":
                left_up_edge = True
            else:
                right_up_edge = True
            self.active_button = None
            self.is_dragging = False
            self._pinch_anchor_px = None
            self._release_t = t
            self._last_click_t = t
            self.filter2d.reseed(raw_x, raw_y, t)
            self.leash.reset(raw_x, raw_y)
            ldx_px, ldy_px = 0.0, 0.0

        else:
            if not self.is_dragging and self._pinch_anchor_px is not None:
                    travel_palm = (
                        math.hypot(
                            fx - self._pinch_anchor_px[0],
                            fy - self._pinch_anchor_px[1],
                        )
                        / max(20.0, self._pinch_palm_len)
                    )
                    if travel_palm >= 0.12:
                        self.is_dragging = True
                        self.leash.reset(fx, fy)
                        ldx_px, ldy_px = 0.0, 0.0

        # -------------------------------------------------------------------
        # Phase 2: Finger-direction scroll (replaces motion-based scroll)
        # State machine: SCROLL_ENTER_S to enter, SCROLL_EXIT_S to leave
        # -------------------------------------------------------------------
        scroll_ticks = 0
        swipe_action = ""
        if self.active_button is None and self.enable_scroll:
            if is_scroll_pose:
                if self._scroll_pose_since is None:
                    self._scroll_pose_since = t
                self._scroll_lost_since = None
                if (t - self._scroll_pose_since) >= self.SCROLL_ENTER_S:
                    self._scroll_state = "SCROLL"
            else:
                self._scroll_pose_since = None
                if self._scroll_state == "SCROLL":
                    if self._scroll_lost_since is None:
                        self._scroll_lost_since = t
                    if (t - self._scroll_lost_since) >= self.SCROLL_EXIT_S:
                        self._scroll_state = "NEUTRAL"
                        self._scroll_dir_prev = "NEUTRAL"
                        self.scroll_rate.units(t, "NEUTRAL")  # reset accumulator

            if self._scroll_state == "SCROLL":
                sdir = scroll_direction(pts_px, prev=self._scroll_dir_prev)
                self._scroll_dir_prev = sdir
                scroll_ticks = self.scroll_rate.units(t, sdir)
                ldx_px, ldy_px = 0.0, 0.0
        else:
            self._scroll_pose_since = None
            self._scroll_lost_since = None
            self._scroll_state = "NEUTRAL"
            self._scroll_dir_prev = "NEUTRAL"

        # Swipe (optional, off by default)
        if (
            self.active_button is None
            and self.enable_swipe
            and is_open_palm
            and self._scroll_state != "SCROLL"
            and (t - self._last_swipe_t) >= 0.55
        ):
            vx = self.filter2d.dx_palm
            vy = self.filter2d.dy_palm
            swipe_thresh = 3.2 / self.swipe_sensitivity
            if abs(vx) >= swipe_thresh and abs(vx) >= 2.5 * abs(vy):
                raw_dir = "SWIPE_RIGHT" if vx > 0 else "SWIPE_LEFT"
                if self.invert_swipe:
                    raw_dir = "SWIPE_LEFT" if raw_dir == "SWIPE_RIGHT" else "SWIPE_RIGHT"
                swipe_action = raw_dir
                self._last_swipe_t = t
                ldx_px, ldy_px = 0.0, 0.0

        # -------------------------------------------------------------------
        # Freeze / Approach / Post-Release Gain Modulation
        # -------------------------------------------------------------------
        min_d = min(d_index, d_middle)
        if self.active_button is not None:
            freeze_factor = 1.0 if self.is_dragging else 0.0
        else:
            dt_rel = t - self._release_t
            if dt_rel < 0.12:
                freeze_factor = 0.0
                self.leash.reset(fx, fy)
            elif dt_rel < 0.24:
                freeze_factor = (dt_rel - 0.12) / 0.12
            elif min_d < self.approach_start:
                span = max(1e-3, self.approach_start - self.pinch_enter)
                freeze_factor = max(0.0, min(1.0, (min_d - self.pinch_enter) / span))
            else:
                freeze_factor = 1.0

        if self.mode != "HAND" or freeze_factor <= 0.0:
            out_dx, out_dy = 0.0, 0.0
        else:
            gain = self.ballistics.gain(speed_palm_s, self.screen_w, self.hand_speed)
            out_dx = (ldx_px / palm_len) * gain * freeze_factor
            out_dy = (ldy_px / palm_len) * gain * freeze_factor

        if self.active_button == "left":
            pinch_state = "DRAG_LEFT" if self.is_dragging else "PINCH_LEFT"
        elif self.active_button == "right":
            pinch_state = "DRAG_RIGHT" if self.is_dragging else "PINCH_RIGHT"
        elif swipe_action:
            pinch_state = "SWIPE"
        elif self._scroll_state == "SCROLL":
            pinch_state = "SCROLL"
        elif min_d < self.approach_start:
            pinch_state = "APPROACH"
        else:
            pinch_state = "OPEN"

        inhibit_gaze = (
            self.mode == "HAND"
            or self.active_button is not None
            or min_d < self.approach_start
            or (t - self._last_click_t) < 0.25
        )

        return HandStepResult(
            mode=self.mode,
            dx=out_dx,
            dy=out_dy,
            speed_palm_s=self.filter2d.last_speed_palm_s,
            d_index=d_index,
            d_middle=d_middle,
            pinch_state=pinch_state,
            scroll_ticks=scroll_ticks,
            swipe_action=swipe_action,
            left_down_edge=left_down_edge,
            left_up_edge=left_up_edge,
            right_down_edge=right_down_edge,
            right_up_edge=right_up_edge,
            rollback_pos=rollback_pos,
            inhibit_gaze=inhibit_gaze,
        )


# ---------------------------------------------------------------------------
# Gaze Extraction, Calibration, Blink/Wink Gating, and Fixation Detector
# ---------------------------------------------------------------------------
class _PercentileCalibrator:
    """
    Bounded percentile auto-calibrator + 5/9-point affine regression mapper.
    Uses a fixed-capacity ring buffer (`maxlen=1800`) so memory never grows unbounded.
    """

    def __init__(
        self, screen_w: int = 1920, screen_h: int = 1080, maxlen: int = 1800
    ) -> None:
        self.screen_w = int(screen_w)
        self.screen_h = int(screen_h)
        self.rx_hist: Deque[float] = deque(maxlen=maxlen)
        self.ry_hist: Deque[float] = deque(maxlen=maxlen)
        self.affine_w: Optional[np.ndarray] = None
        self.last_residual_px: float = 0.0

    def add_raw_sample(self, rx: float, ry: float) -> None:
        if math.isfinite(rx) and math.isfinite(ry):
            self.rx_hist.append(float(rx))
            self.ry_hist.append(float(ry))

    def fit_calibration_points(
        self,
        raw_xy: Sequence[Tuple[float, float]],
        screen_xy: Sequence[Tuple[float, float]],
    ) -> float:
        if len(raw_xy) < 3 or len(raw_xy) != len(screen_xy):
            return 0.0
        X = np.array([[r[0], r[1], 1.0] for r in raw_xy], dtype=np.float64)
        Y = np.array([[s[0], s[1]] for s in screen_xy], dtype=np.float64)
        reg = np.diag([1e-4, 1e-4, 0.0])
        try:
            W = np.linalg.solve(X.T @ X + reg, X.T @ Y)
            self.affine_w = W
            pred = X @ W
            err = np.linalg.norm(pred - Y, axis=1)
            self.last_residual_px = float(np.mean(err))
        except np.linalg.LinAlgError:
            self.affine_w = None
            self.last_residual_px = 0.0
        return self.last_residual_px

    def map_to_screen(self, rx: float, ry: float) -> Tuple[float, float]:
        self.add_raw_sample(rx, ry)
        if self.affine_w is not None:
            vec = np.array([rx, ry, 1.0], dtype=np.float64)
            sx, sy = vec @ self.affine_w
            return (
                float(max(0.0, min(self.screen_w - 1, sx))),
                float(max(0.0, min(self.screen_h - 1, sy))),
            )

        if len(self.rx_hist) >= 30:
            x_lo, x_hi = np.percentile(self.rx_hist, [5, 95])
            y_lo, y_hi = np.percentile(self.ry_hist, [5, 95])
        else:
            x_lo, x_hi = 0.35, 0.65
            y_lo, y_hi = 0.35, 0.65

        span_x = max(0.08, float(x_hi - x_lo))
        span_y = max(0.08, float(y_hi - y_lo))
        nx = (rx - float(x_lo)) / span_x
        ny = (ry - float(y_lo)) / span_y
        sx = max(0.0, min(float(self.screen_w - 1), nx * self.screen_w))
        sy = max(0.0, min(float(self.screen_h - 1), ny * self.screen_h))
        return sx, sy


# ---------------------------------------------------------------------------
# Gaze Sample dataclass
# ---------------------------------------------------------------------------
@dataclass
class GazeSample:
    t: float
    gaze_x: float
    gaze_y: float
    raw_rx: float
    raw_ry: float
    left_ear: float
    right_ear: float
    is_blink: bool
    wink_button: Optional[str] = None


# ---------------------------------------------------------------------------
# Gaze helpers: roll-invariant iris offset, 6-point EAR in pixels
# ---------------------------------------------------------------------------
def _iris_offset(
    iris_px: Tuple[float, float],
    corner_a_px: Tuple[float, float],
    corner_b_px: Tuple[float, float],
) -> Tuple[float, float]:
    """
    Returns (along, perp) iris offset normalised by eye WIDTH (not lid height).
    along: position along the corner-to-corner axis (horizontal gaze)
    perp:  position perpendicular to that axis (vertical gaze, positive = iris lower)
    Both range roughly -0.5 to +0.5 for a typical eye.

    Eye WIDTH is ~40-50 px at 640x480, vs lid HEIGHT ~8-12 px, so noise
    sensitivity is 4-6x lower on the vertical channel than the old lid-ratio method.
    """
    (ax, ay), (bx, by) = (
        (corner_a_px, corner_b_px)
        if corner_a_px[0] <= corner_b_px[0]
        else (corner_b_px, corner_a_px)
    )  # always image-left -> image-right
    ex, ey = bx - ax, by - ay
    w = math.hypot(ex, ey)
    if w < 1e-6:
        return 0.0, 0.0
    ux, uy = ex / w, ey / w
    dx = iris_px[0] - (ax + bx) / 2
    dy = iris_px[1] - (ay + by) / 2
    along = (dx * ux + dy * uy) / w
    perp  = (-dx * uy + dy * ux) / w   # perp > 0 means iris lower in eye frame
    return along, perp


def _ear6_px(
    face_landmarks: Sequence[object],
    indices: Tuple[int, ...],
    fw: float,
    fh: float,
) -> float:
    """
    6-point EAR computed in PIXELS to avoid the normalised-coord w/h skew.
    indices: (outer, upper1, upper2, inner, lower1, lower2)
    """
    def px(i: int) -> Tuple[float, float]:
        lm = face_landmarks[i]
        return float(lm.x) * fw, float(lm.y) * fh

    p = [px(i) for i in indices]
    def _d2(a: Tuple[float, float], b: Tuple[float, float]) -> float:
        return math.hypot(a[0] - b[0], a[1] - b[1])
    denom = max(1e-6, _d2(p[0], p[3]))
    return (_d2(p[1], p[5]) + _d2(p[2], p[4])) / (2.0 * denom)


class GazeExtractor:
    """
    Extracts iris offsets and 6-point pixel EAR from MediaPipe FaceMesh landmarks,
    suppresses blinks (both eyes closed), and provides right-wink click triggers.

    Design changes vs old version (Phase 3, C6, G3, G4):
    - 6-pt EAR computed in PIXELS (not normalised coords) to remove w/h skew.
    - iris_offset() normalises by eye WIDTH, not lid height (4-6x less noisy for ry).
    - Blink gate is threshold-relative; defaults remain fixed (baseline learning needs
      user data; Phase 3.5 upgrade can fit per-user baselines during calibration).
    - Wink: right-eye-only (left-eye is suppressed). This avoids accidental clicks
      from natural bilateral blinking asymmetry.
    - Wink is blocked while any hand button is active.
    """

    WINK_HOLD_S = 0.25        # must hold the wink for 250 ms
    WINK_COOLDOWN_S = 0.60
    WINK_OPEN_RATIO = 0.85    # open eye must be > 85% of closed
    BLINK_K = 0.55            # blink threshold = BLINK_K * open baseline (default: fixed 0.19/0.20)
    WINK_K  = 0.50            # wink threshold

    def __init__(
        self,
        screen_w: int = 1920,
        screen_h: int = 1080,
        enable_winks: bool = False,
    ) -> None:
        self.calibrator = _PercentileCalibrator(screen_w=screen_w, screen_h=screen_h)
        # Product safety invariant (D7): wink/blink-based clicking is strictly prohibited.
        # Parameter is accepted only for signature compatibility and hard-locked to False.
        _ = enable_winks
        self.enable_winks: bool = False
        # Fixed open-eye EAR baselines (fit from calibration if available; see fit_ear_baseline)
        self._left_ear_open: float = 0.30
        self._right_ear_open: float = 0.30
        self._right_wink_since: Optional[float] = None
        self._last_wink_fire_t: float = -1e9

    def fit_ear_baseline(self, left_ears: Sequence[float], right_ears: Sequence[float]) -> None:
        """Store median open-eye EAR from calibration data (called after a successful calibration)."""
        if len(left_ears) >= 5:
            self._left_ear_open = float(np.median(left_ears))
        if len(right_ears) >= 5:
            self._right_ear_open = float(np.median(right_ears))

    def extract(
        self,
        face_landmarks: Optional[Sequence[object]],
        t: float,
        frame_w: int = 640,
        frame_h: int = 480,
        hand_active: bool = False,
    ) -> Optional[GazeSample]:
        if face_landmarks is None or len(face_landmarks) < 478:
            self._right_wink_since = None
            return None

        fw = float(max(1, frame_w))
        fh = float(max(1, frame_h))

        def px(i: int) -> Tuple[float, float]:
            lm = face_landmarks[i]
            return float(lm.x) * fw, float(lm.y) * fh

        # 6-point EAR in pixels
        left_ear  = _ear6_px(face_landmarks, EAR6_L, fw, fh)
        right_ear = _ear6_px(face_landmarks, EAR6_R, fw, fh)

        # Blink: both eyes clearly closed relative to their open baseline
        left_blink_thresh  = self.BLINK_K * max(0.15, self._left_ear_open)
        right_blink_thresh = self.BLINK_K * max(0.15, self._right_ear_open)
        both_closed = left_ear < left_blink_thresh and right_ear < right_blink_thresh
        any_closed  = left_ear < left_blink_thresh or  right_ear < right_blink_thresh

        # Roll-invariant iris offset (normalised by eye width)
        l_iris = px(LEFT_IRIS[0])
        r_iris = px(RIGHT_IRIS[0])
        l_out, l_in = px(L_EYE_OUTER), px(L_EYE_INNER)
        r_in,  r_out = px(R_EYE_INNER), px(R_EYE_OUTER)

        l_along, l_perp = _iris_offset(l_iris, l_out, l_in)
        r_along, r_perp = _iris_offset(r_iris, r_in,  r_out)
        raw_rx = 0.5 * (l_along + r_along)
        raw_ry = 0.5 * (l_perp  + r_perp)

        # Product safety invariant (D7): wink/blink clicking is prohibited.
        # Unilateral or bilateral eyelid closure only gates noisy iris samples (any_closed -> is_blink=True)
        # and never emits a click button.
        _ = (both_closed, hand_active)
        self._right_wink_since = None
        wink_btn: Optional[str] = None

        if any_closed:
            return GazeSample(
                t=t,
                gaze_x=float("nan"),
                gaze_y=float("nan"),
                raw_rx=raw_rx,
                raw_ry=raw_ry,
                left_ear=left_ear,
                right_ear=right_ear,
                is_blink=True,
                wink_button=wink_btn,
            )

        gx, gy = self.calibrator.map_to_screen(raw_rx, raw_ry)
        return GazeSample(
            t=t,
            gaze_x=gx,
            gaze_y=gy,
            raw_rx=raw_rx,
            raw_ry=raw_ry,
            left_ear=left_ear,
            right_ear=right_ear,
            is_blink=False,
            wink_button=wink_btn,
        )


class GazeFixationDetector:
    """
    v5 Gaze Fixation Detector:
    - Gates blinks + 120 ms post-blink hold-off
    - Single-frame spike rejection (prevents 1 glitch sample from resetting dwell)
    - 85th-percentile scatter around the coordinate-wise median (< fixation_radius_px)
    - Dual-space reference distance:
        * Gaze-space reference (>= jump_min_dist) after a gaze jump
        * Cursor-space reference (>= 2.0 * jump_min_dist, bias-compensated) after hand/mouse movement
    - Amplitude-dependent dwell time (dwell_s for large saccades up to near_k * dwell_s for near jumps)
    - Online click-driven bias calibration (eta = 0.25, gated and clamped)
    """

    def __init__(
        self,
        screen_w: int = 1920,
        screen_h: int = 1080,
        dwell_ms: float = 250.0,
        fixation_radius: float = 120.0,
        jump_min_dist: float = 140.0,
        near_k: float = 1.8,
        enable_bias_learning: bool = True,
        bias_lr: float = 0.25,
    ) -> None:
        self.screen_w = int(screen_w)
        self.screen_h = int(screen_h)
        self.dwell_s = max(0.08, float(dwell_ms) / 1000.0)
        self.fixation_radius = float(fixation_radius)
        self.jump_min_dist = float(jump_min_dist)
        self.near_k = float(near_k)
        self.enable_bias_learning = bool(enable_bias_learning)
        self.bias_lr = float(bias_lr)

        self.bias_x: float = 0.0
        self.bias_y: float = 0.0
        self.max_bias_px: float = 280.0

        # Product safety invariant (D7): gaze-dwell-triggered pointer jumps or actions are prohibited.
        # Gaze is used exclusively for smooth continuous pointer movement.
        self.dwell_jumps_prohibited: bool = True
        self._smooth_filter = OneEuroFilter2D(
            fc_min=1.0, beta=2.4, d_cutoff=1.0, speed_floor=0.20
        )
        self.smooth_deadband_px: float = 16.0
        self.smooth_max_step_px: float = 65.0
        self.smooth_blend_alpha: float = 0.30

        self._samples: Deque[Tuple[float, float, float]] = deque()
        self._pending_spike: Optional[Tuple[float, float, float]] = None
        self._blink_holdoff_until: float = -1e9

        self._ref_mode: str = "GAZE"
        self._ref_gaze_xy: Optional[Tuple[float, float]] = None
        self._ref_cursor_xy: Optional[Tuple[float, float]] = None
        self._last_valid_median: Optional[Tuple[float, float, float]] = None
        # Safer bias learning (G8): store fixation metadata
        self._last_stable_fixation: Optional[Tuple[float, float, float, float]] = None  # (t_end, x, y, p85_scatter)
        self._last_stable_dur: float = 0.0
        self._last_click_learn_t: float = -1e9  # time of last bias update (for decay)

    def reset(self) -> None:
        self._samples.clear()
        self._pending_spike = None
        self._smooth_filter.reset()

    def notify_blink(self, t: float) -> None:
        self._blink_holdoff_until = max(self._blink_holdoff_until, float(t) + 0.120)
        self._pending_spike = None

    def notify_external_cursor_move(self, cursor_x: float, cursor_y: float) -> None:
        self._ref_mode = "CURSOR"
        self._ref_cursor_xy = (float(cursor_x), float(cursor_y))

    def notify_jump_committed(
        self, raw_median_x: float, raw_median_y: float
    ) -> Tuple[float, float]:
        self._ref_mode = "GAZE"
        self._ref_gaze_xy = (float(raw_median_x), float(raw_median_y))
        target_x = max(
            0.0, min(float(self.screen_w - 1), raw_median_x + self.bias_x)
        )
        target_y = max(
            0.0, min(float(self.screen_h - 1), raw_median_y + self.bias_y)
        )
        self._ref_cursor_xy = (target_x, target_y)
        self._samples.clear()
        self._pending_spike = None
        return target_x, target_y

    def record_click(self, t: float, click_x: float, click_y: float) -> None:
        """
        Safer bias learning (G8):
        - Fixation must have been stable (p85 scatter < fixation_radius) for >= 0.4 s
        - Stability must have ended within 0.3 s before the click
        - Click must be within 250 px of the gaze estimate
        - Per-click step capped to 25 px, total bias capped to 280 px
        """
        if not self.enable_bias_learning or self._last_stable_fixation is None:
            return
        fix_t, fix_x, fix_y, fix_scatter = self._last_stable_fixation
        fix_dur = self._last_stable_dur
        t = float(t)
        # Gate: fixation was stable for >= 0.4 s and ended within 0.3 s of now
        if fix_dur < 0.4 or not (0.0 <= t - fix_t <= 0.3):
            return
        if fix_scatter >= self.fixation_radius:
            return
        gaze_x = fix_x + self.bias_x
        gaze_y = fix_y + self.bias_y
        err_x = float(click_x) - gaze_x
        err_y = float(click_y) - gaze_y
        err_mag = math.hypot(err_x, err_y)
        if err_mag > 250.0:
            return
        # Capped per-click step
        step_cap = 25.0
        if err_mag > step_cap:
            err_x = err_x * step_cap / err_mag
            err_y = err_y * step_cap / err_mag
        bx = self.bias_x + err_x
        by = self.bias_y + err_y
        # Total bias magnitude cap
        total_mag = math.hypot(bx, by)
        if total_mag > self.max_bias_px:
            bx = bx * self.max_bias_px / total_mag
            by = by * self.max_bias_px / total_mag
        self.bias_x = bx
        self.bias_y = by
        self._last_click_learn_t = t

    def _decay_bias(self, t: float) -> None:
        """Slow decay toward zero if no clicks learned for > 60 s."""
        idle_s = t - self._last_click_learn_t
        if idle_s > 60.0:
            tau = 60.0
            k = math.exp(-max(0.0, idle_s - 60.0) / tau)
            self.bias_x *= k
            self.bias_y *= k

    def update(
        self,
        t: float,
        gaze_x: float,
        gaze_y: float,
        is_blink: bool = False,
        inhibit_jump: bool = False,
    ) -> Optional[Tuple[float, float]]:
        t = float(t)
        # Decay bias toward zero if no recent click-learns
        self._decay_bias(t)
        if is_blink or not (math.isfinite(gaze_x) and math.isfinite(gaze_y)):
            self.notify_blink(t)
            return None

        if t < self._blink_holdoff_until:
            return None

        gx, gy = float(gaze_x), float(gaze_y)

        if len(self._samples) >= 3:
            recent_xs = [s[1] for s in list(self._samples)[-5:]]
            recent_ys = [s[2] for s in list(self._samples)[-5:]]
            med_x = float(np.median(recent_xs))
            med_y = float(np.median(recent_ys))
            dist_to_recent = math.hypot(gx - med_x, gy - med_y)

            if dist_to_recent > 2.2 * self.fixation_radius:
                if self._pending_spike is None:
                    self._pending_spike = (t, gx, gy)
                    return None
                else:
                    ps_t, ps_x, ps_y = self._pending_spike
                    if math.hypot(gx - ps_x, gy - ps_y) <= 1.5 * self.fixation_radius:
                        self._samples.clear()
                        self._samples.append((ps_t, ps_x, ps_y))
                    self._pending_spike = None
            else:
                self._pending_spike = None

        self._samples.append((t, gx, gy))

        max_win_s = max(0.65, self.dwell_s * self.near_k * 1.35)
        while self._samples and (t - self._samples[0][0]) > max_win_s:
            self._samples.popleft()

        if len(self._samples) < 3:
            return None

        span_s = self._samples[-1][0] - self._samples[0][0]
        if span_s < self.dwell_s - 1e-4:
            return None

        tail_cutoff = t - self.dwell_s - 0.02
        tail = [s for s in self._samples if s[0] >= tail_cutoff]
        if len(tail) < 3:
            tail = list(self._samples)[-3:]

        cand_mx = float(np.median([s[1] for s in tail]))
        cand_my = float(np.median([s[2] for s in tail]))

        if self._ref_mode == "GAZE" and self._ref_gaze_xy is not None:
            ref_dist = math.hypot(
                cand_mx - self._ref_gaze_xy[0], cand_my - self._ref_gaze_xy[1]
            )
            min_req_dist = self.jump_min_dist
        elif self._ref_cursor_xy is not None:
            pred_cx = cand_mx + self.bias_x
            pred_cy = cand_my + self.bias_y
            ref_dist = math.hypot(
                pred_cx - self._ref_cursor_xy[0], pred_cy - self._ref_cursor_xy[1]
            )
            min_req_dist = 2.0 * self.jump_min_dist
        else:
            ref_dist = float("inf")
            min_req_dist = self.jump_min_dist

        if ref_dist < min_req_dist:
            dists_tail = [math.hypot(s[1] - cand_mx, s[2] - cand_my) for s in tail]
            p85_near = float(np.percentile(dists_tail, 85))
            if p85_near < self.fixation_radius:
                self._last_valid_median = (t, cand_mx, cand_my)
                # Store stable fixation metadata for safer bias learning (G8)
                stable_span = tail[-1][0] - tail[0][0] if len(tail) > 1 else 0.0
                self._last_stable_fixation = (t, cand_mx, cand_my, p85_near)
                self._last_stable_dur = stable_span
            return None

        if math.isfinite(ref_dist):
            ratio = (ref_dist - min_req_dist) / max(1.0, 1.5 * min_req_dist)
            alpha = max(0.0, min(1.0, ratio))
            req_dwell_s = self.dwell_s * (self.near_k - (self.near_k - 1.0) * alpha)
        else:
            req_dwell_s = self.dwell_s

        if span_s < req_dwell_s - 1e-4:
            return None

        win_samples = [s for s in self._samples if s[0] >= (t - req_dwell_s - 0.02)]
        if len(win_samples) < 3:
            return None

        mx = float(np.median([s[1] for s in win_samples]))
        my = float(np.median([s[2] for s in win_samples]))
        dists = [math.hypot(s[1] - mx, s[2] - my) for s in win_samples]
        p85 = float(np.percentile(dists, 85))

        if p85 >= self.fixation_radius:
            return None

        self._last_valid_median = (t, mx, my)
        # Store fixation metadata for safer bias learning (G8)
        stable_span = win_samples[-1][0] - win_samples[0][0] if len(win_samples) > 1 else 0.0
        self._last_stable_fixation = (t, mx, my, p85)
        self._last_stable_dur = stable_span

        if inhibit_jump or self.dwell_jumps_prohibited:
            return None

        return None

    def smooth_step(
        self,
        t: float,
        gaze_x: float,
        gaze_y: float,
        current_cursor: Tuple[float, float],
        *,
        is_blink: bool = False,
        inhibit: bool = False,
    ) -> Optional[Tuple[float, float]]:
        """
        Compute a smooth, bounded gaze pointer target without discrete dwell jumps (D7).
        Returns None during blinks, post-blink hold-off, or when inhibited by hand activity.
        """
        t = float(t)
        self._decay_bias(t)
        if is_blink or not (math.isfinite(gaze_x) and math.isfinite(gaze_y)):
            self.notify_blink(t)
            return None
        if t < self._blink_holdoff_until or inhibit:
            return None

        target_x = max(0.0, min(float(self.screen_w - 1), float(gaze_x) + self.bias_x))
        target_y = max(0.0, min(float(self.screen_h - 1), float(gaze_y) + self.bias_y))

        fx, fy, _ = self._smooth_filter.filter(target_x, target_y, t, palm_len=120.0)
        cur_x, cur_y = float(current_cursor[0]), float(current_cursor[1])
        dx = fx - cur_x
        dy = fy - cur_y
        dist = math.hypot(dx, dy)
        if dist <= self.smooth_deadband_px:
            return None

        eff_dist = (dist - self.smooth_deadband_px) * self.smooth_blend_alpha
        step = min(self.smooth_max_step_px, eff_dist)
        if step < 0.5:
            return None

        nx = max(0.0, min(float(self.screen_w - 1), cur_x + (dx / dist) * step))
        ny = max(0.0, min(float(self.screen_h - 1), cur_y + (dy / dist) * step))
        self._ref_cursor_xy = (nx, ny)
        return (nx, ny)