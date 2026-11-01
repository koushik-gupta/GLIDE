# =============================================================================
# LEGACY DEV TOOL - NOT USED IN PRODUCTION
# =============================================================================
# This file controls the mouse via Win32 ctypes and was the original
# implementation before the C++ native input engine was introduced.
#
# In production, ALL pointer and key injection is handled exclusively by:
#   ai/src/main_hybrid.py -> IpcMouseAdapter -> InputClient -> C++ engine -> OS
#
# This file is preserved as a historical reference and for standalone debugging.
# DO NOT import or use Win32Mouse from production code paths.
# =============================================================================
"""
GestureFlow - Direct Mouse Control v4
======================================
Controls mouse via Win32 ctypes. No C++ engine needed.

v4: Velocity-Adaptive Smoothing + Eye+Hand Hybrid Architecture
--------------------------------------------------------------

PROBLEM SOLVED: Speed vs Stability tradeoff
  High speed â†’ jittery (tremor amplified).
  Low speed  â†’ requires large hand movements (fatigue).

FIX: Velocity-Adaptive Alpha
  The smoothing factor (alpha) is NOT fixed.
  - When your hand is nearly still (small delta) â†’ high smoothing â†’ stable cursor
  - When your hand sweeps fast (large delta)     â†’ low smoothing  â†’ responsive
  Formula: alpha = clamp(min_alpha + speed_factor * |velocity|, min_alpha, max_alpha)
  This is how real gaming mice work (acceleration curve, but inverted for smoothing).

ARCHITECTURE: Eye+Hand Hybrid (Phase 2 â€” see EYE_TRACKING block below)
  Inspired by Apple Vision Pro:
  - Eye gaze  â†’ COARSE positioning (large screen traversal, zero hand movement)
  - Hand delta â†’ FINE positioning  (precision adjustment within gaze region)
  - Pinch      â†’ Click
  Result: hand barely needs to move at all. Fatigue eliminated.
  Eye tracking uses MediaPipe FaceMesh iris landmarks (no extra hardware).

GHOST-PINCH FIX (from v2):
  Cursor anchored to INDEX_MCP (knuckle), not tip.
  Two-stage pinch: APPROACHING state freezes cursor before click fires.

Gestures:
  - Open hand / any fingers up â†’ cursor moves (delta * adaptive speed)
  - Approaching pinch (pd<0.42) â†’ cursor FREEZES (no ghost drop)
  - Full pinch (pd<0.28)        â†’ left click / hold
  - Fist (5 frames)             â†’ pause
  - Q in window                 â†’ quit

Run:
  .venv\\Scripts\\python.exe ai\\src\\direct_mouse.py [--speed 5.0]
"""

import sys
import os
import cv2
import time
import math
import ctypes
import logging
from pathlib import Path

os.environ["GRPC_VERBOSITY"]   = "ERROR"
os.environ["GLOG_minloglevel"] = "2"

sys.path.insert(0, str(Path(__file__).parent))
from tracker import (
    HandTracker,
    INDEX_TIP, INDEX_PIP, INDEX_MCP,
    MIDDLE_TIP, MIDDLE_PIP, MIDDLE_MCP,
    RING_TIP,   RING_PIP,
    PINKY_TIP,  PINKY_PIP,
    THUMB_TIP,  THUMB_MCP,
    WRIST,
)

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("gestureflow.direct")
logging.getLogger("mediapipe").setLevel(logging.ERROR)
logging.getLogger("absl").setLevel(logging.ERROR)

# â”€â”€ Win32 â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
user32   = ctypes.windll.user32
SCREEN_W = user32.GetSystemMetrics(0)
SCREEN_H = user32.GetSystemMetrics(1)

MOUSEEVENTF_MOVE     = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP   = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000

class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

def get_cursor_pos():
    pt = _POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return float(pt.x), float(pt.y)

def move_cursor(x: float, y: float):
    xi = int(max(0, min(x, SCREEN_W - 1)))
    yi = int(max(0, min(y, SCREEN_H - 1)))
    nx = xi * 65535 // SCREEN_W
    ny = yi * 65535 // SCREEN_H
    user32.mouse_event(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, nx, ny, 0, 0)

def click_down():
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)

def click_up():
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

# â”€â”€ Geometry â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
def dist2d(a, b) -> float:
    return math.sqrt((a.x - b.x)**2 + (a.y - b.y)**2)

def palm_size(lm) -> float:
    return max(dist2d(lm[WRIST], lm[MIDDLE_MCP]), 1e-6)

def finger_up(lm, tip, pip) -> bool:
    return lm[tip].y < lm[pip].y

# â”€â”€ Velocity-Adaptive Smoother â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
class AdaptiveSmoother:
    """
    Smoothing factor adapts to movement speed:
      - Tiny hand tremor  â†’ heavy smoothing (alpha near min_alpha) â†’ stable
      - Fast deliberate sweep â†’ light smoothing (alpha near max_alpha) â†’ responsive

    This eliminates the speed-vs-stability tradeoff of a fixed alpha.
    The 'sensitivity' parameter controls how quickly alpha ramps up with velocity.
    """
    def __init__(self,
                 min_alpha: float = 0.10,   # Max smoothing (very stable at rest)
                 max_alpha: float = 0.70,   # Min smoothing (responsive in motion)
                 sensitivity: float = 2.0): # How quickly to ramp up with velocity
        self.min_alpha   = min_alpha
        self.max_alpha   = max_alpha
        self.sensitivity = sensitivity
        self.sx = self.sy = None

    def update(self, raw_dx: float, raw_dy: float):
        """Feed raw pixel-delta. Returns smoothed (dx, dy)."""
        # Velocity magnitude in pixels
        velocity = math.sqrt(raw_dx**2 + raw_dy**2)
        # Ramp alpha: 0 velocity â†’ min_alpha, large velocity â†’ max_alpha
        alpha = self.min_alpha + self.sensitivity * velocity / (
            self.sensitivity * velocity + 100.0  # Softplus-style ramp
        ) * (self.max_alpha - self.min_alpha)
        alpha = max(self.min_alpha, min(alpha, self.max_alpha))

        if self.sx is None:
            self.sx, self.sy = raw_dx, raw_dy
        else:
            self.sx = alpha * raw_dx + (1 - alpha) * self.sx
            self.sy = alpha * raw_dy + (1 - alpha) * self.sy
        return self.sx, self.sy

    def reset(self):
        self.sx = self.sy = None

# â”€â”€ Gesture States â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
STATE_TRACKING = "TRACKING"
STATE_APPROACH = "APPROACHING"
STATE_PINCH    = "PINCH-CLICK"
STATE_FIST     = "FIST-PAUSED"
STATE_NO_HAND  = "No Hand"

# â”€â”€ Main â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
def main():
    import argparse
    p = argparse.ArgumentParser(description="GestureFlow v4 - Adaptive cursor control")
    p.add_argument("--camera",        type=int,   default=0,    help="Camera index")
    p.add_argument("--speed",         type=float, default=5.0,  help="Base speed multiplier. Try 4-7.")
    p.add_argument("--min-alpha",     type=float, default=0.10, help="Smoothing at rest (lower=more stable)")
    p.add_argument("--max-alpha",     type=float, default=0.70, help="Smoothing in motion (higher=more responsive)")
    p.add_argument("--sensitivity",   type=float, default=2.0,  help="Speed of alpha ramp-up with velocity")
    p.add_argument("--pinch-soft",    type=float, default=0.42, help="Approach threshold (cursor freeze)")
    p.add_argument("--pinch-hard",    type=float, default=0.28, help="Click threshold")
    p.add_argument("--fist-frames",   type=int,   default=5,    help="Fist hold frames before pause")
    p.add_argument("--freeze-frames", type=int,   default=4,    help="Cursor freeze frames on state change")
    args = p.parse_args()

    log.info(f"Screen: {SCREEN_W}x{SCREEN_H}")
    log.info(f"GestureFlow v4  speed={args.speed}x  alpha=[{args.min_alpha},{args.max_alpha}]")
    log.info("  Adaptive smoothing: stable at rest, fast when sweeping")
    log.info("  Gestures: open-hand=move | approach-pinch=freeze | pinch=click | fist=pause")
    log.info("  Q in window = quit")

    tracker  = HandTracker(camera_index=args.camera, width=640, height=480)
    smoother = AdaptiveSmoother(
        min_alpha=args.min_alpha,
        max_alpha=args.max_alpha,
        sensitivity=args.sensitivity,
    )

    state         = STATE_NO_HAND
    fist_count    = 0
    freeze_count  = 0
    was_clicking  = False
    prev_ax       = None   # previous anchor x (normalised 0-1)
    prev_ay       = None   # previous anchor y (normalised 0-1)

    pinch_soft = args.pinch_soft
    pinch_hard = args.pinch_hard
    speed      = args.speed

    frame_count = 0
    t0          = time.time()

    while True:
        result = tracker.process_frame()
        if result is None:
            time.sleep(0.02)
            continue

        frame_count += 1
        new_state = STATE_NO_HAND

        if result.hand_detected:
            lm    = result.landmarks
            scale = palm_size(lm)

            # Finger flags
            idx_up  = finger_up(lm, INDEX_TIP,  INDEX_PIP)
            mid_up  = finger_up(lm, MIDDLE_TIP, MIDDLE_PIP)
            ring_up = finger_up(lm, RING_TIP,   RING_PIP)
            pky_up  = finger_up(lm, PINKY_TIP,  PINKY_PIP)
            is_fist = not idx_up and not mid_up and not ring_up and not pky_up

            # Pinch ratio
            pd = dist2d(lm[THUMB_TIP], lm[INDEX_TIP]) / scale

            # Determine state
            if is_fist:
                fist_count += 1
                new_state = STATE_FIST if fist_count >= args.fist_frames else state
            else:
                fist_count = 0
                if   pd < pinch_hard: new_state = STATE_PINCH
                elif pd < pinch_soft: new_state = STATE_APPROACH
                else:                 new_state = STATE_TRACKING

            # State-change freeze
            if new_state != state and new_state != STATE_APPROACH:
                freeze_count = args.freeze_frames
            freeze_count  = max(0, freeze_count - 1)
            cursor_frozen = freeze_count > 0

            state = new_state

            # Anchor = INDEX_MCP (knuckle) â€” immune to finger bending
            ax = lm[INDEX_MCP].x
            ay = lm[INDEX_MCP].y

            # Delta movement
            if prev_ax is not None:
                raw_dx = (ax - prev_ax) * SCREEN_W * speed
                raw_dy = (ay - prev_ay) * SCREEN_H * speed
            else:
                raw_dx = raw_dy = 0.0

            # Adaptive smooth: heavy when still, light when moving fast
            sdx, sdy = smoother.update(raw_dx, raw_dy)

            cur_x, cur_y = get_cursor_pos()
            new_x = cur_x + sdx
            new_y = cur_y + sdy

            prev_ax = ax
            prev_ay = ay

            # Act on state
            if state == STATE_FIST:
                if was_clicking:
                    click_up(); was_clicking = False
                smoother.reset()

            elif state == STATE_APPROACH:
                # GHOST-PINCH FIX: freeze cursor + reset delta accumulation
                if was_clicking:
                    click_up(); was_clicking = False
                prev_ax = prev_ay = None   # no delta build-up while frozen

            elif state == STATE_PINCH:
                if not cursor_frozen:
                    move_cursor(new_x, new_y)
                if not was_clicking:
                    click_down()
                    log.info("Click DOWN")
                    was_clicking = True

            elif state == STATE_TRACKING:
                if was_clicking:
                    click_up()
                    log.info("Click UP")
                    was_clicking = False
                if not cursor_frozen:
                    move_cursor(new_x, new_y)

        else:
            if was_clicking:
                click_up(); was_clicking = False
            smoother.reset()
            prev_ax = prev_ay = None
            fist_count = freeze_count = 0
            state = STATE_NO_HAND

        # Debug overlay
        tracker.show_debug_frame(gesture_label=state)

        if frame_count % 150 == 0:
            elapsed = time.time() - t0
            fps = frame_count / elapsed if elapsed > 0 else 0
            log.info(f"FPS:{fps:.1f}  State:{state}")

        if cv2.waitKey(1) & 0xFF == ord('q'):
            break

    if was_clicking:
        click_up()
    tracker.release()
    log.info("Stopped.")


if __name__ == "__main__":
    main()

