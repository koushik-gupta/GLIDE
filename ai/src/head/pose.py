"""Pose from mirrored image coordinates. Positive yaw points right, pitch down."""
from dataclasses import dataclass
from math import atan2, degrees, hypot, isfinite

import cv2
import numpy as np


# FaceMesh nose, chin, outer eye corners, lip corners, bridge and forehead.
# Approximate rigid reference in mm, x right, y down, nose towards the camera.
INDICES = (1, 152, 33, 263, 61, 291, 168, 10)
MODEL = np.array([
    [0, 0, 0], [0, 69, 51], [-45, -30, 37], [45, -30, 37],
    [-29, 28, 29], [29, 28, 29], [0, -31, 17], [0, -83, 43],
], dtype=np.float64)


@dataclass(frozen=True)
class Pose:
    t: float
    yaw: float
    pitch: float
    roll: float
    confidence: float
    center_x: float
    center_y: float
    bridge_x_px: float = 0.
    bridge_y_px: float = 0.
    eye_span_px: float = 0.


def estimate(frame, focal_px=None, *, min_confidence=.4):
    """Return None for missing, degenerate or inconsistent face geometry."""
    if not 0 <= min_confidence <= 1:
        raise ValueError("invalid minimum confidence")
    points = frame.face_landmarks
    w, h = frame.frame_w, frame.frame_h
    if (not frame.is_usable or points is None or len(points) <= max(INDICES)
            or not isfinite(frame.capture_t)):
        return None
    f = float(max(w, h) if focal_px is None else focal_px)
    if not isfinite(f) or f <= 0:
        raise ValueError("focal length must be finite and positive")
    uv = np.array([(points[i].x, points[i].y) for i in INDICES], dtype=np.float64)
    if not np.isfinite(uv).all() or np.any((uv < 0) | (uv > 1)):
        return None
    center = uv.mean(axis=0)
    uv *= (w, h)
    span = np.linalg.norm(uv[3] - uv[2])
    if span < 32 or uv[2, 0] >= uv[3, 0] or uv[1, 1] <= uv[7, 1]:
        return None
    camera = np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1.]])
    try:
        ok, r, v = cv2.solvePnP(MODEL, uv, camera, None, flags=cv2.SOLVEPNP_SQPNP)
        if not ok:
            return None
        r, v = cv2.solvePnPRefineLM(MODEL, uv, camera, None, r, v)
        rotation = cv2.Rodrigues(r)[0]
        projected = cv2.projectPoints(MODEL, r, v, camera, None)[0].reshape(-1, 2)
    except cv2.error:
        return None
    if (not np.isfinite(rotation).all() or not np.isfinite(projected).all()
            or not np.isfinite(v).all() or v[2, 0] <= 100):
        return None
    rms = np.sqrt(np.mean(np.sum((uv - projected) ** 2, axis=1)))
    # Geometric quality score, not a calibrated probability.
    quality = max(0., 1. - float(rms / span) / .20)
    yaw = degrees(atan2(rotation[2, 0], hypot(rotation[0, 0], rotation[1, 0])))
    pitch = degrees(atan2(rotation[2, 1], rotation[2, 2]))
    roll = degrees(atan2(rotation[1, 0], rotation[0, 0]))
    if abs(yaw) > 60 or abs(pitch) > 50 or abs(roll) > 50 or quality < min_confidence:
        return None
    return Pose(frame.capture_t, yaw, pitch, roll, quality, *map(float, center),
                *map(float, uv[INDICES.index(168)]), float(span))
