# GestureFlow 🖐️

> A high-performance, hands-free OS control system using real-time hand gesture recognition.

---

## Architecture Overview

> **Current-state note (reviewed 2026-10-28):** This diagram is the target Python-to-C++ IPC architecture. The active prototype instead launches `ai/src/main_hybrid.py`, which currently injects input directly through Python. See [the evidence-based audit](docs/GESTUREFLOW_FULL_AUDIT_REPORT.md) and [Phase 0 closure](docs/PHASE_0_BASELINE_REVIEW.md) before treating this diagram as as-built.

```
┌────────────────────────────────────────────────────────────┐
│                        GestureFlow                         │
│                                                            │
│  ┌──────────┐    IPC     ┌──────────┐    Win32   ┌──────┐ │
│  │ Python   │ ─────────► │  C++     │ ─────────► │  OS  │ │
│  │ AI Layer │  (Socket)  │  Engine  │   APIs     │      │ │
│  │(MediaPipe│            │ (Input   │            │Mouse │ │
│  │ Tracker) │            │  Router) │            │Keybd │ │
│  └──────────┘            └──────────┘            └──────┘ │
│        │                      │                           │
│        │                 ┌──────────┐                     │
│        └────────────────►│   Rust   │                     │
│                          │  Daemon  │◄──── Settings UI    │
│                          │ (Tray +  │      (Web/HTML)     │
│                          │   IPC)   │                     │
│                          └──────────┘                     │
└────────────────────────────────────────────────────────────┘
```

## Tech Stack

| Layer              | Technology         | Purpose                                  |
|--------------------|--------------------|------------------------------------------|
| AI / Vision        | Python + MediaPipe | Hand tracking, gesture classification    |
| Core Engine        | C++ (MSVC)         | Input routing, OS integration, filtering |
| System Daemon      | Rust               | IPC server, system tray, config          |
| Settings UI        | React + Vite       | User-facing settings panel, served by daemon |
| Build System       | CMake + Cargo      | C++ and Rust builds respectively         |
| IPC Protocol       | Unix-style Sockets | Fast local communication between layers  |

## Directory Structure

```
GestureFlow/
├── core/               ← C++ Engine (performance-critical OS integration)
│   ├── include/        ← Public header files (.hpp)
│   └── src/            ← Source files (.cpp)
├── ai/                 ← Python AI layer (MediaPipe, ONNX inference)
│   ├── models/         ← Pre-trained model files
│   ├── src/            ← Python tracking + gesture detection code
│   └── training/       ← Training scripts and datasets
├── daemon/             ← Rust daemon (system tray, IPC, config server)
│   └── src/
├── ui/                 ← Web-based settings panel (HTML/CSS/JS)
│   └── src/
├── assets/             ← Icons, sounds, model binaries
├── docs/               ← Architecture diagrams, API docs, reports
├── scripts/            ← Build, setup, and install helper scripts
├── third_party/        ← External dependencies (MediaPipe, OpenCV, ONNX)
├── build/              ← Compiled output (gitignored)
├── CMakeLists.txt      ← Root CMake build config
└── .venv/              ← Python virtual environment (gitignored)
```

## Quick Start (After Setup)

```bash
# 1. Activate Python environment
.venv\Scripts\activate

# 2. Build C++ core
cmake -B build -S . -G "Visual Studio 17 2022"
cmake --build build --config Release

# 3. Build Rust daemon
cd daemon && cargo build --release

# 4. Run the system
python ai/src/main_hybrid.py --show  # Current prototype AI runtime
./build/release/gestureflow_core.exe  # Start C++ engine
./daemon/target/release/gestureflow_daemon.exe  # Start Rust daemon
```

## Team Roles

| Member   | Domain               | Primary Tech          |
|----------|----------------------|-----------------------|
| Member 1 | Vision & AI Engineer | Python, MediaPipe     |
| Member 2 | Core Engine Dev      | C++, Win32 API        |
| Member 3 | UI & Systems Dev     | Rust, HTML/CSS/JS     |

---
*Final Year Project — Gesture-Based OS Control System*
