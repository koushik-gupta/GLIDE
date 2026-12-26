# File: ai/src/tracker.py
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, List, Optional

# cv2, mediapipe, and numpy are heavy runtime dependencies that also require a
# working camera stack. We import them lazily inside HybridTracker so that
# lightweight modules (classifier.py, gestures.py, tests) can do:
#
#   from tracker import FrameResult, Landmark, normalize_landmarks
#
# without triggering camera/MediaPipe initialisation.
# The TYPE_CHECKING guard lets type-checkers know the type without a runtime import.
if TYPE_CHECKING:
    import numpy as np


@dataclass
class LandmarkPoint:
    x: float
    y: float
    z: float = 0.0
    visibility: float = 1.0


class FrameStatus:
    """Explicit camera & vision frame acquisition states (D1)."""
    OK                      = "OK"
    NO_FRAME_AVAILABLE      = "NO_FRAME_AVAILABLE"
    INVALID_FRAME           = "INVALID_FRAME"
    CAMERA_DISCONNECTED     = "CAMERA_DISCONNECTED"
    CAMERA_READ_EXCEPTION   = "CAMERA_READ_EXCEPTION"
    CAMERA_PROCESSING_STALL = "CAMERA_PROCESSING_STALL"
    NO_HAND_DETECTED        = "NO_HAND_DETECTED"


@dataclass
class TrackerFrame:
    """Container for a single captured frame and its MediaPipe detections."""

    frame_bgr:       Optional[Any]             # Optional[np.ndarray]
    frame_w:         int
    frame_h:         int
    capture_t:       float
    hand_landmarks:  Optional[List[LandmarkPoint]] = None
    hand_ness:       str = "Right"
    face_landmarks:  Optional[List[LandmarkPoint]] = None
    raw_hand_result: Any = field(default=None, repr=False)
    raw_face_result: Any = field(default=None, repr=False)
    status:          str = FrameStatus.OK
    error:           str = ""
    age_s:           float = 0.0

    @property
    def is_usable(self) -> bool:
        return (
            self.status == FrameStatus.OK
            and self.frame_w > 0
            and self.frame_h > 0
        )

    @property
    def detailed_state(self) -> str:
        if self.status != FrameStatus.OK:
            return self.status
        if self.hand_landmarks is None or len(self.hand_landmarks) < 21:
            return FrameStatus.NO_HAND_DETECTED
        return FrameStatus.OK


class HybridTracker:
    """
    Unified MediaPipe Hands + FaceMesh (with Iris refinement) tracker.
    Captures monotonic `capture_t` immediately upon frame grab before inference.
    """

    def __init__(
        self,
        camera_index: int = 0,
        width: int = 640,
        height: int = 480,
        fps: int = 30,
        max_hands: int = 1,
        min_hand_detection_confidence: float = 0.6,
        min_hand_tracking_confidence: float = 0.6,
        min_face_detection_confidence: float = 0.6,
        min_face_tracking_confidence: float = 0.6,
        enable_face: bool = True,
        enable_hands: bool = True,
        refine_landmarks: bool = True,
        hand_edge_padding: bool = False,
    ) -> None:
        # Lazy imports — only needed when camera tracking is actually used
        import cv2 as _cv2
        import mediapipe as _mp
        import numpy as _np   # noqa: F401 (kept for submodules)
        self._cv2 = _cv2
        self._np  = _np

        self.camera_index = int(camera_index)
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.enable_face = bool(enable_face)
        self.enable_hands = bool(enable_hands)
        self.hand_edge_padding = hand_edge_padding

        self.cap: Optional[Any] = None   # cv2.VideoCapture
        self._mp_hands = _mp.solutions.hands
        self._mp_face  = _mp.solutions.face_mesh

        self.hands = (
            self._mp_hands.Hands(
                static_image_mode=False,
                max_num_hands=max_hands,
                model_complexity=1,
                min_detection_confidence=min_hand_detection_confidence,
                min_tracking_confidence=min_hand_tracking_confidence,
            )
            if self.enable_hands
            else None
        )

        self.face_mesh = (
            self._mp_face.FaceMesh(
                static_image_mode=False,
                max_num_faces=1,
                refine_landmarks=refine_landmarks,  # Required for iris landmarks 468..477
                min_detection_confidence=min_face_detection_confidence,
                min_tracking_confidence=min_face_tracking_confidence,
            )
            if self.enable_face
            else None
        )

    def start(self) -> bool:
        import cv2 as _cv2
        if self.cap is not None and self.cap.isOpened():
            return True
        self.cap = _cv2.VideoCapture(self.camera_index, _cv2.CAP_DSHOW)
        if not self.cap.isOpened():
            self.cap = _cv2.VideoCapture(self.camera_index)
        if not self.cap.isOpened():
            return False

        self.cap.set(_cv2.CAP_PROP_FRAME_WIDTH,  self.width)
        self.cap.set(_cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        self.cap.set(_cv2.CAP_PROP_FPS,          self.fps)
        self.cap.set(_cv2.CAP_PROP_BUFFERSIZE,   1)
        return True

    def stop(self) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        if self.hands is not None:
            self.hands.close()
        if self.face_mesh is not None:
            self.face_mesh.close()

    def process_image(
        self,
        frame_bgr: Any,
        capture_t: Optional[float] = None,
        run_face: bool = True,
        flip_horizontal: bool = True,
        run_hand: bool = True,
    ) -> TrackerFrame:
        import cv2 as _cv2
        t_now = time.perf_counter() if capture_t is None else float(capture_t)
        if flip_horizontal:
            frame_bgr = _cv2.flip(frame_bgr, 1)

        h, w = frame_bgr.shape[:2]
        frame_rgb = _cv2.cvtColor(frame_bgr, _cv2.COLOR_BGR2RGB)
        frame_rgb.flags.writeable = False

        hand_lms: Optional[List[LandmarkPoint]] = None
        handedness_label = "Right"
        hand_res = None

        if self.hands is not None and run_hand:
            # Give the hand model context around a crop near either side.
            # Restore landmarks to the original mirrored frame below.
            pad = round(.08 * w) if getattr(self, "hand_edge_padding", False) else 0
            hand_image = frame_rgb
            if pad:
                hand_image = _cv2.copyMakeBorder(frame_rgb, 0, 0, pad, pad, _cv2.BORDER_REPLICATE)
                hand_image.flags.writeable = False
            hand_res = self.hands.process(hand_image)
            factor = (w + 2 * pad) / w
            if hand_res.multi_hand_landmarks:
                raw_hand = hand_res.multi_hand_landmarks[0]
                hand_lms = [
                    LandmarkPoint(
                        x=float(lm.x) * factor - pad / w,
                        y=float(lm.y),
                        z=float(getattr(lm, "z", 0.0)) * factor,
                        visibility=float(getattr(lm, "visibility", 1.0)),
                    )
                    for lm in raw_hand.landmark
                ]
                if hand_res.multi_handedness:
                    try:
                        handedness_label = (
                            hand_res.multi_handedness[0].classification[0].label
                        )
                    except (IndexError, AttributeError):
                        pass

        face_lms: Optional[List[LandmarkPoint]] = None
        face_res = None
        if self.face_mesh is not None and run_face:
            face_res = self.face_mesh.process(frame_rgb)
            if face_res.multi_face_landmarks:
                raw_face = face_res.multi_face_landmarks[0]
                face_lms = [
                    LandmarkPoint(
                        x=float(lm.x),
                        y=float(lm.y),
                        z=float(getattr(lm, "z", 0.0)),
                        visibility=float(getattr(lm, "visibility", 1.0)),
                    )
                    for lm in raw_face.landmark
                ]

        return TrackerFrame(
            frame_bgr=frame_bgr,
            frame_w=w,
            frame_h=h,
            capture_t=t_now,
            hand_landmarks=hand_lms,
            hand_ness=handedness_label,
            face_landmarks=face_lms,
            raw_hand_result=hand_res,
            raw_face_result=face_res,
        )

    DISCONNECT_FAILURE_THRESHOLD = 5
    RECONNECT_COOLDOWN_S = 0.25

    def read_with_status(
        self, run_face: bool = True, flip_horizontal: bool = True, run_hand: bool = True
    ) -> TrackerFrame:
        """
        Acquire and process a camera frame, always returning a TrackerFrame with
        an explicit `status` (OK, NO_FRAME_AVAILABLE, INVALID_FRAME,
        CAMERA_DISCONNECTED, CAMERA_READ_EXCEPTION) so the caller never silently
        skips safety/liveness handling on `None` (D1).
        """
        t_start = time.perf_counter()
        if not hasattr(self, "_consecutive_failures"):
            self._consecutive_failures = 0
            self._last_reconnect_attempt_t = -1e9

        if self.cap is None or not self.cap.isOpened():
            if (t_start - self._last_reconnect_attempt_t) < self.RECONNECT_COOLDOWN_S:
                return TrackerFrame(
                    frame_bgr=None,
                    frame_w=0,
                    frame_h=0,
                    capture_t=t_start,
                    status=FrameStatus.CAMERA_DISCONNECTED,
                    error="Camera disconnected; awaiting reconnect cooldown",
                )
            self._last_reconnect_attempt_t = t_start
            try:
                started = self.start()
            except Exception as exc:
                self._consecutive_failures += 1
                return TrackerFrame(
                    frame_bgr=None,
                    frame_w=0,
                    frame_h=0,
                    capture_t=time.perf_counter(),
                    status=FrameStatus.CAMERA_READ_EXCEPTION,
                    error=f"Camera start exception: {exc}",
                )
            if not started:
                self._consecutive_failures += 1
                return TrackerFrame(
                    frame_bgr=None,
                    frame_w=0,
                    frame_h=0,
                    capture_t=time.perf_counter(),
                    status=FrameStatus.CAMERA_DISCONNECTED,
                    error="Camera device could not be opened",
                )

        assert self.cap is not None
        try:
            ok, frame = self.cap.read()
        except Exception as exc:
            self._consecutive_failures += 1
            try:
                self.cap.release()
            except Exception:
                pass
            self.cap = None
            return TrackerFrame(
                frame_bgr=None,
                frame_w=0,
                frame_h=0,
                capture_t=time.perf_counter(),
                status=FrameStatus.CAMERA_READ_EXCEPTION,
                error=f"Camera read exception: {exc}",
            )

        capture_t = time.perf_counter()
        if not ok or frame is None:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.DISCONNECT_FAILURE_THRESHOLD:
                try:
                    self.cap.release()
                except Exception:
                    pass
                self.cap = None
                return TrackerFrame(
                    frame_bgr=None,
                    frame_w=0,
                    frame_h=0,
                    capture_t=capture_t,
                    status=FrameStatus.CAMERA_DISCONNECTED,
                    error=f"Camera disconnected after {self._consecutive_failures} consecutive empty reads",
                )
            return TrackerFrame(
                frame_bgr=None,
                frame_w=0,
                frame_h=0,
                capture_t=capture_t,
                status=FrameStatus.NO_FRAME_AVAILABLE,
                error="Camera returned no frame",
            )

        # Validate frame dimensions and buffer integrity (distinguish INVALID_FRAME)
        shape = getattr(frame, "shape", None)
        if (
            shape is None
            or len(shape) < 2
            or int(shape[0]) <= 0
            or int(shape[1]) <= 0
            or getattr(frame, "size", 0) <= 0
        ):
            self._consecutive_failures += 1
            return TrackerFrame(
                frame_bgr=None,
                frame_w=0,
                frame_h=0,
                capture_t=capture_t,
                status=FrameStatus.INVALID_FRAME,
                error=f"Invalid camera frame shape: {shape}",
            )

        try:
            tf = self.process_image(
                frame,
                capture_t=capture_t,
                run_face=run_face,
                **({} if run_hand else {"run_hand": False}),
                flip_horizontal=flip_horizontal,
            )
            tf.status = FrameStatus.OK
            tf.age_s = max(0.0, time.perf_counter() - capture_t)
            self._consecutive_failures = 0
            return tf
        except Exception as exc:
            self._consecutive_failures += 1
            return TrackerFrame(
                frame_bgr=None,
                frame_w=0,
                frame_h=0,
                capture_t=capture_t,
                status=FrameStatus.CAMERA_READ_EXCEPTION,
                error=f"Frame processing exception: {exc}",
            )

    def read(
        self, run_face: bool = True, flip_horizontal: bool = True
    ) -> Optional[TrackerFrame]:
        tf = self.read_with_status(run_face=run_face, flip_horizontal=flip_horizontal)
        if tf.status != FrameStatus.OK:
            return None
        return tf


# Backwards-compatible alias if other modules import HandTracker
HandTracker = HybridTracker

# ── Backward-compat layer ─────────────────────────────────────────────────────
# classifier.py and test_classifier.py were written against an older tracker.py
# that exported FrameResult, Landmark, normalize_landmarks, and landmark indices.
# These aliases let those files import without modification.
# ---------------------------------------------------------------------------

# Landmark index constants (MediaPipe Hands canonical ordering)
WRIST        = 0
THUMB_CMC    = 1
THUMB_MCP    = 2
THUMB_IP     = 3
THUMB_TIP    = 4
INDEX_MCP    = 5
INDEX_PIP    = 6
INDEX_DIP    = 7
INDEX_TIP    = 8
MIDDLE_MCP   = 9
MIDDLE_PIP   = 10
MIDDLE_DIP   = 11
MIDDLE_TIP   = 12
RING_MCP     = 13
RING_PIP     = 14
RING_DIP     = 15
RING_TIP     = 16
PINKY_MCP    = 17
PINKY_PIP    = 18
PINKY_DIP    = 19
PINKY_TIP    = 20

# Landmark — simple alias for LandmarkPoint (same fields: x, y, z, visibility)
Landmark = LandmarkPoint


@dataclass
class FrameResult:
    """
    Backward-compat dataclass matching the old tracker.py API.
    Used by classifier.py and test_classifier.py.
    Fields mirror the old FrameResult exactly so no caller changes are needed.
    """
    landmarks:       List[LandmarkPoint]
    norm_landmarks:  List[LandmarkPoint]
    is_right_hand:   bool
    timestamp_ms:    int
    raw_frame:       object          # Optional[np.ndarray]
    detection_score: float

    @property
    def hand_detected(self) -> bool:
        return len(self.landmarks) == 21


def normalize_landmarks(
    lms: List[LandmarkPoint],
) -> List[LandmarkPoint]:
    """
    Wrist-origin, palm-scale normalisation (Phase 3).

    Steps:
      1. Subtract wrist position so wrist becomes (0, 0, 0).
      2. Compute palm_size = Euclidean distance from wrist to MIDDLE_MCP.
      3. Divide every coordinate by palm_size (guards against division by zero).

    Returns a new list of LandmarkPoint; the input is not modified.
    """
    import math

    if not lms or len(lms) < 21:
        return [LandmarkPoint(0.0, 0.0, 0.0) for _ in lms]

    wx, wy, wz = lms[WRIST].x, lms[WRIST].y, lms[WRIST].z

    # Compute palm size (wrist → middle MCP distance)
    dx = lms[MIDDLE_MCP].x - wx
    dy = lms[MIDDLE_MCP].y - wy
    dz = lms[MIDDLE_MCP].z - wz
    scale = math.sqrt(dx * dx + dy * dy + dz * dz)
    scale = max(scale, 1e-6)   # Guard against division by zero

    return [
        LandmarkPoint(
            x=(lm.x - wx) / scale,
            y=(lm.y - wy) / scale,
            z=(lm.z - wz) / scale,
            visibility=lm.visibility,
        )
        for lm in lms
    ]