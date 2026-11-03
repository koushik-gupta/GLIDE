# 02 — System Architecture
## GestureFlow: Runtime, Data Flow, IPC Protocol, and ADRs

> **Document class: Windows-oriented architecture reference.** The diagrams and ADRs below preserve the original Windows-centric design. The current cross-platform target is specified in [12_CROSS_PLATFORM_ARCHITECTURE.md](./12_CROSS_PLATFORM_ARCHITECTURE.md). The active prototype currently uses `main_hybrid.py` with direct Python Win32 input; see the [audit report](./GESTUREFLOW_FULL_AUDIT_REPORT.md) before treating any diagram as as-built. Phase 0 documentation review was closed on 2026-10-28.

> **Cross-platform architecture amendment (2026-11-01):** The long-term target is one shared GLIDE vision/interaction core and C++ input router with platform-specific Windows, macOS, Linux X11 and consent-based Linux Wayland adapters. See [12_CROSS_PLATFORM_ARCHITECTURE.md](./12_CROSS_PLATFORM_ARCHITECTURE.md) for the target, capability contract, IPC, permission model and migration plan. This is a design baseline, not a claim that macOS/Linux are implemented. The code in this document remains a Windows-oriented reference until migrated and audited.

**Status:** 🔧 IN PROGRESS  
**Last updated:** 2026-11-03  
**Audience:** All developers  
**Related docs:** [03_GESTURE_ENGINE](./03_GESTURE_ENGINE.md) · [05_CROSS_DEVICE_TRANSFER](./05_CROSS_DEVICE_TRANSFER.md)

---

> **IPC implementation status (2026-11-03):** The protocol and transport description in the legacy sections below is retained as historical Windows/TCP reference material. A newer local-IPC implementation has been developed and validated on the separate branch `feat/cross-platform-ipc-phase2` at commit `44f17e0`. It uses Windows named pipes and Unix-domain sockets on Linux, with bounded newline-delimited JSON frames and correlated session/sequence responses. The branch has **not** been merged into `main`; the current `main` source must not be assumed to contain these changes. See [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md) for exact test evidence and remaining refinements.

## 1. System Overview

GestureFlow is a **three-process Windows desktop application**. Each process owns one responsibility:

| Process | Technology | Responsibility |
|---|---|---|
| Python AI Layer (`ai/`) | Python 3.11+, MediaPipe, OpenCV | Camera capture, hand landmark detection, gesture classification, IPC client |
| C++ Core Engine (`core/`) | C++17, Win32, Winsock | IPC server, gesture routing, OS input injection (SendInput), cursor smoothing |
| Rust Daemon (`daemon/`) | Rust, Tokio, Axum | System tray, config REST API, static file server for the Next.js UI |

The **Next.js UI** (`ui/`) is a static web application served by the Rust daemon — it is not a separate process.

---

## 2. Runtime Architecture Diagram

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                              USER'S DESKTOP                                  │
│                                                                              │
│  ┌──────────────────────┐   JSON / TCP:7878   ┌────────────────────────┐    │
│  │   PYTHON AI LAYER    │ ──────────────────►  │   C++ CORE ENGINE      │    │
│  │   (ai/src/)          │                      │   (core/src/)          │    │
│  │                      │                      │                        │    │
│  │  OpenCV camera cap.  │                      │  IpcServer (Winsock)   │    │
│  │  MediaPipe Hands     │                      │  InputRouter           │  SendInput()  │
│  │  GestureClassifier   │                      │  SmoothingFilter (1€)  │ ──────────► OS │
│  │  IpcClient (TCP)     │                      │  MouseController       │    │
│  │  Config              │                      │  KeyboardController    │    │
│  └──────────────────────┘                      └────────────────────────┘    │
│                                                                              │
│  ┌──────────────────────────────────────────────────────────────────────┐   │
│  │   RUST DAEMON  (daemon/src/)                                          │   │
│  │   System Tray  ·  Config API :8787  ·  Static File Server :8787      │   │
│  └──────────────────────────────────────────────────────────────────────┘   │
│                                    ▲                                         │
│                                    │ HTTP / REST                             │
│  ┌──────────────────────┐          │                                         │
│  │   NEXT.JS UI          │ ─────────┘                                        │
│  │   Settings / Lab      │                                                   │
│  │   Playground          │                                                   │
│  └──────────────────────┘                                                   │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Full Gesture Pipeline (V1 Target — All Safety Layers Included)

```
WEBCAM
  │
  ▼
FRAME ACQUISITION
  OpenCV VideoCapture, 30fps, buffer_size=1 (prevents lag accumulation)
  │
  ▼
IMAGE PREPROCESSING
  Horizontal flip (mirror view), brightness estimation
  │
  ▼
MEDIAPIPE HAND DETECTION
  mediapipe.solutions.hands or Tasks API
  Outputs: 21 3D landmarks [0,1], hand_detected bool, detection_confidence
  │
  ├─ hand_detected=False → send GestureEvent{type=NONE}
  ▼
LANDMARK NORMALIZATION
  Translate: subtract wrist (landmark[0]) → origin
  Scale: divide by palm_size (dist(lm[0], lm[9]))
  Result: 63 floats invariant to position, scale, and camera distance
  │
  ▼
FEATURE EXTRACTION
  Per-finger extension check (tip.y vs pip.y, handedness-aware)
  Pinch distance (thumb tip to index tip, normalized by palm_size)
  Inter-finger distances for two-hand gestures (Phase 8+)
  │
  ▼
TEMPORAL BUFFER  (N = 5 frames)
  Sliding window of last 5 frame classifications
  Majority vote: a gesture is confirmed when ≥4/5 frames agree
  │
  ▼
GESTURE CLASSIFIER
  Phase 4: Rule-based geometry
  Phase 11+: ONNX ML model (MLP or LSTM)
  Output: GestureType enum, confidence score [0,1]
  │
  ▼
CONFIDENCE GUARD  (Safety Engine Layer 1)
  confidence < 0.70  →  output NONE
  │
  ▼
DWELL TIMER  (Safety Engine Layer 2)
  Gesture must be present for ≥3 consecutive frames
  Counter reset on any class change
  │
  ▼
HYSTERESIS  (Safety Engine Layer 3)
  Transition A→B requires A→NONE→B
  Prevents oscillation between similar poses
  │
  ▼
GESTURE COOLDOWN  (Safety Engine Layer 4)
  Click: suppress for 400ms after trigger
  Scroll: continuous, no cooldown
  │
  ▼
IPC CLIENT  (Python)
  Serialize GestureEvent → newline-delimited JSON
  Send over TCP to 127.0.0.1:7878
  Auto-reconnect on disconnect (background thread, 2s retry)
  │
  ▼ (TCP, ~5μs latency on localhost)
IPC SERVER  (C++)
  Winsock SOCK_STREAM, SO_REUSEADDR
  Newline-delimited message framing with accumulation buffer
  Deserialise JSON → GestureEvent struct
  Fire callback → InputRouter
  │
  ▼
INTERACTION STATE MACHINE  (C++ InputRouter)
  States: INACTIVE, ACTIVE, TRACKING, CLUTCH_RELEASED, CLICKING, SCROLLING
  Transitions defined by incoming GestureEvent type
  │
  ▼
ACTION DISPATCHER  (C++ InputRouter)
  CURSOR  → delta computation → 1€ filter → SendInput(MOUSEEVENTF_MOVE)
  CLICK   → SendInput(LEFTDOWN) + SendInput(LEFTUP)
  DRAG    → SendInput(LEFTDOWN) … SendInput(LEFTUP) on release
  SCROLL  → delta-Y velocity → SendInput(MOUSEEVENTF_WHEEL)
  KB SHORTCUT → SendInput(keyboard events)
  TRANSFER → (Phase 17) gesture grab state machine → network layer
  │
  ▼
WINDOWS OS
  Cursor moves, clicks, scrolls, shortcuts fire
```

---

## 4. IPC Protocol

**Transport:** TCP, localhost only (`127.0.0.1`), port `7878`  
**Direction:** Python → C++ (one-way for V1; bidirectional config hot-reload planned for V2)  
**Format:** Newline-delimited JSON — each message is one UTF-8 JSON object followed by `\n`  
**Latency:** ~5μs on localhost loopback — negligible at 30fps

### 4.1 GestureEvent JSON Schema

```json
{
  "gesture_type":  "POINT",
  "cursor_x":      0.48321,
  "cursor_y":      0.31204,
  "confidence":    0.953,
  "is_right_hand": true,
  "timestamp_ms":  1700000000123,
  "label":         "Point"
}
```

### 4.2 GestureType Enum Values

| Value | Trigger Pose | Default Action | Notes |
|---|---|---|---|
| `NONE` | No hand, low confidence | Nothing | Safe default |
| `POINT` | Index finger up, others curled | Move cursor | Primary navigation gesture |
| `PINCH` | Thumb tip near index tip | Click / drag | Normalized distance threshold |
| `TWO_FINGER_SCROLL` | Index + middle up, others curled | Scroll | Velocity-sensitive |
| `THREE_FINGER_SWIPE` | Index + middle + ring up + horizontal motion | Switch virtual desktop | Requires temporal history |
| `FIST` | All fingers curled | Clutch release | Cursor freezes, hand repositions |
| `PEACE_SIGN` | Index + middle up, ring + pinky curled, thumb in | Activate / Deactivate | Hold: 1s activate, 2s deactivate |
| `THUMBS_UP` | Thumb extended upward, others curled | Volume up | Optional mode |
| `THUMBS_DOWN` | Thumb extended downward, others curled | Volume down | Optional mode |
| `OPEN_PALM` | All five fingers extended | Drag release | Used in clutch + transfer |
| `CUSTOM_1/2/3` | User-defined | Configurable | Phase 8+ |

### 4.3 Future: Bidirectional Protocol

In V2, C++ will be able to send commands back to Python:
- `CMD_SET_SENSITIVITY` — hot-reload sensitivity without restart
- `CMD_PAUSE` / `CMD_RESUME` — from tray icon hotkey to Python
- `CMD_CALIBRATE` — trigger a calibration measurement cycle

---

## 5. Port Map

| Port | Process | Protocol | Bound to | Purpose |
|---|---|---|---|---|
| 7878 | C++ Engine (listens) | TCP | 127.0.0.1 | Receives GestureEvents from Python AI |
| 8787 | Rust Daemon (listens) | HTTP | 127.0.0.1 | Settings REST API + static UI file server |
| 9878 | Rust Daemon (future) | HTTPS/TLS | 0.0.0.0 | File transfer server (Phase 17) |

> **Security note:** Ports 7878 and 8787 are bound to `127.0.0.1` only. Any other process on the machine can connect — this is acceptable for V1 (single-user). Review before any networked deployment.

---

## 6. Architecture Decision Records (ADRs)

### ADR-001 — Runtime Architecture: Three Separate Processes

**Decision:** Python AI + C++ Engine + Rust Daemon run as three separate OS processes.

**Options considered:**
- A: Single Python process with `pyautogui` for OS input
- B: Python AI + C++ Engine (current) ✅
- C: Native C++ monolith with embedded MediaPipe C++ API
- D: Rust daemon orchestrating Python subprocess
- E: Tauri desktop shell + Python service

**Why B wins for V1:**
- Python is mandatory for MediaPipe (Python-first ecosystem; C++ MediaPipe API requires significant setup).
- C++ is mandatory for Win32 `SendInput` — Python's `pyautogui` via ctypes adds ~2ms overhead per call and shares the GIL with the camera thread.
- Rust has the right properties for a persistent background process (near-zero RAM, instant start, memory safety, async I/O via tokio).
- Fault isolation: Python crash does not kill C++ engine.
- Team separation: each layer can be developed and restarted independently.

**Why C wins for V2:**
- Eliminates Python runtime from the installer (~150MB saved).
- Sub-millisecond input injection latency (no IPC overhead).
- MediaPipe C++ API is documented and supported for desktop use.
- Estimated migration effort: 4–6 developer-weeks.

**Rejected options:**
- A: Python GIL prevents true parallelism between camera thread and input thread. `pyautogui` latency is unacceptable for interactive pointer control.
- D: Rust has no native MediaPipe bindings; FFI to Python adds more complexity than benefit.
- E: Tauri + cross-platform adds scope; Win32 dependency makes cross-platform a separate major project anyway.

---

### ADR-002 — Gesture Recognition: Hybrid (Rules First, ML Later)

**Decision:** Rule-based classifier for MVP and V1. ML experiment (Experiment A) in Phase 11–12. ML replaces rules in production only if it shows ≥15% accuracy improvement on user-independent test data.

**Why:**
- Rule-based works for ≤8 simple static gestures in controlled conditions.
- Rule-based is transparent, debuggable, and requires no data.
- ML requires a dataset — Phase 10. Building ML before collecting data is premature.
- The kinivi pipeline (Apache 2.0) provides the ML infrastructure when ready.

**Decision boundary:** See [ML_AND_DATASET.md](./04_ML_AND_DATASET.md) for the full experiment protocol.

---

### ADR-003 — Cursor Mapping: Relative (Clutch) Model

**Decision:** Relative (clutch/touchpad) cursor model. **Mandatory before any user testing.**

**Current state:** `InputRouter.cpp:handle_cursor_move()` uses absolute mapping. This is a known prototype shortcut (BUG — must fix in Phase 5).

**Implementation:**
- `FIST` gesture → clutch RELEASED: cursor position freezes, hand movement has no effect
- `POINT` gesture → clutch ENGAGED: new baseline established at re-entry position; only delta from baseline drives cursor

**Why absolute mapping is wrong:**
- Requires the user to hold their arm in exact positions to reach screen edges → rapid fatigue
- Any accidental hand drop causes a cursor jump
- No mature gesture mouse product uses absolute mapping for general use

---

### ADR-004 — IPC Protocol: Newline-Delimited JSON over TCP

**Decision:** JSON for V1. Binary (MessagePack or Protobuf) only in V2 if benchmarks justify it.

**Why:** The 5μs TCP loopback overhead is 0.015% of a 33ms frame budget. Replacing JSON with binary saves ~2ms per frame. This is premature optimisation for V1. JSON is human-readable, debuggable, and requires no additional dependencies.

**Security note:** No authentication on port 7878 in V1 (localhost-only, single-user assumption). Review before V2 if multi-user scenarios arise.

---

### ADR-005 — Frontend: Next.js + Tailwind v4 Static Export

**Decision:** Next.js (App Router) + Tailwind CSS v4 + TypeScript + Lucide React. Static export served by the Rust Axum daemon.

**Why:** Static export eliminates a Node.js server in production. The Rust daemon serves the pre-built `ui/out/` directory over HTTP. Tailwind v4's `@theme` directive enforces the design system.

**Known issue:** `ui/app/globals.css` has `@import url(...)` inside a Tailwind `@layer` block (BUG-004). This breaks PostCSS. Fix: move all `@import` statements to line 1 of the file.

---

### ADR-006 — Cross-Device Transport: mDNS + TLS 1.3

**Decision:** mDNS for peer discovery, TLS 1.3 over TCP for file transfer, SHA-256 integrity, PIN or QR code pairing.

**Why not WebRTC:** Unnecessary complexity for LAN-only transfer. STUN/TURN not needed.  
**Why not raw UDP:** No reliable delivery guarantees; transfer integrity requires checksumming at the application layer anyway.  
**Why TLS:** Industry standard; excellent Rust library support (rustls/tokio-rustls); TLS 1.3 has forward secrecy by default.

Full design: [CROSS_DEVICE_TRANSFER.md](./05_CROSS_DEVICE_TRANSFER.md).

---

### ADR-007 — Mobile Companion: Progressive Web App (PWA)

**Decision:** PWA served by the Rust daemon over HTTPS on the local network, not a native app.

**Why:** No app store installation. Works on both Android (Chrome) and iOS (Safari). Service worker allows offline shell display. Estimated development: ~2 developer-weeks for a functional file receiver.

**Rejected:** Native Android app (Play Store, Kotlin, longer timeline); Flutter (extra runtime, complexity).

---

## 7. Process Startup Sequence

```
Rust Daemon starts first
  → Reads / creates gestureflow.json in %LOCALAPPDATA%
  → Binds Config API on 127.0.0.1:8787
  → Shows system tray icon
  → (Future) Spawns C++ Engine and Python AI as child processes

C++ Engine starts
  → Reads engine_port from config (or defaults to 7878)
  → Binds IpcServer on 127.0.0.1:7878
  → Registers global hotkeys (Ctrl+Shift+G pause, Ctrl+Shift+Q stop)
  → Enters message loop

Python AI Layer starts
  → Reads config from gestureflow.json
  → Opens webcam (camera_index from config)
  → Connects IpcClient to 127.0.0.1:7878 (retries until C++ Engine is ready)
  → Enters frame capture loop at 30fps
```

> Currently the startup order is manual (`run_dev.ps1`). In V1, the Rust daemon should spawn and supervise the other two processes.

---

## 8. Win32 Input Injection Notes

The C++ engine uses **`SendInput()`** exclusively for all OS input injection. This is the correct, modern Win32 API because:

- NOT blocked by UAC (unlike older `mouse_event()` API)
- Works with most applications including DirectX games
- Supports `MOUSEEVENTF_VIRTUALDESK` for multi-monitor setups
- Required for correct absolute positioning across multiple monitors

**Multi-monitor fix needed (BUG-002):** Currently uses `SM_CXSCREEN` / `SM_CYSCREEN` (primary monitor dimensions only). Must change to `SM_CXVIRTUALSCREEN` / `SM_CYVIRTUALSCREEN` (virtual desktop total dimensions) for correct behaviour on multi-monitor setups.

---

## 9. 1€ Filter (Cursor Smoothing)

The SmoothingFilter class in `core/src/utils/` implements the **One Euro Filter** (Casiez, Roussel, Vogel — CHI 2012):

- **Adaptive:** uses more smoothing when the signal is slow (reduces jitter), less smoothing when the signal is fast (reduces lag)
- **Two parameters:** `min_cutoff` (rest smoothing, default 1.0) and `beta` (speed response, default 0.007)
- **Computational cost:** O(1) per sample, ~10 floating-point operations

Current default parameters are reasonable starting values. The calibration wizard (Phase 6) must expose these for user tuning. Research shows the optimal values differ between users — a one-size-fits-all default will not be optimal for everyone.

---

*Document 02 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*

---

## Plan amendment — Hand-first multimodal direction (2026-10-30)

The architecture must now represent three distinct input responsibilities:

| Input | Responsibility | Restrictions |
|---|---|---|
| Hand tracking | Primary gesture control: relative cursor movement, clutch, PINCH click/drag, scrolling | Owns pointer while deliberate hand interaction is active |
| Gaze tracking | Smooth, calibrated pointer positioning and target pointing when hand control is idle | No blink/wink/dwell click or action mapping |
| Voice | Explicit allow-listed action at the current pointer target; initial intent is “click” / “click it” | Does not move cursor; no arbitrary natural-language or shell execution |

**Pointer source arbitration:** physical-mouse override takes precedence, then active hand control, then gaze. Never allow hand and gaze to inject competing cursor movement. Voice is an action-request channel, not a fourth pointer source. A voice request is rejected unless the pointer target is fresh, stable, and still owned by the same source that positioned it.

**Voice pipeline:** microphone in a push-to-talk or explicitly enabled listening state → replaceable local/offline speech-recognition adapter → deterministic allow-listed intent parser → confidence/freshness/deduplication/target checks → shared input dispatcher → one action and UI feedback. A recogniser/provider has not yet been selected; evaluate options before adding a dependency. Raw audio must not be persisted or sent to cloud services. Show a visible listening indicator and fail closed when recognition or target validation fails.

**Gaze pipeline:** eye/iris estimation → calibration and quality/confidence checks → gaze-specific temporal smoothing → pointer arbiter. Natural blinking is ignored, not interpreted. Low-confidence gaze holds the last safe position or yields pointer ownership. Do not reuse hand smoothing thresholds without measurement.

The Python→C++ diagrams remain target architecture only where the current audit says those paths are not connected to the active hybrid runtime. These new modality requirements do not resolve the runtime split by themselves. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md).

### ADR-011 — Hand-First Multimodal Interaction

**Decision (2026-10-30):** Hand gestures remain the primary control. Gaze is restricted to calibrated/smoothed pointer tracking. Voice is an explicit action-request channel at a stable target positioned by hand or gaze. Physical mouse override takes precedence; active hand control takes precedence over gaze.

**Constraints:** No blink/wink/dwell actions, no competing pointer injection, and no voice-triggered action against a stale or ownerless target.

### ADR-012 — Local Voice Commands

**Decision (2026-10-30):** Speech recognition runs behind a replaceable adapter, with local/offline recognition as a product requirement. Begin with a deterministic allow-list for “click” / “click it”.

**Constraints:** Explicit listening state, visible microphone indicator, one action per utterance, duplicate/freshness/target checks, no raw-audio retention/upload and no arbitrary natural-language execution.

### ADR-013 — Gaze Is Pointer-Only

**Decision (2026-10-30):** Gaze output may position the pointer after calibration, confidence checks and smoothing. It never activates controls by itself.

**Constraints:** Natural blinking/winking is not an action; no gaze dwell-click. Low-confidence tracking holds the last safe pointer or yields ownership.

