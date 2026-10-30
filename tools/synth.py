# File: tools/synth.py
from __future__ import annotations

import ctypes
import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np


class FakeUser32:
    """
    Headless mock of Win32 user32.dll for deterministic offline testing.
    Tracks cursor position and button state so Win32Mouse works without OS calls.
    """

    def __init__(self, width: int = 1920, height: int = 1080) -> None:
        self.width = int(width)
        self.height = int(height)
        self.cursor_x = width // 2
        self.cursor_y = height // 2
        self.events: List[Tuple[int, int, int, int]] = []  # (dx, dy, flags, extra)
        self.left_down = False
        self.right_down = False

    def GetSystemMetrics(self, idx: int) -> int:
        if idx in (76, 77):   # SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN (origin)
            return 0
        if idx == 78 or idx == 0:   # SM_CXVIRTUALSCREEN / SM_CXSCREEN
            return self.width
        if idx == 79 or idx == 1:   # SM_CYVIRTUALSCREEN / SM_CYSCREEN
            return self.height
        return 0

    def GetCursorPos(self, pt_byref) -> bool:
        """
        Win32Mouse calls this as GetCursorPos(ctypes.byref(wintypes.POINT())).
        ctypes.byref() returns a CArgObject; we can get the underlying object via _obj.
        Fall back to the old cast approach for forward-compat.
        """
        try:
            obj = pt_byref._obj  # ctypes byref — access underlying POINT struct
            obj.x = int(self.cursor_x)
            obj.y = int(self.cursor_y)
        except AttributeError:
            # Legacy path: raw pointer cast
            try:
                pt = ctypes.cast(pt_byref, ctypes.POINTER(ctypes.c_long * 2)).contents
                pt[0] = int(self.cursor_x)
                pt[1] = int(self.cursor_y)
            except Exception:
                pass
        return True

    def SetProcessDPIAware(self) -> int:
        return 1

    def SendInput(self, n_inputs: int, inp_ptr, cb_size: int) -> int:
        from gaze_mouse import (
            INPUT,
            MOUSEEVENTF_ABSOLUTE,
            MOUSEEVENTF_LEFTDOWN,
            MOUSEEVENTF_LEFTUP,
            MOUSEEVENTF_MOVE,
            MOUSEEVENTF_RIGHTDOWN,
            MOUSEEVENTF_RIGHTUP,
        )

        inp = ctypes.cast(inp_ptr, ctypes.POINTER(INPUT)).contents
        mi = inp.u.mi
        flags = int(mi.dwFlags)

        if flags & MOUSEEVENTF_MOVE:
            if flags & MOUSEEVENTF_ABSOLUTE:
                self.cursor_x = int(round((mi.dx / 65535.0) * (self.width - 1)))
                self.cursor_y = int(round((mi.dy / 65535.0) * (self.height - 1)))
            else:
                self.cursor_x = max(0, min(self.width - 1, self.cursor_x + mi.dx))
                self.cursor_y = max(0, min(self.height - 1, self.cursor_y + mi.dy))

        if flags & MOUSEEVENTF_LEFTDOWN:
            self.left_down = True
        if flags & MOUSEEVENTF_LEFTUP:
            self.left_down = False
        if flags & MOUSEEVENTF_RIGHTDOWN:
            self.right_down = True
        if flags & MOUSEEVENTF_RIGHTUP:
            self.right_down = False

        self.events.append((int(mi.dx), int(mi.dy), flags, int(mi.dwExtraInfo)))
        return 1



@dataclass
class SynthLandmark:
    x: float
    y: float
    z: float = 0.0
    visibility: float = 1.0


def make_hand_landmarks(
    center_px: Tuple[float, float],
    palm_len_px: float = 85.0,
    d_index_palm: float = 0.75,
    d_middle_palm: float = 0.80,
    knuckle_pull_px: Tuple[float, float] = (0.0, 0.0),
    rng: Optional[np.random.Generator] = None,
    noise_px: float = 0.0,
    t: float = 0.0,
    frame_w: int = 640,
    frame_h: int = 480,
) -> List[SynthLandmark]:
    """
    Synthesizes a 21-landmark MediaPipe hand with 8–12 Hz physiological tremor,
    per-landmark measurement noise, and realistic knuckle drift during pinch closure.
    """
    cx, cy = center_px
    tremor_x = 0.0
    tremor_y = 0.0
    if noise_px > 0.0:
        tremor_x = 0.45 * noise_px * math.sin(2.0 * math.pi * 9.5 * t)
        tremor_y = 0.45 * noise_px * math.cos(2.0 * math.pi * 10.7 * t)

    offsets = {
        0: (0.0, 0.56 * palm_len_px),
        5: (-0.36 * palm_len_px + knuckle_pull_px[0], -0.14 * palm_len_px + knuckle_pull_px[1]),
        9: (-0.12 * palm_len_px + 0.5 * knuckle_pull_px[0], -0.44 * palm_len_px + 0.5 * knuckle_pull_px[1]),
        13: (0.12 * palm_len_px, -0.14 * palm_len_px),
        17: (0.36 * palm_len_px, 0.16 * palm_len_px),
    }

    pts = [(cx, cy) for _ in range(21)]
    for idx, (ox, oy) in offsets.items():
        pts[idx] = (cx + ox, cy + oy)

    thumb_x = cx - 0.25 * palm_len_px
    thumb_y = cy - 0.55 * palm_len_px
    pts[4] = (thumb_x, thumb_y)
    pts[8] = (thumb_x + d_index_palm * palm_len_px, thumb_y)
    pts[12] = (thumb_x, thumb_y - d_middle_palm * palm_len_px)

    out: List[SynthLandmark] = []
    for px, py in pts:
        jx = float(rng.normal(0.0, noise_px)) if (rng is not None and noise_px > 0) else 0.0
        jy = float(rng.normal(0.0, noise_px)) if (rng is not None and noise_px > 0) else 0.0
        out.append(
            SynthLandmark(
                x=(px + tremor_x + jx) / float(frame_w),
                y=(py + tremor_y + jy) / float(frame_h),
            )
        )
    return out