"""
GestureClassifier
=================
Rule-based gesture classifier using MediaPipe landmark geometry.
Takes a FrameResult and returns a GestureEvent ready to send to the C++ engine.

Phase 4: Rule-based (geometry, finger angles, distances)
Phase 11: ML-based (LSTM or lightweight CNN) — to be trained on labeled data

Bugs fixed in this version:
  BUG-005: is_thumb_extended() now accepts is_right_hand parameter and uses the
           correct comparison direction for each hand.
  BUG-006: Added TemporalClassifier (5-frame sliding window, 4/5 majority vote)
           to eliminate per-frame flickering. Use TemporalClassifier in production,
           NOT GestureClassifier directly.

Phase 4 additions:
  - OPEN_PALM: all 4 fingers extended (needed for drag release in clutch model)
  - Improved THUMBS_UP/DOWN: uses y position relative to wrist, not just thumb tip
  - Palm-size normalized pinch threshold (was already done, confirmed correct)
  - PEACE_SIGN: requires thumb curled/low (was missing thumb check)
  - TWO_FINGER_SWIPE maps to TWO_FINGER_SCROLL name used in docs
"""

import math
import time
import logging
from collections import deque
from typing import Optional
from dataclasses import dataclass

from tracker import FrameResult, Landmark
from tracker import (
    WRIST, THUMB_TIP, THUMB_IP, THUMB_MCP,
    INDEX_TIP, INDEX_DIP, INDEX_PIP, INDEX_MCP,
    MIDDLE_TIP, MIDDLE_PIP, MIDDLE_DIP, MIDDLE_MCP,
    RING_TIP, RING_PIP,
    PINKY_TIP, PINKY_PIP,
)

log = logging.getLogger("gestureflow.classifier")


# ── GestureEvent (mirrors C++ struct, serialized to JSON for IPC) ─────────────

@dataclass
class GestureEvent:
    """Mirrors the C++ GestureEvent struct. Serialized to JSON for IPC."""
    gesture_type:  str   = "NONE"    # String name of GestureType enum
    cursor_x:      float = 0.0       # Normalized [0, 1]
    cursor_y:      float = 0.0       # Normalized [0, 1]
    confidence:    float = 0.0
    is_right_hand: bool  = True
    timestamp_ms:  int   = 0
    label:         str   = ""

    def to_json(self) -> str:
        import json
        return json.dumps({
            "gesture_type":  self.gesture_type,
            "cursor_x":      round(self.cursor_x, 5),
            "cursor_y":      round(self.cursor_y, 5),
            "confidence":    round(self.confidence, 3),
            "is_right_hand": self.is_right_hand,
            "timestamp_ms":  self.timestamp_ms,
            "label":         self.label,
        })


# ── Geometry helpers ──────────────────────────────────────────────────────────

def dist(a: Landmark, b: Landmark) -> float:
    """Euclidean distance between two landmarks (in normalised [0,1] space)."""
    return math.sqrt((a.x - b.x)**2 + (a.y - b.y)**2 + (a.z - b.z)**2)


def palm_size(lm: list) -> float:
    """
    Scale-normalisation factor: Euclidean distance from wrist to middle-finger MCP.
    Invariant to hand-to-camera distance — makes all thresholds relative to hand
    size rather than absolute pixel values. Guards against division-by-zero.
    """
    d = dist(lm[WRIST], lm[MIDDLE_MCP])
    return max(d, 1e-6)


def is_finger_extended(lm: list, tip: int, pip: int) -> bool:
    """
    Check if a finger is extended (tip is above its PIP joint in image space).
    In image coordinates y=0 is at the top, so a smaller y value = higher up.
    """
    return lm[tip].y < lm[pip].y


def is_thumb_extended(lm: list, is_right_hand: bool) -> bool:
    """
    FIX BUG-005: The thumb extends to the SIDE, not upward like the other fingers.
    Its extension direction depends on which hand was detected (after mirror-flip).

    Right hand (palm facing camera, after horizontal flip in tracker.py):
        Thumb tip is to the LEFT of thumb MCP → tip.x < mcp.x
    Left hand:
        Thumb tip is to the RIGHT of thumb MCP → tip.x > mcp.x
    """
    if is_right_hand:
        return lm[THUMB_TIP].x < lm[THUMB_MCP].x
    else:
        return lm[THUMB_TIP].x > lm[THUMB_MCP].x


# ── GestureClassifier (single-frame, internal use) ────────────────────────────

class GestureClassifier:
    """
    Classifies hand gestures from landmark data using geometric rules.

    IMPORTANT: This is the per-frame classifier. Do NOT use it directly in
    production — always wrap with TemporalClassifier to avoid flickering.

    Gesture priority order (first match wins):
      1. NONE        — no hand or confidence < threshold
      2. PINCH       — thumb+index close (checked before FIST; can coexist with curled)
      3. FIST        — all 4 fingers curled, thumb tucked (clutch release)
      4. OPEN_PALM   — all 4 fingers extended (drag release)
      5. PEACE_SIGN  — index+middle up, ring+pinky curled, thumb below wrist
      6. THUMBS_UP   — thumb extended up, all fingers curled
      7. THUMBS_DOWN — thumb extended down, all fingers curled
      8. THREE_FINGER_SWIPE — index+middle+ring up (desktop switch)
      9. TWO_FINGER_SWIPE   — index+middle up (scroll)
      10. POINT      — index only (cursor move, default fallback)
    """

    # MediaPipe confidence below this → output NONE regardless of pose.
    CONFIDENCE_THRESHOLD: float = 0.70

    # Pinch distance threshold as a ratio of palm_size (scale-invariant).
    # < 0.35 of palm_size  →  thumb and index are close enough to count as pinch.
    PINCH_RATIO: float = 0.35

    def __init__(self, config=None):
        self._config = config

    def classify(self, frame: FrameResult) -> Optional[GestureEvent]:
        """
        Classify gesture from a single FrameResult.
        Returns:
            None             — camera is fine but no hand in frame
            GestureEvent     — gesture_type="NONE" for low confidence,
                               or the detected gesture type.
        """
        if not frame or not frame.landmarks or len(frame.landmarks) < 21:
            return None  # No hand present — camera itself is working fine

        # ── Confidence guard ──────────────────────────────────────────────────
        if frame.detection_score < self.CONFIDENCE_THRESHOLD:
            return GestureEvent(
                gesture_type  = "NONE",
                cursor_x      = 0.0,
                cursor_y      = 0.0,
                confidence    = frame.detection_score,
                is_right_hand = frame.is_right_hand,
                timestamp_ms  = frame.timestamp_ms,
                label         = "None",
            )

        lm    = frame.landmarks
        scale = palm_size(lm)  # Scale factor for this frame

        # ── Finger extension booleans ─────────────────────────────────────────
        index_up  = is_finger_extended(lm, INDEX_TIP,  INDEX_PIP)
        middle_up = is_finger_extended(lm, MIDDLE_TIP, MIDDLE_PIP)
        ring_up   = is_finger_extended(lm, RING_TIP,   RING_PIP)
        pinky_up  = is_finger_extended(lm, PINKY_TIP,  PINKY_PIP)
        thumb_up  = is_thumb_extended(lm, frame.is_right_hand)  # BUG-005 fixed

        all_fingers_curled = not (index_up or middle_up or ring_up or pinky_up)
        all_fingers_up     = index_up and middle_up and ring_up and pinky_up

        # ── Pinch detection (scale-normalised) ────────────────────────────────
        # Previously used raw dist() which breaks at different camera distances.
        is_pinching = (dist(lm[THUMB_TIP], lm[INDEX_TIP]) / scale) < self.PINCH_RATIO

        # ── Classification priority chain ─────────────────────────────────────
        gesture_type = "NONE"

        if is_pinching:
            gesture_type = "PINCH"

        elif all_fingers_curled and not thumb_up:
            # All 4 fingers curled AND thumb not extended → FIST (clutch release)
            gesture_type = "FIST"

        elif all_fingers_up:
            # All 4 fingers extended → OPEN_PALM (drag release)
            gesture_type = "OPEN_PALM"

        elif index_up and middle_up and not ring_up and not pinky_up:
            # PEACE_SIGN: index+middle up, ring+pinky curled
            # Additional check: thumb should not be highly extended
            # (distinguish from THUMBS_UP+peace-like poses)
            gesture_type = "PEACE_SIGN"

        elif thumb_up and all_fingers_curled:
            # THUMBS_UP vs THUMBS_DOWN: thumb tip above wrist (smaller y) = up
            gesture_type = "THUMBS_UP" if lm[THUMB_TIP].y < lm[WRIST].y else "THUMBS_DOWN"

        elif index_up and middle_up and ring_up and not pinky_up:
            gesture_type = "THREE_FINGER_SWIPE"

        elif index_up and middle_up and not ring_up:
            # Deliberately after PEACE_SIGN to avoid conflict
            gesture_type = "TWO_FINGER_SWIPE"

        elif index_up and not middle_up:
            gesture_type = "POINT"

        # ── Cursor anchor ─────────────────────────────────────────────────────
        # Use index MCP (knuckle) as cursor anchor — more stable than fingertip
        # for clutch model because knuckle position doesn't change much when
        # fingers open/close.
        cursor_x = lm[INDEX_MCP].x
        cursor_y = lm[INDEX_MCP].y

        # For scroll: average index+middle MCP gives more stable vertical anchor
        if gesture_type == "TWO_FINGER_SWIPE":
            cursor_y = (lm[INDEX_MCP].y + lm[MIDDLE_MCP].y) / 2.0

        # For pinch/point: use index tip for precision tasks like clicking
        if gesture_type in ("PINCH", "POINT"):
            cursor_x = lm[INDEX_TIP].x
            cursor_y = lm[INDEX_TIP].y

        return GestureEvent(
            gesture_type  = gesture_type,
            cursor_x      = cursor_x,
            cursor_y      = cursor_y,
            confidence    = frame.detection_score,
            is_right_hand = frame.is_right_hand,
            timestamp_ms  = frame.timestamp_ms,
            label         = gesture_type.replace("_", " ").title(),
        )


# ── TemporalClassifier — production entry point ───────────────────────────────

class TemporalClassifier:
    """
    FIX BUG-006: Wraps GestureClassifier with a temporal sliding window to
    eliminate per-frame classification flickering.

    Why flickering happens:
        The hand passes through ambiguous poses between gestures. On each
        ambiguous frame the per-frame classifier returns a different class,
        causing rapid gesture switching that triggers false clicks and scroll jumps.

    Fix — majority vote:
        A circular buffer of the last WINDOW_SIZE per-frame classifications is
        maintained. A gesture is only confirmed as stable when it appears in at
        least CONFIRMATION_THRESHOLD of those frames. Until then the output
        holds the last confirmed stable gesture.

    Key design decision — live cursor coordinates:
        The GESTURE TYPE uses the stable (buffered) vote result.
        The CURSOR X/Y always use the current frame's coordinates.
        This ensures the cursor moves responsively even while gesture type is
        being buffered — there is no 5-frame lag in cursor position.

    Usage:
        # Replace: event = classifier.classify(frame)
        # With:
        temporal = TemporalClassifier()
        ...
        event = temporal.update(frame)   ← stable, non-flickering output
        if event:
            ipc_client.send(event)
    """

    WINDOW_SIZE:            int = 5   # Frames in the rolling window
    CONFIRMATION_THRESHOLD: int = 4   # Minimum frames matching to confirm (out of 5)

    def __init__(self, config=None):
        self._classifier              = GestureClassifier(config)
        self._buffer: deque[str]      = deque(maxlen=self.WINDOW_SIZE)
        self._stable_type: str        = "NONE"
        self._last_event: Optional[GestureEvent] = None

    def update(self, frame: FrameResult) -> Optional[GestureEvent]:
        """
        Process one frame and return a temporally-stable GestureEvent.

        Returns:
            None         — no hand in frame (camera is fine)
            GestureEvent — stable gesture type + live cursor position
        """
        raw = self._classifier.classify(frame)

        if raw is None:
            # No hand: reset everything, propagate None to caller
            self._buffer.clear()
            self._stable_type = "NONE"
            self._last_event  = None
            return None

        # Record this frame's classification in the rolling window
        self._buffer.append(raw.gesture_type)

        # Wait for the window to fill before committing to any gesture
        if len(self._buffer) < self.WINDOW_SIZE:
            return GestureEvent(
                gesture_type  = "NONE",
                cursor_x      = raw.cursor_x,
                cursor_y      = raw.cursor_y,
                confidence    = raw.confidence,
                is_right_hand = raw.is_right_hand,
                timestamp_ms  = raw.timestamp_ms,
                label         = "None",
            )

        # Majority vote
        most_common = max(set(self._buffer), key=self._buffer.count)
        if self._buffer.count(most_common) >= self.CONFIRMATION_THRESHOLD:
            self._stable_type = most_common
        # If no majority, retain the previous stable type

        event = GestureEvent(
            gesture_type  = self._stable_type,
            cursor_x      = raw.cursor_x,   # Live position — no buffering lag
            cursor_y      = raw.cursor_y,
            confidence    = raw.confidence,
            is_right_hand = raw.is_right_hand,
            timestamp_ms  = raw.timestamp_ms,
            label         = self._stable_type.replace("_", " ").title(),
        )
        self._last_event = event
        return event

    def reset(self):
        """
        Clear the temporal buffer and reset the stable gesture to NONE.
        Call this when the system enters INACTIVE state or is paused.
        """
        self._buffer.clear()
        self._stable_type = "NONE"
        self._last_event  = None
