"""Hand pointing experiment. All output is normalized and virtual."""
from dataclasses import dataclass
import math

import numpy as np

from gaze_mouse import OneEuroFilter2D, PALM_CENTROID_LM


MODES = ("tip", "pip", "mcp", "palm", "weighted")


@dataclass(frozen=True)
class Settings:
    sensitivity: float = 1.
    gain_x: float = 1.
    gain_y: float = 1.
    smoothing_ms: float = 90.
    acceleration: float = .35
    dead_zone: float = .015
    pinch_ratio: float = .28

    def __post_init__(self):
        if not (.1 <= self.sensitivity <= 4 and .1 <= self.gain_x <= 4
                and .1 <= self.gain_y <= 4 and 5 <= self.smoothing_ms <= 500
                and 0 <= self.acceleration <= 2 and 0 <= self.dead_zone <= .12
                and .1 <= self.pinch_ratio <= .4):
            raise ValueError("Hand settings outside supported range")


def reference(points, mode):
    if mode == "palm":
        return points[list(PALM_CENTROID_LM), :2].mean(axis=0)
    if mode == "weighted":
        return np.array([.2, .3, .5]) @ points[6:9, :2]
    return points[{"tip": 8, "pip": 6, "mcp": 5}[mode], :2]


def geometry(frame, mode):
    """Use visible control anchors even when peripheral fingers leave the frame."""
    lm = frame.hand_landmarks
    if not frame.is_usable:
        return None, "camera frame unavailable"
    if not lm or len(lm) != 21:
        return None, "no hand detected"
    w, h = frame.frame_w, frame.frame_h
    pts = np.array([(p.x, p.y, p.z) for p in lm], dtype=float)
    if not np.isfinite(pts).all() or np.any((pts[:, :2] < -.15) | (pts[:, :2] > 1.15)):
        return None, "invalid landmarks"
    visible = ((pts[:, :2] >= 0) & (pts[:, :2] <= 1)).all(axis=1)
    required = {"tip": [8], "pip": [6], "mcp": [5], "weighted": [6, 7, 8],
                "palm": list(PALM_CENTROID_LM)}[mode]
    if not visible[required].all():
        return None, "pointer landmark outside frame"
    if not visible[[0, 5, 9]].all() or visible.sum() < 12:
        return None, "insufficient palm visibility"
    pts *= (w, h, w)
    axial = math.dist(pts[0, :2], pts[9, :2])
    width = math.dist(pts[5, :2], pts[17, :2])
    scale = .65 * axial + .35 * width if visible[17] else axial
    if axial < 12 or (visible[17] and width < 12) or not .04*w <= scale <= .45*w:
        return None, "invalid palm size"
    return (pts, scale, bool(visible[[4, 5, 6, 8, 12]].all())), ""


class Pinch:
    """Require a visible open hand before each simulated thumb-index click."""
    def __init__(self):
        self.state = "open to arm"
        self.since = None

    def update(self, t, distance, clear, threshold):
        if self.state in ("open to arm", "held"):
            if distance < 1.6 * threshold:
                self.since = None
            elif self.since is None:
                self.since = t
            elif t - self.since >= .10:
                self.state, self.since = "ready", None
        elif not clear or distance > threshold * (1.12 if self.state == "closing" else 1.):
            self.state, self.since = "ready", None
        elif self.since is None:
            self.state, self.since = "closing", t
        elif t - self.since >= .06:
            self.state, self.since = "held", None
            return True
        return False


class HandPointer:
    def __init__(self, mode="pip", settings=Settings()):
        if mode not in MODES:
            raise ValueError("Unknown hand mode")
        self.mode, self.cfg = mode, settings
        self.xy = (.5, .5)
        self.precision = False
        self.last = None
        self.reset()

    def reset(self, center=False):
        if center:
            self.xy = (.5, .5)
        self.state = "calibrating"
        self.samples = []
        self.filters = [OneEuroFilter2D(fc_min=1000 / (2 * math.pi * self.cfg.smoothing_ms))
                        for _ in range(21)]
        self.pinch = Pinch()
        self.points = self.raw = self.filtered = self.scale = self.side = None
        self.radius = self.distance = None
        self.clicked = False

    def lose(self, reason):
        self.loss_reason = reason
        self.state = "lost"
        self.pinch = Pinch()
        self.raw = self.filtered = self.points = self.distance = None
        self.samples.clear()

    def update(self, frame, now, clutch=False):
        self.clicked = False
        self.loss_reason = ""
        self.blocker = "unavailable"
        self.depth_gap = None
        if clutch:
            if self.state != "clutch":
                self.reset()
                self.state = "clutch"
            return
        t = frame.capture_t
        dt = 0 if self.last is None else t - self.last
        data, reason = geometry(frame, self.mode)
        if data is None or not 0 <= now - t <= .15 or (self.last is not None and dt <= 0):
            self.lose(reason or "stale or repeated frame")
            return
        pts, scale, pinch_visible = data
        if self.side is not None and self.side != frame.hand_ness and dt <= .35:
            self.lose("hand identity changed")
            return
        if dt > .35:
            self.reset()
        if self.scale is not None and not .6 < scale / self.scale < 1.6:
            self.lose("palm scale jump")
            return
        raw = reference(pts, self.mode)
        if self.raw is not None and math.dist(raw, self.raw) > scale * max(.45, 8 * dt):
            self.lose("pointer jump")
            return
        recovery = self.state == "lost" or dt > .16
        self.side, self.last, self.raw = frame.hand_ness, t, raw
        alpha = -math.expm1(-dt / .25)
        self.scale = scale if self.scale is None else self.scale + alpha * (scale - self.scale)
        if recovery:
            self.pinch = Pinch()
            self.samples.clear()
            for f in self.filters:
                f.reset()
        filtered = pts.copy()
        for i, f in enumerate(self.filters):
            filtered[i, :2] = f.filter(*pts[i, :2], t, self.scale)[:2]
        if self.points is not None and not recovery:
            filtered[:, 2] = self.points[:, 2] + (-math.expm1(-dt / .06)) * (
                pts[:, 2] - self.points[:, 2])
        self.points = filtered
        self.filtered = reference(filtered, self.mode)
        # Depth is estimated from a single image. Limit its effect on contact
        # distance and reject clear depth separation independently.
        dx, dy, dz = (filtered[4] - filtered[8]) / self.scale
        self.depth_gap = abs(float(dz))
        self.distance = math.hypot(dx, dy, .5 * dz)
        if self.radius is None:
            self.state = "calibrating"
            if self.samples and math.dist(raw, self.samples[0][1]) > .14 * self.scale:
                self.samples.clear()
            self.samples.append((t, raw))
            if len(self.samples) < 5 or t - self.samples[0][0] < .55:
                return
            samples = np.array([v for _, v in self.samples])
            noise = np.linalg.norm(samples - np.median(samples, axis=0), axis=1)
            self.radius = max(self.cfg.dead_zone, min(.06, np.percentile(noise, 85) / self.scale))
            self.samples.clear()
            recovery = True
        self.state = "tracking"
        if recovery:
            self.anchor = self.filtered.copy()
            return

        # Reject a fist or ambiguous pinch and require a bent or extended index,
        # with a visible segment on either side of its middle joint.
        a, b = filtered[5] - filtered[6], filtered[8] - filtered[6]
        lengths = np.linalg.norm(a), np.linalg.norm(b)
        if not pinch_visible:
            self.blocker = "pinch landmarks outside frame"
        elif self.depth_gap > .45:
            self.blocker = "depth"
        elif min(lengths) <= .07 * self.scale or a @ b >= .5 * math.prod(lengths):
            self.blocker = "index angle"
        elif math.dist(filtered[4], filtered[12]) <= .4 * self.scale:
            self.blocker = "middle finger"
        else:
            self.blocker = ""
        previous = self.pinch.state
        if pinch_visible:
            self.clicked = self.pinch.update(t, self.distance, not self.blocker, self.cfg.pinch_ratio)
        else:
            self.pinch = Pinch()
        # Discard motion from curling and unfolding instead of replaying it.
        if self.pinch.state in ("closing", "held") or previous in ("closing", "held"):
            self.anchor = self.filtered.copy()
            return
        delta = (self.filtered - self.anchor) / self.scale
        length = np.linalg.norm(delta)
        if length <= self.radius:
            return
        step = delta * (1 - self.radius / length)
        self.anchor += step * self.scale
        speed = np.linalg.norm(step) / dt
        gain = self.cfg.sensitivity * (1 + self.cfg.acceleration * min(1., speed / 3))
        if self.precision:
            gain = .4 * self.cfg.sensitivity
        movement = step * (self.cfg.gain_x / 2.4, self.cfg.gain_y / 1.65) * gain
        movement *= min(1., min(.10, dt * 2.5) / max(1e-9, np.linalg.norm(movement)))
        self.xy = tuple(map(float, np.clip(self.xy + movement, 0., 1.)))
