"""Deterministic, normalized preview motion. No desktop or input dependencies."""
from dataclasses import dataclass
import math
from typing import Optional

from .pose import Pose


@dataclass(frozen=True)
class Settings:
    sensitivity: float = 1.0
    dead_zone: float = .45  # degrees
    smoothing_ms: float = 65
    acceleration: float = .65
    max_gap: float = .20
    max_age: float = .15
    stable_s: float = .20
    gain_x: float = 1.0
    gain_y: float = 1.6
    min_confidence: float = .4

    def __post_init__(self):
        if not all(math.isfinite(x) for x in vars(self).values()) or not (
            .1 <= self.sensitivity <= 5 and 0 <= self.dead_zone <= 5
            and 0 <= self.smoothing_ms <= 500 and 0 <= self.acceleration <= 3
            and 0 < self.max_gap <= 1 and 0 < self.max_age <= 1
            and 0 < self.stable_s <= 2
            and .1 <= self.gain_x <= 5 and .1 <= self.gain_y <= 5
            and 0 <= self.min_confidence <= 1
        ):
            raise ValueError("invalid head tracking settings")


class Pointer:
    """Hold through gaps, clutch and recalibration. Rebase at the current pixel."""

    def __init__(self, mode="absolute", settings=Settings()):
        if mode not in ("relative", "absolute", "bridge"):
            raise ValueError("unknown mapping")
        self.mode = mode
        self.cfg = settings
        self.xy = (.5, .5)
        self.last_t = None
        self.calibrated_span = None
        self.desktop_bounds = None
        self.recenter()

    def recenter(self, state="calibrating"):
        self.state = state
        self.anchor = self.xy
        self.reference = None
        self.seed = None
        self.previous = None
        self.bridge_span = None

    @property
    def quality_cutoff(self):
        # A small dip should not repeatedly disarm an already tracked face.
        threshold = self.cfg.min_confidence
        if self.state == "tracking":
            return round(threshold - min(.05, .125 * threshold), 12)
        return threshold

    def _control_point(self, pose):
        if self.mode != "bridge":
            return pose.yaw, pose.pitch
        # Fixed calibration scale prevents yaw-induced span changes moving
        # the pointer. Convert pixels to equivalent controller units.
        if self.bridge_span is None:
            self.bridge_span = pose.eye_span_px
        return (90 * pose.bridge_x_px / self.bridge_span,
                75 * pose.bridge_y_px / self.bridge_span)

    def update(self, pose: Optional[Pose], now: float, clutch=False):
        cfg = self.cfg
        if clutch:
            self.recenter("clutch")
            return self.xy
        if (pose is None or not math.isfinite(now)
                or not all(map(math.isfinite, vars(pose).values()))
                or not self.quality_cutoff <= pose.confidence <= 1
                or (self.mode == "bridge" and pose.eye_span_px < 32)
                or pose.confidence == 0
                or not 0 <= now - pose.t <= cfg.max_age
                or (self.last_t is not None and pose.t <= self.last_t)):
            if self.mode != "relative" and self.reference is not None:
                self.state = "lost"
                self.previous = None
            else:
                self.recenter("lost")
            return self.xy
        dt = 0 if self.last_t is None else pose.t - self.last_t
        self.last_t = pose.t
        angles = self._control_point(pose)
        if (self.mode != "relative" and self.reference is not None
                and (self.state == "lost" or dt > cfg.max_gap)):
            if dt <= 1.0:
                # Hold the first frame, then ease from the pre-loss filter
                # toward the new pose using the original calibration.
                self.previous = angles
                self.state = "tracking"
                return self.xy
            self.recenter()
        jump = self.previous is not None and math.dist(angles, self.previous) > max(6., 320 * dt)
        if jump and self.desktop_bounds and self.reference is not None:
            # A quick turn between screens can exceed the outlier threshold.
            # Drop this frame and use the normal loss recovery path. This
            # invalidates click targets without making the turn the new neutral.
            self.previous = None
            self.state = "lost"
            return self.xy
        if dt > cfg.max_gap or jump:
            self.recenter()
            angles = self._control_point(pose)
        self.previous = angles
        if self.reference is None:
            self.state = "calibrating"
            if (self.mode == "bridge" and self.calibrated_span is not None
                    and .8 <= self.bridge_span/self.calibrated_span <= 1.25):
                # Rebase on the held cursor after a pause, never reuse the old target.
                self.reference = self.filtered = self.accepted = angles
                self.state = "tracking"
                return self.xy
            if self.seed is None or math.dist(angles, self.seed[1]) > 2:
                self.seed = (pose.t, angles)
            if pose.t - self.seed[0] >= cfg.stable_s:
                self.calibrated_span = self.bridge_span
                self.reference = self.filtered = self.accepted = angles
                self.state = "tracking"
            return self.xy

        # An exponential filter keeps the time constant independent of camera FPS.
        tau = cfg.smoothing_ms / 1000
        alpha = -math.expm1(-dt / tau) if tau else 1.
        self.filtered = tuple(a + alpha * (b - a) for a, b in zip(self.filtered, angles))
        # Track the nearest edge of a moving dead band on each axis. This
        # rejects tremor away from neutral without coupling yaw to pitch.
        def outside(d):
            return math.copysign(max(0., abs(d) - cfg.dead_zone), d)

        step = tuple(outside(a - b) for a, b in zip(self.filtered, self.accepted))
        self.accepted = tuple(a + d for a, d in zip(self.accepted, step))
        gain = cfg.sensitivity
        base = self.anchor
        if self.mode == "relative":
            gain *= 1 + cfg.acceleration * min(1., math.hypot(*step) / dt / 60)
            base = self.xy
        else:
            # Remove the residual band offset when returning to neutral.
            step = tuple(outside(a - b) for a, b in zip(self.accepted, self.reference))
        gains = (gain * cfg.gain_x, gain * cfg.gain_y)
        # Before axis gains and dead bands, half-screen travel is 18° yaw or 12° pitch.
        target = tuple(a + g * d / width for a, g, d, width in zip(base, gains, step, (36., 24.)))
        if self.desktop_bounds is not None:
            # Keep the calibrated monitor unchanged. Beyond each seam, apply
            # one monitor's gain instead of the entire desktop's gain. Do this
            # before clamping so the outermost pixels remain reachable.
            def across(value, bounds):
                lo, hi = bounds
                edge = min(hi, max(lo, value))
                return edge + (value-edge) * (hi-lo)
            target = tuple(map(across, target, self.desktop_bounds))
        target = tuple(min(1., max(0., v)) for v in target)
        length = math.dist(target, self.xy)
        limit = min(.09, 2.5 * dt)
        fraction = min(1., limit / length) if length else 1.
        self.xy = tuple(a + fraction * (b - a) for a, b in zip(self.xy, target))
        return self.xy
