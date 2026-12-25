# File: ai/src/main_hybrid.py
from __future__ import annotations

import argparse
import atexit
import csv
import json
import math
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional, Tuple


def is_process_alive(pid: int) -> bool:
    """Cross-platform check whether a supervisor process PID is still alive (D2)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            WAIT_OBJECT_0 = 0
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                rc = k32.WaitForSingleObject(h, 0)
                return rc != WAIT_OBJECT_0
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False

    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False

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
from tracker import FrameStatus, HybridTracker, TrackerFrame  # noqa: E402
from voice.coordinator import VoiceCoordinator  # noqa: E402
from voice.schemas import SpeechStartAnchor, now_monotonic_ms  # noqa: E402
from voice.transport import read_bounded_line  # noqa: E402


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

    last_button_ok: bool = True

    def press_at(self, _button: str, x_px: float, y_px: float) -> Tuple[int, int]:
        self.last_button_ok = True
        return self.move_to(x_px, y_px)

    def mouse_down(self, _button: str) -> bool:
        self.last_button_ok = True
        return True

    def mouse_up(self, _button: str) -> bool:
        self.last_button_ok = True
        return True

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
        self.last_button_ok: bool = True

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

    @property
    def is_paused(self) -> bool:
        return self._client.paused

    @property
    def pause_epoch(self) -> int:
        return self._client.pause_epoch

    @property
    def session_id(self) -> str:
        return self._client.session_id

    @property
    def session_state(self) -> str:
        return self._client.session_state

    def press_at(self, button: str, x_px: float, y_px: float) -> Tuple[int, int]:
        """Move to (x_px, y_px) and press button down; records truthful outcome in last_button_ok (D5)."""
        # Continuous moves can coalesce. A click must wait for its own
        # position acknowledgement or it could land on the previous target.
        self.last_button_ok = False
        if not (math.isfinite(x_px) and math.isfinite(y_px)):
            return (self._cur_x_px, self._cur_y_px)
        resolved = self._resolve_display_and_normalized(x_px, y_px)
        if resolved is None:
            return (self._cur_x_px, self._cur_y_px)
        display, nx, ny, ix, iy = resolved
        if not self._client.move(nx, ny, display_id=display, wait=True):
            return (self._cur_x_px, self._cur_y_px)
        self._cur_x_px, self._cur_y_px = pos = (ix, iy)
        self._last_automated_move_t = time.monotonic()
        ok = self._client.set_button(self._map_button(button), True, wait=True)
        self.last_button_ok = bool(ok)
        return pos

    def mouse_down(self, button: str) -> bool:
        ok = self._client.set_button(self._map_button(button), True, wait=True)
        self.last_button_ok = bool(ok)
        return bool(ok)

    def mouse_up(self, button: str) -> bool:
        ok = self._client.set_button(self._map_button(button), False, wait=True)
        self.last_button_ok = bool(ok)
        return bool(ok)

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

    def has_physical_input(self) -> Tuple[bool, str]:
        """
        Return (True, reason) if the latest native cursor telemetry reports external
        physical mouse click, physical scroll, or physical key press (D3).
        """
        info = self._client.last_cursor
        if info is not None and info.ok:
            if info.physical_button_down:
                return (True, "physical_button")
            if info.physical_scroll:
                return (True, "physical_scroll")
            if info.physical_key_down:
                return (True, "physical_key")
        return (False, "")

    def get_cursor_pos(self) -> Tuple[int, int]:
        """
        Return current OS cursor position in pixels using bounded-rate IPC telemetry.
        In production camera-thread mode (wait_for_move_ack=False and cursor_poll_interval_s > 0),
        uses non-blocking O(1) cached telemetry with coalesced background cursor.query refresh (D6).
        """
        if not self._client.connected or not self.has_valid_geometry:
            return (self._cur_x_px, self._cur_y_px)

        caps = self._client.capabilities
        if not caps.get("cursor_position_readback", True):
            return (self._cur_x_px, self._cur_y_px)

        now = time.monotonic()
        sync_wait = self._wait_for_move_ack or (self._cursor_poll_interval_s <= 0.0)
        info = self._client.query_cursor(
            max_age_s=self._cursor_poll_interval_s,
            wait=sync_wait,
            timeout=0.1,
        )
        self._last_cursor_poll_t = now

        # Avoid treating minor OS cursor rounding during the automated-move settle window as drift
        if (now - self._last_automated_move_t) < self.AUTOMATED_MOVE_GRACE_S:
            return (self._cur_x_px, self._cur_y_px)

        if info is not None:
            px_pos = self._cursor_info_to_pixels(info)
            if px_pos is not None:
                return px_pos
        return (self._cur_x_px, self._cur_y_px)

    def sync_from_os(self) -> Tuple[int, int]:
        """Synchronize internal cursor coordinates from OS cursor telemetry."""
        if self._client.connected and self.has_valid_geometry:
            sync_wait = (
                self._wait_for_move_ack
                or (self._cursor_poll_interval_s <= 0.0)
                or (self._client.last_cursor is None)
            )
            info = self._client.query_cursor(max_age_s=0.0, wait=sync_wait, timeout=0.2)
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

    def notify_vision_frame_processed(self) -> None:
        self._client.notify_vision_frame_processed()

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
    VISION_LIVENESS_TIMEOUT_S = 0.50
    STALE_FRAME_MAX_AGE_S = 0.25
    VISION_RECOVERY_FRAMES = 3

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
        vision_timeout_s: float = VISION_LIVENESS_TIMEOUT_S,
        stale_frame_max_age_s: float = STALE_FRAME_MAX_AGE_S,
        recovery_required_frames: int = VISION_RECOVERY_FRAMES,
        supervisor_pid: Optional[int] = None,
        trace_path: Optional[str] = None,
        enable_voice: bool = False,
        voice_start_muted: bool = False,
        voice_supervised_external: bool = False,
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
        # Product safety invariant (D7): wink/blink clicking is strictly prohibited.
        _ = enable_winks
        self.gaze_extractor = GazeExtractor(
            screen_w=sw, screen_h=sh, enable_winks=False,
        )
        self.gaze_detector = GazeFixationDetector(
            screen_w=sw,
            screen_h=sh,
            dwell_ms=dwell_ms,
            fixation_radius=fixation_radius,
            jump_min_dist=jump_min_dist,
            enable_bias_learning=enable_gaze_bias,
        )

        self.enable_winks = False
        self._expected_cursor: Tuple[int, int] = self.mouse.sync_from_os()
        self.gaze_detector.notify_external_cursor_move(
            self._expected_cursor[0], self._expected_cursor[1]
        )

        self.vision_timeout_s: float = max(0.10, float(vision_timeout_s))
        self.stale_frame_max_age_s: float = max(0.05, float(stale_frame_max_age_s))
        self.recovery_required_frames: int = max(1, int(recovery_required_frames))

        self._mouse_override_until: float = -1e9
        self._in_override_paused: bool = False
        self._external_ui_paused: bool = False
        self._native_paused_latch: bool = False
        self._last_known_pause_epoch: int = getattr(self.mouse, "pause_epoch", 0)
        self._last_known_session_id: str = getattr(self.mouse, "session_id", "")
        self._was_active_last_frame: bool = False

        client_obj = getattr(self.mouse, "client", None)
        if client_obj is not None and hasattr(client_obj, "register_state_listener"):
            client_obj.register_state_listener(self._on_native_state_changed)
        self._vision_disarmed: bool = False
        self._vision_stall_reason: str = ""
        self._recovery_valid_frames: int = 0
        self._consecutive_camera_failures: int = 0
        self._last_valid_frame_t: Optional[float] = None

        # Supervisor-loss fail-closed tracking (D2)
        env_sup_pid = os.environ.get("GLIDE_SUPERVISOR_PID", "").strip()
        if supervisor_pid is not None:
            self.supervisor_pid: Optional[int] = int(supervisor_pid)
        elif env_sup_pid.isdigit():
            self.supervisor_pid = int(env_sup_pid)
        else:
            self.supervisor_pid = None
        self._initial_ppid: int = os.getppid() if hasattr(os, "getppid") else -1
        self._supervisor_lost: bool = False
        self._supervisor_loss_reason: str = ""
        self._normal_shutdown: bool = False
        self._pending_wink_release: Optional[Tuple[float, str]] = None
        self._last_t: Optional[float] = None
        self._last_nav_banner: Tuple[float, str] = (-1e9, "")

        # V1-G1 voice is an observation-only sidecar. It never receives InputClient.
        self._voice_control_lock = threading.Lock()
        self.voice_coordinator: Optional[VoiceCoordinator] = None
        if enable_voice:
            self.voice_coordinator = VoiceCoordinator(
                anchor_provider=self,
                manage_worker_process=not voice_supervised_external,
                start_muted=voice_start_muted,
                control_request_callback=self._request_supervisor_voice_control if voice_supervised_external else None,
            )
            self.voice_coordinator.start()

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


    def _request_supervisor_voice_control(self, envelope) -> bool:
        """Ask the Rust parent to control its separately-owned voice child."""
        payload = {"schema_version": 1, **envelope.to_dict()}
        line = "GLIDE_VOICE_CTRL_REQUEST " + json.dumps(payload, separators=(",", ":")) + "\n"
        try:
            with self._voice_control_lock:
                sys.stdout.write(line)
                sys.stdout.flush()
            return True
        except (OSError, ValueError):
            return False

    def set_voice_mute(self, muted: bool) -> bool:
        if self.voice_coordinator is None:
            return False
        return self.voice_coordinator.set_software_mute(bool(muted))

    def notify_tts_playback(self, speaking: bool, tail_guard_ms: int = 250) -> bool:
        if self.voice_coordinator is None:
            return False
        return self.voice_coordinator.notify_tts_playback(bool(speaking), tail_guard_ms)

    def voice_status(self) -> dict:
        if self.voice_coordinator is None:
            return {"enabled": False, "worker_alive": False, "worker_ready": False,
                    "listening_state": "STOPPED", "software_muted": True,
                    "hardware_mute": "UNKNOWN", "observation_only_g1": True}
        return self.voice_coordinator.status().to_dict()


    def _on_native_state_changed(self, session_state: str, paused: bool) -> None:
        """Callback invoked when the authoritative native C++ SessionState changes (D5)."""
        t_now = self._last_t if self._last_t is not None else time.perf_counter()
        if paused or session_state != "SESSION_ACTIVE":
            self.hand.suppress(t_now)
            self.gaze_detector.reset()
            self._pending_wink_release = None
            if not self._in_override_paused and not self._vision_disarmed:
                self._native_paused_latch = True
        else:
            self._native_paused_latch = False
            self._external_ui_paused = False

    def set_external_pause(self, paused: bool) -> None:
        """Record explicit user/daemon pause or resume so camera frames respect it (D5)."""
        t_now = self._last_t if self._last_t is not None else time.perf_counter()
        self._external_ui_paused = bool(paused)
        if paused:
            self._native_paused_latch = True
            self._pending_wink_release = None
            self.hand.suppress(t_now)
            self.gaze_detector.reset()
            self.mouse.release_all()
            if hasattr(self.mouse, "pause"):
                self.mouse.pause()
        else:
            self._native_paused_latch = False
            if not self._in_override_paused and not self._vision_disarmed and hasattr(self.mouse, "resume"):
                self.mouse.resume()
            self._expected_cursor = self.mouse.sync_from_os()
            self.gaze_detector.notify_external_cursor_move(
                self._expected_cursor[0], self._expected_cursor[1]
            )

    def snapshot_speech_start_anchor(
        self, utterance_id: str, t_speech_start_monotonic_ms: int
    ) -> SpeechStartAnchor:
        """Capture O(1) vision/input context at the audio worker's onset timestamp."""
        now_t = self._last_t if self._last_t is not None else time.perf_counter()
        override = bool(now_t < self._mouse_override_until)
        owner = (
            "PAUSED" if self._external_ui_paused
            else ("MOUSE_OVERRIDE" if override else str(getattr(self.hand, "mode", "IDLE")))
        )
        client = getattr(self.mouse, "client", None)
        session_state = str(client.session_state) if client is not None else (
            "VISION_ONLY" if self.vision_only else "UNKNOWN"
        )
        paused = (
            bool(client.paused) if client is not None
            else bool(self._external_ui_paused or self._native_paused_latch or override)
        )
        # Use the last vision-owned cursor snapshot. Never make an OS or IPC
        # query from the audio worker's speech-start callback.
        x, y = self._expected_cursor
        return SpeechStartAnchor(
            utterance_id=utterance_id,
            t_speech_start_monotonic_ms=int(t_speech_start_monotonic_ms),
            anchor_captured_monotonic_ms=now_monotonic_ms(),
            display_id="primary",
            cursor_x=int(x), cursor_y=int(y),
            owner_modality=owner, session_state=session_state, paused=paused,
            mouse_override_active=override,
            hand_pinch_state=str(getattr(self.hand, "pinch_state",
                                         getattr(self.hand, "active_button", None) or "OPEN")),
        )

    def close(self) -> None:
        if self.voice_coordinator is not None:
            self.voice_coordinator.stop()
            self.voice_coordinator = None
        self.mouse.release_all()
        if self._trace_file is not None:
            self._trace_file.flush()
            self._trace_file.close()
            self._trace_file = None

    @property
    def vision_disarmed(self) -> bool:
        return self._vision_disarmed

    @property
    def supervisor_lost(self) -> bool:
        if self._supervisor_lost:
            return True
        client = getattr(self.mouse, "client", None)
        if client is not None and getattr(client, "supervisor_lost", False):
            self._supervisor_lost = True
            self._supervisor_loss_reason = getattr(client, "supervisor_loss_reason", "IPC client supervisor lost")
            return True
        return False

    @property
    def supervisor_loss_reason(self) -> str:
        return self._supervisor_loss_reason

    @property
    def normal_shutdown_requested(self) -> bool:
        return self._normal_shutdown

    def mark_normal_shutdown(self) -> None:
        self._normal_shutdown = True
        client = getattr(self.mouse, "client", None)
        if client is not None and hasattr(client, "mark_normal_shutdown"):
            client.mark_normal_shutdown()

    def trigger_supervisor_loss(self, reason: str = "Supervisor terminated unexpectedly") -> None:
        """
        Fail-closed transition on supervisor loss (D2):
          - Stops issuing new input commands.
          - Releases all held inputs and pauses/disconnects the native IPC session.
          - Resets gesture FSM state so no drag or click remains active.
        """
        if self._normal_shutdown or self._supervisor_lost:
            return
        self._supervisor_lost = True
        self._supervisor_loss_reason = reason
        self._vision_disarmed = True
        t_now = self._last_t if self._last_t is not None else time.perf_counter()
        self.hand.suppress(t_now)
        self.gaze_detector.reset()
        try:
            self.mouse.release_all()
        except Exception:
            pass
        if hasattr(self.mouse, "pause"):
            try:
                self.mouse.pause()
            except Exception:
                pass
        client = getattr(self.mouse, "client", None)
        if client is not None and hasattr(client, "trigger_supervisor_loss"):
            client.trigger_supervisor_loss(reason)

    def check_supervisor_alive(self) -> bool:
        """Verify supervisor process liveness; triggers fail-closed state if supervisor died (D2)."""
        if self._normal_shutdown:
            return True
        if self.supervisor_lost:
            return False
        if self.supervisor_pid is not None:
            if (
                self.supervisor_pid == self._initial_ppid
                and hasattr(os, "getppid")
                and os.getppid() != self._initial_ppid
            ):
                self.trigger_supervisor_loss(
                    f"Parent supervisor PID changed from {self._initial_ppid} to {os.getppid()}"
                )
                return False
            if not is_process_alive(self.supervisor_pid):
                self.trigger_supervisor_loss(
                    f"Supervisor process PID={self.supervisor_pid} is no longer alive"
                )
                return False
        return True

    @property
    def consecutive_camera_failures(self) -> int:
        return self._consecutive_camera_failures

    def _disarm_vision_and_release(self, t: float, reason: str) -> None:
        """
        Fail-safe vision liveness action (D1):
          1. Releases all held injected buttons and keys.
          2. Pauses/disarms automated input on the native engine.
          3. Resets the hand/pinch gesture FSM so no drag or click remains latched.
          4. Requires an explicit multi-frame open-hand reactivation sequence on recovery.
        """
        self.mouse.release_all()
        if hasattr(self.mouse, "pause"):
            self.mouse.pause()
        self.hand.suppress(t)
        self.gaze_detector.reset()
        self._vision_disarmed = True
        self._vision_stall_reason = reason
        self._recovery_valid_frames = 0

    def notify_camera_failure(
        self,
        t: Optional[float] = None,
        status: str = FrameStatus.NO_FRAME_AVAILABLE,
        error: str = "",
    ) -> dict:
        """
        Handle a missing, invalid, disconnected, or exception-throwing camera frame (D1).
        Never bypasses hand-loss release or vision-liveness timeout enforcement.
        """
        self._consecutive_camera_failures += 1
        if t is not None and math.isfinite(float(t)):
            now_t = float(t)
        elif self._last_t is not None:
            now_t = self._last_t + (1.0 / 30.0)
        else:
            now_t = time.perf_counter()
        self._last_t = now_t

        elapsed = (
            (now_t - self._last_valid_frame_t)
            if self._last_valid_frame_t is not None
            else float("inf")
        )
        Immediate_statuses = (
            FrameStatus.CAMERA_DISCONNECTED,
            FrameStatus.CAMERA_READ_EXCEPTION,
            FrameStatus.CAMERA_PROCESSING_STALL,
            FrameStatus.INVALID_FRAME,
        )
        should_disarm = (
            status in Immediate_statuses
            or elapsed >= self.vision_timeout_s
            or (self.hand.active_button is not None and elapsed >= self.hand.HELD_LOST_S)
            or self._consecutive_camera_failures >= 5
        )
        if should_disarm:
            self._disarm_vision_and_release(now_t, reason=status or FrameStatus.NO_FRAME_AVAILABLE)

        mode_str = "VISION_STALLED" if self._vision_disarmed else "CAMERA_WAIT"
        return {
            "t": now_t,
            "mode": mode_str,
            "frame_status": status,
            "error": error,
            "vision_disarmed": self._vision_disarmed,
            "cursor": self._expected_cursor,
            "dx": 0.0,
            "dy": 0.0,
            "speed_palm_s": 0.0,
            "d_index": 1.0,
            "d_middle": 1.0,
            "pinch_state": "OPEN",
            "scroll_ticks": 0,
            "swipe_action": "",
            "gaze_x": float("nan"),
            "gaze_y": float("nan"),
            "jump_x": float("nan"),
            "jump_y": float("nan"),
        }

    def step_frame(self, tf: Optional[TrackerFrame]) -> dict:
        if not self.check_supervisor_alive():
            now_t = (
                float(tf.capture_t)
                if (tf is not None and math.isfinite(getattr(tf, "capture_t", float("nan"))))
                else (self._last_t or time.perf_counter())
            )
            self.hand.suppress(now_t)
            return {
                "t": now_t,
                "mode": "SUPERVISOR_LOST",
                "frame_status": "SUPERVISOR_LOST",
                "error": self._supervisor_loss_reason,
                "vision_disarmed": True,
                "supervisor_lost": True,
                "cursor": self._expected_cursor,
                "dx": 0.0,
                "dy": 0.0,
                "speed_palm_s": 0.0,
                "d_index": 1.0,
                "d_middle": 1.0,
                "pinch_state": "OPEN",
                "scroll_ticks": 0,
                "swipe_action": "",
                "gaze_x": float("nan"),
                "gaze_y": float("nan"),
                "jump_x": float("nan"),
                "jump_y": float("nan"),
            }

        if tf is None:
            return self.notify_camera_failure(
                t=None,
                status=FrameStatus.NO_FRAME_AVAILABLE,
                error="Camera returned None frame",
            )

        frame_status = getattr(tf, "status", FrameStatus.OK)
        raw_t = getattr(tf, "capture_t", float("nan"))
        if (
            frame_status != FrameStatus.OK
            or getattr(tf, "frame_w", 0) <= 0
            or getattr(tf, "frame_h", 0) <= 0
            or not math.isfinite(float(raw_t))
        ):
            eff_status = frame_status if frame_status != FrameStatus.OK else FrameStatus.INVALID_FRAME
            return self.notify_camera_failure(
                t=float(raw_t) if math.isfinite(float(raw_t)) else None,
                status=eff_status,
                error=getattr(tf, "error", "Invalid or unusable frame"),
            )

        t = float(raw_t)
        # Detect processing stall / frame gap exceeding vision_timeout_s before processing new frame (D1)
        if self._last_valid_frame_t is not None and (t - self._last_valid_frame_t) > self.vision_timeout_s:
            self._disarm_vision_and_release(t, reason=FrameStatus.CAMERA_PROCESSING_STALL)

        # Reject stale buffered frames so delayed frames never trigger actions (D1)
        frame_age_s = float(getattr(tf, "age_s", 0.0))
        if frame_age_s > self.stale_frame_max_age_s:
            self.mouse.release_all()
            self.hand.suppress(t)
            self._last_t = t
            return {
                "t": t,
                "mode": "STALE_FRAME",
                "frame_status": "STALE_FRAME",
                "vision_disarmed": self._vision_disarmed,
                "cursor": self._expected_cursor,
                "dx": 0.0,
                "dy": 0.0,
                "speed_palm_s": 0.0,
                "d_index": 1.0,
                "d_middle": 1.0,
                "pinch_state": "OPEN",
                "scroll_ticks": 0,
                "swipe_action": "",
                "gaze_x": float("nan"),
                "gaze_y": float("nan"),
                "jump_x": float("nan"),
                "jump_y": float("nan"),
            }

        dt = 0.0 if self._last_t is None else max(0.0, t - self._last_t)
        self._last_t = t
        self._last_valid_frame_t = t
        self._consecutive_camera_failures = 0
        if hasattr(self.mouse, "notify_vision_frame_processed"):
            self.mouse.notify_vision_frame_processed()

        # 0. Wink clicking is prohibited by safety policy (D7); ensure no stale state exists
        self._pending_wink_release = None

        # 1. Priority 1: Check for physical user input override (D3):
        #    - Physical mouse movement (>= 6 px unexpected drift)
        #    - Physical mouse button press
        #    - Physical scroll wheel / trackpad scroll
        #    - Physical keyboard interaction
        actual_x, actual_y = self.mouse.get_cursor_pos()
        drift = math.hypot(
            actual_x - self._expected_cursor[0],
            actual_y - self._expected_cursor[1],
        )
        phys_active, phys_reason = (
            self.mouse.has_physical_input()
            if hasattr(self.mouse, "has_physical_input")
            else (False, "")
        )
        if drift >= self.MOUSE_OVERRIDE_PX or phys_active:
            self._mouse_override_until = t + self.MOUSE_OVERRIDE_HOLD_S
            self._override_reason = phys_reason if phys_active else "physical_move"
            self._in_override_paused = True
            self.hand.suppress(t)
            self.gaze_detector.reset()
            self.mouse.release_all()
            if hasattr(self.mouse, "pause"):
                self.mouse.pause()
            self._last_known_pause_epoch = getattr(self.mouse, "pause_epoch", self._last_known_pause_epoch)
            self.mouse.sync_from_os()
            self._expected_cursor = (actual_x, actual_y)
            self._pending_wink_release = None
            self.gaze_detector.notify_external_cursor_move(actual_x, actual_y)

        # Reconcile authoritative native SessionState / pause_epoch / session_id (D5)
        cur_epoch = getattr(self.mouse, "pause_epoch", 0)
        cur_sid = getattr(self.mouse, "session_id", "")
        native_is_paused = bool(getattr(self.mouse, "is_paused", False))
        if cur_epoch != self._last_known_pause_epoch or (
            cur_sid and self._last_known_session_id and cur_sid != self._last_known_session_id
        ):
            self._last_known_pause_epoch = cur_epoch
            self._last_known_session_id = cur_sid
            self.hand.suppress(t)
            self.gaze_detector.reset()
            if native_is_paused and not self._in_override_paused and not self._vision_disarmed:
                self._native_paused_latch = True
        elif cur_sid and not self._last_known_session_id:
            self._last_known_session_id = cur_sid

        if native_is_paused and self._was_active_last_frame:
            # Native engine transitioned to paused (e.g. native hotkey, quarantine, or disconnect)
            self.hand.suppress(t)
            self.gaze_detector.reset()
            if not self._in_override_paused and not self._vision_disarmed:
                self._native_paused_latch = True
        elif not native_is_paused and hasattr(self.mouse, "is_paused"):
            self._native_paused_latch = False

        in_mouse_override = t < self._mouse_override_until
        if not in_mouse_override and self._in_override_paused:
            self._in_override_paused = False
            if not self._external_ui_paused and not self._native_paused_latch and hasattr(self.mouse, "resume"):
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

        # Safe reactivation sequence after vision-liveness timeout or camera disconnect (D1):
        # Require VISION_RECOVERY_FRAMES consecutive usable frames with no active pinch
        # before re-arming automated input.
        was_vision_disarmed = self._vision_disarmed
        if was_vision_disarmed:
            hand_is_safe_open = (
                tf.hand_landmarks is None
                or (
                    hand_res.pinch_state == "OPEN"
                    and hand_res.d_index >= self.hand.approach_start
                    and not hand_res.left_down_edge
                    and not hand_res.right_down_edge
                )
            )
            self.hand.suppress(t)
            if hand_is_safe_open:
                self._recovery_valid_frames += 1
                if self._recovery_valid_frames >= self.recovery_required_frames:
                    self._vision_disarmed = False
                    self._vision_stall_reason = ""
                    self._recovery_valid_frames = 0
                    if not self._external_ui_paused and not in_mouse_override and hasattr(self.mouse, "resume"):
                        self.mouse.resume()
                    self._expected_cursor = self.mouse.sync_from_os()
                    self.gaze_detector.notify_external_cursor_move(
                        self._expected_cursor[0], self._expected_cursor[1]
                    )
            else:
                self._recovery_valid_frames = 0

        is_authoritatively_paused = (
            self._external_ui_paused
            or self._native_paused_latch
            or (
                bool(getattr(self.mouse, "is_paused", False))
                and not self._in_override_paused
                and not was_vision_disarmed
            )
        )
        if is_authoritatively_paused or in_mouse_override or was_vision_disarmed:
            self._was_active_last_frame = False
            self.hand.suppress(t)
            if gaze_sample is not None:
                self.gaze_detector.update(
                    t=t,
                    gaze_x=gaze_x,
                    gaze_y=gaze_y,
                    is_blink=is_blink,
                    inhibit_jump=True,
                )
            if is_authoritatively_paused:
                active_mode = "PAUSED"
            elif in_mouse_override:
                active_mode = "MOUSE_OVERRIDE"
            else:
                active_mode = "VISION_RECOVERING"
            hand_res.pinch_state = "OPEN"
            applied_dx, applied_dy = 0.0, 0.0
            scroll_ticks = 0
            swipe_action = ""
        else:
            self._was_active_last_frame = True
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
                if not getattr(self.mouse, "last_button_ok", True):
                    # Invariant 10 (D5): rejected button-down must NOT leave Python FSM believing drag started
                    self.hand.suppress(t)
                    hand_res.pinch_state = "OPEN"
                else:
                    self.gaze_detector.record_click(
                        t, self._expected_cursor[0], self._expected_cursor[1]
                    )
                    self.gaze_detector.notify_external_cursor_move(
                        self._expected_cursor[0], self._expected_cursor[1]
                    )
            elif hand_res.left_up_edge:
                up_ok = self.mouse.mouse_up("left")
                if up_ok is False or not getattr(self.mouse, "last_button_ok", True):
                    # Invariant 11 (D5): rejected/failed button-up triggers safe reconciliation
                    self.mouse.release_all()
                    self.hand.suppress(t)
                    hand_res.pinch_state = "OPEN"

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
                if not getattr(self.mouse, "last_button_ok", True):
                    self.hand.suppress(t)
                    hand_res.pinch_state = "OPEN"
                else:
                    self.gaze_detector.record_click(
                        t, self._expected_cursor[0], self._expected_cursor[1]
                    )
                    self.gaze_detector.notify_external_cursor_move(
                        self._expected_cursor[0], self._expected_cursor[1]
                    )
            elif hand_res.right_up_edge:
                up_ok = self.mouse.mouse_up("right")
                if up_ok is False or not getattr(self.mouse, "last_button_ok", True):
                    self.mouse.release_all()
                    self.hand.suppress(t)
                    hand_res.pinch_state = "OPEN"

            # Product safety invariant (D7):
            #   1. Wink and blink events NEVER trigger mouse_down / mouse_up / click actions.
            #   2. Gaze dwell NEVER triggers discrete pointer jumps or click actions.
            #   3. Gaze is used solely for smooth continuous pointer movement when in GAZE mode.
            if gaze_sample is not None:
                self.gaze_detector.update(
                    t=t,
                    gaze_x=gaze_x,
                    gaze_y=gaze_y,
                    is_blink=is_blink,
                    inhibit_jump=True,
                )
                if hand_res.mode == "GAZE" and not hand_res.inhibit_gaze and not is_blink:
                    smooth_pos = self.gaze_detector.smooth_step(
                        t=t,
                        gaze_x=gaze_x,
                        gaze_y=gaze_y,
                        current_cursor=self._expected_cursor,
                        is_blink=is_blink,
                        inhibit=hand_res.inhibit_gaze,
                    )
                    if smooth_pos is not None:
                        self._expected_cursor = self.mouse.move_to(smooth_pos[0], smooth_pos[1])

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
    stop_event: Optional[threading.Event] = None,
    supervisor_pid: Optional[int] = None,
    supervised: bool = True,
    poll_interval_s: float = 0.04,
) -> threading.Thread:
    """
    Start background supervisor control & liveness threads (Phase 2.2 §4 & D2):
      1. Consumes `GLIDE_CTRL_REQ {...}` lines from the Rust supervisor on stdin
         (using unbuffered `readline()`) and writes correlated `GLIDE_CTRL_RESP {...}`
         responses to stdout.
      2. Detects unexpected stdin EOF, control-channel write/read failures, or
         supervisor process termination (`supervisor_pid`), immediately releasing
         all held inputs, latching fail-closed `supervisor_lost` state on both
         `HybridOrchestrator` and `InputClient`, and signaling `stop_event` so the
         Python worker cannot continue injecting input without its supervisor.
      3. Distinguishes normal supervisor-initiated `"shutdown"` requests from
         unexpected supervisor termination.
    """
    in_stream = stdin_stream if stdin_stream is not None else sys.stdin
    out_stream = stdout_stream if stdout_stream is not None else sys.stdout
    out_lock = getattr(orchestrator, "_voice_control_lock", None) or threading.Lock()
    normal_shutdown_ev = threading.Event()

    eff_sup_pid = supervisor_pid
    if eff_sup_pid is None and orchestrator is not None:
        eff_sup_pid = orchestrator.supervisor_pid
    if eff_sup_pid is not None and orchestrator is not None:
        orchestrator.supervisor_pid = eff_sup_pid

    def _on_pause_changed(paused: bool) -> None:
        if orchestrator is not None:
            orchestrator.set_external_pause(paused)

    def _on_shutdown_requested() -> None:
        normal_shutdown_ev.set()
        if orchestrator is not None:
            orchestrator.mark_normal_shutdown()
        if client is not None:
            client.mark_normal_shutdown()
        if stop_event is not None:
            stop_event.set()

    def _trigger_loss(reason: str) -> None:
        if normal_shutdown_ev.is_set():
            return
        if orchestrator is not None and orchestrator.normal_shutdown_requested:
            return
        if client is not None and client.normal_shutdown_requested:
            return
        if orchestrator is not None:
            orchestrator.trigger_supervisor_loss(reason)
        if client is not None:
            client.trigger_supervisor_loss(reason)
        if stop_event is not None:
            stop_event.set()

    def _loop() -> None:
        if in_stream is None:
            if supervised:
                _trigger_loss("Supervised worker started with None stdin_stream")
            return
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return
                raw_line, eof, oversized = read_bounded_line(in_stream, 8192)
                if oversized:
                    sys.stderr.write("[VoiceControl] discarded oversized supervisor frame\n")
                    continue
                if eof:
                    # EOF on control stdin
                    if supervised and not normal_shutdown_ev.is_set():
                        _trigger_loss("Supervisor control stdin reached unexpected EOF")
                    return
                # Voice controls share the existing supervisor<->vision pipe.
                # They are observation/mute operations only and never enter InputClient.
                try:
                    import json as _json
                    _payload = raw_line.strip()
                    if _payload.startswith("GLIDE_CTRL_REQ "):
                        _req = _json.loads(_payload[len("GLIDE_CTRL_REQ "):])
                        _action = str(_req.get("action", ""))
                        if _action in ("voice_mute", "voice_unmute", "voice_status", "voice_tts_lockout"):
                            if orchestrator is None or orchestrator.voice_coordinator is None:
                                _ok = False
                                _error = "Voice subsystem is disabled"
                                _voice = {"enabled": False, "observation_only_g1": True}
                            else:
                                if _action == "voice_mute":
                                    _ok = orchestrator.set_voice_mute(True)
                                elif _action == "voice_unmute":
                                    _ok = orchestrator.set_voice_mute(False)
                                elif _action == "voice_tts_lockout":
                                    _ok = orchestrator.notify_tts_playback(
                                        bool(_req.get("speaking", False)),
                                        tail_guard_ms=max(0, min(5000, int(_req.get("tail_guard_ms", 250)))),
                                    )
                                else:
                                    _ok = True
                                # Rust's API path performs acknowledged mute transitions.
                                # This legacy in-band request path only confirms enqueueing;
                                # never block the sole stdin reader needed for voice events.
                                _error = "" if _ok else "Voice control request could not be queued"
                                _voice = orchestrator.voice_status()
                            _vresp = {
                                "request_id": str(_req.get("request_id", "")),
                                "action": _action,
                                "ok": bool(_ok),
                                "status": ("REQUESTED" if _ok else "VOICE_UNAVAILABLE"),
                                "session_state": client.session_state if client is not None else "VISION_ONLY",
                                "paused": client.paused if client is not None else False,
                                "session_id": client.session_id if client is not None else "",
                                "voice": _voice,
                                "error": _error,
                            }
                            if out_stream is not None:
                                with out_lock:
                                    out_stream.write("GLIDE_CTRL_RESP " + _json.dumps(_vresp, separators=(",", ":")) + "\\n")
                                    out_stream.flush()
                            continue
                except Exception as _voice_exc:
                    sys.stderr.write(f"[VoiceControl] rejected control request: {_voice_exc}\\n")
                if raw_line.startswith("GLIDE_VOICE_EVENT "):
                    if orchestrator is not None and orchestrator.voice_coordinator is not None:
                        orchestrator.voice_coordinator.ingest_event_line(raw_line.strip())
                    continue
                resp_line = handle_daemon_control_line(
                    raw_line,
                    client,
                    on_pause_state_changed=_on_pause_changed,
                    on_shutdown_requested=_on_shutdown_requested,
                )
                if resp_line is not None and out_stream is not None:
                    with out_lock:
                        out_stream.write(resp_line + "\n")
                        out_stream.flush()
                if normal_shutdown_ev.is_set():
                    return
        except Exception as exc:
            if supervised and not normal_shutdown_ev.is_set():
                _trigger_loss(f"Supervisor control listener failed: {exc}")

    th = threading.Thread(target=_loop, name="glide-daemon-ctrl-listener", daemon=True)
    th.start()

    if eff_sup_pid is not None and eff_sup_pid > 0:
        def _pid_watchdog() -> None:
            while not normal_shutdown_ev.is_set():
                if stop_event is not None and stop_event.is_set():
                    return
                if orchestrator is not None and orchestrator.supervisor_lost:
                    return
                if not is_process_alive(eff_sup_pid):
                    _trigger_loss(f"Supervisor PID {eff_sup_pid} terminated unexpectedly")
                    return
                time.sleep(max(0.01, float(poll_interval_s)))

        w_th = threading.Thread(target=_pid_watchdog, name="glide-supervisor-pid-watchdog", daemon=True)
        w_th.start()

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
    p.add_argument("--no-voice", action="store_true", help="Disable the V1-G1 voice subsystem")
    p.add_argument("--voice-muted", action="store_true", help="Start voice capture software-muted")
    p.add_argument("--voice-supervised-external", action="store_true",
                   help="Receive voice events forwarded by the Rust EngineSupervisor")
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
        enable_voice=not args.no_voice,
        voice_start_muted=args.voice_muted,
        voice_supervised_external=args.voice_supervised_external,
    )

    stop_event = threading.Event()
    is_supervised = os.environ.get("GLIDE_SUPERVISED", "").strip() == "1"
    if ipc_client is not None:
        start_daemon_control_listener(
            ipc_client,
            orchestrator,
            stop_event=stop_event,
            supervised=is_supervised,
        )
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

        if ipc_client is not None:
            ipc_client.set_vision_liveness_timeout(orchestrator.vision_timeout_s)

        while not stop_event.is_set() and not orchestrator.supervisor_lost:
            t0 = time.perf_counter()
            tf = tracker.read_with_status(run_face=True)
            t1 = time.perf_counter()
            perf_timer.add("capture", t1 - t0)

            t2 = time.perf_counter()
            info = orchestrator.step_frame(tf)
            t3 = time.perf_counter()
            perf_timer.add("logic", t3 - t2)
            perf_timer.tick()

            if tf.status != FrameStatus.OK:
                # Bounded exponential backoff to avoid CPU spinning during camera failures (D1)
                fail_n = min(6, orchestrator.consecutive_camera_failures)
                time.sleep(min(0.10, 0.015 * (1.4 ** fail_n)))
                continue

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
                voice_status = orchestrator.voice_status()
                if voice_status.get("enabled", False):
                    voice_state = str(voice_status.get("listening_state", "UNKNOWN"))
                    voice_muted = bool(voice_status.get("software_muted", False))
                    voice_label = "MUTED" if voice_muted else voice_state
                    _cv2.putText(
                        hud,
                        f"Voice: {voice_label} (M: toggle mute)",
                        (12, 114),
                        _cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        (80, 180, 255) if voice_muted else (0, 255, 180),
                        1,
                    )
                _cv2.imshow("GestureFlow v5 HUD (Q/ESC: quit, R: recalibrate, M: voice mute)", hud)
                key = _cv2.waitKey(1) & 0xFF
                if key in (27, ord("q"), ord("Q")):
                    break
                if key in (ord("r"), ord("R")):
                    run_calibration_routine(tracker, orchestrator)
                elif key in (ord("m"), ord("M")) and voice_status.get("enabled", False):
                    orchestrator.set_voice_mute(not bool(voice_status.get("software_muted", False)))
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