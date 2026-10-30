# File: ai/src/gestures.py
"""
Pure-Python gesture primitives for GestureFlow (no Win32 / cv2 imports).
Implements Phase 1 (accidental-click elimination) and Phase 2 (finger-direction scroll)
as specified in GESTUREFLOW_CODE_SNIPPETS.md / GESTUREFLOW_FIX_INSTRUCTIONS.md.
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

# ---------------------------------------------------------------------------
# 1.1  Finger-state classifier and pose detector
# ---------------------------------------------------------------------------
FINGERS = {
    "index":  (5, 8),   # (MCP index, tip index) in MediaPipe 21-landmark hand
    "middle": (9, 12),
    "ring":   (13, 16),
    "pinky":  (17, 20),
}


def _d(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def finger_states(
    pts: list,          # list of 21 (x, y) PIXEL tuples
    palm_len: float,
    fold_k: float = 1.0,
    ext_k: float = 1.5,
) -> dict:
    """
    Returns dict finger_name -> 'folded' | 'extended' | 'mid'.

    Rules (wrist-distance based, rotation-invariant):
      folded  : tip closer to wrist than fold_k * MCP distance to wrist
      extended: tip further from wrist than ext_k * palm_len
      mid     : anything between (covers natural pinch-curl)

    fold_k / ext_k should be calibrated from real traces.  The defaults (1.0 / 1.5)
    match the values used in development; lower fold_k to 0.8 if normal pinches
    mis-classify as FIST.
    """
    w = pts[0]
    out = {}
    for name, (mcp, tip) in FINGERS.items():
        t_d = _d(pts[tip], w)
        m_d = _d(pts[mcp], w)
        if t_d < fold_k * m_d:
            out[name] = "folded"
        elif t_d > ext_k * palm_len:
            out[name] = "extended"
        else:
            out[name] = "mid"
    return out


def classify_pose(fs: dict) -> str:
    """
    FIST       – all fingers folded
    SCROLL     – index + middle extended, ring + pinky folded
    OPEN_PALM  – all four fingers extended
    NEUTRAL    – everything else (covers pinch with some fingers curled/mid)
    """
    if all(v == "folded" for v in fs.values()):
        return "FIST"
    if (
        fs["index"] == "extended"
        and fs["middle"] == "extended"
        and fs["ring"] == "folded"
        and fs["pinky"] == "folded"
    ):
        return "SCROLL"
    if all(v == "extended" for v in fs.values()):
        return "OPEN_PALM"
    return "NEUTRAL"


class PoseTracker:
    """
    Time-based hysteresis over classify_pose output (seconds, not frames).
    Stable pose changes only after the candidate has been consistent for `hold_s` seconds.
    """

    def __init__(self, hold_s: float = 0.10) -> None:
        self.hold_s = float(hold_s)
        self.stable: str = "NEUTRAL"
        self._cand: str = "NEUTRAL"
        self._since: float = 0.0
        self.changed_t: float = -1e9

    def update(self, raw: str, t: float) -> str:
        if raw != self._cand:
            self._cand = raw
            self._since = t
        if raw != self.stable and (t - self._since) >= self.hold_s:
            self.stable = raw
            self.changed_t = t
        return self.stable


# ---------------------------------------------------------------------------
# 1.2  Arming gate  (fixes C5, C8)
# ---------------------------------------------------------------------------
class ClickArmer:
    """Blocks clicks for a fixed duration after destabilising events."""

    def __init__(self) -> None:
        self.block_until: float = -1e9

    def block(self, t: float, dur: float = 0.25) -> None:
        self.block_until = max(self.block_until, t + dur)

    def armed(self, t: float) -> bool:
        return t >= self.block_until


def hand_ok(
    cx: float,
    cy: float,
    palm_len: float,
    fw: int,
    fh: int,
    margin: float = 0.06,
    palm_range: Tuple[float, float] = (0.04, 0.45),
) -> bool:
    """
    Returns True when the palm centroid is well inside the frame and
    the palm size is within a sane range.  Rejects border-hugging hands
    (entering/leaving frame) and hands so small/large the measurement is
    unreliable.
    """
    inside = (
        margin * fw < cx < (1 - margin) * fw
        and margin * fh < cy < (1 - margin) * fh
    )
    return inside and palm_range[0] * fw <= palm_len <= palm_range[1] * fw


# ---------------------------------------------------------------------------
# 1.3  Pinch FSM: open-before-close, time debounce, L/R lock  (fixes C2-C4)
# ---------------------------------------------------------------------------
class PinchFSM:
    """
    Stateful pinch detector that:
      • requires the finger to have been open (>= APPROACH) within the last OPEN_MEM_S
      • confirms on TIME (>= CLOSE_S of closed state), not frame count
      • decides L vs R on the MEAN over the confirm window (not a single-frame argmin)
      • locks the button until the release is confirmed (>= RELEASE_S open)
      • right-click only when middle is clearly closer AND index is clearly not pinching

    Caveat: a drag-pinch with curled fingers can read as FIST.
    While a button is held the caller should ignore pose changes (no clutch).
    Clutch only when button is None.
    """

    APPROACH: float = 0.51        # finger must have been at least this open within OPEN_MEM_S
    OPEN_MEM_S: float = 0.60      # memory window for the "was open" check
    CLOSE_S: float = 0.09         # time of closed state before committing
    RELEASE_S: float = 0.07       # time of open state before releasing
    RIGHT_RATIO: float = 0.85     # right only if d_middle < RIGHT_RATIO * d_index
    RIGHT_IDX_MIN: float = 0.60   # right only if index is clearly NOT pinching

    def __init__(self, enter: float = 0.30, exit_k: float = 1.45) -> None:
        self.enter = float(enter)
        self.exit = float(enter) * float(exit_k)
        self.button: Optional[str] = None
        self.reset()

    def reset(self) -> None:
        self._hist: list = []
        self._win: list = []
        self._close_since: Optional[float] = None
        self._rel_since: Optional[float] = None

    def update(
        self,
        t: float,
        d_i: float,    # thumb-to-index-tip distance / palm_len
        d_m: float,    # thumb-to-middle-tip distance / palm_len
        can_click: bool,
    ) -> Optional[str]:
        """
        Returns one of:
          'left_down' | 'right_down'  – button just committed
          'left_up'   | 'right_up'   – button just released
          None                        – no event this frame
        """
        # Maintain open-memory history (trim expired entries)
        self._hist = [h for h in self._hist if (t - h[0]) <= self.OPEN_MEM_S] + [(t, d_i, d_m)]

        if self.button:
            # === ENGAGED: lock the active button until release ===
            d = d_i if self.button == "left" else d_m
            if d < self.exit:
                self._rel_since = None
                return None
            self._rel_since = self._rel_since if self._rel_since is not None else t
            if (t - self._rel_since) >= self.RELEASE_S:
                b = self.button
                self.button = None
                self.reset()
                return b + "_up"
            return None

        # === IDLE: wait for a clean closing motion ===
        if not can_click or min(d_i, d_m) > self.enter:
            self._win = []
            self._close_since = None
            return None

        self._close_since = self._close_since if self._close_since is not None else t
        self._win.append((d_i, d_m))

        if (t - self._close_since) < self.CLOSE_S:
            return None

        # Decide side on the MEAN over the confirm window
        mi = sum(w[0] for w in self._win) / len(self._win)
        mm = sum(w[1] for w in self._win) / len(self._win)

        if (
            mm <= self.enter
            and mm < self.RIGHT_RATIO * mi
            and mi > self.RIGHT_IDX_MIN
        ):
            side = "right"
        elif mi <= self.enter:
            side = "left"
        else:
            return None

        # Open-before-close gate: must have been >= APPROACH at some point in history
        col = 1 if side == "left" else 2
        if max(h[col] for h in self._hist) < self.APPROACH:
            return None   # started near-closed; must open fully first (re-arm)

        self.button = side
        return side + "_down"


# ---------------------------------------------------------------------------
# 2.1  Scroll: direction from wrist→fingertip vector (fixes motion-based scroll)
# ---------------------------------------------------------------------------
def scroll_direction(
    pts: list,          # 21 (x, y) PIXEL tuples
    prev: str = "NEUTRAL",
    band: float = 40.0,
    hyst: float = 8.0,
) -> str:
    """
    Determines scroll direction from the wrist→mean(index_tip, middle_tip) vector.
    Image y grows downward; fingers-up means the vector points toward smaller y,
    giving an angle near +90° in standard math convention (atan2 with negated dy).

    Returns 'UP', 'DOWN', or 'NEUTRAL'.
    Hysteresis: the current state requires a wider band to stay than to enter.
    Note: tracker.py flips horizontally, but up/down are unaffected.
    """
    w = pts[0]
    tx = (pts[8][0] + pts[12][0]) / 2
    ty = (pts[8][1] + pts[12][1]) / 2
    ang = math.degrees(math.atan2(-(ty - w[1]), tx - w[0]))   # +90 = fingers up

    up_b   = band + (hyst if prev == "UP"   else -hyst)
    down_b = band + (hyst if prev == "DOWN" else -hyst)

    if abs(ang - 90) <= up_b:
        return "UP"
    if abs(ang + 90) <= down_b:
        return "DOWN"
    return "NEUTRAL"


# ---------------------------------------------------------------------------
# 2.2  Scroll rate ramp with fractional accumulator (quarter-notch units)
# ---------------------------------------------------------------------------
class ScrollRate:
    """
    Ramps scroll rate from `start` ticks/s to `vmax` ticks/s over `ramp_s` seconds.
    Uses a float accumulator so fractional ticks are not lost.
    Returns integer quarter-notch units (positive = scroll up).
    One notch = WHEEL_DELTA = 120; one quarter-notch = 30.
    """

    def __init__(
        self,
        start: float = 6.0,
        vmax: float = 20.0,
        ramp_s: float = 1.2,
        speed: float = 1.0,
        invert: bool = False,
    ) -> None:
        self.start = float(start)
        self.vmax = float(vmax)
        self.ramp_s = float(ramp_s)
        self.speed = float(speed)
        self.sign = -1 if invert else 1
        self._t0: Optional[float] = None
        self._last: Optional[float] = None
        self._acc: float = 0.0

    def units(self, t: float, direction: str) -> int:
        """
        Returns signed integer quarter-notches for this frame.
        Positive = scroll up (MOUSEEVENTF_WHEEL with positive mouseData).
        direction: 'UP', 'DOWN', or 'NEUTRAL'.
        """
        if direction == "NEUTRAL":
            self._t0 = self._last = None
            self._acc = 0.0
            return 0
        if self._t0 is None:
            self._t0 = self._last = t
        dt = t - self._last if self._last is not None else 0.0
        self._last = t
        elapsed = t - self._t0
        rate = self.start + (self.vmax - self.start) * min(1.0, elapsed / max(1e-3, self.ramp_s))
        delta = (1 if direction == "UP" else -1) * self.sign * rate * dt * self.speed * 4
        self._acc += delta
        n = int(self._acc)      # truncates toward 0: sign-symmetric
        self._acc -= n
        return n


# ---------------------------------------------------------------------------
# 4 (partial)  Per-stage timing utility
# ---------------------------------------------------------------------------
import time as _time


class StageTimer:
    """Accumulates per-stage wall time and prints fps + per-stage ms every 5 s."""

    def __init__(self, interval_s: float = 5.0) -> None:
        self.interval_s = float(interval_s)
        self.acc: dict = {}
        self.n: int = 0
        self.t0: float = _time.perf_counter()

    def add(self, name: str, dt: float) -> None:
        self.acc[name] = self.acc.get(name, 0.0) + dt

    def tick(self) -> None:
        self.n += 1
        now = _time.perf_counter()
        if now - self.t0 >= self.interval_s:
            fps = self.n / (now - self.t0)
            parts = " ".join(
                f"{k}={1000 * v / self.n:.1f}ms" for k, v in self.acc.items()
            )
            print(f"[perf] fps={fps:.1f} {parts}")
            self.acc = {}
            self.n = 0
            self.t0 = now
