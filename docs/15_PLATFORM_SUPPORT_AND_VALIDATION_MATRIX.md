# Platform Support, Per-Monitor DPI & Validation Matrix

This document defines GLIDE's platform support matrix, native input backend capabilities, Windows Per-Monitor DPI V2 coordinate contract, Linux X11 vs. Wayland policy, and automated validation coverage as of Phase 2.2.

---

## 1. Platform Support Matrix

| Operating System / Session | Native Backend | Status | Transport Endpoint & Security | Required Permissions / Dependencies |
| :--- | :--- | :--- | :--- | :--- |
| **Windows 10 / 11 (Win32 Desktop)** | `Win32Backend` (`SendInput`, `EnumDisplayMonitors`, `Shcore!GetDpiForMonitor`) | **Supported (Production)** | Named Pipe `\\.\pipe\gestureflow-input-<username>` with current-user SID DACL + `PIPE_REJECT_REMOTE_CLIENTS` | Standard desktop session; UIPI prevents injecting into elevated (`High` / `System` integrity) windows unless running at matching integrity. |
| **macOS 13+ (Quartz / Aqua)** | `QuartzBackend` (`CGEvent`, `CGDisplayBounds`, `TISCopyCurrentKeyboardLayoutInputSource`) | **Supported (Production)** | Unix Socket `$XDG_RUNTIME_DIR/glide/gestureflow-input.sock` or `/tmp/glide-runtime-<uid>/gestureflow-input.sock` (`0700` dir / `0600` socket) | macOS **Accessibility** permission (`AXIsProcessTrusted()`). If not granted, `backend_ready: false` is reported truthfully with remediation instructions. |
| **Linux X11 (`XDG_SESSION_TYPE=x11`)** | `X11Backend` (`XTest` + `Xrandr`) | **Supported (Production)** | Unix Socket `$XDG_RUNTIME_DIR/glide/gestureflow-input.sock` or `/tmp/glide-runtime-<uid>/gestureflow-input.sock` (`0700` dir / `0600` socket) | `libX11`, `libXtst`, `libXrandr`, and active `DISPLAY` with XTest extension enabled. |
| **Linux Wayland (`WAYLAND_DISPLAY` / `XDG_SESSION_TYPE=wayland`)** | `WaylandBackend` (Explicit Blocker Stub) | **Explicitly Unsupported in Phase 2.2** | Same private Unix Socket (`0700` dir / `0600` socket) | Reports `backend_ready: false`, `status: UNSUPPORTED_CAPABILITY`. Automatic XWayland fallback is **disabled by safety policy** unless `GLIDE_ALLOW_XWAYLAND=1` is explicitly set by the user. |

---

## 2. Windows Per-Monitor DPI V2 & Multi-Monitor Coordinate Contract (Phase 2.2 §7)

### 2.1 Process DPI Initialization (`core/src/main.cpp` & `Win32Backend.cpp`)

At the very start of `main()` on Windows — before any display enumeration or window/GDI call — `Win32Backend::establish_dpi_awareness()` configures process DPI awareness using dynamic runtime resolution with ordered fallbacks:

1. **Primary (`user32.dll!SetProcessDpiAwarenessContext`):** Requests `DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2`.
   - If the process DPI context is already locked (`ERROR_ACCESS_DENIED`), the current thread context is inspected. A temporary Per-Monitor-V2 thread context is used for the backend's probe/geometry work when Windows allows it; the caller's previous thread context is restored.
2. **Fallback 1 (`Shcore.dll!SetProcessDpiAwareness`):** Requests `PROCESS_PER_MONITOR_DPI_AWARE` (`2`) on systems without the process-context API, handling `E_ACCESSDENIED` when already set.
3. **Fallback 2 (`user32.dll!SetProcessDPIAware`):** Requests system DPI awareness on legacy Windows builds. The effective context and whether per-thread promotion was available are recorded in `DpiContextResolution`.

### 2.2 Per-Monitor Effective DPI & Physical Coordinate Space (`core/include/platform/DisplayMath.hpp`)

1. **Per-Monitor Scale Factor:** During `EnumDisplayMonitors`, the backend creates a temporary hidden 1×1 probe HWND under a per-monitor-aware thread context. It moves the probe to the center of each monitor and uses `GetDpiForWindow()` as the primary source. The window is checked against the target `HMONITOR` and destroyed before the refresh returns.
   - If the window query is unavailable, `GetDpiForMonitor(MDT_EFFECTIVE_DPI)` is attempted only after temporarily switching the calling thread to System-Aware, or when the current context is known to be non-per-monitor-aware.
   - Remaining fallbacks are `GetDpiForSystem()`, `GetDeviceCaps(LOGPIXELSX)`, and finally 96 DPI. Older per-monitor-aware Windows versions without `GetDpiForWindow` may therefore report system fallback scale for secondary monitors rather than call `GetDpiForMonitor` from an incompatible per-monitor thread.
2. **Single-Pass Physical Mapping (No Double Scaling):** When the thread can use Per-Monitor DPI Awareness V1/V2, `GetMonitorInfoA` (`rcMonitor`) and `GetCursorPos` operate directly in **physical virtual-desktop pixels**, while `scale_factor` records the queried DPI ratio (`1.0` at 96 DPI, `1.5` at 144 DPI, `2.0` at 192 DPI).
   - `map_target_to_sendinput()` maps normalized monitor coordinates `(nx, ny) ∈ [0.0, 1.0]` directly into `[origin_x, origin_x + width - 1]` and then normalizes across the full virtual desktop `[vdesk.origin_x, vdesk.origin_x + vdesk.width - 1]` into `[0, 65535]` for `SendInput` (`MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK`).
   - `scale_factor` is **never multiplied or divided a second time** during coordinate conversion.
   - Negative secondary monitor origins (monitors positioned to the left of or above the primary monitor) are preserved accurately in both `map_target_to_sendinput()` and `map_cursor_pixel_to_target()`.
   - Mixed-DPI behaviour still requires validation on physical Windows hardware with at least two monitors; mathematical helper tests do not substitute for that validation.

---

## 3. Linux Wayland Policy Decision (Phase 2.2 §8)

GLIDE **explicitly marks native Linux Wayland as unsupported in Phase 2.2**:

1. **No Privileged `/dev/uinput` Bypass:** GLIDE never opens `/dev/uinput` or requires `root` / `input` group privileges.
2. **No Silent XWayland Degradation:** Under a Wayland session (`WAYLAND_DISPLAY` set or `XDG_SESSION_TYPE=wayland`), `DISPLAY` is frequently set for XWayland compatibility. However, X11 `XTest` events injected via XWayland cannot control native Wayland windows or the Wayland compositor shell. Therefore, `BackendFactory::create_backend()` refuses to silently select `X11Backend` under Wayland.
3. **Truthful Capability & Readiness Reporting:** `WaylandBackend` returns empty capabilities (`{}`), `backend_ready: false`, and `ResultStatus::UNSUPPORTED_CAPABILITY` with a clear diagnostic explaining that XDG Desktop Portal `org.freedesktop.portal.RemoteDesktop` + `libei` (`ConnectToEIS`) session negotiation is required for native Wayland support.
4. **Explicit XWayland Opt-In:** Users who intentionally wish to control XWayland-hosted X11 applications only may opt in via `GLIDE_ALLOW_XWAYLAND=1` (reported as `BackendKind::XWayland`).

---

## 4. Automated Validation Matrix

| Test Suite | Executable / File | Verified Scenarios |
| :--- | :--- | :--- |
| **C++ Smoothing & Signal Filter** | `test_smoothing_filter` (`core/tests/test_smoothing_filter.cpp`) | 1€ filter convergence, reset, NaN/Inf rejection, zero-frequency guard, duplicate and out-of-order timestamps (11 assertions). |
| **C++ Legacy Gesture Parser** | `test_gesture_event_parser` (`core/tests/test_gesture_event_parser.cpp`) | Strict JSON parsing, escape handling, nesting depth bounds, NaN/out-of-bounds rejection (25 assertions). |
| **C++ Backend, Router, Safety State Machine & DPI Math** | `test_input_backend` (`core/tests/test_input_backend.cpp`) | `SessionState` transitions, pause/disconnect/watchdog release guarantees, strict `MessageParser` validation, keyboard chord rollback, `DisplayMath` (100% DPI, 150% DPI, dual 100%+150% mixed DPI, negative secondary monitor origins, cross-monitor cursor read-back), and Linux Wayland non-degradation policy (250 assertions). |
| **Python Unit & Mock IPC Protocol** | `ai/tests/test_ipc_integration.py` | `QUEUED` → `CANCELLED` (never transmitted), `SENT` → `DELIVERY_UNKNOWN`, late ack filtering, lost ack after `mouse_down`/`key_down` fail-closed quarantine & recovery, strict queue backpressure with concurrent producers & reserved release capacity, daemon-to-worker `GLIDE_CTRL_REQ`/`GLIDE_CTRL_RESP` bridge, multi-display cursor override. |
| **Real C++ ↔ Python Subprocess IPC Integration** | `ai/tests/test_cpp_python_ipc.py` + `test_ipc_host` | 20-step end-to-end lifecycle over real OS socket/pipe, real C++ `DROP_NEXT_ACKS` lost-ack quarantine after `mouse_down` and `key_down` verifying `FakeBackend::release_all()`, active-session daemon-to-worker pause/resume routing, watchdog expiration, protocol framing attacks, and burst drag-termination safety stress. |
| **Rust Supervisor & Daemon Tests** | `cargo test` (`daemon/src/engine_supervisor.rs`) | Collision-resistant session ID generation (2,000 rapid IDs), executable discovery, startup timeout orphan prevention, 8-thread concurrent `shutdown()` serialization via `Condvar`, daemon-to-worker `dispatch_control_action()` routing and mid-request worker crash handling, and bounded IPC timeout on stalled servers. |

---

## 5. D1–D7 Runtime Safety Validation Status (2026-11-04)

| Safety area | Automated coverage | Current integration evidence |
|---|---|---|
| D1 — Vision-loop liveness | Python pipeline and IPC fault-injection tests | Integrated; full suite execution on final branch head pending. |
| D2 — Supervisor loss | Rust lifecycle and process-control tests | Recorded Rust result: 17 passed, 0 failed. |
| D3 — Physical-input override | FakeBackend telemetry and Python override tests | New C++ telemetry/self-injection test added; execution pending. |
| D4 — Native emergency stop | Fake hotkey lifecycle and real IPC/process tests | New C++ pause/resume/stop lifecycle test added; execution pending. |
| D5 — Pause synchronization | Python queue-purge, late-ack and gesture-state tests | Integrated; full suite execution on final branch head pending. |
| D6 — Non-blocking IPC | Camera-thread latency and command-ordering tests | Integrated; full suite execution on final branch head pending. |
| D7 — Wink/blink/dwell restrictions | Gaze and pipeline tests | Integrated; full suite execution on final branch head pending. |

FakeBackend coverage is not evidence of physical hardware acceptance. Do not update assertion counts or mark suites CI-verified until the corresponding test executables have actually run and their output has been reviewed.
