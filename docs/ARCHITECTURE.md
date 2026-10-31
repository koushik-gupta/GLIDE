# GestureFlow Architecture — Redirected

> ⚠️ **This file has been superseded by the full documentation library.**
> All content from this file has been expanded, corrected, and reorganised into the multi-document library below.

---

## 📚 New Documentation Library

All architecture, design, research, and engineering documentation now lives in the `docs/` directory.

| Document | Description |
|---|---|
| [00_INDEX.md](./00_INDEX.md) | **START HERE** — Master index and quick reference |
| [01_PROJECT_OVERVIEW.md](./01_PROJECT_OVERVIEW.md) | Vision, goals, personas, honest current state |
| [02_SYSTEM_ARCHITECTURE.md](./02_SYSTEM_ARCHITECTURE.md) | Runtime architecture, pipeline, IPC protocol, ADRs |
| [03_GESTURE_ENGINE.md](./03_GESTURE_ENGINE.md) | Gesture vocabulary, normalisation, classifier, safety engine |
| [04_ML_AND_DATASET.md](./04_ML_AND_DATASET.md) | ML strategy, dataset spec, training pipeline |
| [05_CROSS_DEVICE_TRANSFER.md](./05_CROSS_DEVICE_TRANSFER.md) | Transfer architecture, networking, security |
| [06_FRONTEND_AND_UI.md](./06_FRONTEND_AND_UI.md) | Design system, pages, calibration, onboarding, accessibility |
| [07_RESEARCH_AND_UX.md](./07_RESEARCH_AND_UX.md) | Research findings, experiments A–E, UX studies |
| [08_ENGINEERING_QUALITY.md](./08_ENGINEERING_QUALITY.md) | Testing, observability, CI/CD, packaging |
| [09_ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md) | 31-phase roadmap with task lists and exit criteria |
| [10_RISK_AND_DECISIONS.md](./10_RISK_AND_DECISIONS.md) | Risk register, feature prioritisation, license inventory |

---

## Quick Summary (for navigation)

GestureFlow is a **three-process Windows desktop application**:
- **Python AI layer** — MediaPipe hand tracking + gesture classification → sends JSON events over TCP:7878
- **C++ Core Engine** — receives gesture events → Win32 SendInput (cursor, click, scroll)
- **Rust Daemon** — system tray + config REST API:8787 + static file server for the Next.js UI

Current completion: **~6–8% of production-ready**. The Critical Path to MVP is:
```
Phase 1 → Phase 2 → Phase 3 → Phase 4 → Phase 5 (Clutch Model) → Phase 6 (Safety Engine) → MVP ✓
```

See [09_ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md) for the full 31-phase plan.

---

*This file remains a historical architecture entry point. Its 2026-10-30 product-direction note is a pointer to the current multimodal plan; detailed updates belong in the numbered library and [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md).*


```
┌────────────────────────────────────────────────────────────────────┐
│                         USER'S DESKTOP                             │
│                                                                    │
│   ┌────────────┐   JSON/TCP    ┌────────────┐   Win32 API   ┌───┐ │
│   │  Python    │ ────────────► │   C++      │ ────────────► │ O │ │
│   │  AI Layer  │   port 7878   │   Engine   │  SendInput()  │ S │ │
│   │            │               │            │               │   │ │
│   │ MediaPipe  │               │ InputRouter│               │   │ │
│   │ Classifier │               │ IpcServer  │               └───┘ │
│   └────────────┘               └────────────┘                     │
│         │                           │                             │
│         │                    ┌──────────────┐                     │
│         └───────────────────►│  Rust Daemon │                     │
│                               │              │◄─── http://        │
│                               │ System Tray  │     127.0.0.1:8787 │
│                               │ Config API   │◄─── Settings UI    │
│                               └──────────────┘                    │
└────────────────────────────────────────────────────────────────────┘
```

---

## 2. Layer Descriptions

### Layer 1 — Python AI Layer (`ai/`)
**Owner:** Member 1 (Vision & AI Engineer)

**Responsibilities:**
- Captures frames from the webcam via OpenCV
- Runs MediaPipe Hands to extract 21 3D hand landmarks per frame
- Classifies landmarks into a `GestureType` using geometric rules (Phase 1) or an ONNX model (Phase 2)
- Serializes the `GestureEvent` as newline-delimited JSON
- Sends the event to the C++ engine over a TCP socket (localhost:7878)

**Key classes:**
- `HandTracker` — wraps `mediapipe.solutions.hands`, manages camera lifecycle
- `GestureClassifier` — landmark geometry → gesture enum
- `IpcClient` — TCP socket client with auto-reconnect
- `Config` — loads `gestureflow.json`, provides typed access

**Performance target:** ≥30 FPS on a mid-range CPU (AMD Ryzen 5 / Intel i5)

---

### Layer 2 — C++ Core Engine (`core/`)
**Owner:** Member 2 (Core Engine Developer)

**Responsibilities:**
- Listens for incoming JSON `GestureEvent` messages from Python (IpcServer)
- Routes each event to the correct OS action (InputRouter)
- Applies the 1€ Filter to smooth cursor coordinates before moving the mouse
- Calls Win32 `SendInput()` for mouse movement, clicks, scrolling
- Calls Win32 `SendInput()` for keyboard shortcuts (media keys, system shortcuts)
- Registers global hotkeys (Ctrl+Shift+G = pause, Ctrl+Shift+Q = stop)

**Key classes:**
- `IpcServer` — Winsock TCP server, parses JSON to `GestureEvent`
- `InputRouter` — gesture-type → Win32 action dispatch table
- `MouseController` — wraps `SendInput()` for all mouse actions
- `KeyboardController` — wraps `SendInput()` for all keyboard actions
- `SmoothingFilter` — 1€ Filter for X/Y cursor smoothing

**Why C++ for this layer?**
- Direct Win32 API access without JNI/FFI overhead
- Sub-millisecond input injection latency
- `SendInput()` is the only safe, UAC-compatible way to inject input globally
- No Python GIL, no garbage collection pauses affecting input timing

---

### Layer 3 — Rust Daemon (`daemon/`)
**Owner:** Member 3 (UI & Systems Developer)

**Responsibilities:**
- Runs the system tray icon (shows status, pause/resume/quit menu)
- Hosts the Settings UI REST API on `http://127.0.0.1:8787`
- Reads and writes `gestureflow.json` to `%LOCALAPPDATA%/GestureFlow/`
- (Future) Spawns and supervises the Python + C++ processes on startup

**Key modules:**
- `config.rs` — `AppConfig` struct, JSON persistence to AppData
- `tray.rs` — Windows system tray using `tray-icon` crate
- `ipc/api_server.rs` — axum HTTP API (GET/POST `/api/config`, `/api/status`, `/api/action/*`)

**Why Rust for this layer?**
- Zero-cost abstractions: async HTTP server + tray with minimal RAM (~5MB)
- No runtime (unlike Python/Node), starts instantly
- Memory safety without GC — ideal for a persistent background process
- `tokio` async runtime is the best-in-class for I/O-bound tasks

---

### Settings UI (`ui/`)
**Owner:** Member 3 (UI & Systems Developer)

**Responsibilities:**
- A static HTML/CSS/JS single-page application served by the Rust daemon
- Connects to the daemon REST API to read and write configuration
- Provides sliders for sensitivity, smoothing (1€ Filter beta/min_cutoff)
- Provides toggles for enabling/disabling gesture categories
- Shows live system status (daemon up/down, engine up/down)

---

## 3. Data Flow

```
Webcam Frame (30fps)
      │
      ▼
MediaPipe Hands  →  21 Landmarks (x, y, z per joint)
      │
      ▼
GestureClassifier  →  GestureEvent {type, cursor_x, cursor_y, confidence, ...}
      │
      ▼ (JSON over TCP socket, ~5μs overhead)
IpcServer (C++)   →  deserialize_event()
      │
      ▼
InputRouter       →  match gesture_type { POINT → handle_cursor_move, ... }
      │
      ▼
SmoothingFilter   →  1€ Filter removes jitter from cursor_x, cursor_y
      │
      ▼
MouseController   →  SendInput(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE)
      │
      ▼
Windows Cursor moves on screen  ✓
```

---

## 4. IPC Protocol

**Transport:** TCP, localhost only (`127.0.0.1`), port `7878`  
**Direction:** Python → C++ (one-way; future: bidirectional for config hot-reload)  
**Format:** Newline-delimited JSON (`\n` as message separator)

### GestureEvent JSON Schema:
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

### GestureType Enum Values:
| Value | Trigger | Action |
|---|---|---|
| `NONE` | No hand | Nothing |
| `POINT` | Index finger up | Move cursor |
| `PINCH` | Thumb + index close | Click-drag |
| `INDEX_CLICK` | Index tap down | Left click |
| `TWO_FINGER_TAP` | Index + middle tap | Right click |
| `TWO_FINGER_SWIPE` | Index + middle vertical | Scroll |
| `THREE_FINGER_SWIPE` | 3 fingers horizontal | Switch desktop |
| `FIST` | All fingers curled | Window drag |
| `PEACE_SIGN` | V sign | Wake/activate |
| `THUMBS_UP` | Thumb up | Volume up |
| `THUMBS_DOWN` | Thumb down | Volume down |

---

## 5. Key Design Decisions

### Why not use Python for everything?
Python can inject input via `pyautogui`, but it has fundamental limitations:
- `pyautogui` uses `ctypes` to call Win32 — adds ~2ms overhead per call
- Python GIL means the camera thread and input thread share a single OS thread
- No access to raw Win32 `RegisterHotKey()` for global hotkeys without C extension

### Why the 1€ Filter?
The 1€ Filter (Casiez et al., 2012) is the gold standard in HCI research for pointer smoothing because:
- **Adaptive**: uses more smoothing at rest (removes jitter), less when moving fast (preserves intent)
- **Tunable with 2 parameters**: `beta` (speed response) and `min_cutoff` (rest smoothing)
- **Very low computational cost**: O(1) per sample, ~10 floating point operations

### Why separate processes instead of one?
- **Fault isolation**: if the Python AI layer crashes, the OS integration (C++) stays running
- **Separate restart**: you can restart only the AI layer without losing mouse control
- **Team separation**: Members can develop their layers completely independently
- **Future**: enables running the AI layer on a phone and sending events over WiFi

---

## 6. Performance Targets

| Metric | Target | How |
|---|---|---|
| End-to-end latency | < 30ms | C++ input injection + 1€ filter |
| AI FPS | ≥ 30 FPS | MediaPipe optimized inference |
| CPU usage (idle) | < 2% | Rust daemon sleeps in event loop |
| CPU usage (active) | < 15% | MediaPipe runs on CPU cores |
| RAM footprint | < 200MB total | ~150MB Python/MediaPipe, ~5MB Rust, ~2MB C++ |

---

## 7. Privacy & Security

- **All processing is local** — no data leaves the machine, no cloud API calls
- **Camera is off by default** — the system requires a wake gesture to activate tracking
- **Camera indicator** — Windows always shows the camera LED when OpenCV has it open
- **Kill switch** — Ctrl+Shift+Q immediately stops all processes including the camera
- **Localhost only** — the settings API is bound to `127.0.0.1` (not `0.0.0.0`)

---

## Product direction update — 2026-10-30

This retained architecture entry point predates the current multimodal product plan. For new architecture work, follow [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) and the amended [02_SYSTEM_ARCHITECTURE.md](./02_SYSTEM_ARCHITECTURE.md).

- **Hand gestures remain primary** for deliberate cursor control and gesture actions.
- **Gaze is pointer-only:** calibrated and smoothed pointer tracking; no blink/wink/dwell actions.
- **Voice is an explicit command layer:** initially “click” / “click it” at a fresh, stable target positioned by gaze or hand.
- **Pointer arbitration:** physical mouse override > active hand > gaze; voice does not move the pointer.
- Speech recognition is intended to be local/offline, visibly enabled, and deterministic/allow-listed. No raw audio retention or arbitrary voice execution.

The historical process diagrams and technology references in this file are preserved for traceability; they are not proof of the currently wired runtime. Consult the audit report for as-built status.


