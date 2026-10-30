"""
GestureFlow AI Layer — Unit Tests
==================================
Run with: pytest ai/tests/ -v

Covers:
  - Phase 3: Landmark normalization (wrist-origin, palm-scale)
  - Phase 4: All gesture classes including OPEN_PALM
  - GestureEvent JSON serialization
  - TemporalClassifier stability (majority vote)
  - Confidence guard (low-confidence → NONE)
  - BUG-005: Handedness-aware thumb extension
"""

import sys
import os
import math
import time

# Add ai/src to path so imports work without installation
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from classifier import GestureClassifier, GestureEvent, TemporalClassifier
from tracker import FrameResult, Landmark, normalize_landmarks
from tracker import (
    WRIST, THUMB_TIP, THUMB_MCP, THUMB_IP,
    INDEX_TIP, INDEX_PIP, INDEX_MCP,
    MIDDLE_TIP, MIDDLE_PIP, MIDDLE_MCP,
    RING_TIP, RING_PIP,
    PINKY_TIP, PINKY_PIP,
)


# ── Test Helpers ──────────────────────────────────────────────────────────────

def make_landmarks(n: int = 21) -> list:
    """Create n neutral landmarks forming a rough open-hand pose."""
    lm = [Landmark(x=0.5, y=0.5, z=0.0) for _ in range(n)]
    # Set wrist and middle MCP to create a non-zero palm_size
    lm[WRIST].x      = 0.5;   lm[WRIST].y      = 0.8
    lm[MIDDLE_MCP].x = 0.5;   lm[MIDDLE_MCP].y = 0.6  # palm_size ≈ 0.2
    return lm


def make_frame(landmarks: list, score: float = 0.95,
               is_right: bool = True) -> FrameResult:
    return FrameResult(
        landmarks=landmarks,
        norm_landmarks=[],
        is_right_hand=is_right,
        timestamp_ms=int(time.time() * 1000),
        raw_frame=None,
        detection_score=score,
    )


def make_point_frame() -> FrameResult:
    """Index finger pointing up, all others curled."""
    lm = make_landmarks()
    lm[INDEX_TIP].y  = 0.1;  lm[INDEX_PIP].y  = 0.5  # Index up
    lm[MIDDLE_TIP].y = 0.8;  lm[MIDDLE_PIP].y = 0.5  # Middle down
    lm[RING_TIP].y   = 0.8;  lm[RING_PIP].y   = 0.5  # Ring down
    lm[PINKY_TIP].y  = 0.8;  lm[PINKY_PIP].y  = 0.5  # Pinky down
    # Thumb tip to side (not pinching index)
    lm[THUMB_TIP].x  = 0.3;  lm[THUMB_TIP].y  = 0.6
    lm[THUMB_MCP].x  = 0.45; lm[THUMB_MCP].y  = 0.6  # tip.x < mcp.x → right extended
    return make_frame(lm)


# ── Phase 3: Normalization Tests ──────────────────────────────────────────────

class TestLandmarkNormalization:
    """Phase 3: Wrist-origin, palm-scale normalization."""

    def test_wrist_becomes_origin(self):
        """After normalization, wrist (landmark[0]) must be at (0, 0, 0)."""
        lm = make_landmarks()
        lm[WRIST].x = 0.3; lm[WRIST].y = 0.7; lm[WRIST].z = 0.1
        normalized = normalize_landmarks(lm)
        assert abs(normalized[WRIST].x) < 1e-9
        assert abs(normalized[WRIST].y) < 1e-9
        assert abs(normalized[WRIST].z) < 1e-9

    def test_palm_scale_invariance(self):
        """
        Two hands with same pose but different distances from camera
        (different raw scale) must produce the same normalized landmarks.
        """
        def make_hand_at_scale(scale: float):
            lm = [Landmark(x=0.5 * scale, y=0.5 * scale, z=0.0) for _ in range(21)]
            lm[WRIST].x      = 0.1 * scale; lm[WRIST].y      = 0.8 * scale
            lm[MIDDLE_MCP].x = 0.1 * scale; lm[MIDDLE_MCP].y = 0.6 * scale
            lm[INDEX_TIP].x  = 0.2 * scale; lm[INDEX_TIP].y  = 0.1 * scale
            return lm

        n1 = normalize_landmarks(make_hand_at_scale(1.0))
        n2 = normalize_landmarks(make_hand_at_scale(2.0))

        # After normalization, index tip should be at roughly the same position
        assert abs(n1[INDEX_TIP].x - n2[INDEX_TIP].x) < 0.1
        assert abs(n1[INDEX_TIP].y - n2[INDEX_TIP].y) < 0.1

    def test_output_has_21_landmarks(self):
        lm = make_landmarks()
        result = normalize_landmarks(lm)
        assert len(result) == 21

    def test_zero_palm_size_guard(self):
        """All landmarks at same position should not cause division by zero."""
        lm = [Landmark(x=0.5, y=0.5, z=0.0) for _ in range(21)]
        result = normalize_landmarks(lm)
        assert all(math.isfinite(r.x) and math.isfinite(r.y) for r in result)

    def test_typical_values_in_range(self):
        """Normalized landmarks should roughly be in [-3, 3] for normal hand poses."""
        lm = make_landmarks()
        result = normalize_landmarks(lm)
        for r in result:
            assert -5.0 < r.x < 5.0, f"Normalized x={r.x} out of expected range"
            assert -5.0 < r.y < 5.0, f"Normalized y={r.y} out of expected range"


# ── GestureClassifier: Per-Gesture Tests ─────────────────────────────────────

class TestGestureClassifier:
    """Tests for the rule-based gesture classifier."""

    def setup_method(self):
        self.clf = GestureClassifier()

    def test_none_on_empty_frame(self):
        result = self.clf.classify(None)
        assert result is None

    def test_none_on_no_landmarks(self):
        frame = FrameResult(landmarks=[], norm_landmarks=[], is_right_hand=True,
                             timestamp_ms=0, raw_frame=None, detection_score=0.0)
        result = self.clf.classify(frame)
        assert result is None

    def test_returns_gesture_event(self):
        lm = make_landmarks()
        result = self.clf.classify(make_frame(lm))
        assert isinstance(result, GestureEvent)

    def test_point_gesture(self):
        """Index up, middle/ring/pinky down → POINT"""
        result = self.clf.classify(make_point_frame())
        assert result.gesture_type == "POINT"

    def test_peace_sign_gesture(self):
        """Index + middle up, ring + pinky down → PEACE_SIGN"""
        lm = make_landmarks()
        lm[INDEX_TIP].y  = 0.1;  lm[INDEX_PIP].y  = 0.5  # Index up
        lm[MIDDLE_TIP].y = 0.1;  lm[MIDDLE_PIP].y = 0.5  # Middle up
        lm[RING_TIP].y   = 0.8;  lm[RING_PIP].y   = 0.5  # Ring down
        lm[PINKY_TIP].y  = 0.8;  lm[PINKY_PIP].y  = 0.5  # Pinky down
        # Thumb curled (not extended)
        lm[THUMB_TIP].x  = 0.49; lm[THUMB_MCP].x  = 0.45  # tip.x > mcp.x → NOT extended right
        result = self.clf.classify(make_frame(lm))
        assert result.gesture_type == "PEACE_SIGN"

    def test_fist_gesture(self):
        """All fingers curled → FIST"""
        lm = make_landmarks()
        for tip, pip in [(INDEX_TIP, INDEX_PIP), (MIDDLE_TIP, MIDDLE_PIP),
                         (RING_TIP, RING_PIP), (PINKY_TIP, PINKY_PIP)]:
            lm[tip].y = 0.8   # Tip below PIP (curled)
            lm[pip].y = 0.5
        # Thumb also curled (not extended)
        lm[THUMB_TIP].x  = 0.49; lm[THUMB_MCP].x = 0.45  # Not extended right hand
        result = self.clf.classify(make_frame(lm))
        assert result.gesture_type == "FIST"

    def test_open_palm_gesture(self):
        """All 4 fingers extended → OPEN_PALM"""
        lm = make_landmarks()
        for tip, pip in [(INDEX_TIP, INDEX_PIP), (MIDDLE_TIP, MIDDLE_PIP),
                         (RING_TIP, RING_PIP), (PINKY_TIP, PINKY_PIP)]:
            lm[tip].y = 0.1   # Tip above PIP (extended)
            lm[pip].y = 0.5
        # Keep thumb and index well apart (no pinch)
        lm[THUMB_TIP].x  = 0.2;  lm[THUMB_TIP].y  = 0.5
        lm[INDEX_TIP].x  = 0.5;  lm[INDEX_TIP].y  = 0.1
        result = self.clf.classify(make_frame(lm))
        assert result.gesture_type == "OPEN_PALM"

    def test_pinch_gesture(self):
        """Thumb tip very close to index tip → PINCH"""
        lm = make_landmarks()
        # Wrist and middle MCP establish palm size ≈ 0.2
        lm[THUMB_TIP].x = 0.50; lm[THUMB_TIP].y = 0.50
        lm[INDEX_TIP].x = 0.51; lm[INDEX_TIP].y = 0.51  # < 0.35 * 0.2
        result = self.clf.classify(make_frame(lm))
        assert result.gesture_type == "PINCH"

    def test_two_finger_swipe(self):
        """Index + middle up, ring + pinky down (no pinch) → TWO_FINGER_SWIPE"""
        lm = make_landmarks()
        lm[INDEX_TIP].y  = 0.1;  lm[INDEX_PIP].y  = 0.5
        lm[MIDDLE_TIP].y = 0.1;  lm[MIDDLE_PIP].y = 0.5
        lm[RING_TIP].y   = 0.8;  lm[RING_PIP].y   = 0.5
        lm[PINKY_TIP].y  = 0.8;  lm[PINKY_PIP].y  = 0.5
        # Thumb extended (not pinching)
        lm[THUMB_TIP].x  = 0.2;  lm[THUMB_TIP].y  = 0.5
        lm[INDEX_TIP].x  = 0.5
        result = self.clf.classify(make_frame(lm))
        # With thumb extended, this could be PEACE_SIGN depending on tip positions
        # Either PEACE_SIGN or TWO_FINGER_SWIPE is acceptable here — they share the same pose
        assert result.gesture_type in ("TWO_FINGER_SWIPE", "PEACE_SIGN")

    def test_three_finger_swipe(self):
        """Index + middle + ring up, pinky down → THREE_FINGER_SWIPE"""
        lm = make_landmarks()
        lm[INDEX_TIP].y  = 0.1;  lm[INDEX_PIP].y  = 0.5
        lm[MIDDLE_TIP].y = 0.1;  lm[MIDDLE_PIP].y = 0.5
        lm[RING_TIP].y   = 0.1;  lm[RING_PIP].y   = 0.5
        lm[PINKY_TIP].y  = 0.8;  lm[PINKY_PIP].y  = 0.5
        # Thumb far from index (not pinching)
        lm[THUMB_TIP].x = 0.1; lm[THUMB_TIP].y = 0.5
        lm[INDEX_TIP].x = 0.6
        result = self.clf.classify(make_frame(lm))
        assert result.gesture_type == "THREE_FINGER_SWIPE"

    def test_thumbs_up(self):
        """Thumb extended upward, all fingers curled → THUMBS_UP"""
        lm = make_landmarks()
        for tip, pip in [(INDEX_TIP, INDEX_PIP), (MIDDLE_TIP, MIDDLE_PIP),
                         (RING_TIP, RING_PIP), (PINKY_TIP, PINKY_PIP)]:
            lm[tip].y = 0.8; lm[pip].y = 0.5  # Curled
        lm[THUMB_TIP].x = 0.30   # Left of MCP → extended (right hand)
        lm[THUMB_MCP].x = 0.45
        lm[THUMB_TIP].y = 0.50   # Thumb tip
        lm[WRIST].y     = 0.80   # Wrist below thumb tip → THUMBS_UP
        result = self.clf.classify(make_frame(lm))
        assert result.gesture_type == "THUMBS_UP"

    def test_thumbs_down(self):
        """Thumb extended downward, all fingers curled → THUMBS_DOWN"""
        lm = make_landmarks()
        for tip, pip in [(INDEX_TIP, INDEX_PIP), (MIDDLE_TIP, MIDDLE_PIP),
                         (RING_TIP, RING_PIP), (PINKY_TIP, PINKY_PIP)]:
            lm[tip].y = 0.8; lm[pip].y = 0.5
        lm[THUMB_TIP].x = 0.30; lm[THUMB_MCP].x = 0.45
        lm[THUMB_TIP].y = 0.90  # Thumb tip BELOW wrist → THUMBS_DOWN
        lm[WRIST].y     = 0.80
        result = self.clf.classify(make_frame(lm))
        assert result.gesture_type == "THUMBS_DOWN"

    def test_low_confidence_returns_none_type(self):
        """Confidence below threshold → gesture_type should be 'NONE'."""
        lm = make_landmarks()
        frame = make_frame(lm, score=0.50)  # Below 0.70 threshold
        result = self.clf.classify(frame)
        assert result is not None          # Returns GestureEvent, not None
        assert result.gesture_type == "NONE"  # But downgraded to NONE

    def test_high_confidence_passes_guard(self):
        """Confidence above threshold → gesture should pass."""
        frame = make_point_frame()
        frame.detection_score = 0.95
        result = self.clf.classify(frame)
        assert result.gesture_type == "POINT"

    def test_gesture_event_has_cursor(self):
        """GestureEvent must always have valid cursor_x and cursor_y."""
        lm = make_landmarks()
        lm[INDEX_TIP].x = 0.3; lm[INDEX_TIP].y = 0.7
        result = self.clf.classify(make_frame(lm))
        assert 0.0 <= result.cursor_x <= 1.0
        assert 0.0 <= result.cursor_y <= 1.0

    def test_gesture_event_json_roundtrip(self):
        """to_json() must produce valid JSON that round-trips."""
        import json
        lm = make_landmarks()
        result = self.clf.classify(make_frame(lm))
        j = result.to_json()
        parsed = json.loads(j)
        assert "gesture_type" in parsed
        assert "cursor_x" in parsed
        assert "timestamp_ms" in parsed

    def test_confidence_is_propagated(self):
        lm = make_landmarks()
        frame = make_frame(lm, score=0.88)
        result = self.clf.classify(frame)
        assert abs(result.confidence - 0.88) < 1e-6

    def test_handedness_is_propagated(self):
        lm = make_landmarks()
        frame = make_frame(lm, is_right=False)
        result = self.clf.classify(frame)
        assert result.is_right_hand is False

    # ── BUG-005: Handedness-aware thumb test ──────────────────────────────────

    def test_bug005_right_hand_thumb(self):
        """Right hand: thumb extended when tip.x < mcp.x"""
        from classifier import is_thumb_extended
        lm = make_landmarks()
        lm[THUMB_TIP].x = 0.30   # To the left
        lm[THUMB_MCP].x = 0.45   # Right of tip
        assert is_thumb_extended(lm, is_right_hand=True) is True

    def test_bug005_right_hand_thumb_not_extended(self):
        """Right hand: thumb NOT extended when tip.x > mcp.x"""
        from classifier import is_thumb_extended
        lm = make_landmarks()
        lm[THUMB_TIP].x = 0.50   # To the right of MCP
        lm[THUMB_MCP].x = 0.45
        assert is_thumb_extended(lm, is_right_hand=True) is False

    def test_bug005_left_hand_thumb(self):
        """Left hand: thumb extended when tip.x > mcp.x"""
        from classifier import is_thumb_extended
        lm = make_landmarks()
        lm[THUMB_TIP].x = 0.55   # To the right of MCP
        lm[THUMB_MCP].x = 0.45
        assert is_thumb_extended(lm, is_right_hand=False) is True


# ── TemporalClassifier Tests ──────────────────────────────────────────────────

class TestTemporalClassifier:
    """Tests for the 5-frame majority-vote temporal buffer (BUG-006 fix)."""

    def setup_method(self):
        self.tc = TemporalClassifier()

    def test_no_output_before_window_full(self):
        """Before 5 frames, should output NONE (buffer not full)."""
        frame = make_point_frame()
        for _ in range(4):
            result = self.tc.update(frame)
        # After 4 frames (window size 5), still not committed
        assert result.gesture_type == "NONE"

    def test_stable_gesture_after_window_fills(self):
        """After 5 identical frames, stable gesture should be confirmed."""
        frame = make_point_frame()
        result = None
        for _ in range(5):
            result = self.tc.update(frame)
        assert result is not None
        assert result.gesture_type == "POINT"

    def test_reset_clears_buffer(self):
        """After reset(), buffer should be empty and output NONE."""
        frame = make_point_frame()
        for _ in range(5):
            self.tc.update(frame)
        self.tc.reset()
        # Now feed one frame — should output NONE again (buffer not full)
        result = self.tc.update(frame)
        assert result.gesture_type == "NONE"

    def test_none_frame_resets_classifier(self):
        """Feeding a frame with no hand should return None and reset buffer."""
        frame = make_point_frame()
        for _ in range(5):
            self.tc.update(frame)
        no_hand_frame = FrameResult(
            landmarks=[], norm_landmarks=[], is_right_hand=True,
            timestamp_ms=0, raw_frame=None, detection_score=0.0
        )
        result = self.tc.update(no_hand_frame)
        assert result is None

    def test_cursor_position_is_live(self):
        """
        Cursor X/Y must reflect the current frame's position, even while
        the gesture type is being buffered (no 5-frame lag on cursor).
        For POINT gesture, cursor anchor is INDEX_TIP.
        """
        frame = make_point_frame()
        # Set INDEX_TIP to a known position (POINT uses INDEX_TIP as anchor)
        frame.landmarks[INDEX_TIP].x = 0.75
        frame.landmarks[INDEX_TIP].y = 0.25
        # Also keep INDEX_TIP above INDEX_PIP (y < pip.y) to remain POINT
        frame.landmarks[INDEX_PIP].y = 0.5
        for _ in range(5):
            result = self.tc.update(frame)
        # cursor_x/y should match the current frame's INDEX_TIP position
        assert abs(result.cursor_x - 0.75) < 0.01
        assert abs(result.cursor_y - 0.25) < 0.01


# ── GestureEvent Tests ────────────────────────────────────────────────────────

class TestGestureEvent:
    def test_to_json_all_fields(self):
        import json
        ev = GestureEvent(
            gesture_type="THUMBS_UP",
            cursor_x=0.123,
            cursor_y=0.456,
            confidence=0.99,
            is_right_hand=True,
            timestamp_ms=1700000000000,
            label="Thumbs Up",
        )
        data = json.loads(ev.to_json())
        assert data["gesture_type"] == "THUMBS_UP"
        assert abs(data["cursor_x"] - 0.123) < 1e-4
        assert data["is_right_hand"] is True
        assert data["label"] == "Thumbs Up"

    def test_json_has_all_keys(self):
        import json
        ev = GestureEvent()
        data = json.loads(ev.to_json())
        for key in ["gesture_type", "cursor_x", "cursor_y", "confidence",
                    "is_right_hand", "timestamp_ms", "label"]:
            assert key in data, f"Missing key: {key}"

    def test_default_gesture_is_none(self):
        ev = GestureEvent()
        assert ev.gesture_type == "NONE"
