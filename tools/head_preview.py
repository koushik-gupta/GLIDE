"""Preview head control in a private window. No native input client."""
import argparse
from collections import deque
from contextlib import ExitStack, suppress
import csv
from dataclasses import asdict, replace
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time

import cv2
import numpy as np

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai" / "src"))
from head.motion import Pointer, Settings
from head.pose import INDICES, estimate
from tracker import HybridTracker

TITLE = "GLIDE | Head tracking preview"
W, H = 960, 540
HIT_RADIUS_PX = 35
TARGET_DURATION_S = 3.0
SCORE_DELAY_S = 2.0
JITTER_DURATION_S = 10.0
DEFAULT_RESULTS_DIR = Path(__file__).resolve().parents[1] / "results" / "head_tracking"
TARGETS = ((.5, .5), (.18, .5), (.82, .5), (.5, .2), (.5, .8),
           (.18, .2), (.82, .8), (.18, .8), (.82, .2))
MODES = ("absolute", "relative", "bridge", "gaze")


def pixel(point):
    return round(point[0] * (W - 1)), round(point[1] * (H - 1))


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / f"{stem}{suffix}"
    counter = 2
    while candidate.exists():
        candidate = directory / f"{stem}_{counter}{suffix}"
        counter += 1
    return candidate


def _dist_stats(values):
    if not values:
        return {"mean": None, "median": None, "p95": None, "min": None, "max": None}
    arr = np.asarray(values, dtype=np.float64)
    return {
        "mean": round(float(np.mean(arr)), 3),
        "median": round(float(np.median(arr)), 3),
        "p95": round(float(np.percentile(arr, 95)), 3),
        "min": round(float(np.min(arr)), 3),
        "max": round(float(np.max(arr)), 3),
    }


def _rotation_from_ypr(yaw_deg: float, pitch_deg: float, roll_deg: float) -> np.ndarray:
    x, y, z = np.radians([pitch_deg, -yaw_deg, roll_deg])
    cx, cy, cz = np.cos([x, y, z])
    sx, sy, sz = np.sin([x, y, z])
    rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return rz @ ry @ rx


class Trial:
    """Three seconds per target. Score the final second, including lost frames."""

    def __init__(self, now, hit_radius_px=HIT_RADIUS_PX,
                 target_duration_s=TARGET_DURATION_S, score_delay_s=SCORE_DELAY_S):
        self.start = now
        self.index = 0
        self.hit_radius_px = hit_radius_px
        self.target_duration_s = target_duration_s
        self.score_delay_s = score_delay_s
        self.frames = self.valid = self.hits = 0
        self.errors = []
        self._targets = []
        self.motion_samples = []
        self._reset_target(now)

    def _reset_target(self, now):
        self._t_start = now
        self._t_first_hit = None
        self._t_settled = None
        self._ever_in_radius = False
        self._max_overshoot_px = 0.0
        self._lost_in_target = False
        self._scored_frames = 0
        self._scored_valid = 0
        self._scored_frame_hits = 0
        self._scored_pts = []
        self._scored_errs = []

    def _finalize_target(self):
        idx = self.index
        tx, ty = pixel(TARGETS[idx])
        if self._scored_pts:
            arr = np.asarray(self._scored_pts, dtype=np.float64)
            med_x = float(np.median(arr[:, 0]))
            med_y = float(np.median(arr[:, 1]))
            actual_xy = (round(med_x, 1), round(med_y, 1))
            dist_err = round(math.dist((med_x, med_y), (tx, ty)), 2)
            jitter = round(float(np.sqrt(np.mean(np.sum((arr - [med_x, med_y]) ** 2, axis=1)))), 2)
            med_err = round(float(np.median(self._scored_errs)), 2)
            mean_err = round(float(np.mean(self._scored_errs)), 2)
            p95_err = round(float(np.percentile(self._scored_errs, 95)), 2)
            target_hit = med_err <= self.hit_radius_px
        else:
            actual_xy = None
            dist_err = None
            jitter = None
            med_err = None
            mean_err = None
            p95_err = None
            target_hit = False

        self._targets.append({
            "target_index": idx + 1,
            "target_xy": [tx, ty],
            "actual_xy": list(actual_xy) if actual_xy is not None else None,
            "distance_error_px": dist_err,
            "mean_error_px": mean_err,
            "median_error_px": med_err,
            "p95_error_px": p95_err,
            "stability_jitter_px": jitter,
            "time_to_target_s": round(self._t_first_hit - self._t_start, 3) if self._t_first_hit is not None else None,
            "settling_time_s": round(self._t_settled - self._t_start, 3) if self._t_settled is not None else None,
            "overshoot_px": round(self._max_overshoot_px, 2) if self._ever_in_radius else None,
            "tracking_lost": self._lost_in_target,
            "scored_frames": self._scored_frames,
            "valid_frames": self._scored_valid,
            "frame_hits": self._scored_frame_hits,
            "hit": target_hit,
        })

    def sample(self, now, point, pose=None):
        if point is not None and pose is not None and pose.eye_span_px >= 32:
            self.motion_samples.append((pose.yaw, pose.pitch, pose.bridge_x_px, pose.bridge_y_px))
        elapsed = now - self.start
        if elapsed >= self.target_duration_s:
            self._finalize_target()
            self.index += 1
            if self.index == len(TARGETS):
                return True
            self.start = now
            self._reset_target(now)
            return False

        target_px = pixel(TARGETS[self.index])
        if point is None:
            self._lost_in_target = True
            self._t_settled = None
        else:
            pt_px = pixel(point)
            err_now = math.dist(pt_px, target_px)
            if err_now <= self.hit_radius_px:
                if not self._ever_in_radius:
                    self._ever_in_radius = True
                    self._t_first_hit = now
                if self._t_settled is None:
                    self._t_settled = now
            else:
                self._t_settled = None
                if self._ever_in_radius:
                    self._max_overshoot_px = max(self._max_overshoot_px, err_now - self.hit_radius_px)

        if elapsed >= self.score_delay_s:
            self.frames += 1
            self._scored_frames += 1
            if point is not None:
                pt_px = pixel(point)
                err = math.dist(pt_px, target_px)
                self.valid += 1
                self.errors.append(err)
                is_hit = int(err <= self.hit_radius_px)
                self.hits += is_hit
                self._scored_valid += 1
                self._scored_frame_hits += is_hit
                self._scored_pts.append(pt_px)
                self._scored_errs.append(err)
        return False

    def summary(self):
        return dict(scored_frames=self.frames, valid=self.valid, hits=self.hits,
                    median_error_px=float(np.median(self.errors)) if self.errors else None)

    def detailed_summary(self):
        # Central 90% of the trial limits the effect of isolated noisy frames.
        motion = {}
        if len(self.motion_samples) >= 2:
            low, high = np.percentile(self.motion_samples, [5, 95], axis=0)
            motion = dict(zip(("yaw_deg", "pitch_deg", "bridge_x_px", "bridge_y_px"),
                              map(float, np.round(high - low, 2))))
        total_targets = len(self._targets)
        target_hits = sum(1 for t in self._targets if t["hit"])
        jitters = [t["stability_jitter_px"] for t in self._targets if t["stability_jitter_px"] is not None]
        times = [t["time_to_target_s"] for t in self._targets if t["time_to_target_s"] is not None]
        overshoots = [t["overshoot_px"] for t in self._targets if t["overshoot_px"] is not None]
        settles = [t["settling_time_s"] for t in self._targets if t["settling_time_s"] is not None]
        return dict(
            motion_range_p05_p95=motion,
            scored_frames=self.frames,
            valid=self.valid,
            hits=self.hits,
            median_error_px=float(np.median(self.errors)) if self.errors else None,
            mean_error_px=round(float(np.mean(self.errors)), 2) if self.errors else None,
            p95_error_px=round(float(np.percentile(self.errors, 95)), 2) if self.errors else None,
            hit_radius_px=self.hit_radius_px,
            target_duration_s=self.target_duration_s,
            score_window_s=round(self.target_duration_s - self.score_delay_s, 2),
            total_targets=total_targets,
            target_hits=target_hits,
            target_hit_rate_pct=round(100.0 * target_hits / total_targets, 1) if total_targets else None,
            frame_hit_rate_pct=round(100.0 * self.hits / self.frames, 1) if self.frames else None,
            tracking_availability_pct=round(100.0 * self.valid / self.frames, 1) if self.frames else None,
            stationary_jitter_px=round(float(np.median(jitters)), 2) if jitters else None,
            mean_time_to_target_s=round(float(np.mean(times)), 3) if times else None,
            mean_overshoot_px=round(float(np.mean(overshoots)), 2) if overshoots else None,
            mean_settling_time_s=round(float(np.mean(settles)), 3) if settles else None,
            targets=list(self._targets),
        )


class JitterTest:
    """Measure stationary pointer jitter over a fixed duration."""

    def __init__(self, now, duration_s=JITTER_DURATION_S):
        self.start = now
        self.duration_s = duration_s
        self.total_frames = 0
        self.lost_frames = 0
        self._pts = []
        self._yaws = []
        self._pitches = []

    def sample(self, now, point, pose=None):
        self.total_frames += 1
        if point is None:
            self.lost_frames += 1
        else:
            self._pts.append(pixel(point))
        if pose is not None:
            self._yaws.append(pose.yaw)
            self._pitches.append(pose.pitch)
        return (now - self.start) >= self.duration_s

    def elapsed(self, now):
        return max(0.0, now - self.start)

    def summary(self):
        valid = len(self._pts)
        avail = round(100.0 * valid / self.total_frames, 1) if self.total_frames else None
        if valid >= 2:
            arr = np.asarray(self._pts, dtype=np.float64)
            med = np.median(arr, axis=0)
            dists = np.linalg.norm(arr - med, axis=1)
            rms = round(float(np.sqrt(np.mean(dists ** 2))), 3)
            std_x = round(float(np.std(arr[:, 0])), 3)
            std_y = round(float(np.std(arr[:, 1])), 3)
            ptp_x = round(float(np.ptp(arr[:, 0])), 2)
            ptp_y = round(float(np.ptp(arr[:, 1])), 2)
            max_drift = round(float(np.max(dists)), 2)
        else:
            rms = std_x = std_y = ptp_x = ptp_y = max_drift = None
        return {
            "duration_s": self.duration_s,
            "total_frames": self.total_frames,
            "valid_frames": valid,
            "lost_frames": self.lost_frames,
            "tracking_availability_pct": avail,
            "rms_jitter_px": rms,
            "std_x_px": std_x,
            "std_y_px": std_y,
            "peak_to_peak_x_px": ptp_x,
            "peak_to_peak_y_px": ptp_y,
            "max_drift_px": max_drift,
            "yaw_std_deg": round(float(np.std(self._yaws)), 3) if len(self._yaws) >= 2 else None,
            "pitch_std_deg": round(float(np.std(self._pitches)), 3) if len(self._pitches) >= 2 else None,
        }


class StatsTracker:
    """Track rolling and session-wide performance metrics without faking latency."""

    def __init__(self, window=30):
        self._frame_times = deque(maxlen=window)
        self._cursor_times = deque(maxlen=window)
        self.grab_ms = []
        self.facemesh_ms = []
        self.pose_ms = []
        self.cursor_ms = []
        self.age_ms = []
        self.frame_interval_ms = []
        self.mode_stats = {}
        self.tracking_losses = {}
        self.last_grab_ms = 0.0
        self.last_facemesh_ms = 0.0
        self.last_pose_ms = 0.0
        self.last_cursor_ms = 0.0
        self.last_age_ms = 0.0
        self.last_cpu_pct = None
        self.last_rss_mb = None
        self._last_t = None
        self._last_res_t = 0.0
        self._prev_state = None
        self._proc = psutil.Process() if psutil is not None else None
        if self._proc is not None:
            with suppress(Exception):
                self._proc.cpu_percent(interval=None)

    def record(self, now, mode, state, read_ms, facemesh_ms, pose_ms, cursor_ms, age_ms):
        self._frame_times.append(now)
        if state == "tracking":
            self._cursor_times.append(now)
        grab_ms = max(0.0, read_ms - facemesh_ms)
        self.last_grab_ms = grab_ms
        self.last_facemesh_ms = facemesh_ms
        self.last_pose_ms = pose_ms
        self.last_cursor_ms = cursor_ms
        self.last_age_ms = age_ms
        self.grab_ms.append(grab_ms)
        self.facemesh_ms.append(facemesh_ms)
        self.pose_ms.append(pose_ms)
        self.cursor_ms.append(cursor_ms)
        self.age_ms.append(age_ms)
        if self._last_t is not None:
            self.frame_interval_ms.append((now - self._last_t) * 1000.0)
        self._last_t = now

        ms = self.mode_stats.setdefault(mode, {
            "frames": 0, "tracking_frames": 0, "lost_frames": 0,
            "calibrating_frames": 0, "clutch_frames": 0,
            "pose_ms": [], "facemesh_ms": [], "quality": [],
        })
        ms["frames"] += 1
        if state == "tracking":
            ms["tracking_frames"] += 1
        elif state == "lost":
            ms["lost_frames"] += 1
        elif state == "calibrating":
            ms["calibrating_frames"] += 1
        elif state == "clutch":
            ms["clutch_frames"] += 1
        ms["pose_ms"].append(pose_ms)
        ms["facemesh_ms"].append(facemesh_ms)

        if state == "lost" and self._prev_state != "lost":
            self.tracking_losses[mode] = self.tracking_losses.get(mode, 0) + 1
        self._prev_state = state

        if self._proc is not None and (now - self._last_res_t) >= 0.5:
            self._last_res_t = now
            with suppress(Exception):
                self.last_cpu_pct = self._proc.cpu_percent(interval=None)
                self.last_rss_mb = self._proc.memory_info().rss / (1024 * 1024)

    def record_quality(self, mode, quality):
        if mode in self.mode_stats and quality is not None:
            self.mode_stats[mode]["quality"].append(float(quality))

    @property
    def fps(self):
        if len(self._frame_times) < 2:
            return 0.0
        span = self._frame_times[-1] - self._frame_times[0]
        return (len(self._frame_times) - 1) / span if span > 0 else 0.0

    @property
    def cursor_hz(self):
        if len(self._cursor_times) < 2:
            return 0.0
        span = self._cursor_times[-1] - self._cursor_times[0]
        return (len(self._cursor_times) - 1) / span if span > 0 else 0.0

    def summary(self):
        modes = {}
        for mode, ms in self.mode_stats.items():
            frames = ms["frames"]
            modes[mode] = {
                "frames": frames,
                "tracking_frames": ms["tracking_frames"],
                "lost_frames": ms["lost_frames"],
                "calibrating_frames": ms["calibrating_frames"],
                "clutch_frames": ms["clutch_frames"],
                "tracking_availability_pct": round(100.0 * ms["tracking_frames"] / frames, 1) if frames else None,
                "loss_events": self.tracking_losses.get(mode, 0),
                "pose_ms": _dist_stats(ms["pose_ms"]),
                "facemesh_ms": _dist_stats(ms["facemesh_ms"]),
                "quality": _dist_stats(ms["quality"]),
            }
        intervals = self.frame_interval_ms
        mean_fps = round(1000.0 / float(np.mean(intervals)), 2) if intervals and np.mean(intervals) > 0 else None
        return {
            "mean_fps": mean_fps,
            "frame_interval_ms": _dist_stats(intervals),
            "camera_grab_ms": _dist_stats(self.grab_ms),
            "facemesh_ms": _dist_stats(self.facemesh_ms),
            "head_pose_ms": _dist_stats(self.pose_ms),
            "cursor_mapping_ms": _dist_stats(self.cursor_ms),
            "frame_age_ms": _dist_stats(self.age_ms),
            "last_cpu_percent": round(self.last_cpu_pct, 1) if self.last_cpu_pct is not None else None,
            "last_rss_mb": round(self.last_rss_mb, 1) if self.last_rss_mb is not None else None,
            "tracking_loss_events": dict(self.tracking_losses),
            "per_mode": modes,
        }


def draw(mode, state, pose, xy, trial, message):
    canvas = np.full((H, W, 3), (32, 24, 18), np.uint8)
    for x in range(0, W, 60):
        cv2.line(canvas, (x, 0), (x, H), (48, 39, 32))
    for y in range(0, H, 60):
        cv2.line(canvas, (0, y), (W, y), (48, 39, 32))
    if trial:
        target = pixel(TARGETS[trial.index])
        cv2.circle(canvas, target, trial.hit_radius_px, (70, 190, 255), 2, cv2.LINE_AA)
        cv2.circle(canvas, target, 3, (70, 190, 255), -1)
    if xy is not None:
        color = (175, 245, 100) if state == "tracking" else (140, 140, 140)
        cv2.circle(canvas, pixel(xy), 10, color, -1, cv2.LINE_AA)
        cv2.circle(canvas, pixel(xy), 15, color, 1, cv2.LINE_AA)
    labels = [(28, f"GLIDE   /   {mode.upper()}   /   {state.upper()}   /   PREVIEW ONLY"),
              (H - 38, message),
              (H - 12, "B bridge  M mode  C center  R neutral  SPACE clutch  +/- sens  [] vert  T trial  J jitter  Q quit")]
    if pose:
        labels.append((54, f"Yaw {pose.yaw:+5.1f}    Pitch {pose.pitch:+5.1f}    "
                       f"Roll {pose.roll:+5.1f}    Quality {pose.confidence:.2f}"))
    for y, label in labels:
        cv2.putText(canvas, label, (18, y), cv2.FONT_HERSHEY_SIMPLEX,
                    .55, (235, 239, 240), 1, cv2.LINE_AA)
    return canvas


def draw_camera_debug(frame, pose, state, mode="absolute"):
    if frame is None or frame.frame_bgr is None:
        cam = np.full((H, 640, 3), (20, 20, 24), np.uint8)
        cv2.putText(cam, "NO CAMERA FRAME", (180, H // 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (60, 80, 240), 2, cv2.LINE_AA)
        return cam
    cam = frame.frame_bgr.copy()
    h, w = cam.shape[:2]
    lms = frame.face_landmarks
    if lms is not None and len(lms) > max(INDICES):
        for idx in INDICES:
            pt = (round(lms[idx].x * w), round(lms[idx].y * h))
            color = (0, 255, 255) if idx == 1 else (90, 220, 120)
            radius = 5 if idx == 1 else 3
            cv2.circle(cam, pt, radius, color, -1, cv2.LINE_AA)
        origin = lms[168 if mode == "bridge" else 1]
        axis_origin = (round(origin.x * w), round(origin.y * h))
        if mode == "bridge":
            cv2.circle(cam, axis_origin, 9, (0, 255, 255), 2, cv2.LINE_AA)
        if pose is not None:
            center = (round(pose.center_x * w), round(pose.center_y * h))
            cv2.circle(cam, center, 4, (255, 100, 220), 2, cv2.LINE_AA)
            rot = _rotation_from_ypr(pose.yaw, pose.pitch, pose.roll)
            axis_len = max(45.0, min(w, h) * 0.14)
            axes = [
                (np.array([axis_len, 0, 0]), (60, 70, 255), "X"),
                (np.array([0, axis_len, 0]), (70, 240, 90), "Y"),
                (np.array([0, 0, -axis_len]), (255, 170, 60), "Z"),
            ]
            for vec, color, label in axes:
                p_rot = rot @ vec
                end = (round(axis_origin[0] + p_rot[0]), round(axis_origin[1] + p_rot[1]))
                cv2.line(cam, axis_origin, end, color, 2, cv2.LINE_AA)
                cv2.putText(cam, label, end, cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
    if pose is None or state == "lost":
        cv2.rectangle(cam, (0, 0), (w, 42), (30, 30, 200), -1)
        cv2.putText(cam, "TRACKING LOST", (16, 29),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255), 2, cv2.LINE_AA)
    scale = H / float(h)
    return cv2.resize(cam, (round(w * scale), H), interpolation=cv2.INTER_LINEAR)


def draw_debug_view(frame, mode, state, pose, xy, trial, jitter, message, stats, settings, now):
    cam = draw_camera_debug(frame, pose, state, mode)
    canvas = draw(mode, state, pose, xy, trial, message)
    px_text = f"({pixel(xy)[0]}, {pixel(xy)[1]})" if xy is not None else "(--, --)"
    lines = [
        f"Mode: {mode.upper()}  State: {state.upper()}",
        f"FPS: {stats.fps:4.1f}  Cursor: {stats.cursor_hz:4.1f} Hz  Pos: {px_text}",
        f"Grab: {stats.last_grab_ms:4.1f}ms  Mesh: {stats.last_facemesh_ms:4.1f}ms  Pose: {stats.last_pose_ms:4.2f}ms",
        f"Map: {stats.last_cursor_ms:4.2f}ms  Age: {stats.last_age_ms:4.1f}ms",
        f"Sens: {settings.sensitivity:.2f}  Gx/Gy: {settings.gain_x:.2f}/{settings.gain_y:.2f}  DZ: {settings.dead_zone:.2f}deg",
        f"Smooth: {settings.smoothing_ms:.0f}ms  Accel: {settings.acceleration:.2f}  Cal: {settings.stable_s:.2f}s  Conf: {settings.min_confidence:.2f}",
    ]
    if stats.last_cpu_pct is not None:
        lines.append(f"CPU: {stats.last_cpu_pct:4.1f}%  RAM: {stats.last_rss_mb:5.1f} MB")
    if jitter is not None:
        lines.append(f"JITTER TEST: {jitter.elapsed(now):.1f}/{jitter.duration_s:.0f}s  (hold still)")
    # Leave the upper target row clear during accuracy trials.
    y0 = 300 if trial and TARGETS[trial.index][1] < .5 else 84
    for i, line in enumerate(lines):
        cv2.putText(canvas, line, (18, y0 + i * 20), cv2.FONT_HERSHEY_SIMPLEX,
                    0.46, (195, 225, 220), 1, cv2.LINE_AA)
    return np.hstack([cam, canvas])


def close_preview():
    # The OS close button can destroy the window before the final cleanup.
    with suppress(cv2.error):
        cv2.destroyWindow(TITLE)


def run(args):
    from gaze_mouse import GazeExtractor

    debug = bool(getattr(args, "debug", False))
    gain_x = float(getattr(args, "gain_x", 1.0))
    gain_y = float(getattr(args, "gain_y", Settings.gain_y))
    calibration_s = float(getattr(args, "calibration_s", 0.20))
    min_confidence = float(getattr(args, "min_confidence", 0.40))
    results_dir = getattr(args, "results_dir", None)
    if results_dir is None and debug:
        results_dir = str(DEFAULT_RESULTS_DIR)

    settings = Settings(
        sensitivity=args.sensitivity,
        dead_zone=args.dead_zone,
        smoothing_ms=args.smoothing_ms,
        acceleration=args.acceleration,
        stable_s=calibration_s,
        gain_x=gain_x,
        gain_y=gain_y,
        min_confidence=min_confidence,
    )
    modes = MODES if args.compare_gaze else MODES[:-1]
    mode = args.mode
    pointer = Pointer() if mode == "gaze" else Pointer(mode, settings)
    gaze = GazeExtractor(W, H) if args.compare_gaze else None
    clutch = False
    trial = None
    jitter = None
    stats = StatsTracker()
    trial_reports = []
    jitter_reports = []
    message = ("Look around the preview to calibrate gaze before pressing T." if gaze and mode == "gaze"
               else "Move the bridge between your eyes gently. B compares with absolute." if mode == "bridge"
               else "Turn your head to move the dot. Press T for the nine-target trial.")

    session_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    trace_path = None
    summary_path = None
    if args.trace:
        trace_path = Path(args.trace)
    elif results_dir:
        trace_path = unique_path(Path(results_dir), f"head_session_{session_stamp}", ".csv")
        summary_path = unique_path(Path(results_dir), f"head_summary_{session_stamp}", ".json")

    with ExitStack() as stack:
        log = None
        if trace_path is not None:
            log = csv.writer(stack.enter_context(open(trace_path, "x", newline="", encoding="utf8")))
            log.writerow(
                "seconds,mode,state,yaw,pitch,roll,quality,center_x,center_y,x,y,target,sensitivity,gain_x,gain_y,quality_cutoff,"
                "read_ms,facemesh_ms,pose_ms,cursor_ms,age_ms,bridge_x_px,bridge_y_px,eye_span_px".split(",")
            )
        tracker = HybridTracker(camera_index=args.camera, enable_hands=False,
                                refine_landmarks=args.compare_gaze)
        stack.callback(tracker.stop)
        if not tracker.start():
            raise RuntimeError("Camera unavailable. Close other camera apps and check permissions.")
        cv2.namedWindow(TITLE, cv2.WINDOW_AUTOSIZE)
        stack.callback(close_preview)
        start = time.perf_counter()
        try:
            while True:
                t_read0 = time.perf_counter()
                frame = tracker.read_with_status(flip_horizontal=True)
                t_read1 = time.perf_counter()
                # Retain low scores for diagnostics. Pointer owns the live gate.
                pose = estimate(frame, args.focal_px, min_confidence=0.)
                cutoff = pointer.quality_cutoff if mode != "gaze" else ""
                t_pose1 = time.perf_counter()
                now = t_pose1
                if mode == "gaze":
                    g = gaze.extract(frame.face_landmarks, frame.capture_t, frame.frame_w,
                                     frame.frame_h) if frame.is_usable else None
                    xy = None
                    if (g and not g.is_blink and 0 <= now - frame.capture_t <= settings.max_age
                            and math.isfinite(g.gaze_x) and math.isfinite(g.gaze_y)):
                        xy = (g.gaze_x / (W - 1), g.gaze_y / (H - 1))
                    state = "tracking" if xy else "lost"
                else:
                    xy = pointer.update(pose, now, clutch)
                    state = pointer.state
                t_map1 = time.perf_counter()

                read_ms = (t_read1 - t_read0) * 1000.0
                facemesh_ms = frame.age_s * 1000.0 if frame.is_usable else 0.0
                pose_ms = (t_pose1 - t_read1) * 1000.0
                cursor_ms = (t_map1 - t_pose1) * 1000.0
                age_ms = max(0.0, (now - frame.capture_t) * 1000.0) if frame.is_usable else 0.0
                stats.record(now, mode, state, read_ms, facemesh_ms, pose_ms, cursor_ms, age_ms)
                stats.record_quality(mode, pose.confidence if pose else None)

                active_point = xy if state == "tracking" else None
                if trial and trial.sample(now, active_point, pose):
                    report = trial.detailed_summary()
                    trial_reports.append(dict(mode=mode, settings=asdict(settings), **report))
                    print(json.dumps(dict(event="trial", mode=mode, sensitivity=settings.sensitivity,
                                          motion_range_p05_p95=report["motion_range_p05_p95"],
                                          target_hits=report["target_hits"],
                                          total_targets=report["total_targets"],
                                          target_hit_rate_pct=report["target_hit_rate_pct"],
                                          frame_hits=report["hits"],
                                          scored_frames=report["scored_frames"],
                                          median_error_px=report["median_error_px"])))
                    message = (f"Targets {report['target_hits']}/{report['total_targets']} "
                               f"({report['target_hit_rate_pct']}%)  Frames {trial.hits}/{trial.frames}  "
                               f"Med err {report['median_error_px']} px")
                    trial = None

                if jitter and jitter.sample(now, active_point, pose):
                    jrep = jitter.summary()
                    jitter_reports.append(dict(mode=mode, settings=asdict(settings), **jrep))
                    print(json.dumps(dict(event="jitter", mode=mode, **jrep)))
                    message = (f"Jitter RMS {jrep['rms_jitter_px']} px  "
                               f"Avail {jrep['tracking_availability_pct']}%  "
                               f"Max drift {jrep['max_drift_px']} px")
                    jitter = None

                if log:
                    values = (pose.yaw, pose.pitch, pose.roll, pose.confidence,
                              pose.center_x, pose.center_y) if pose else ("",) * 6
                    log.writerow([
                        now - start, mode, state, *values, *(xy or ("", "")),
                        trial.index if trial else "", settings.sensitivity, settings.gain_x, settings.gain_y, cutoff,
                        round(read_ms, 3), round(facemesh_ms, 3),
                        round(pose_ms, 3), round(cursor_ms, 3), round(age_ms, 3),
                        *((pose.bridge_x_px, pose.bridge_y_px, pose.eye_span_px) if pose else ("",)*3),
                    ])
                hint = (f"Target {trial.index + 1}/9   Hold inside the ring" if trial
                        else f"Stationary test {jitter.elapsed(now):.1f}/{jitter.duration_s:.0f}s - hold still" if jitter
                        else message)
                if not frame.is_usable:
                    hint = frame.status + " - waiting for camera"
                elif state == "calibrating":
                    hint = "Hold still facing forward to set neutral."
                elif state == "lost":
                    hint = "Tracking lost. Face the camera and hold still."
                view = (draw_debug_view(frame, mode, state, pose, xy, trial, jitter, hint, stats, settings, now)
                        if debug else draw(mode, state, pose, xy, trial, hint))
                cv2.imshow(TITLE, view)
                key = cv2.waitKey(1) & 255
                if key in (27, ord("q")) or cv2.getWindowProperty(TITLE, cv2.WND_PROP_VISIBLE) < 1:
                    break
                if key == ord("t"):
                    if state == "tracking":
                        trial = Trial(now)
                        jitter = None
                    continue
                if key == ord("j"):
                    if state == "tracking":
                        jitter = JitterTest(now)
                        trial = None
                    continue
                if key == ord("b"):
                    mode = "absolute" if mode == "bridge" else "bridge"
                elif key == ord("m"):
                    mode = modes[(modes.index(mode) + 1) % len(modes)]
                elif key == ord(" ") and mode != "gaze":
                    clutch = not clutch
                    message = "Return to neutral, then press SPACE." if clutch else "Hold still."
                    continue
                elif key in (43, 61, 45, ord("["), ord("]")) and mode != "gaze":
                    field = "gain_y" if key in (ord("["), ord("]")) else "sensitivity"
                    gain = getattr(settings, field) + (-.1 if key in (45, ord("[")) else .1)
                    settings = replace(settings, **{field: max(.1, min(5., round(gain, 2)))})
                    trial, jitter = None, None
                    pointer.cfg = settings
                    pointer.recenter()
                    message = f"Sensitivity {settings.sensitivity:.2f}   Vertical {settings.gain_y:.2f}"
                    continue
                elif key in (ord("c"), ord("C")) and mode != "gaze":
                    # Start a fresh calibration at the centre, keeping the current settings.
                    pointer = Pointer(mode, settings)
                    trial, jitter, clutch = None, None, False
                    message = "Pointer centered."
                    continue
                elif key != ord("r"):
                    continue
                trial, jitter, clutch = None, None, False
                if mode == "gaze":
                    gaze = GazeExtractor(W, H)
                    message = "Look around the preview to calibrate gaze before pressing T."
                else:
                    if key == ord("r"):
                        pointer.recenter()
                    else:
                        pointer = Pointer(mode, settings)
                    message = f"Sensitivity {settings.sensitivity:.2f}. Press T for 9-target, J for 10s jitter."
        finally:
            if summary_path is not None:
                payload = {
                    "timestamp": session_stamp,
                    "canvas_px": [W, H],
                    "settings": asdict(settings),
                    "compare_gaze": bool(args.compare_gaze),
                    "focal_px": args.focal_px,
                    "trace_file": str(trace_path) if trace_path else None,
                    "performance": stats.summary(),
                    "trials": trial_reports,
                    "jitter_tests": jitter_reports,
                }
                with open(summary_path, "x", encoding="utf8") as fh:
                    json.dump(payload, fh, indent=2)
                print(json.dumps({"event": "summary_saved", "summary_file": str(summary_path),
                                  "trace_file": str(trace_path)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--mode", choices=MODES, default="absolute")
    parser.add_argument("--compare-gaze", action="store_true", help="Enable iris comparison")
    parser.add_argument("--debug", action="store_true",
                        help="Show side-by-side camera landmarks, orientation axes, stats, and auto-save results")
    parser.add_argument("--sensitivity", type=float, default=1.)
    parser.add_argument("--gain-x", type=float, default=1.)
    parser.add_argument("--gain-y", type=float, default=Settings.gain_y)
    parser.add_argument("--dead-zone", type=float, default=.45)
    parser.add_argument("--smoothing-ms", type=float, default=65)
    parser.add_argument("--acceleration", type=float, default=.65)
    parser.add_argument("--calibration-s", type=float, default=.20)
    parser.add_argument("--min-confidence", type=float, default=.40)
    parser.add_argument("--focal-px", type=float, help="Calibrated camera focal length in pixels")
    parser.add_argument("--trace", help="New CSV file for pose and virtual pointer metrics")
    parser.add_argument("--results-dir", help="Directory for unique timestamped CSV and JSON session logs")
    args = parser.parse_args()
    if args.mode == "gaze":
        args.compare_gaze = True
    try:
        run(args)
    except (RuntimeError, OSError, ValueError, cv2.error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
