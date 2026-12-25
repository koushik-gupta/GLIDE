"""Reproducible synthetic head-motion comparison. No camera or native input."""
import json
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai" / "src"))
from head.motion import Pointer
from head.pose import INDICES, MODEL, estimate
from tracker import TrackerFrame, LandmarkPoint


def project(t, yaw=0., pitch=0., roll=0., shift=0., noise=None, size=(640, 480)):
    """Independent pinhole projection with optional pixel noise."""
    w, h = size
    x, y, z = np.radians([pitch, -yaw, roll])
    cx, cy, cz = np.cos([x, y, z])
    sx, sy, sz = np.sin([x, y, z])
    rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    xyz = MODEL @ (rz @ ry @ rx).T + (shift, 0, 550)
    pixels = xyz[:, :2] * max(size) / xyz[:, 2:] + np.array(size) / 2
    if noise is not None:
        pixels += noise
    landmarks = [LandmarkPoint(0, 0) for _ in range(468)]
    for idx, uv in zip(INDICES, pixels / size):
        landmarks[idx] = LandmarkPoint(*uv)
    return TrackerFrame(None, w, h, t, face_landmarks=landmarks)


def compare(fps=30):
    """Ten seconds including rest, turn, return, translation and occlusion."""
    rng = np.random.default_rng(731)
    pointers = {name: Pointer(name) for name in ("relative", "absolute")}
    traces = {name: [] for name in pointers}
    errors = []
    for i in range(10 * fps):
        t = i / fps
        yaw = 12 * math.sin(math.pi * (t - 2) / 3) if 2 <= t < 5 else 0.
        shift = 55 * math.sin(math.pi * (t - 5)) if 5 <= t < 6 else 0.
        if 7 <= t < 7.5:
            pose = None
        else:
            if t >= 7.5:
                yaw = -9
            pose = estimate(project(t, yaw, shift=shift, noise=rng.normal(0, .2, (8, 2))))
            if pose is None:
                raise ValueError("unexpected synthetic tracking loss")
            errors.append(abs(pose.yaw - yaw))
        for name, controller in pointers.items():
            traces[name].append(controller.update(pose, t))
    report = {"fps": fps, "yaw_mae_deg": float(np.mean(errors))}
    for name, trace in traces.items():
        def distance(i, j):
            return round(math.dist(trace[i], trace[j]), 6)

        report[name] = {
            "rest_peak": max(distance(i, 0) for i in range(2 * fps)),
            "turn_peak_x": round(max(x for x, y in trace), 6),
            "return_error": distance(6 * fps, 0),
            "recovery_step": distance(math.ceil(7.5 * fps), 7 * fps - 1),
        }
    return report


if __name__ == "__main__":
    print(json.dumps([compare(fps) for fps in (15, 30, 60)], indent=2))
