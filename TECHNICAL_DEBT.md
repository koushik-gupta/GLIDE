# Technical Debt Tracker
## GestureFlow — All Known Shortcuts and Their Replacement Plans

> **Rule:** Every shortcut taken must be documented here before it is committed.  
> Every item must state: what it is, why it was taken, what replaces it, and by which phase.  
> Do NOT delete entries — mark them as RESOLVED with a date.

---

## Format

```
## TD-NNN: Short Description
- **Status:** OPEN | RESOLVED (date)
- **Location:** file path(s)
- **What:** Description of the shortcut or deficiency
- **Why taken:** Honest explanation
- **Risk:** What breaks if this is not fixed
- **Replacement:** What the correct solution is
- **Must fix by:** Phase N (reason)
```

---

## TD-001: Hand-Rolled JSON Parser in IpcServer.cpp

- **Status:** OPEN  
- **Location:** `core/src/pipeline/IpcServer.cpp`  
- **What:** The IPC server uses a custom string-parsing approach to deserialise JSON from the Python AI layer instead of a proper JSON library.  
- **Why taken:** Avoided adding a CMake dependency during initial prototyping; faster to write for the simple structure of `GestureEvent`.  
- **Risk:** The parser fails silently or crashes on JSON with escaped characters (e.g., `\"`, `\\n` in string values), Unicode, or non-trivial nesting. This is BUG-007.  
- **Replacement:** Add `nlohmann/json` as a header-only CMake FetchContent dependency. Replace the custom parser with `nlohmann::json::parse()`.  
- **Must fix by:** Phase 7 (before the state machine formalisation — parser failures could cause incorrect state transitions that are hard to debug)

---

## TD-002: Absolute Cursor Mapping in InputRouter.cpp

- **Status:** OPEN  
- **Location:** `core/src/pipeline/InputRouter.cpp` — `handle_cursor_move()` or equivalent  
- **What:** The cursor position is calculated by mapping the hand landmark position directly to screen coordinates. Camera frame position → screen position (absolute mapping).  
- **Why taken:** The simplest implementation to get end-to-end cursor movement working in a prototype.  
- **Risk:** Requires the user to hold their arm in exact positions to reach screen edges (gorilla arm fatigue). Causes cursor jumps when the hand re-enters the frame. Will produce poor results and invalid data in any user study. Research unanimously confirms this model is unusable for real interaction.  
- **Replacement:** Implement the clutch model (relative/delta mapping). See `GESTURE_ENGINE.md §1.3` for the exact design. FIST = clutch release (cursor freezes, hand repositions), POINT = clutch engage (delta tracking from re-entry position).  
- **Must fix by:** Phase 5 — CRITICAL PATH. Do NOT conduct any user testing until this is replaced.

---

## TD-003: Hardcoded Port 7878 in core/src/main.cpp

- **Status:** OPEN  
- **Location:** `core/src/main.cpp`  
- **What:** The IPC listen port is hardcoded as `7878` in the C++ engine instead of being read from the configuration file.  
- **Why taken:** Expedient during development; avoids needing to parse the config file in main.cpp.  
- **Risk:** Low. If the user changes `engine_port` in `gestureflow.json`, the change has no effect. Only affects scenarios where the port is in use by another application.  
- **Replacement:** Read `engine_port` from `gestureflow.json` at startup. The Rust daemon already reads and persists this value; the C++ engine should receive it either via a command-line argument (simplest) or by reading the config file directly.  
- **Must fix by:** Phase 7 (config-driven architecture required before state machine formalisation)

---

## TD-004: max_num_hands=1 Hardcoded in tracker.py

- **Status:** OPEN  
- **Location:** `ai/src/tracker.py` — `mp.solutions.hands.Hands()` initialisation  
- **What:** MediaPipe is initialised with `max_num_hands=1`, preventing dual-hand tracking regardless of any future configuration.  
- **Why taken:** Dual-hand support was not needed for the initial prototype. Simplifies classifier logic (only one hand's events to route).  
- **Risk:** Low for V1 (two-hand gestures not in scope). Blocks Phase 8 (two-hand zoom, grab/resize) without a code change.  
- **Replacement:** Read `max_num_hands` from config (default: 1, Phase 8 changes to 2). Pass both hand results when `max_num_hands=2`.  
- **Must fix by:** Phase 8 (two-hand interaction)

---

## TD-007: No Temporal Context in Gesture Classifier

- **Status:** RESOLVED (2026-10-04)  
- **Location:** `ai/src/classifier.py`, `ai/src/main.py`  
- **Fix applied:** Added `TemporalClassifier` class with a `deque(maxlen=5)` sliding window and 4/5 majority vote. `main.py` now uses `TemporalClassifier.update()` as the production entry point. Buffer is reset via `classifier.reset()` on hand-lost. Cursor coordinates remain live (no positional lag).

- **Status:** OPEN  
- **Location:** `ai/src/classifier.py`  
- **What:** The classifier operates on a single frame. Each frame is classified independently with no memory of the previous frame. There is no temporal buffer or majority vote.  
- **Why taken:** Simplest possible classifier for initial proof-of-concept.  
- **Risk:** Gesture classification flickers visibly between classes as the hand moves. Any transient pose that matches a gesture class triggers an action on that single frame. The system is unusable for real interaction. This is BUG-006.  
- **Replacement:** Implement `TemporalClassifier` with N=5 frame sliding window and 4/5 majority vote. Full implementation in `GESTURE_ENGINE.md §5`.  
- **Must fix by:** Phase 3 — CRITICAL PATH. Temporal buffer is required before accuracy benchmarking can produce meaningful results.

---

## TD-006: No Confidence Propagation from MediaPipe to Actions

- **Status:** OPEN  
- **Location:** `ai/src/classifier.py`, `ai/src/tracker.py`  
- **What:** The MediaPipe detection confidence score is available but is not propagated to the `GestureEvent` sent to C++. The C++ safety engine cannot apply the confidence threshold guard.  
- **Why taken:** The initial prototype sent only gesture type and cursor coordinates.  
- **Risk:** The C++ safety engine Layer 1 (confidence threshold guard, threshold = 0.70) cannot function without a confidence score in the `GestureEvent`. Low-quality detections are treated identically to high-quality detections.  
- **Replacement:** Add `confidence: float` field to `GestureEvent` in the Python IPC protocol. Derive confidence from `hand_landmarks.landmark[0]` visibility score or from MediaPipe's `multi_hand_world_landmarks` confidence. Apply the 0.70 threshold in C++.  
- **Must fix by:** Phase 4 (confidence required for the improved rule-based engine)

---

## TD-007: Single Monitor Assumption in MouseController.cpp

- **Status:** OPEN  
- **Location:** `core/src/input/MouseController.cpp`  
- **What:** Cursor positioning uses `GetSystemMetrics(SM_CXSCREEN)` and `GetSystemMetrics(SM_CYSCREEN)`, which return only the dimensions of the primary monitor. On multi-monitor setups, the cursor cannot be moved onto secondary monitors.  
- **Why taken:** Single-monitor was the development environment. Simpler to implement initially.  
- **Risk:** Any user with multiple monitors will find the cursor trapped on the primary screen. This is BUG-002.  
- **Replacement:** Replace with `GetSystemMetrics(SM_CXVIRTUALSCREEN)` and `GetSystemMetrics(SM_CYVIRTUALSCREEN)`, which return the bounding dimensions of the entire virtual desktop across all monitors. Also use `GetSystemMetrics(SM_XVIRTUALSCREEN)` and `SM_YVIRTUALSCREEN` for the virtual desktop origin (may not be 0,0 on all configurations).  
- **Must fix by:** Phase 1 — simple fix with significant impact for multi-monitor users.

---

## TD-008: Uninitialised m_last_y in InputRouter.cpp

- **Status:** OPEN  
- **Location:** `core/src/pipeline/InputRouter.cpp` — scroll handling code  
- **What:** The variable tracking the previous frame's Y landmark position for scroll delta computation is not explicitly initialised to a safe value. On the first scroll frame, the delta is computed from an undefined initial value.  
- **Why taken:** Oversight during initial implementation.  
- **Risk:** On the first scroll gesture of any session, the scroll delta will be a large garbage value, causing the page to scroll wildly. This is BUG-001.  
- **Replacement:** Initialise `m_last_y = -1.0f` (sentinel for "no previous frame") in the constructor. Add a guard: `if (m_last_y < 0.0f) { m_last_y = current_y; return; }` on first scroll frame.  
- **Must fix by:** Phase 1 — quick fix that prevents a visible bug on every first scroll.

---

## TD-009: CSS @import Inside CSS Block in globals.css

- **Status:** RESOLVED (2026-10-04)  
- **Location:** `ui/app/globals.css`  
- **Fix applied:** Moved `@import url(...)` for Google Fonts to line 1, before `@import "tailwindcss"` and all other directives. Build now produces zero warnings. All 5 static routes compile successfully.  
- **Location:** `ui/app/globals.css`  
- **What:** One or more `@import url(...)` statements are placed inside a `@layer`, `@theme`, or other CSS rule block instead of at the top of the file.  
- **Why taken:** Editing error during UI development.  
- **Risk:** PostCSS/Tailwind v4 cannot build. The entire Next.js UI fails to compile. The UI is completely non-functional. This is BUG-004.  
- **Replacement:** Move ALL `@import url(...)` statements to the very first lines of `globals.css`, before any other CSS declaration. PostCSS resolves @imports before processing any other rules.  
- **Must fix by:** Phase 1 — CRITICAL. Blocks ALL UI development.

---

## TD-010: is_thumb_extended() Assumes Right Hand

## TD-006: is_thumb_extended() Assumes Right Hand

- **Status:** RESOLVED (2026-10-04)  
- **Location:** `ai/src/classifier.py`  
- **Fix applied:** `is_thumb_extended()` now takes `is_right_hand: bool` and uses direction-appropriate comparison (`tip.x < mcp.x` for right, `tip.x > mcp.x` for left). `main.py` passes `frame.is_right_hand` from MediaPipe handedness label.

---

## TD-011: No Authentication on IPC Port 7878

- **Status:** OPEN (ACCEPTED FOR V1)  
- **Location:** `core/src/pipeline/IpcServer.cpp`  
- **What:** The C++ IPC server accepts any TCP connection on port 7878 without authentication. Any process running on the same machine can connect and send arbitrary gesture events, gaining full cursor and keyboard control.  
- **Why taken:** The port is bound to `127.0.0.1` only, limiting exposure to local processes. Single-user machine assumption is valid for V1.  
- **Risk:** On a multi-user machine, a malicious process could inject cursor events. On a shared machine (corporate, lab), this is a real threat.  
- **Replacement:** In V2: implement a connection token. The Rust daemon generates a session token at startup, writes it to a permissions-restricted file, and the Python AI layer reads and includes it in every connection handshake. C++ server rejects connections without the correct token.  
- **Must fix by:** V2 (before any deployment on shared/multi-user machines)

---

## TD-012: Tray Icon _config Parameter Unused in tray.rs

- **Status:** OPEN  
- **Location:** `daemon/src/tray.rs`  
- **What:** The tray icon setup function accepts a `_config` parameter that is not used. This produces a Rust compiler warning.  
- **Why taken:** The parameter was added in anticipation of tray-icon-driven config changes that have not yet been implemented.  
- **Risk:** Low — only a compiler warning. No functional issue.  
- **Replacement:** Either implement tray-config integration (update tray icon/tooltip based on config state) or remove the parameter and re-add it when needed.  
- **Must fix by:** Phase 7 (clean up warnings before state machine work)

---

## RESOLVED ITEMS

*None yet — all items are currently open.*

---

*Last updated: 2026-10-04*  
*To add an item: assign the next TD-NNN number, fill in all fields, and commit with message `[TECH-DEBT] Add TD-NNN: short description`.*
