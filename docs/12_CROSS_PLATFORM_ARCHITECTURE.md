# 12 — GLIDE Cross-Platform Architecture

**Status:** APPROVED TARGET ARCHITECTURE — implementation baseline  
**Last updated:** 2026-11-03  
**Document class:** Architecture decision and implementation specification  
**Scope:** Windows, macOS, and Linux desktop systems  
**Audience:** All developers  
**Precedence:** This document supersedes the Windows-only target assumptions in [02_SYSTEM_ARCHITECTURE.md](./02_SYSTEM_ARCHITECTURE.md) wherever they conflict.

---

## 1. Executive decision

GLIDE will be **one desktop application with one shared vision and interaction core, one native input engine, and operating-system-specific input adapters**.

The project must not fork gesture logic, calibration logic, settings UI, or product behaviour into separate Windows, macOS, and Linux implementations. Only code that must communicate with the operating system should vary by platform.

The target is:

- **Python:** camera acquisition, MediaPipe inference, landmark processing, gesture recognition, gaze estimation, and platform-independent interaction policy.
- **C++20:** a shared native input engine. It validates and routes input intents, owns held input state, applies final safety checks, and dispatches to one platform backend.
- **Rust:** the desktop shell and service. It owns lifecycle, tray/window hosting, configuration, permission onboarding, process supervision, health reporting, and the local settings API.
- **React + Vite:** the shared settings and calibration interface.
- **Native adapters:** Win32 on Windows, Core Graphics on macOS, and XTest/libei on Linux depending on the active display session.

This direction deliberately preserves the existing C++ engine and its parser, IPC, input-state, and cleanup work. That code becomes the shared routing and safety layer; its current Win32 implementation becomes one backend rather than the architecture for every operating system.

### 1.1 What cross-platform means

The initial product target is desktop operating systems:

| Platform | Primary target | Input path |
|---|---|---|
| Windows | Windows 10/11, x64 | Win32 User32 input APIs |
| macOS | Supported Intel and Apple Silicon releases, subject to dependency and CI qualification | Core Graphics / Quartz events |
| Linux X11 | Supported 64-bit desktop distributions | XTest extension |
| Linux Wayland | Compositors implementing the required XDG RemoteDesktop portal and EIS/libei support | XDG Desktop Portal + libei |

“Linux support” must not be described as universal across every distribution, compositor, sandbox, and desktop session. Wayland intentionally restricts global input injection; GLIDE must use the session's user-consent mechanism and clearly report when a compositor does not provide the required capability.

Mobile operating systems, browser-only control, BSD, and remote control of another machine are outside this architecture's first release.

---

## 2. Current repository reality

The architecture must be based on source that exists, not on old target diagrams.

| Existing area | Current implementation | Required evolution |
|---|---|---|
| Python AI layer | MediaPipe/OpenCV tracking, hybrid hand/gaze controller, direct Win32 mouse implementation | Keep vision and interaction algorithms shared; replace direct OS input with a typed input client |
| C++ core | Windows-only IPC server, input router, mouse/keyboard controllers, smoothing filter, parser and regression tests | Keep shared router/parser/safety logic; introduce a platform-neutral backend interface and per-OS implementations |
| Rust daemon | Settings API, WebView host, tray lifecycle, Windows-specific startup/config assumptions | Keep as the desktop shell; isolate startup, paths, permissions, and webview hosting by platform |
| React/Vite UI | Shared web interface source | Keep one UI; render capabilities and permission state supplied by the shell |
| Build and CI | CMake currently rejects non-Windows builds; Windows C++ workflow exists | Add CMake platform selection and Windows/macOS/Linux CI |

The active Python controller currently calls its Win32 mouse implementation directly. Therefore, simply compiling the C++ engine on another operating system would **not** make GLIDE cross-platform. The Python-to-native input boundary must be implemented as part of the migration.

The existing C++ engine's pause/emergency hotkeys also belong to its standalone process today. They must not be represented as controlling the Python runtime until the processes share the defined command and health protocol.

---

## 3. Target system architecture

The three main processes have distinct ownership. A process must not silently duplicate another process's responsibility.

~~~mermaid
flowchart TB
    subgraph APP["GLIDE desktop application"]
      direction TB
      subgraph PY["Python vision and interaction worker"]
        CAM["Camera provider"]
        MP["MediaPipe vision"]
        LAND["Landmark and feature pipeline"]
        GEST["Gesture and gaze estimators"]
        POLICY["Interaction policy and pointer arbitration"]
        CAM --> MP --> LAND --> GEST --> POLICY
      end
      subgraph CPP["C++ native input engine"]
        IPC["Local IPC transport"]
        VALID["Protocol validation"]
        ROUTER["Input router and safety gate"]
        BACKEND["IInputBackend interface"]
        IPC --> VALID --> ROUTER --> BACKEND
      end
      subgraph OS["Platform backend — one selected at runtime"]
        WIN["Windows / Win32"]
        MAC["macOS / Quartz"]
        X11["Linux / XTest"]
        WAY["Linux / XDG Portal + libei"]
      end
      subgraph RUST["Rust desktop shell and service"]
        SUP["Process supervisor"]
        PERM["Permission and capability service"]
        CONFIG["Versioned configuration"]
        API["Loopback settings API"]
        HOST["Native window, tray and WebView host"]
        SUP --- PERM
        SUP --- CONFIG
        HOST <--> API
      end
      UI["React + Vite settings UI"]
      UI <--> API
      POLICY -- "versioned input intents" --> IPC
      BACKEND --> WIN
      BACKEND --> MAC
      BACKEND --> X11
      BACKEND --> WAY
      SUP -. starts / monitors .-> PY
      SUP -. starts / monitors .-> CPP
      PERM -. capabilities and status .-> BACKEND
    end
~~~

The arrows from the backend interface to the four native backends are compile-time/platform selection alternatives. They are not four simultaneous input engines. On Linux, either the X11 or Wayland backend is selected according to the active session and granted capabilities.

### 3.1 Process ownership

| Process | Owns | Must not own |
|---|---|---|
| Python worker | Camera frames, vision models, gesture state, gaze estimation, user-intent generation and pointer-source arbitration | Native OS injection, permission bypass, process lifecycle |
| C++ input engine | IPC validation, input state, final safety checks, native pointer/button/key/scroll injection, release of held inputs | Camera capture, MediaPipe, product UI, voice recognition |
| Rust shell/service | Starting/stopping workers, tray/window, settings API, configuration, permission state, health and user-facing status | Gesture classification, direct mouse injection, unvalidated command execution |
| React UI | Settings, visual feedback, onboarding and calibration screens | Native API calls, local process spawning, permission bypass |

There is one authoritative pointer owner at a time. The Python interaction policy decides the desired owner; the native engine independently validates whether the requested action is currently permitted.

---

## 4. The most important boundary: platform-independent input

The platform adapter is the only place that should know how Windows, macOS, or Linux represents and injects mouse and keyboard events.

### 4.1 Required C++ interface

Introduce a narrow native interface in the C++ core. The names below define the contract; exact types may be adjusted during implementation.

~~~cpp
enum class BackendCapability {
    PointerMove,
    LeftButton,
    RightButton,
    MiddleButton,
    VerticalScroll,
    HorizontalScroll,
    KeyboardInput,
    GlobalPhysicalInputMonitor,
    EmergencyHotkey,
    MultiDisplayGeometry
};

struct DisplayInfo {
    std::string id;
    double origin_x;
    double origin_y;
    double width;
    double height;
    double scale_factor;
    bool primary;
};

struct PointerTarget {
    std::string display_id;
    double normalized_x; // [0.0, 1.0]
    double normalized_y; // [0.0, 1.0]
};

class IInputBackend {
public:
    virtual ~IInputBackend() = default;

    virtual BackendCapabilities capabilities() const = 0;
    virtual Result<std::vector<DisplayInfo>> displays() = 0;
    virtual Result<void> move_to(const PointerTarget& target) = 0;
    virtual Result<void> move_by(double dx, double dy) = 0;
    virtual Result<void> set_button(MouseButton button, bool down) = 0;
    virtual Result<void> scroll(double horizontal, double vertical) = 0;
    virtual Result<void> key_action(const KeyAction& action) = 0;
    virtual Result<void> release_all() = 0;
    virtual Result<void> shutdown() = 0;
};
~~~

The interface must return structured success/failure information. A method must never silently pretend to inject input when its platform API is unavailable, denied, or blocked.

### 4.2 Coordinate system

Do not use raw OS pixels as the vision engine's cross-platform coordinate contract.

1. The vision and interaction layer emits a target in normalized coordinates.
2. A target includes a display identifier, so calibration is tied to the correct display.
3. The backend maps normalized coordinates into the operating system's coordinate space.
4. The backend owns display origin, scale factor, rotation, virtual-desktop bounds, and logical-versus-physical pixel conversion.
5. If a display disappears or its geometry changes, the backend invalidates the old mapping and asks the controller to hold or recalibrate.

This avoids assuming that Windows physical pixels, macOS points, X11 coordinates, and Wayland logical coordinates are interchangeable.

Relative movement remains a separate operation. It must be bounded, finite, and clamped by the backend to valid display bounds.

### 4.3 Capability negotiation

The shell and UI must not assume that every platform provides every input feature.

At startup, the native engine reports a capability snapshot such as:

~~~json
{
  "schema_version": 1,
  "platform": "linux",
  "session_type": "wayland",
  "backend": "wayland_libei",
  "capabilities": {
    "pointer_move": true,
    "left_button": true,
    "right_button": true,
    "vertical_scroll": true,
    "keyboard_input": true,
    "global_physical_input_monitor": false,
    "emergency_hotkey": false,
    "multi_display_geometry": true
  },
  "permissions": {
    "input_control": "granted",
    "camera": "granted"
  }
}
~~~

The example is illustrative. Real values must come from the backend and OS permission checks, not hardcoded defaults.

The UI renders unavailable features as unavailable, explains why, and offers a safe alternative where possible. It must not label a feature as working merely because its source code exists.

---

## 5. Platform backend design

Each backend implements the same input contract and reports its own limitations.

### 5.1 Windows backend

**Native mechanism:** Win32 User32 APIs, retaining the existing Windows input implementation where practical.

- Pointer movement, mouse buttons, scroll, and keyboard events use checked input calls such as SendInput.
- Preserve virtual-desktop handling for multi-monitor systems.
- Keep coordinate conversion and DPI awareness inside the Windows backend.
- Use native APIs to observe physical input for manual override where permitted.
- Keep the existing C++ pause and emergency-stop behaviour, but route these commands through the shared safety state and expose their status to the shell.

**Limitations:**

- Windows integrity-level rules apply. SendInput is subject to User Interface Privilege Isolation (UIPI), so elevated or secure-desktop targets may reject input from a normal process.
- GLIDE must not ask users to run as administrator just to make ordinary pointer control work.
- On a blocked or partial injection result, the engine reports the error, stops issuing dependent actions, and releases any tracked buttons/keys where possible.

The Windows implementation is the first backend to extract behind IInputBackend, because it reuses the native code already in the repository.

### 5.2 macOS backend

**Native mechanism:** Core Graphics / Quartz events, using Core Graphics and ApplicationServices frameworks.

- Use Quartz event creation and posting for pointer movement, button transitions, scroll, and supported keyboard events.
- Use AXIsProcessTrustedWithOptions to check the application's Accessibility trust state.
- Explain why Accessibility access is needed and direct the user to the relevant macOS setting. The user must grant it; GLIDE must never attempt to bypass the consent flow.
- Keep camera permission separate from input permission.
- Include NSCameraUsageDescription in the signed application's Info.plist; include NSMicrophoneUsageDescription only when microphone functionality is actually shipped.
- Check permission state at startup and when returning from system settings. Do not repeatedly prompt the user.
- Handle Retina scale factors, display arrangement, display rotation, and multiple monitors in the backend.

**Packaging requirement:** the shipped app bundle and the process that actually opens the camera must have a stable, correctly signed identity. Test camera attribution and permission prompts using the packaged application, not only by running a script from a terminal.

**Limitations:**

- Accessibility permission is a user-controlled gate, not a technical detail that can be silently assumed.
- Global physical-input observation may have additional permission and API constraints. Report it as a separate capability from event injection.
- Do not claim universal macOS support until both Apple Silicon and Intel dependency/build combinations have passed CI and hardware testing.

### 5.3 Linux X11 backend

**Native mechanism:** XTest for synthetic pointer and keyboard input, with X11 display geometry APIs.

- Detect the current session rather than assuming X11.
- Use XTest for supported pointer, button, scroll, and keyboard events.
- Query XRandR/display information for display layout and scaling where available.
- Use an X11 input-observation path for physical mouse override only when the session and permissions permit it.
- Report missing XTest or display extensions as capability errors at startup.

This backend is the first Linux milestone because it is a narrower path than Wayland's portal model.

### 5.4 Linux Wayland backend

**Native mechanism:** XDG Desktop Portal RemoteDesktop plus the EIS/libei emulated-input protocol.

The intended flow is:

1. Ask the desktop portal to create a remote-desktop session.
2. Request only the device classes GLIDE needs, initially pointer and keyboard.
3. Start the session and let the compositor show its user-consent UI.
4. If consent is granted and the compositor exposes EIS, connect through ConnectToEIS.
5. Send input through libei.
6. Close the session and release held inputs when GLIDE pauses, exits, disconnects, or loses permission.

The XDG RemoteDesktop portal documents the session flow and recommends EIS through ConnectToEIS for input events. See the official [RemoteDesktop portal specification](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html) and [libei documentation](https://libinput.pages.freedesktop.org/libei/).

**Hard rules:**

- Do not use /dev/uinput as the default application backend.
- Do not require root, permanent privileged helpers, or instructions to weaken system security.
- Do not try to circumvent Wayland's permission model by falling back to raw input-device access.
- If the compositor does not provide the required portal/EIS capability, show a clear unsupported-session state and keep automated input disabled.

**Physical mouse override:** global observation of physical input is not guaranteed to be available through the same Wayland session used for injection. Treat it as a separately negotiated capability. If it is unavailable, provide a visible pause/stop control and an explicitly supported user-triggered fallback; never pretend automatic override is active.

### 5.5 Backend selection

Selection order:

1. Identify operating system.
2. Identify display-server/session type where relevant.
3. Initialise the matching backend.
4. Query its capabilities.
5. Check permission state.
6. Enter READY only when the minimum safe capabilities are present.
7. Otherwise enter a visible LIMITED or BLOCKED state with no automatic input.

Do not choose a backend by checking only which shared library happens to be installed. A successful library load does not prove that the user session has granted input control.

---

## 6. Shared Python vision and interaction layer

The vision layer should remain independent of the native input APIs.

### 6.1 Internal modules

Refactor the current Python AI source into clear responsibilities without changing recognition behaviour in the same patch:

| Module | Responsibility |
|---|---|
| capture | Camera discovery, open/close, frame timestamping, reconnect and camera status |
| vision | MediaPipe hand/face/iris processing and landmark outputs |
| features | Normalised geometry, distances, orientation and confidence |
| gestures | Pose, pinch, scroll and swipe recognition |
| gaze | Gaze estimation, calibration mapping, smoothing and confidence |
| interaction | Hand/gaze/physical-input arbitration and interaction state |
| input_client | Versioned native-engine IPC client; no OS-specific APIs |
| telemetry | Local diagnostics and optional CSV trace |

Current algorithms can be migrated incrementally. The first portability change should only replace the direct Win32 mouse calls with an input-client boundary. Do not simultaneously redesign the gesture vocabulary or change model behaviour in the same patch.

### 6.2 Camera providers

Expose a small provider interface so camera-specific code does not leak into gesture recognition:

- Windows: OpenCV using the available DirectShow or Media Foundation backend.
- macOS: OpenCV/AVFoundation where verified by the packaged runtime.
- Linux: V4L2 through OpenCV for native desktop packages.

The provider returns the same frame object and monotonic capture timestamp regardless of platform.

A failed camera open, denied permission, disconnected camera, or camera switch must produce a clear state. It must not leave the gesture controller using stale frames.

### 6.3 MediaPipe and Python packaging

Google's current MediaPipe Tasks setup documentation lists Windows, Mac, and Linux desktop support and Python 3.9 or later. However, actual wheel availability still depends on the exact release, Python version, OS, and CPU architecture.

The repository currently pins an older MediaPipe release and uses its existing APIs. Do not blindly replace that dependency with the newest release. First create and test a supported dependency matrix, then update the implementation and lock files together.

Maintain platform-specific lock files or a single lock strategy that can resolve tested wheels for:

- Windows x64;
- macOS ARM64 and Intel x64 where supported;
- Linux x86_64 and ARM64 where the selected distribution and runtime are supported.

CI must import MediaPipe, open the model/task configuration, and run deterministic synthetic-frame tests on every promised Python/OS/architecture combination.

---

## 7. Native IPC contract

The Python worker must send **semantic input intents**, not webcam frames or raw MediaPipe landmark arrays, to the native engine.

### 7.1 Transport

Use a local operating-system IPC transport:

| OS | Preferred transport |
|---|---|
| Windows | Named pipe with a current-user-only security descriptor |
| macOS | Unix-domain socket in a private per-user runtime directory |
| Linux | Unix-domain socket in a private per-user runtime directory |

Do not expose the privileged input channel on a public network interface. The current localhost TCP design should be replaced for the native input-control channel.

The Rust settings API may continue to use loopback HTTP during migration, but it must bind only to loopback and apply strict origin/CSRF controls or a per-launch token. It must never bind to 0.0.0.0 for convenience.

### 7.2 Message envelope

Keep the first protocol version small and explicit. Newline-delimited JSON is acceptable for the initial local transport because the existing parser already has regression coverage. A binary protocol is not justified until measurement shows JSON parsing is a real bottleneck.

Every message contains:

- protocol_version;
- session_id;
- monotonically increasing sequence;
- type;
- typed payload;
- an optional diagnostic timestamp.

Example:

~~~json
{
  "protocol_version": 1,
  "session_id": "session-generated-at-startup",
  "sequence": 1042,
  "type": "pointer.move",
  "payload": {
    "display_id": "primary",
    "x": 0.51,
    "y": 0.43,
    "source": "hand"
  }
}
~~~

Supported message types should be deliberately narrow:

| Message | Purpose |
|---|---|
| session.hello | Protocol and capability negotiation |
| session.ready | Native engine confirms that input is available |
| pointer.move | Absolute normalized target or bounded relative delta |
| button.set | Set a tracked mouse-button state |
| scroll | Bounded horizontal/vertical scroll amount |
| key.chord | Explicit allow-listed key action |
| input.release_all | Release every button and key owned by the session |
| control.pause / control.resume | Change the shared control state |
| health.heartbeat | Prove the worker is alive |
| health.status | Report backend, permissions and errors |

Unknown message types, unsupported protocol versions, invalid numeric values, out-of-range coordinates, duplicate/replayed sequence values, excessive message sizes, and unknown display identifiers must be rejected.

### 7.3 Queueing and back-pressure

- Camera frames stay inside the Python worker.
- Pointer movement may be coalesced to the newest valid target when the native queue is under pressure.
- Button-down, button-up, key-down, key-up, pause, stop, and release-all transitions must never be silently dropped or reordered.
- Bound the queue and message size.
- Reject stale queued movement instead of replaying it after a long pause.
- Keep one active control session. A second client cannot take ownership without an explicit handover.
- On IPC disconnect or worker crash, stop accepting movement and release every input state owned by that session.

---

## 8. Interaction arbitration and safety

Safety is a core system function, not an optional feature of one OS backend.

### 8.1 Pointer ownership

Maintain exactly one pointer owner:

1. Explicit user pause / stop always disables automation.
2. Physical mouse override takes priority when the backend can reliably observe it.
3. Deliberate hand control owns the pointer while active.
4. Gaze may own the pointer only when hand control is idle and gaze confidence/calibration are valid.
5. Voice is an action request, not a pointer owner. It cannot move the pointer or guess a target.

When the owner changes, clear stale movement samples and revalidate the target before any action executes.

### 8.2 Native safety gate

The C++ input router must independently enforce:

- session validity and sequence order;
- finite values and coordinate bounds;
- allowed message and key/action types;
- confidence and enable-state requirements passed by the controller;
- maximum event and scroll rates;
- valid display identifiers;
- button/key ownership;
- pause and emergency-stop state;
- maximum age of queued commands;
- exactly one active control session.

A low-confidence or malformed event must become **no input**, never a guessed action.

### 8.3 Release and watchdog rules

The native engine tracks every button and key it presses.

- Release all tracked inputs on explicit stop, session disconnect, worker crash, backend shutdown, and application exit.
- Start a watchdog when a control session becomes active.
- If heartbeats stop beyond the configured timeout, disable automated input, release tracked states, and report a worker failure.
- Do not automatically resume after an unexpected disconnect. Require a fresh session handshake and explicit resume.
- If a backend cannot guarantee a release after OS permission loss or process termination, surface that limitation and keep click/drag activation disabled until a fresh safe state is established.

### 8.4 Emergency controls

Provide a platform-independent Stop action in the UI and a native emergency path where supported.

The backend must report whether a global emergency hotkey is actually available. Do not advertise a Windows-style hotkey on macOS or Wayland merely because one is configured in a common settings file.

No backend may require users to disable antivirus, Gatekeeper, System Integrity Protection, Secure Boot, Wayland security, or other operating-system security mechanisms.

---

## 9. Rust desktop shell and UI

Keep the existing Rust shell rather than migrating frameworks as part of the first portability milestone.

The repository already uses TAO/WRY-style window hosting and a tray icon. TAO and WRY are designed as cross-platform Rust window/WebView building blocks, but their platform-specific host paths and native dependencies still need to be configured and tested.

### 9.1 Responsibilities

- Detect OS and desktop session.
- Start and supervise the Python worker and C++ native engine.
- Stop children in a defined order.
- Store configuration using the platform's standard per-user directories.
- Expose backend capability and permission state to the UI.
- Host the shared React/Vite settings experience.
- Provide a tray/menu and a visible pause/stop control.
- Register optional per-user autostart using the OS-native mechanism.

### 9.2 OS-specific shell work

| Concern | Windows | macOS | Linux |
|---|---|---|---|
| Window/WebView | WebView2 | WKWebView | WebKitGTK |
| Autostart | Per-user Run key or Startup shortcut | Per-user LaunchAgent | XDG autostart desktop entry |
| Config/data | LocalAppData / AppData | Application Support / Preferences | XDG config/data directories |
| Camera permission | OS camera privacy controls | Info.plist + TCC permission flow | Device/portal access according to packaging and session |
| Input permission | API and integrity-level constraints | Accessibility trust | Portal consent on Wayland; X server access on X11 |
| Packaging | Signed installer | Signed/notarised app bundle and DMG | Native package first; sandboxed formats after portal validation |

Move paths, startup registration, and permission checks behind Rust modules selected with target-specific compilation. Do not call Windows Registry or use LOCALAPPDATA as the universal configuration strategy.

### 9.3 WebView details

On Linux, test the exact WRY/GTK integration used by GLIDE on both X11 and Wayland. The WRY documentation distinguishes the child-WebView path from the GTK host path used for Linux session support. A Linux build succeeding is not sufficient evidence that the settings window works on both display systems.

Keep the UI itself platform-neutral. The Rust shell sends capabilities, permissions, display information, and status to React; React must not guess the operating system by parsing user-agent strings.

---

## 10. Permission and privacy model

Permissions must be visible, minimal, and independently represented.

| Permission/capability | Why GLIDE needs it | Behaviour when unavailable |
|---|---|---|
| Camera | Hand and face tracking | Vision worker remains stopped |
| Input control | Move pointer and send actions | Native engine stays blocked |
| Physical-input monitoring | Detect manual mouse override where supported | Report unavailable and provide explicit pause/stop fallback |
| Microphone | Future local voice commands only | No voice listener is created |
| Screen capture | Not required for the current pointer-control MVP | Do not request it unless a future feature needs it |

**Rules:**

- Ask only for a permission when the user enables a feature that needs it.
- Explain the purpose before the OS prompt.
- Never store camera frames, microphone audio, or face images unless the user explicitly enables a separate diagnostic/data-collection workflow.
- Default telemetry to local and opt-in.
- Never upload camera or microphone data by default.
- Never run the input engine with elevated privileges solely to avoid a permission prompt.
- Never treat “permission requested” as “permission granted.”

macOS requires explicit authorization for camera/microphone access and usage descriptions in the application Info.plist. macOS Accessibility trust is a separate check for accessibility-client operations. Linux Wayland input must use the compositor's consent-backed portal/EIS path.

---

## 11. Configuration and calibration

Use one versioned configuration schema shared by the UI, Rust shell, and Python worker.

Minimum top-level sections:

~~~json
{
  "schema_version": 1,
  "general": {
    "start_paused": true,
    "start_at_login": false
  },
  "camera": {
    "device_id": "default",
    "width": 640,
    "height": 480,
    "target_fps": 30
  },
  "hand": {
    "enabled": true,
    "sensitivity": 1.0
  },
  "gaze": {
    "enabled": false,
    "dwell_ms": 250
  },
  "voice": {
    "enabled": false,
    "mode": "push_to_talk"
  },
  "safety": {
    "require_explicit_resume": true,
    "release_on_disconnect": true
  }
}
~~~

This schema is illustrative; it must be validated and migrated before implementation.

Calibration is scoped to the combination of:

- user profile;
- camera device and relevant camera orientation;
- display identifier and display geometry;
- model/calibration version.

A monitor layout change invalidates only the affected display mapping. Switching operating systems must not require changing gesture algorithms, but OS-specific display geometry and permission state must be refreshed.

---

## 12. Proposed repository structure

This is the target structure, not a claim that all directories already exist.

~~~text
GLIDE/
├── ai/
│   ├── src/
│   │   ├── capture/
│   │   ├── vision/
│   │   ├── features/
│   │   ├── gestures/
│   │   ├── gaze/
│   │   ├── interaction/
│   │   ├── input_client/
│   │   └── telemetry/
│   ├── tests/
│   └── requirements/
│       ├── common.txt
│       ├── windows-x64.lock
│       ├── macos-arm64.lock
│       ├── macos-x64.lock
│       ├── linux-x64.lock
│       └── linux-arm64.lock
├── core/
│   ├── include/
│   │   ├── protocol/
│   │   ├── pipeline/
│   │   ├── input/
│   │   └── platform/
│   ├── src/
│   │   ├── protocol/
│   │   ├── pipeline/
│   │   ├── input/
│   │   └── platform/
│   │       ├── windows/
│   │       ├── macos/
│   │       └── linux/
│   │           ├── x11/
│   │           └── wayland/
│   └── tests/
├── daemon/
│   └── src/
│       ├── platform/
│       │   ├── windows.rs
│       │   ├── macos.rs
│       │   └── linux.rs
│       ├── permissions/
│       ├── process/
│       ├── config/
│       ├── api/
│       └── ui_host/
├── ui/
│   └── src/
├── packaging/
│   ├── windows/
│   ├── macos/
│   └── linux/
├── docs/
└── CMakePresets.json
~~~

Keep the first refactor incremental. Existing files can move only when the corresponding interface and tests are ready; do not perform a large folder rename before the code has a working build on all targets.

---

## 13. Build, packaging, and release strategy

### 13.1 Build system

Replace the current Windows-only CMake gate with platform selection:

- Windows: build the Win32 backend and shared engine.
- macOS: build the Quartz backend and shared engine; link the required Apple frameworks.
- Linux/X11: build the XTest backend when the X11 development libraries are present.
- Linux/Wayland: build the libei/portal backend when the required development packages are present.
- A build without a backend must fail with a clear configuration message; it must not silently compile a no-op production executable.

Use CMake presets for repeatable development builds and keep platform-specific dependencies in target-specific CMake blocks.

### 13.2 Python packaging

- Keep the vision worker independent from the native input engine.
- Build/test Python dependencies per OS and architecture.
- Bundle the worker as a sidecar or packaged executable for release; do not require users to install developer tooling.
- Verify camera permission attribution and model-file loading from the packaged app.
- Keep the development path available for contributors.

### 13.3 Desktop packages

| Platform | First release format | Later options |
|---|---|---|
| Windows | Signed x64 installer | MSIX |
| macOS | Signed and notarised app bundle / DMG | Managed distribution |
| Linux | Native .deb package for the first supported Ubuntu target | RPM, AppImage, Flatpak after portal validation |

Do not announce a release for an OS merely because a CI compile completed. Release readiness includes install, first-run permissions, webcam access, pointer movement, click/drag, scrolling, shutdown, upgrade, and uninstall tests on real hardware.

---

## 14. Cross-platform testing strategy

Testing must separate shared logic from operating-system behaviour.

### 14.1 Platform-independent tests

Run on every CI target:

- Landmark normalization and finite-value validation.
- Gesture/pinch/scroll state transitions using deterministic fixtures.
- Hand/gaze ownership and handoff rules.
- Calibration math and stale-calibration invalidation.
- IPC serialization, protocol versioning, malformed messages and replay rejection.
- Input router validation, rate limits, button/key ownership and release-all.
- Configuration schema migration and defaults.
- Process watchdog and reconnect state transitions.

These tests use a fake input backend. They must not move the CI runner's real mouse.

### 14.2 Native backend tests

| Platform | Automated checks | Manual acceptance |
|---|---|---|
| Windows | Compile, unit tests, mocked backend contract, API error handling | Real cursor, click/drag, multi-monitor, DPI, elevated-window limitation, stop |
| macOS | Compile on Intel/ARM target where available, mocked backend, permission-state tests | Accessibility prompt, camera TCC, Retina, multi-monitor, actual input and release |
| Linux X11 | Build with XTest, contract tests | X11 cursor, click/drag, scroll, display geometry |
| Linux Wayland | Build with libei, portal lifecycle tests | Consent dialog, supported compositor, pointer/keyboard events, session revoke, unsupported-compositor handling |

### 14.3 CI matrix

Initial CI jobs:

- Windows latest runner, x64.
- macOS runner, with the runner architecture recorded.
- Ubuntu 24.04 runner for common C++/Python/Rust tests.
- A Linux job with X11 dependencies.
- A Linux job that compiles the Wayland/libei adapter when the required portal development packages are available.

The CI should always run fake-backend tests. Real desktop input tests belong to controlled interactive test sessions, not unattended CI.

### 14.4 Definition of platform support

A platform is **supported** only when all of the following pass:

1. Clean configure/build from a fresh checkout.
2. Dependency installation for the published Python/runtime combination.
3. Installer or package installation and clean uninstall.
4. Camera permission and camera capture.
5. Hand tracking and gesture inference.
6. Native pointer movement and button events.
7. Scroll and supported keyboard actions.
8. Multi-display geometry and scaling.
9. Physical override or clearly documented safe fallback.
10. Pause, stop, disconnect, crash recovery and release-all.
11. Settings UI, configuration persistence and app restart.
12. A dated manual acceptance report on real hardware.

A successful compiler build is only one gate.

---

## 15. Implementation roadmap

The work should be sequenced to preserve a working Windows prototype while extending platform coverage.

| Phase | Deliverable | Exit criteria |
|---|---|---|
| 0. Architecture baseline | This document and agreed contracts | Team accepts process ownership, IPC, backend and support scope |
| 1. Input abstraction | C++ IInputBackend, fake backend, capability model | Existing Windows behaviour passes through the interface without regressions |
| 2. Python decoupling | Replace Win32Mouse calls in the active controller with the input client | Python contains no direct OS mouse/keyboard injection calls |
| 3. Portable IPC and CMake | Named pipe/Unix socket transports and platform build selection | Clean Windows build; Linux/macOS configure without Windows headers or Winsock assumptions |
| 4. macOS backend | Quartz input, Accessibility checks, camera permission packaging | Real Mac test passes pointer, click, drag, scroll, stop and restart |
| 5. Linux X11 backend | XTest input and display geometry | Real X11 test passes input and shutdown checks |
| 6. Linux Wayland backend | Portal session and libei input | Consent, session loss, release-all and supported-compositor tests pass |
| 7. Portable desktop shell | Rust paths, autostart, permissions, WebView and tray | Settings app works on each supported OS/session |
| 8. Packaging and release | Installers, signing, updates, diagnostics | Fresh-machine acceptance matrix passes |

Do not begin by porting every source file. Phase 1 should create a fake backend and the contract tests first. Then extract Windows behind that interface. This establishes a reference implementation before adding macOS and Linux.

### Recommended ownership

| Workstream | Main responsibility |
|---|---|
| Shared Python vision and interaction | Camera, tracking, gesture/gaze algorithms, input-client messages |
| C++ native engine | Common router, protocol, input state, native backend adapters |
| Rust shell | Process management, permissions, config, platform startup, UI host |
| UI and QA | Capability presentation, onboarding, cross-platform acceptance matrix |

---

## 16. Architecture decisions

### ADR-12-01 — One shared vision and interaction core

**Decision:** Keep hand/gaze recognition and pointer-source policy in shared Python modules.  
**Reason:** These algorithms should not fork per OS. A platform adapter is not a reason to duplicate vision logic.

### ADR-12-02 — Keep C++ as the native input engine

**Decision:** Preserve the C++ engine and move OS-specific calls behind IInputBackend.  
**Reason:** The existing parser, router, smoothing, and cleanup work remains useful. Replacing the engine wholesale would add migration risk without improving the platform boundary.

### ADR-12-03 — Rust remains the desktop shell

**Decision:** Retain the Rust service and its TAO/WRY-based host while isolating platform-specific startup, paths, permissions, and WebView setup.  
**Reason:** The current stack is already based on cross-platform building blocks; the platform-specific code should be isolated instead of changing frameworks in the same project phase.

### ADR-12-04 — Local native IPC, not an open TCP control port

**Decision:** Use named pipes on Windows and private Unix-domain sockets on macOS/Linux for Python-to-native input commands.  
**Reason:** Input injection is a privileged local action. The channel should be scoped to the current user and should not be reachable through the network.

### ADR-12-05 — Respect Wayland's portal model

**Decision:** Use XDG RemoteDesktop + EIS/libei for Wayland, with XTest for X11. Do not ship a root-based uinput fallback.  
**Reason:** A desktop interaction utility must use the user's compositor session and consent model rather than asking users to weaken the operating system's security boundary.

### ADR-12-06 — Capabilities are runtime facts

**Decision:** Every backend reports capabilities and permission state. The UI renders the actual report.  
**Reason:** Feature availability differs by OS, compositor, user permission, and hardware. A static cross-platform feature checklist would be misleading.

---

## 17. Acceptance checklist for the architecture

Before implementation is marked complete, verify:

- [ ] No shared Python module imports or calls Win32 APIs.
- [ ] No shared C++ router includes OS headers or calls native input APIs directly.
- [ ] All OS input calls are inside one selected backend.
- [ ] Backend capability reporting is runtime-derived and tested.
- [ ] Python-to-native IPC uses user-scoped local transports.
- [ ] Input commands are versioned, bounded, validated and ordered.
- [ ] Button and key states are released on all failure paths.
- [ ] Wayland injection uses the portal/EIS consent flow.
- [ ] macOS permission prompts are correctly packaged and tested.
- [ ] Rust config paths and autostart are platform-specific modules.
- [ ] UI is shared and displays unavailable features honestly.
- [ ] Windows, macOS, Linux X11 and supported Linux Wayland sessions have dated acceptance reports.

---

## 18. Official technical references

The architecture is based on the following upstream platform contracts. Re-check these specifications when implementing a backend because OS releases and package support can change.

1. [MediaPipe Python setup — desktop OS and Python support](https://developers.google.com/edge/mediapipe/solutions/setup_python)
2. [MediaPipe PyPI release files — actual wheel/architecture availability](https://pypi.org/project/mediapipe/)
3. [Microsoft SendInput API — event injection and UIPI constraints](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)
4. [Apple Core Graphics CGEvent](https://developer.apple.com/documentation/coregraphics/cgevent)
5. [Apple AXIsProcessTrustedWithOptions](https://developer.apple.com/documentation/applicationservices/1459186-axisprocesstrustedwithoptions)
6. [Apple camera and microphone authorization](https://developer.apple.com/documentation/bundleresources/requesting-authorization-for-media-capture-on-macos)
7. [XDG Desktop Portal RemoteDesktop](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html)
8. [libei protocol and API documentation](https://libinput.pages.freedesktop.org/libei/)
9. [TAO cross-platform windowing](https://github.com/tauri-apps/tao)
10. [WRY cross-platform WebView documentation](https://docs.rs/wry/latest/wry/)

---

**Final architectural rule:** GLIDE's behaviour is shared; only its operating-system boundary changes. If a new feature requires a separate gesture implementation for Windows, macOS, and Linux, the platform boundary has leaked and the design should be revisited.


---

## 19. Implementation status and validation checkpoint — 2026-11-03

The IPC design in §7 has a working implementation checkpoint on `feat/cross-platform-ipc-phase2`, commit `44f17e0`:

- Windows transport: named pipes; the Windows C++ build and named-pipe integration tests passed.
- Linux transport: Unix-domain sockets; Linux build, Rust daemon tests and IPC integration tests passed in the WSL Ubuntu validation environment.
- Protocol hardening includes version/session/sequence envelope checks, monotonic sequence validation, correlated readiness and command acknowledgements, bounded line/frame reading, and lifecycle/timeout regression coverage.
- The C++ Windows named-pipe shutdown path no longer uses blocking `FlushFileBuffers`; it disconnects without waiting indefinitely for a client to consume all buffered bytes.

**Validation results:** Linux CTest 3/3, Rust daemon 17/17, IPC integration 22/22, and full Python suite 93/93. Windows CTest 3/3, IPC integration 12 passed / 10 expected Unix-mock skips, and full Python suite 83 passed / 10 expected platform-specific skips. Both C++ builds succeeded. These were local manual runs; no CI workflows were triggered. macOS was not tested.

**Branch boundary:** the implementation commit is on `feat/cross-platform-ipc-phase2` and has not been merged into `main`. This documentation amendment is on `main` only; it does not copy or imply the presence of the feature-branch source changes.

The implementation is frozen for feature work. The remaining non-blocking hardening items are endpoint permission verification, fuzz/property testing, latency/throughput and soak benchmarks, strict deadline review, native Linux desktop and macOS validation, and cleanup of the remaining MSVC `getenv()` / `strcpy()` warnings. Track the detailed acceptance evidence and follow-up work in [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md).
