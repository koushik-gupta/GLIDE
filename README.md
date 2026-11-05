<!-- GLIDE project README: readme-typing-svg + Shields.io. -->

<p align="center">
  <img src="https://readme-typing-svg.demolab.com?font=JetBrains+Mono&weight=600&size=34&duration=2600&pause=900&color=7CFFB2&center=true&vCenter=true&repeat=true&width=760&height=66&lines=GLIDE;Move+naturally.+Control+directly.;A+more+natural+desktop+experience." alt="GLIDE — move naturally, control directly" />
</p>

<p align="center">
  <strong>A hand-first, cross-platform desktop interaction system.</strong><br/>
  One shared interaction core, with native input backends for Windows, macOS and Linux as implementation progresses.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/CURRENT%20PROTOTYPE-WINDOWS-17231D?style=flat-square&logo=windows&logoColor=91F5B4" alt="Current prototype baseline: Windows" />
  <img src="https://img.shields.io/badge/PYTHON-3.11-17231D?style=flat-square&logo=python&logoColor=91F5B4" alt="Python 3.11" />
  <img src="https://img.shields.io/badge/C%2B%2B-20-17231D?style=flat-square&logo=cplusplus&logoColor=91F5B4" alt="C++20" />
  <img src="https://img.shields.io/badge/INTERFACE-REACT%20%2B%20VITE-17231D?style=flat-square&logo=react&logoColor=91F5B4" alt="React and Vite" />
  <a href="https://github.com/koushik-gupta/GLIDE/actions/workflows/cpp-engine-windows.yml">
    <img src="https://img.shields.io/badge/CI-WINDOWS%20BACKEND%20BUILD%20%26%20TESTS-17231D?style=flat-square&logo=githubactions&logoColor=91F5B4" alt="Windows native backend build and test workflow" />
  </a>
</p>

<p align="center">
  <a href="#the-idea">The idea</a> ·
  <a href="#interaction-in-motion">Interaction</a> ·
  <a href="#capabilities">Capabilities</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#under-the-hood">Architecture</a> ·
  <a href="#development">Development</a>
</p>

---

## The idea

**GLIDE turns natural movement into desktop control.**

The goal is simple: make interacting with a computer feel less tied to a physical mouse. A webcam reads hand and face landmarks; the shared interaction core interprets movement and gestures; the selected native backend delivers pointer input to the operating system. The current prototype is Windows-specific; the approved target architecture adds macOS and Linux backends.

The product is being built around three complementary modalities:

| Modality | Role |
|---|---|
| **Hand** | Primary control for pointer movement, pinch interactions and scrolling |
| **Gaze** | Pointer positioning, with calibration and smoothing |
| **Voice** | Planned always-available voice input with VAD; future actions will be allow-listed and policy-checked |

Voice implementation has not started yet. The approved first step is an integrated runtime bring-up: voice capture starts with GLIDE, VAD detects speech, and transcripts reach the interaction runtime in observation-only mode. A visible software mute is required; push-to-talk is not the default. G1 will not dispatch OS or application actions. The current Python prototype also retains some legacy gaze behaviour: fixation-based cursor jumps are implemented, while wink clicking is disabled by default.

## Interaction in motion

<p align="center">
  <img src="docs/assets/glide-interaction-loop.svg" alt="Current Windows prototype flow: webcam capture moves through the Python controller to Windows pointer input. C++ and the desktop interface are shown separately." width="100%" />
</p>

<p align="center">
  <sub>Static architecture illustration of the current Windows-specific Python prototype path. It is not a live telemetry feed.</sub>
</p>

## Capabilities

<p align="center">
  <img src="https://readme-typing-svg.demolab.com?font=JetBrains+Mono&weight=500&size=15&duration=1900&pause=650&color=91F5B4&center=true&vCenter=true&repeat=true&width=700&height=32&lines=HAND+TRACKING;PINCH+TO+CLICK+%2F+DRAG;TWO-FINGER+SCROLLING;GAZE-BASED+POINTER+POSITIONING" alt="Hand tracking, pinch interactions, scrolling, and gaze-based pointer positioning" />
</p>

| Available in the Python prototype | What it does |
|---|---|
| **Hand tracking** | Detects hand landmarks through MediaPipe |
| **Pointer movement** | Uses filtered relative hand movement and pointer acceleration |
| **Pinch interaction** | Handles click and held-button drag states |
| **Two-finger scrolling** | Scrolls vertically with adjustable speed and direction |
| **Gaze positioning** | Uses fixation/dwell logic to reposition the pointer |
| **Physical mouse override** | Gives control back to the physical mouse when it is moved in the current Windows prototype |
| **Debug HUD** | Shows the camera feed and controller state |
| **CSV telemetry** | Can record per-frame controller data for debugging |

These are prototype capabilities. Accuracy and responsiveness depend on camera quality, lighting, hand visibility, distance, and display setup.

<details>
<summary><strong>Controls and optional modes</strong></summary>

| Input | Behaviour |
|---|---|
| Move your hand | Move the pointer while hand control is active |
| Pinch | Click or hold for a drag |
| Two-finger gesture | Scroll vertically |
| Press <kbd>R</kbd> in the preview | Run five-point gaze calibration |
| Press <kbd>Q</kbd> or <kbd>Esc</kbd> in the preview | Exit |
| Press <kbd>Ctrl</kbd> + <kbd>C</kbd> in the terminal | Stop the Python process |

Optional command-line modes:

- <code>--calibrate</code> runs gaze calibration at startup.
- <code>--swipe</code> enables horizontal swipe navigation.
- <code>--winks</code> enables the legacy wink-click path; it is off by default.
- <code>--no-scroll</code> disables two-finger scrolling.
- <code>--trace path/to/file.csv</code> records controller telemetry.

Calibration is currently held in memory and is not persisted after the process exits. Keep the physical mouse accessible as an override while testing.

</details>

## Project status

GLIDE is a work in progress. The repository contains multiple components, but they are not yet one fully integrated runtime.

| Component | Current state |
|---|---|
| Python vision and control | <img src="https://img.shields.io/badge/ACTIVE%20PROTOTYPE-91F5B4?style=flat-square&labelColor=17231D" alt="Active prototype" /> |
| C++ native input engine | <img src="https://img.shields.io/badge/BUILDS%20%26%20TESTS-91F5B4?style=flat-square&labelColor=17231D" alt="Builds and tests" /> Separate from the active Python path |
| React + Vite interface | <img src="https://img.shields.io/badge/IN%20DEVELOPMENT-D7B56D?style=flat-square&labelColor=17231D" alt="In development" /> |
| Rust desktop service | <img src="https://img.shields.io/badge/INTEGRATION%20WORK-D7B56D?style=flat-square&labelColor=17231D" alt="Integration work" /> |
| Voice runtime | <img src="https://img.shields.io/badge/G1%20NOT%20STARTED-88958E?style=flat-square&labelColor=17231D" alt="G1 not started" /> Integrated startup, automatic microphone capture, VAD, software mute and observation-only transcript delivery are specified in [Voice Control Architecture](docs/14_VOICE_CONTROL_ARCHITECTURE.md) |
| Persistent gaze calibration | <img src="https://img.shields.io/badge/PLANNED-88958E?style=flat-square&labelColor=17231D" alt="Planned" /> |

**Important:** the currently runnable controller is <code>ai/src/main_hybrid.py</code>. It sends input directly through Python's Windows input layer; this is a prototype implementation detail, not the target architecture. The C++ engine has its own IPC server and input routing, but the active Python controller does not yet send events through it. The approved migration is to make the shared Python worker send versioned intents through user-scoped local IPC to the C++ native input engine, with Win32, Quartz/CoreGraphics, XTest and Portal + EIS/libei backends. Launching both processes does not connect them.

## Quick start — current Windows prototype

This quick start runs the existing Windows-specific prototype. It does not imply that macOS or Linux runtime backends are implemented yet.

### Requirements

- Windows 10 or Windows 11 (64-bit)
- Python 3.11 recommended
- A working webcam
- Git

### 1 · Get the source

~~~powershell
git clone https://github.com/koushik-gupta/GLIDE.git
cd GLIDE
~~~

The repository is private, so your GitHub account must have access.

### 2 · Prepare Python

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r ai\requirements.txt
~~~

### 3 · Launch GLIDE

~~~powershell
.\.venv\Scripts\python.exe ai\src\main_hybrid.py --show
~~~

A camera preview/HUD should appear after the webcam opens successfully.

To start with the five-point gaze calibration:

~~~powershell
.\.venv\Scripts\python.exe ai\src\main_hybrid.py --show --calibrate
~~~

> **First test:** use a clear desktop and a harmless window such as Notepad. Keep your physical mouse close so you can immediately take back control.

## Under the hood

The main path below is the part that currently runs on Windows only. The supporting components are shown separately so the diagram does not imply integrations that are not active yet.

~~~mermaid
flowchart LR
    CAM[Webcam] --> MP[MediaPipe]
    MP --> PY[Python controller]
    PY --> WIN[Windows pointer]

    subgraph SUPPORT[Supporting components]
      CPP[C++ input engine]
      RS[Rust service]
      UI[React + Vite interface]
      RS <--> UI
    end

    PY -. integration work .-> CPP
    RS -. lifecycle integration .-> PY
    RS -. lifecycle integration .-> CPP
~~~

### Target cross-platform architecture

The diagram below is the **approved GLIDE architecture and implementation target**. It expands the current prototype into one shared vision and interaction pipeline, one native input router, and OS-specific adapters. It is a design target, not a claim that all backends are already implemented or connected.

~~~mermaid
flowchart TB
  subgraph APP["GLIDE desktop application"]
    direction TB

    subgraph RUST["Rust desktop shell and service"]
      direction LR
      HOST["Native window, tray and WebView host"]
      API["Loopback settings API"]
      UI["React + Vite settings UI"]
      SUP["Process supervisor"]
      CONFIG["Versioned configuration"]
      PERM["Permission and capability service"]
      HOST --> UI
      UI <--> API
      SUP --> CONFIG
      SUP --> PERM
    end

    subgraph PY["Shared Python vision and interaction worker"]
      direction LR
      CAM["Camera provider"]
      MP["MediaPipe vision"]
      LAND["Landmark and feature pipeline"]
      GEST["Gesture and gaze estimators"]
      POLICY["Interaction policy and pointer arbitration"]
      CAM --> MP --> LAND --> GEST --> POLICY
    end

    subgraph CPP["C++ native input engine"]
      direction LR
      IPC["Local IPC transport"]
      VALID["Protocol validation"]
      ROUTER["Input router and safety gate"]
      BACKEND["Platform-independent input interface"]
      IPC --> VALID --> ROUTER --> BACKEND
    end

    subgraph OS["Native operating-system backends — select one"]
      direction LR
      WIN["Windows · Win32"]
      MAC["macOS · Quartz"]
      X11["Linux X11 · XTest"]
      WAY["Linux Wayland · Portal + EIS/libei"]
    end

    POLICY -- "Versioned input intents" --> IPC
    BACKEND --> WIN
    BACKEND --> MAC
    BACKEND --> X11
    BACKEND --> WAY

    SUP -. "Starts and monitors" .-> PY
    SUP -. "Starts and monitors" .-> CPP
    PERM -. "Capabilities and permissions" .-> BACKEND
  end
~~~

<p align="center">
  <sub><strong>One shared product, one input contract, platform-specific native adapters.</strong></sub>
</p>

The operating-system backend arrows are alternatives selected for the active platform/session, not simultaneous input paths. The current prototype is Windows-only; the other backends are target work and must not be represented as implemented until tested. Linux Wayland support depends on the compositor's consent-backed portal and EIS/libei support.

For the complete design—including IPC contracts, permission handling, coordinate mapping, safety/watchdogs, packaging, CI and the migration plan—see the [Cross-platform architecture specification](docs/12_CROSS_PLATFORM_ARCHITECTURE.md).

<details>
<summary><strong>Technology and responsibilities</strong></summary>

| Layer | Stack | Responsibility |
|---|---|---|
| Vision and control | Python, MediaPipe, OpenCV, NumPy | Capture, landmark tracking and hand/gaze interpretation |
| Native input engine | C++20, CMake | Shared routing and safety; Win32 is the current implementation baseline, with Quartz/CoreGraphics, XTest and Portal + EIS/libei as target backends |
| Desktop service | Rust, TAO/WRY, Tokio, Axum | Shared desktop shell/service foundation; WRY uses the platform webview provided by each OS |
| Interface | React 19, Vite, Tailwind CSS | Settings interface |
| Tests and automation | pytest, CTest, GitHub Actions | Regression checks and Windows C++ build/test workflow |

</details>

## Development

<details>
<summary><strong>Python · run the test suite</strong></summary>

From the repository root:

~~~powershell
.\.venv\Scripts\python.exe -m pytest ai\tests -q
~~~

The last recorded full Python audit had one failing test. Run the suite locally and inspect the result; do not assume it is green.

</details>

<details>
<summary><strong>C++ · build and run regression tests</strong></summary>

Requires CMake and Visual Studio C++ build tools on Windows.

~~~powershell
cmake -S . -B build -A x64 -DBUILD_TESTING=ON
cmake --build build --config Debug --parallel
ctest --test-dir build -C Debug --output-on-failure
~~~

The executable is produced under <code>build/bin/Debug/</code>. The C++ engine is a separately testable component and is not currently the input backend used by the Python prototype.

The same Windows build and CTest steps are defined in [the GitHub Actions workflow](.github/workflows/cpp-engine-windows.yml).

</details>

<details>
<summary><strong>Interface · run the Vite development server</strong></summary>

~~~powershell
cd ui
npm ci
npm run dev
~~~

For a production build:

~~~powershell
npm run build
~~~

This starts/builds the interface only. It does not automatically start the Rust service or connect the Python controller.

</details>

## Safety first

The current Windows prototype can move the real Windows pointer and send mouse-button events. The target architecture routes such actions through the platform backend selected for the user's OS/session.

- Test with a harmless window and avoid destructive controls.
- Keep the physical mouse accessible to override vision control.
- Do not test while unsaved work or sensitive forms are open.
- Exit with <kbd>Q</kbd>, <kbd>Esc</kbd>, or <kbd>Ctrl</kbd> + <kbd>C</kbd>.

The Python runtime attempts to release held mouse buttons during shutdown. The standalone C++ prototype has its own pause/emergency controls; their global-shortcut integration is platform-dependent and they do not currently protect the active Python controller.

## Explore the project

- [Documentation index](docs/00_INDEX.md) — start here
- [Project overview](docs/01_PROJECT_OVERVIEW.md)
- [System architecture](docs/02_SYSTEM_ARCHITECTURE.md)
- [Gesture engine](docs/03_GESTURE_ENGINE.md)
- [Multimodal interaction plan](docs/11_MULTIMODAL_INTERACTION_PLAN.md)
- [Cross-platform architecture](docs/12_CROSS_PLATFORM_ARCHITECTURE.md) — Windows, macOS and Linux target

---

<p align="center">
  <strong>GLIDE</strong><br/>
  <sub>Natural interaction, built one reliable gesture at a time.</sub>
</p>

<p align="center">
  <sub>Animated text: <a href="https://github.com/DenverCoder1/readme-typing-svg">readme-typing-svg</a> · Badges: <a href="https://shields.io/">Shields.io</a></sub>
</p>
