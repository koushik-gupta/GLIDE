# 08 — Engineering Quality
## Testing, Observability, Performance, CI/CD, Packaging

> **Document class: quality plan and evidence log.** The test inventory below is a historical plan and must not be read as current test status. The 2026-11-03 IPC validation snapshot is recorded in [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md); it applies to feature branch `feat/cross-platform-ipc-phase2` at `44f17e0`, not to `main`. Other product-wide audit statements remain governed by [GESTUREFLOW_FULL_AUDIT_REPORT.md](./GESTUREFLOW_FULL_AUDIT_REPORT.md).

**Status:** 📋 PLANNED (tests are stubs; CI/CD does not exist)  
**Last updated:** 2026-11-03  
**Audience:** QA Engineers, DevOps Engineers, All Developers  
**Related docs:** [02_SYSTEM_ARCHITECTURE](./02_SYSTEM_ARCHITECTURE.md) · [09_ROADMAP_AND_PHASES](./09_ROADMAP_AND_PHASES.md)

---

## 1. Current Test Status (Honest)

| Layer | Test directory | Status |
|---|---|---|
| Python AI (`ai/`) | `ai/tests/` | Directory exists; all files are stubs; zero tests pass |
| C++ Engine (`core/`) | `core/tests/` | Unclear if tests exist; CI not verified |
| Rust Daemon (`daemon/`) | `daemon/tests/` | Rust unit tests not written |
| Next.js UI (`ui/`) | None | No UI tests |

**CI/CD:** Does not exist. No GitHub Actions configuration.

---

## 2. Unit Test Plan

### 2.1 Python AI Layer (`ai/tests/`)

```
test_tracker.py
  - test_frame_result_when_hand_detected()
  - test_frame_result_when_no_hand()
  - test_camera_opens_successfully() [requires mock]
  - test_camera_reconnects_on_failure() [requires mock]

test_normalisation.py
  - test_wrist_at_origin_after_normalisation()
  - test_palm_size_equals_one_after_normalisation()
  - test_normalisation_invariant_to_hand_position()
  - test_normalisation_invariant_to_camera_distance()
  - test_degenerate_palm_size_guard() [palm_size < 1e-6]

test_classifier.py
  - test_point_gesture_recognised() [synthetic landmarks]
  - test_pinch_gesture_recognised()
  - test_fist_gesture_recognised()
  - test_peace_sign_recognised()
  - test_thumbs_up_right_hand()
  - test_thumbs_up_left_hand()
  - test_thumbs_down_right_hand()
  - test_thumbs_down_left_hand()
  - test_low_confidence_returns_none()
  - test_temporal_buffer_requires_4_of_5_frames()
  - test_gesture_does_not_fire_on_single_frame()

test_ipc_client.py
  - test_sends_json_with_newline_terminator()
  - test_reconnects_after_disconnect()
  - test_thread_safe_send()

test_config.py
  - test_loads_valid_config()
  - test_uses_defaults_when_file_missing()
  - test_rejects_invalid_config_keys()
```

**Framework:** `pytest` with `unittest.mock` for external dependencies (camera, socket).

### 2.2 C++ Engine (`core/tests/`)

```
test_gesture_event.cpp
  - parse_valid_json_event()
  - parse_json_with_escaped_characters()  [BUG-007 regression]
  - parse_missing_confidence_field_uses_default()
  - parse_empty_message_returns_none()
  - parse_truncated_json_does_not_crash()

test_smoothing_filter.cpp
  - known_input_produces_known_output()
  - filter_reduces_jitter_at_rest()
  - filter_reduces_lag_at_speed()
  - filter_reset_clears_state()

test_input_router.cpp  [requires mock SendInput]
  - point_gesture_in_active_state_moves_cursor()
  - pinch_in_tracking_state_fires_mousedown()
  - fist_in_tracking_state_enters_clutch_released()
  - peace_sign_held_1s_activates_system()
  - peace_sign_held_2s_deactivates_system()
  - low_confidence_event_does_not_trigger_action()
  - dwell_counter_suppresses_single_frame_gesture()
  - click_cooldown_prevents_rapid_fire()

test_state_machine.cpp
  - initial_state_is_inactive()
  - all_allowed_transitions_succeed()
  - all_disallowed_transitions_are_rejected()
  - state_is_logged_on_every_transition()
```

**Framework:** Google Test (gtest) via CMake FetchContent.

### 2.3 Rust Daemon (`daemon/tests/`)

```rust
// In daemon/src/config.rs tests block
#[cfg(test)]
mod tests {
    #[test]
    fn test_config_serialisation_roundtrip() { ... }
    #[test]
    fn test_missing_fields_use_defaults() { ... }
    #[test]
    fn test_invalid_json_returns_error() { ... }
}

// In daemon/tests/test_api.rs (integration tests)
#[tokio::test]
async fn test_get_config_returns_200() { ... }
#[tokio::test]
async fn test_post_config_updates_field() { ... }
#[tokio::test]
async fn test_get_status_returns_json() { ... }
#[tokio::test]
async fn test_post_pause_returns_200() { ... }
#[tokio::test]
async fn test_unknown_route_returns_404() { ... }
```

---

## 3. Integration Tests

### 3.1 Full Pipeline Integration

```python
# tests/test_pipeline_integration.py
# Feeds pre-recorded landmark sequences into the classifier
# and verifies the correct GestureEvents are produced at the IPC layer

def test_point_sequence_produces_point_events():
    """Load 30 frames of synthetic POINT landmarks, run through pipeline,
    assert that GestureType.POINT is produced consistently."""
    landmarks = load_fixture("fixtures/point_landmarks_30frames.json")
    classifier = TemporalClassifier(rule_based_classify)
    events = [classifier.update(lm, is_right_hand=True, palm_size=1.0) for lm in landmarks]
    # After 5-frame buffer fills, should produce POINT
    assert all(e == GestureType.POINT for e in events[5:])

def test_gesture_transition_requires_none_state():
    """Verify that A→B without going through NONE does not fire B immediately."""
    ...
```

### 3.2 IPC Integration Test

```python
# tests/test_ipc_integration.py
# Starts a mock C++ IPC server, connects IpcClient, sends a POINT event,
# verifies the mock server received the correct JSON

def test_ipc_client_sends_correct_json():
    with MockTcpServer(port=17878) as server:
        client = IpcClient(host="127.0.0.1", port=17878)
        client.send(GestureEvent(type=GestureType.POINT, x=0.5, y=0.5, confidence=0.9))
        received = server.last_message()
        data = json.loads(received.strip())
        assert data["gesture_type"] == "POINT"
        assert data["cursor_x"] == 0.5
        assert data["confidence"] == pytest.approx(0.9, abs=0.01)
```

---

## 4. Accuracy Test Matrix

These tests must be run empirically (not unit tests — they require a camera and real hand):

| Test Condition | Gesture | Minimum Required Accuracy |
|---|---|---|
| Bright (>300 lux), 70cm, clean background | POINT | ≥95% |
| Normal (100–300 lux), 70cm, clean background | POINT | ≥85% |
| Dim (<100 lux), 70cm, clean background | POINT | ≥70% |
| Normal, 40cm, clean background | PINCH | ≥90% |
| Normal, 70cm, clean background | PINCH | ≥85% |
| Normal, 100cm, clean background | PINCH | ≥75% |
| Normal, 70cm, cluttered background | POINT | ≥80% |
| Normal, 70cm, clean background | TWO_FINGER_SCROLL | ≥85% |
| Normal, 70cm, clean background | FIST | ≥90% |
| Normal, 70cm, left hand | POINT | ≥85% |

Run with `tools/accuracy_benchmark.py` (to be built in Phase 6).

---

## 5. Performance Targets

> These are targets. Baselines must be measured first. Only optimise if a target is missed.

| Metric | Target | How to Measure |
|---|---|---|
| MediaPipe inference latency | ≤30ms per frame | `time.perf_counter()` around `mp_hands.process()` |
| End-to-end latency (camera → SendInput) | ≤80ms | Windows `QueryPerformanceCounter` from frame start to SendInput call |
| AI layer frame rate | ≥25fps | Frame counter / elapsed time, logged every 30s |
| TCP IPC round-trip latency | <1ms | Loopback benchmark: Python sends, C++ echoes |
| AI layer CPU usage | ≤20% single core | Windows perfmon / Task Manager |
| C++ engine CPU usage | ≤2% | perfmon |
| Python AI RAM | ≤250MB | Task Manager private bytes |
| Rust daemon RAM | ≤10MB | Task Manager private bytes |
| Startup time (all processes ready) | ≤5 seconds | Timer from script launch to first gesture event |

### 5.1 Minimum Specification Hardware

All performance targets must be met on the following minimum spec:
- **CPU:** Intel Core i5 (8th generation) or equivalent
- **RAM:** 8GB
- **GPU:** Integrated Intel UHD 620 (no discrete GPU)
- **Camera:** Standard USB 1080p webcam or integrated laptop webcam
- **OS:** Windows 10 22H2

### 5.2 Benchmark Script (`tools/benchmark.py`)

```python
# tools/benchmark.py — Phase 21
# Runs the AI layer for 60 seconds, measures all timing metrics,
# outputs a structured JSON report

import time, statistics, json
from ai.src.tracker import HandTracker
from ai.src.classifier import GestureClassifier
from ai.src.ipc_client import IpcClient

def run_benchmark(duration_seconds=60):
    tracker = HandTracker()
    classifier = GestureClassifier()
    client = IpcClient()
    client.connect()

    frame_times, inference_times, ipc_times = [], [], []

    start = time.perf_counter()
    while time.perf_counter() - start < duration_seconds:
        t0 = time.perf_counter()
        frame = tracker.get_frame()
        t1 = time.perf_counter()
        event = classifier.classify(frame)
        t2 = time.perf_counter()
        client.send(event)
        t3 = time.perf_counter()

        frame_times.append(t1 - t0)
        inference_times.append(t2 - t1)
        ipc_times.append(t3 - t2)

    report = {
        "duration_s": duration_seconds,
        "fps_mean": 1.0 / statistics.mean(frame_times),
        "fps_min": 1.0 / max(frame_times),
        "inference_mean_ms": statistics.mean(inference_times) * 1000,
        "inference_p99_ms": sorted(inference_times)[int(0.99 * len(inference_times))] * 1000,
        "ipc_mean_ms": statistics.mean(ipc_times) * 1000,
    }
    print(json.dumps(report, indent=2))
    return report
```

---

## 6. Observability

### 6.1 What to Log (Production Mode)

**Always log** (rotating file, max 10MB per file, 3 rotations, `%LOCALAPPDATA%/GestureFlow/logs/`):

| Event | Level | Fields |
|---|---|---|
| Process start | INFO | version, os, python_version, timestamp |
| Camera opened | INFO | device_name, resolution, fps_target |
| Camera failed | ERROR | reason, retry_count |
| Camera reconnected | INFO | attempt_number |
| IPC connection established | INFO | port |
| IPC connection lost | WARN | reason |
| Gesture state transition | DEBUG | from_state, to_state, gesture |
| Config loaded | INFO | config_path |
| Config save failed | ERROR | reason |
| Exception with stacktrace | ERROR | exception_type, message, traceback |
| Performance summary | INFO | fps, inference_ms, ipc_ms (every 30s) |

**Debug mode only** (opt-in flag `--debug`):
- Every gesture event: type, confidence, cursor_x, cursor_y
- Every frame timing breakdown
- Filter input/output values

**NEVER log:**
- Raw pixel data
- Landmark coordinates (in production mode)
- File names being transferred
- User keystrokes or clipboard content

### 6.2 Python Logging Setup

```python
# ai/src/logging_setup.py
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

def setup_logging(debug: bool = False):
    log_dir = Path.home() / "AppData" / "Local" / "GestureFlow" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    handlers = [
        RotatingFileHandler(
            log_dir / "gestureflow_ai.log",
            maxBytes=10 * 1024 * 1024,  # 10MB
            backupCount=3,
            encoding="utf-8"
        ),
        logging.StreamHandler()  # Also print to console in dev
    ]

    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers
    )
```

### 6.3 Crash Reports

On any unhandled exception, write a crash report to `%LOCALAPPDATA%/GestureFlow/crash_{timestamp}.txt`:

```python
import sys, traceback, datetime
from pathlib import Path

def setup_crash_handler():
    original_excepthook = sys.excepthook
    def crash_handler(exc_type, exc_value, exc_tb):
        crash_dir = Path.home() / "AppData" / "Local" / "GestureFlow"
        crash_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        crash_file = crash_dir / f"crash_{ts}.txt"
        with open(crash_file, "w") as f:
            f.write(f"GestureFlow Crash Report\n")
            f.write(f"Time: {ts}\n")
            f.write(f"Python: {sys.version}\n\n")
            f.write("--- Last 100 log lines ---\n")
            # ... read last 100 lines from log
            f.write("\n--- Exception ---\n")
            traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
        original_excepthook(exc_type, exc_value, exc_tb)
    sys.excepthook = crash_handler
```

**No automatic upload.** User manually shares the crash file if they want to report it.

---

## 7. CI/CD Pipeline

### 7.1 GitHub Actions Configuration

Create `.github/workflows/ci.yml`:

```yaml
name: CI

on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main]

jobs:
  python-tests:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: '3.11' }
      - run: pip install -r ai/requirements.txt
      - run: pytest ai/tests/ --cov=ai --cov-report=xml -v
      - uses: codecov/codecov-action@v4

  cpp-build-and-test:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - run: cmake -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTS=ON
      - run: cmake --build build --config Release
      - run: ctest --test-dir build --output-on-failure

  rust-tests:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - run: cargo test --manifest-path daemon/Cargo.toml --all-features

  ui-build:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with: { node-version: '20' }
      - run: npm ci
        working-directory: ui
      - run: npm run build
        working-directory: ui

  security-audit:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - run: pip install pip-audit && pip-audit -r ai/requirements.txt
      - run: cargo audit --manifest-path daemon/Cargo.toml
      - run: npm audit --prefix ui

  release-build:
    if: startsWith(github.ref, 'refs/tags/v')
    needs: [python-tests, cpp-build-and-test, rust-tests, ui-build]
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - run: .\scripts\build_release.ps1
      - uses: actions/upload-artifact@v4
        with:
          name: gestureflow-installer
          path: dist/GestureFlow-*.msi
```

### 7.2 Branch Protection Rules (GitHub)

Before merging to `main`:
- All CI checks must pass (Python tests, C++ build, Rust tests, UI build, security audit)
- At least 1 approving review
- No force-push to main

---

## 8. Packaging Plan (Phase 25)

### 8.1 Target Format

Single `.msi` installer for Windows 10/11 (x64). Tested on clean VMs.

**The user must NEVER need to:**
- Install Python
- Run pip install
- Open a terminal
- Manually start any process

### 8.2 Component Bundling

| Component | Bundling method | Estimated size |
|---|---|---|
| Python AI layer | PyInstaller `--onefile` mode | ~150MB (includes Python runtime + MediaPipe) |
| C++ engine | Native `.exe`, compiled Release | ~500KB |
| Rust daemon | Native `.exe`, compiled Release | ~2MB |
| Next.js UI | `next export` → `ui/out/` directory | ~5MB |
| Default config | `gestureflow.default.json` | <1KB |
| Start menu shortcut | WiX shortcut element | N/A |

**Total installer estimate:** ~160–180MB. This is dominated by the Python runtime + MediaPipe. If this is unacceptable, the V2 C++ migration (ADR-001) reduces this to <10MB.

### 8.3 PyInstaller Command

```powershell
# From project root
pyinstaller `
  --onefile `
  --name gestureflow_ai `
  --add-data "ai/models;models" `
  --hidden-import mediapipe `
  --hidden-import cv2 `
  ai/src/main.py
```

### 8.4 WiX Toolset Configuration (Skeleton)

```xml
<!-- installer/gestureflow.wxs -->
<Wix xmlns="http://wixtoolset.org/schemas/v4/wxs">
  <Package Name="GestureFlow" Version="1.0.0" Manufacturer="GestureFlow Project"
           UpgradeCode="GENERATE-NEW-GUID-HERE">
    <MajorUpgrade DowngradeErrorMessage="A newer version is already installed." />
    <Feature Id="MainFeature" Title="GestureFlow" Level="1">
      <ComponentGroupRef Id="ApplicationFiles" />
      <ComponentGroupRef Id="UIFiles" />
    </Feature>
  </Package>
</Wix>
```

### 8.5 Installer Behaviour

1. Install all binaries to `%ProgramFiles%\GestureFlow\`
2. Copy default config to `%LOCALAPPDATA%\GestureFlow\` (if no existing config)
3. Create Start Menu shortcut → `gestureflow_daemon.exe`
4. Optional: Create autostart entry in `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
5. The daemon starts, which then spawns the C++ engine and Python AI layer as child processes

### 8.6 Uninstaller Behaviour

1. Terminate all GestureFlow processes
2. Remove all files from `%ProgramFiles%\GestureFlow\`
3. Remove Start Menu shortcut and autostart entry
4. Leave user data in `%LOCALAPPDATA%\GestureFlow\` (config, logs) — offer option to delete

---

## 9. Technical Debt Tracking

Maintain `TECHNICAL_DEBT.md` in the repository root. Every shortcut taken must be documented:

```markdown
## TD-001: Hand-rolled JSON parser in IpcServer.cpp
- **What:** Custom string parsing instead of nlohmann/json
- **Why taken:** Avoided adding a dependency during initial prototype
- **Risk:** Fails on JSON with escaped characters (BUG-007)
- **Replacement:** Add nlohmann/json as a header-only dependency; replace parser
- **Must fix by:** Phase 7 (before State Machine formalisation)

## TD-002: Absolute cursor mapping in InputRouter.cpp
- **What:** Camera frame → screen position (absolute, not relative)
- **Why taken:** Simpler to prototype; faster to get something working
- **Risk:** Unusable in user testing; causes gorilla arm fatigue
- **Replacement:** Implement clutch model (see GESTURE_ENGINE.md §1.3)
- **Must fix by:** Phase 5 (CRITICAL PATH — before any user testing)

## TD-003: Hardcoded port 7878 in main.cpp
- **What:** Engine port is hardcoded, ignores config file
- **Why taken:** Expedient during development
- **Risk:** Low — only affects multi-instance scenarios
- **Replacement:** Read engine_port from gestureflow.json config
- **Must fix by:** Phase 7
```

---

*Document 08 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*

---

## Plan amendment — Multimodal quality gates (2026-10-30)

Add the following independent test areas to the existing Python/C++/Rust/UI quality plan. These are **new requirements**, not claims that test coverage exists today.

### Gaze pointer tests
- Calibration persistence and reload; invalid/stale profile handling.
- Synthetic and recorded gaze traces for smoothing, jitter, target stability, head movement, monitor origin and DPI scaling.
- Natural blink, wink, squint and temporary eye-tracking loss must not trigger actions.
- Low-confidence/lost gaze holds the last safe pointer location or yields ownership; no pointer teleportation.
- Hand-to-gaze and gaze-to-hand ownership changes must not cause cursor jumps or competing SendInput events.

### Voice command tests
- Listening disabled, microphone denied/disconnected and recogniser crash all fail closed; hand and gaze remain operational.
- Positive utterances for “click” / “click it”; negative tests for ordinary conversation, background media, similar-sounding phrases, ambiguous commands and low-confidence recognition.
- One utterance causes at most one click; repeated/late recognition events are deduplicated.
- No click when pointer target is absent, stale, unstable, moving, or owned by a source that changed during the command.
- Physical mouse override, emergency stop, application shutdown and target loss cancel pending commands.
- Test that no raw audio or transcript is persisted or uploaded; logs contain only minimal non-sensitive outcomes/diagnostics.

### Multimodal end-to-end scenarios
1. Hand POINT positions cursor → voice “click” → exactly one click at the current hand target.
2. Hand inactive → gaze positions cursor → voice “click” → exactly one click at the current gaze target.
3. Hand control re-engages while a voice command is pending → target invalidated/revalidated; no stale click.
4. Physical mouse moves during voice recognition → pending automated action cancelled.
5. Microphone unavailable → hand-only and gaze-only behaviours remain functional.
6. Natural blinking during gaze tracking → tracking may briefly vary according to estimator confidence, but no action is triggered.

Report measured gaze error/jitter/recovery, false and missed voice commands, one-shot action correctness, command latency and resource cost. Choose numerical thresholds from pilot baselines; do not fabricate pass status.



---

## 9. IPC validation evidence — 2026-11-03

The following results were run manually against feature branch `feat/cross-platform-ipc-phase2`, commit `44f17e0`. They are not GitHub Actions results and do not certify the current `main` source.

| Check | Linux (WSL Ubuntu) | Windows 11 |
|---|---:|---:|
| C++ configure/build | Passed | Passed |
| CTest | 3/3 passed | 3/3 passed |
| Rust daemon unit tests | 17/17 passed | Not run on Windows |
| IPC integration selection | 22/22 passed | 12 passed, 10 expected platform-specific skips |
| Full `ai/tests` suite | 93/93 passed | 83 passed, 10 expected platform-specific skips |

The Windows skips are tests that use the Unix-domain-socket mock server; the Windows-specific named-pipe and overlapped-I/O tests ran and passed. Linux IPC tests ran without skips. No macOS validation was performed. The test runs were local; CI was deliberately not triggered.

For the detailed scope, interpretation, and follow-up backlog, see [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md).
