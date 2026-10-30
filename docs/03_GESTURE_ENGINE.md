# 03 — Gesture Engine
## Vocabulary, Normalisation, Classifier, Safety Engine, and State Machine

> **Document class: gesture/safety design baseline.** The vocabulary and C++ safety model are target specifications. The audit report identifies which portions are exercised by the active runtime and which remain inactive. Phase 0 documentation review was closed on 2026-10-28.

**Status:** 🔧 IN PROGRESS  
**Last updated:** 2026-10-30  
**Audience:** AI/CV Engineers, C++ Engineers  
**Related docs:** [02_SYSTEM_ARCHITECTURE](./02_SYSTEM_ARCHITECTURE.md) · [04_ML_AND_DATASET](./04_ML_AND_DATASET.md)

---

## 1. Gesture Vocabulary

The MVP gesture vocabulary is deliberately minimal — 9 gesture classes. Each gesture was selected for:
- **High geometric distinctiveness** from every other gesture (low ambiguity)
- **MediaPipe reliability** — robust under camera angle variation and typical household lighting
- **Ergonomic comfort** — minimises the mid-air arm extension required
- **Learnability** — maps to intuitive analogies (point to move, pinch to grab, fist to pause)

### 1.1 Gesture Reference Table

| Class ID | Name | Finger Configuration | Trigger Type | Default Action |
|---|---|---|---|---|
| 0 | `NONE` | No hand detected or low confidence | Always | Nothing — safe default |
| 1 | `POINT` | Index up, thumb + middle + ring + pinky curled | Sustained | Move cursor (delta) |
| 2 | `PINCH` | Thumb tip to index tip distance < threshold | Sustained entry | Left click / drag |
| 3 | `TWO_FINGER_SCROLL` | Index + middle up, ring + pinky + thumb curled | Sustained | Scroll (velocity) |
| 4 | `THREE_FINGER_SWIPE` | Index + middle + ring up + horizontal velocity | Directional | Switch virtual desktop |
| 5 | `FIST` | All five fingers curled, thumb in | Entry event | Clutch release (cursor freezes) |
| 6 | `PEACE_SIGN` | Index + middle up, ring + pinky curled, thumb tucked | Hold 1s / 2s | Activate (1s) / Deactivate (2s) |
| 7 | `THUMBS_UP` | Thumb extended upward, all others curled | Tap | Volume up |
| 8 | `THUMBS_DOWN` | Thumb extended downward, all others curled | Tap | Volume down |
| 9 | `OPEN_PALM` | All five fingers extended | Entry event | Drag release / transfer release |

### 1.2 Gesture Design Rules (Do Not Break These)

1. **No gestures requiring ring or pinky precision.** MediaPipe's z-coordinate (depth) estimates for ring and pinky are least reliable from a monocular camera. Any gesture that distinguishes based purely on ring/pinky depth will fail.
2. **No gesture that closely resembles a natural resting hand pose.** Users should never accidentally activate gestures when their hand is relaxed.
3. **No gesture requiring more than one hand for core functionality.** Two-hand gestures (zoom, two-hand resize) are Phase 8+ and optional.
4. **Gestures should not require sustained raised-arm positions for more than 15 seconds.** Mitigates gorilla arm fatigue.

### 1.3 Interaction Mode: The Clutch Model

The clutch model is the core interaction metaphor. It is not optional.

```
CLUTCH RELEASED (hand can reposition freely):
  Trigger: FIST gesture detected
  Cursor: position frozen at last known position
  Hand: can move anywhere — no effect on cursor

CLUTCH ENGAGED (cursor follows hand delta):
  Trigger: POINT gesture detected
  Cursor: tracks delta from the re-entry position
  Formula: cursor_delta = (current_lm_pos - re_entry_lm_pos) × sensitivity
```

**Why not absolute mapping?**
Absolute mapping (camera frame maps 1:1 to screen) forces the user to hold their arm in exact positions to reach screen edges. Research confirms this causes rapid shoulder fatigue. Every mature gesture mouse implementation studied uses relative/clutch mapping.

---

## 2. MediaPipe Hand Landmarks

MediaPipe Hands provides 21 3D landmarks per hand, indexed 0–20:

```
        4 (THUMB_TIP)
       /
      3 (THUMB_IP)
     /
    2 (THUMB_MCP)
   /
  1 (THUMB_CMC)
  |
  0 (WRIST) ──── 5 (INDEX_MCP) ──── 9 (MIDDLE_MCP) ──── 13 (RING_MCP) ──── 17 (PINKY_MCP)
                 |                  |                    |                   |
                 6 (INDEX_PIP)      10 (MIDDLE_PIP)      14 (RING_PIP)      18 (PINKY_PIP)
                 |                  |                    |                   |
                 7 (INDEX_DIP)      11 (MIDDLE_DIP)      15 (RING_DIP)      19 (PINKY_DIP)
                 |                  |                    |                   |
                 8 (INDEX_TIP)      12 (MIDDLE_TIP)      16 (RING_TIP)      20 (PINKY_TIP)
```

Key landmark pairs used in rule-based classification:
- **Finger extension:** `TIP.y < PIP.y` in image coordinates (y increases downward)
- **Thumb extension:** handedness-dependent — see Section 3.2
- **Pinch:** `dist(lm[4], lm[8])` normalised by palm size

---

## 3. Landmark Normalisation

Before classification, landmarks must be normalised to remove:
- **Position variance** — hand can be anywhere in frame
- **Scale variance** — hand size varies by user and camera distance
- **Orientation variance** — (partial; full orientation normalisation is in the ML path)

### 3.1 Normalisation Algorithm

```python
def normalize_landmarks(landmarks, is_right_hand: bool) -> list[float]:
    """
    Returns 63 normalised floats (21 landmarks × 3 coordinates).
    Landmarks are relative to the wrist and scaled by palm size.
    """
    wrist = landmarks[0]
    middle_mcp = landmarks[9]

    # Palm size = distance from wrist to middle finger MCP
    palm_size = math.sqrt(
        (middle_mcp.x - wrist.x) ** 2 +
        (middle_mcp.y - wrist.y) ** 2 +
        (middle_mcp.z - wrist.z) ** 2
    )
    if palm_size < 1e-6:
        palm_size = 1e-6  # Guard against division by zero

    normalised = []
    for lm in landmarks:
        normalised.extend([
            (lm.x - wrist.x) / palm_size,
            (lm.y - wrist.y) / palm_size,
            (lm.z - wrist.z) / palm_size,
        ])
    return normalised  # 63 floats
```

**Properties of normalised landmarks:**
- Wrist is always at origin (0, 0, 0)
- Palm size is always 1.0 — hand size and camera distance are factored out
- Values are roughly in the range [-2, 2] for typical hand poses

---

## 4. Rule-Based Classifier (Phase 4)

### 4.1 Finger Extension Check

```python
def is_finger_extended(landmarks, tip_idx: int, pip_idx: int) -> bool:
    """
    Returns True if the finger is extended.
    In image coordinates, y increases downward.
    A finger is extended when its tip is ABOVE its PIP joint (lower y value).
    """
    return landmarks[tip_idx].y < landmarks[pip_idx].y

# Finger landmark indices:
# Index:  tip=8,  pip=6
# Middle: tip=12, pip=10
# Ring:   tip=16, pip=14
# Pinky:  tip=20, pip=18
```

### 4.2 Thumb Extension (Handedness-Aware — BUG-005 Fix)

The thumb extends to the SIDE, not up. Its extension direction depends on which hand is detected.

```python
def is_thumb_extended(landmarks, is_right_hand: bool) -> bool:
    """
    Thumb tip (4) should be to the LEFT of thumb MCP (2) for a right hand,
    and to the RIGHT for a left hand, when the hand is palm-facing-camera.
    """
    tip = landmarks[4]
    mcp = landmarks[2]
    if is_right_hand:
        return tip.x < mcp.x   # Tip is left of MCP → extended
    else:
        return tip.x > mcp.x   # Tip is right of MCP → extended
```

> **BUG-005:** The current implementation always uses the right-hand check regardless of `is_right_hand`. Fix by implementing the check above.

### 4.3 Pinch Distance (Palm-Normalised)

```python
def get_pinch_distance(landmarks, palm_size: float) -> float:
    """
    Returns normalised distance between thumb tip and index tip.
    At ~0.1: pinched | At ~0.5+: open
    """
    thumb_tip = landmarks[4]
    index_tip = landmarks[8]
    raw_dist = math.sqrt(
        (thumb_tip.x - index_tip.x) ** 2 +
        (thumb_tip.y - index_tip.y) ** 2
    )
    return raw_dist / palm_size  # Normalised — invariant to camera distance

PINCH_THRESHOLD = 0.12  # Configurable in gestureflow.json
```

> **Current bug:** The existing classifier uses an absolute pixel distance for pinch detection, which breaks at different camera distances. The normalised version above must replace it.

### 4.4 Classification Decision Tree

```python
def classify(landmarks, is_right_hand: bool, palm_size: float) -> GestureType:
    index_ext   = is_finger_extended(landmarks, 8, 6)
    middle_ext  = is_finger_extended(landmarks, 12, 10)
    ring_ext    = is_finger_extended(landmarks, 16, 14)
    pinky_ext   = is_finger_extended(landmarks, 20, 18)
    thumb_ext   = is_thumb_extended(landmarks, is_right_hand)
    pinch_dist  = get_pinch_distance(landmarks, palm_size)

    all_curled  = not any([index_ext, middle_ext, ring_ext, pinky_ext])
    all_ext     = all([index_ext, middle_ext, ring_ext, pinky_ext])

    if pinch_dist < PINCH_THRESHOLD:                         return PINCH
    if all_curled and not thumb_ext:                         return FIST
    if index_ext and middle_ext and not ring_ext:            return PEACE_SIGN
    if index_ext and not middle_ext and not ring_ext:        return POINT
    if index_ext and middle_ext and ring_ext:                return THREE_FINGER_SWIPE
    if all_ext:                                              return OPEN_PALM
    if thumb_ext and not index_ext and not middle_ext:
        # Determine THUMBS_UP vs THUMBS_DOWN by thumb tip y position
        if landmarks[4].y < landmarks[3].y:                 return THUMBS_UP
        else:                                               return THUMBS_DOWN
    return NONE
```

---

## 5. Temporal Buffer (BUG-006 Fix)

The classifier must NOT classify on a single frame. Single-frame classification causes visible flickering as the hand moves between poses.

### 5.1 Implementation

```python
from collections import deque

class TemporalClassifier:
    WINDOW_SIZE = 5
    CONFIRMATION_THRESHOLD = 4  # ≥4/5 frames must agree

    def __init__(self, classifier_fn):
        self._classify = classifier_fn
        self._buffer: deque[GestureType] = deque(maxlen=self.WINDOW_SIZE)
        self._stable_gesture: GestureType = GestureType.NONE

    def update(self, landmarks, is_right_hand: bool, palm_size: float) -> GestureType:
        raw = self._classify(landmarks, is_right_hand, palm_size)
        self._buffer.append(raw)

        if len(self._buffer) < self.WINDOW_SIZE:
            return GestureType.NONE  # Not enough history

        # Majority vote
        most_common = max(set(self._buffer), key=self._buffer.count)
        count = self._buffer.count(most_common)

        if count >= self.CONFIRMATION_THRESHOLD:
            self._stable_gesture = most_common
        else:
            self._stable_gesture = GestureType.NONE

        return self._stable_gesture
```

---

## 6. Safety Engine

The safety engine is a mandatory layer between the classifier output and the C++ action dispatcher. It is implemented in C++ (`InputRouter`) because the C++ layer has the most reliable timing.

### 6.1 Layer Stack

```
Classifier Output (Python)
    │
    ▼ TCP → IPC Server (C++)
    │
    ├── 1. CONFIDENCE GUARD: drop if confidence < 0.70
    ├── 2. DWELL TIMER: must be present ≥3 consecutive frames (~100ms at 30fps)
    ├── 3. HYSTERESIS: require NONE state between A and B transitions
    ├── 4. GESTURE COOLDOWN: suppress click for 400ms after trigger
    └── 5. SESSION TIMER: log warning after 10 minutes of continuous use
    │
    ▼
Interaction State Machine
```

### 6.2 Confidence Guard

```cpp
// In IpcServer.cpp or InputRouter.cpp
if (event.confidence < 0.70f) {
    event.type = GestureType::NONE;  // Downgrade low-confidence events
}
```

### 6.3 Dwell Timer

```cpp
// In InputRouter.cpp — track consecutive frames of the same gesture
struct DwellState {
    GestureType current_gesture = GestureType::NONE;
    int consecutive_count = 0;
    static constexpr int REQUIRED_FRAMES = 3;
};

GestureType InputRouter::apply_dwell(GestureType incoming) {
    if (incoming == m_dwell.current_gesture) {
        m_dwell.consecutive_count++;
    } else {
        m_dwell.current_gesture = incoming;
        m_dwell.consecutive_count = 1;
    }
    if (m_dwell.consecutive_count >= DwellState::REQUIRED_FRAMES) {
        return m_dwell.current_gesture;
    }
    return GestureType::NONE;
}
```

### 6.4 Click Cooldown

```cpp
// In InputRouter.cpp
static constexpr int64_t CLICK_COOLDOWN_MS = 400;

bool InputRouter::can_click_now() {
    auto now = current_time_ms();
    if (now - m_last_click_time < CLICK_COOLDOWN_MS) return false;
    m_last_click_time = now;
    return true;
}
```

### 6.5 Hysteresis

```cpp
// Transition A→B requires A→NONE→B
// Track last non-NONE gesture
GestureType InputRouter::apply_hysteresis(GestureType incoming) {
    if (incoming == GestureType::NONE) {
        m_hysteresis_gate_open = true;
        m_last_non_none = GestureType::NONE;
        return GestureType::NONE;
    }
    if (incoming != m_last_non_none) {
        if (!m_hysteresis_gate_open) return GestureType::NONE;  // Gate closed — suppress
        m_last_non_none = incoming;
        m_hysteresis_gate_open = false;
    }
    return incoming;
}
```

---

## 7. Interaction State Machine (C++)

The state machine runs in C++ (`InputRouter`). Python sends raw gesture events. C++ decides state transitions.

### 7.1 States

```
INACTIVE          — System idle. No input injected. PEACE_SIGN (1s) → ACTIVE
ACTIVE            — System ready. No cursor movement. POINT → TRACKING, FIST → CLUTCH_RELEASED
TRACKING          — Cursor follows hand delta. PINCH → CLICKING, TWO_FINGER → SCROLLING, FIST → CLUTCH_RELEASED
CLICKING          — Left button held. PINCH released → TRACKING (mouse_up)
SCROLLING         — Scroll active. Finger change → TRACKING
CLUTCH_RELEASED   — Cursor frozen. POINT → TRACKING (new baseline), NONE → ACTIVE
```

### 7.2 Transition Rules

| From State | Trigger | To State | Action |
|---|---|---|---|
| Any | PEACE_SIGN (2s hold) | INACTIVE | Stop all input, release mouse |
| INACTIVE | PEACE_SIGN (1s hold) | ACTIVE | Enable input processing |
| ACTIVE | POINT | TRACKING | Record baseline position |
| ACTIVE | FIST | CLUTCH_RELEASED | Freeze cursor |
| ACTIVE | NONE | ACTIVE | No change |
| TRACKING | PINCH | CLICKING | `mouse_down(LEFT)` |
| TRACKING | TWO_FINGER_SCROLL | SCROLLING | Begin scroll |
| TRACKING | FIST | CLUTCH_RELEASED | Freeze cursor, `mouse_up(LEFT)` if dragging |
| TRACKING | NONE | ACTIVE | Hand lost |
| CLICKING | OPEN_PALM | TRACKING | `mouse_up(LEFT)` |
| SCROLLING | any other | TRACKING | Stop scroll |
| CLUTCH_RELEASED | POINT | TRACKING | New baseline = current hand position |
| CLUTCH_RELEASED | NONE | ACTIVE | Hand lost |

### 7.3 PEACE_SIGN Hold Timer (C++)

```cpp
// Track how long PEACE_SIGN has been held
constexpr int64_t ACTIVATE_MS = 1000;
constexpr int64_t DEACTIVATE_MS = 2000;

void InputRouter::handle_peace_sign(const GestureEvent& ev) {
    if (m_peace_hold_start == 0) {
        m_peace_hold_start = ev.timestamp_ms;
    }
    int64_t held_ms = ev.timestamp_ms - m_peace_hold_start;

    if (m_state == State::INACTIVE && held_ms >= ACTIVATE_MS) {
        m_state = State::ACTIVE;
        m_peace_hold_start = 0;
    } else if (m_state != State::INACTIVE && held_ms >= DEACTIVATE_MS) {
        m_state = State::INACTIVE;
        m_peace_hold_start = 0;
        if (m_is_dragging) { m_mouse->release(MouseButton::LEFT); m_is_dragging = false; }
    }
}
```

---

## 8. Cursor Smoothing: The 1€ Filter

The 1€ Filter is implemented in `core/src/utils/SmoothingFilter`. Its parameters:

| Parameter | Config key | Default | Effect |
|---|---|---|---|
| `min_cutoff` | `smoother.min_cutoff` | 1.0 | Lower = more smoothing at rest (less jitter, more lag) |
| `beta` | `smoother.beta` | 0.007 | Higher = faster response to movement (less lag, more jitter) |
| `d_cutoff` | (hardcoded) | 1.0 | Derivative cutoff, usually left at 1.0 |

**Current default (min_cutoff=1.0, beta=0.007)** is a reasonable starting point for 70cm, normal lighting. The calibration wizard must expose these for user tuning.

**Scroll does not use the 1€ filter** — scroll uses velocity (delta-Y between frames) directly to drive the scroll wheel.

---

## 9. Two-Hand Gestures (Phase 8)

Two-hand gestures are not implemented in V1. They require:
1. `max_num_hands=2` in MediaPipe tracker
2. Both hand events transmitted per frame (IPC protocol extension)
3. Two-hand state matching in C++ InputRouter

### Planned Two-Hand Gestures

| Gesture | Both Hands | Action |
|---|---|---|
| PINCH SPREAD | Both hands, thumbs + indexes | Zoom in |
| PINCH SQUEEZE | Both hands, thumbs + indexes | Zoom out |
| GRAB RESIZE | One FIST + other hand | Object resize (Phase 14) |

### Two-Hand Pinch Distance → Zoom

```python
# Compute distance between left and right hand index fingers
def two_hand_pinch_distance(left_lms, right_lms) -> float:
    left_index  = left_lms[8]
    right_index = right_lms[8]
    return math.sqrt((left_index.x - right_index.x)**2 + (left_index.y - right_index.y)**2)

# Map to zoom delta
zoom_delta = (current_dist - previous_dist) * ZOOM_SENSITIVITY
```

---

*Document 03 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*

---

## Plan amendment — Hand-first multimodal direction (2026-10-30)

Hand gesture recognition remains the primary interaction engine. Gaze and voice are separate subsystems and must not be added as classes to the hand landmark classifier.

**Gaze:** use calibrated and smoothed gaze only to position the pointer when hand control is not engaged. Gaze loss/low confidence holds the last safe pointer position or yields ownership. A gaze-positioned control is not activated automatically. In particular, remove/disable any product-path wink, blink, squint, eyelid or gaze-dwell action. Ordinary blinking must not interrupt tracking or trigger anything.

**Voice:** local speech recognition feeds a deterministic allow-listed parser. Initial command: “click” / “click it”. A valid voice intent requests one click at the current stable pointer target, whether that target was positioned by gaze or by POINT/hand control. It must pass listening-state, confidence, freshness, duplicate, source-ownership and target-stability gates. Unknown or ambiguous speech produces no OS action. PINCH remains the direct hand click/drag path; voice click is an additional explicit option.

**Pointer arbitration:** physical mouse override > active deliberate hand control > gaze tracking. Voice does not own/move the pointer. Any change of pointer owner invalidates a pending target until it is revalidated.

The existing gesture vocabulary, classifier and safety design remain relevant to hand gestures. ML/dataset work is for hand landmarks only; gaze samples and audio/transcripts are not to be mixed into the hand gesture training dataset. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) for the complete interaction and safety contract.
