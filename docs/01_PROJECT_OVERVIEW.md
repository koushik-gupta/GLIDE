# 01 — Project Overview
## GestureFlow: Vision-Based Spatial Interaction System

> **Document class: design baseline.** This file states the intended product and may describe later phases. For audited implementation state, use [GESTUREFLOW_FULL_AUDIT_REPORT.md](./GESTUREFLOW_FULL_AUDIT_REPORT.md). Phase 0 documentation review was closed on 2026-10-28 in [PHASE_0_BASELINE_REVIEW.md](./PHASE_0_BASELINE_REVIEW.md).

**Status:** 🔧 IN PROGRESS  
**Last updated:** 2026-10-30  
**Audience:** Everyone — developers, designers, researchers, stakeholders  
**Related docs:** [02_SYSTEM_ARCHITECTURE](./02_SYSTEM_ARCHITECTURE.md) · [09_ROADMAP_AND_PHASES](./09_ROADMAP_AND_PHASES.md)

---

## 1. The One-Line Description

GestureFlow is a local-first, hand-gesture-first desktop interaction system: hands provide primary control, gaze smoothly positions the pointer, and voice confirms explicit actions at the current target. It also plans nearby-device file transfer — without specialised hardware or cloud processing.

---

## 2. Product Vision

### 2.1 What We Are Building

A **local-first, privacy-preserving, hand-gesture-first multimodal interaction platform** for Windows that:

1. Uses deliberate hand gestures as the primary control method for relative cursor movement, clutching, direct click/drag and scrolling.
2. Uses calibrated gaze only for smooth pointer tracking and target positioning when hand control is not engaged. Gaze never clicks or triggers actions.
3. Uses explicit voice commands as an important action layer: the user can gaze at or point to a control and say "click" / "click it" to perform one validated action at the current target.
4. Preserves the planned grab-carry-release workflow for transferring files to nearby devices.
5. Processes camera and speech inputs locally. Speech recognition is intended to be offline; no raw audio is retained or uploaded.
6. Targets a single installer that non-technical Windows users can run.

### 2.2 The Core Interaction Model

```
INACTIVE (system idle)
      ↓  PEACE_SIGN held 1 second
ACTIVE
      ↓  POINT gesture
TRACKING → cursor follows hand delta (clutch model)
      ↓  PINCH
CLICKING → left click / drag
      ↓  TWO_FINGER_SCROLL
SCROLLING → velocity-sensitive scroll
      ↓  FIST
CLUTCH RELEASED → cursor freezes, hand repositions freely
      ↓  PEACE_SIGN held 2 seconds
INACTIVE
```

> **The clutch model is fundamental.** Absolute mapping (camera frame → screen position) is explicitly rejected. See [GESTURE_ENGINE.md §5](./03_GESTURE_ENGINE.md) for why.

### 2.3 What GestureFlow Is NOT

| Claim | Reality |
|---|---|
| "The best mouse replacement for all-day work" | ❌ Research confirms gesture control fatigues users faster than a mouse for sustained tasks |
| "Works in any lighting on any camera" | ❌ Unvalidated — requires controlled minimum conditions |
| "Zero latency" | ❌ MediaPipe inference adds 20–50ms; target is <80ms end-to-end |
| "Production-ready today" | ❌ Current completion ~6–8%; see Section 5 |

### 2.4 What Actually Differentiates GestureFlow

This project is NOT differentiating by having more gestures, using MediaPipe (everyone does), or doing cursor control (dozens of repos already do this). It IS differentiating through:

- **Cross-device grab-carry-release** — file transfer via spatial gesture (first formally evaluated, security-hardened, packaged implementation)
- **Production engineering rigour** — safety engine, calibration, reliability, packaging
- **Formal research** — usability studies, ML vs. rules experiment, fatigue study

---

## 3. Goals and Non-Goals

### Goals (Priority Ordered)

| Priority | Goal |
|---|---|
| G1 | Reliable, comfortable **hand-gesture-first** cursor control on Windows with a standard webcam |
| G2 | A small, precise gesture vocabulary with reliable clutch, click/drag and scroll behaviour |
| G3 | Calibrated, smooth **gaze-only pointer tracking** that complements hand control and never auto-clicks |
| G4 | Safe local **voice commands** at a stable gaze- or hand-positioned target, initially "click" / "click it" |
| G5 | Local-first privacy for camera, gaze and speech processing |
| G6 | A single installable Windows application for non-technical users |
| G7 | Formal usability evaluation of hand, gaze and multimodal interaction |
| G8 (Research) | Cross-device file transfer via grab-carry-release gesture |
| G9 (Research) | Formal ML experiment comparing rule-based vs. trained hand-gesture classifier |

### Non-Goals

| Code | Non-Goal | Reason |
|---|---|---|
| NG1 | Replace the conventional mouse for all desktop tasks | Research does not support this claim |
| NG2 | macOS or Linux support | Win32 is too tightly coupled in V1 |
| NG3 | Cross-network (internet) file transfer | Local LAN only — complexity and security scope |
| NG4 | Real-time camera video stream to the UI | Hard privacy boundary |
| NG5 | Free-form conversational assistant, dictation, speaker identification or arbitrary voice-triggered code execution | Outside scope; narrow local allow-listed voice commands are in scope |
| NG6 | Air keyboard as primary input | Accessibility edge case only |
| NG7 | Physical monocular phone targeting in V1 | Not reliable without depth sensor — Research only |

---

## 4. User Personas

### Persona A — Accessibility User (Primary)
Has difficulty using a conventional mouse (tremor, limited mobility, temporary injury). Needs a camera-only alternative. **Core need:** Reliable cursor control and clicking with minimal fatigue.

### Persona B — Presenter / Demo User
Controls slides or content while standing away from the keyboard. Short bursts (10–30 minutes). **Core need:** Swipe to navigate, scroll, click — and a reliable way to pause when not presenting.

### Persona C — Developer / Researcher
Evaluates gesture control as a research platform. Will run formal experiments and contribute to the ML pipeline. **Core need:** Calibration tools, metrics, dataset collection, reproducible experiments.

### Persona D — Curious Power User
Motivated by novelty. Abandons the system quickly if false activations are frequent or the learning curve is too steep. **Core need:** Clear onboarding, low false-activation rate, minimal setup.

---

## 5. Honest Current State

> This section must be kept brutally accurate. Do not soften it.

### 5.1 What Actually Works

| Component | What works | What doesn't |
|---|---|---|
| Python AI (`ai/src/`) | Camera opens, MediaPipe runs, landmarks extracted, JSON sent to C++ | No temporal context → gesture flickers every frame; no confidence filtering; absolute thresholds don't adapt to hand size; left-hand thumb detection wrong |
| C++ Engine (`core/src/`) | Winsock IPC server receives events; Win32 SendInput moves mouse; 1€ filter smooths cursor | Absolute cursor mapping (broken UX); m_last_y uninitialized on first scroll; single-monitor only |
| Rust Daemon (`daemon/src/`) | Config API on port 8787; system tray stub; serves static files | Tray `_config` parameter unused (warning) |
| Next.js UI (`ui/`) | Pages exist: `/`, `/gestures`, `/playground`, `/system` | **BROKEN — cannot build** due to CSS @import inside a block (PostCSS error); no live data; gesture canvas is static demonstration |

### 5.2 Known Bugs (Must Track)

| ID | File | Description | Severity |
|---|---|---|---|
| BUG-001 | `InputRouter.cpp` | `m_last_y` uninitialized on first scroll | Medium |
| BUG-002 | `MouseController.cpp` | Uses `SM_CXSCREEN` not `SM_CXVIRTUALSCREEN` — single monitor only | Medium |
| BUG-003 | `main.cpp` | Port 7878 hardcoded, ignores config file | Low |
| BUG-004 | `ui/app/globals.css` | `@import url(...)` inside a CSS block — PostCSS fails | **CRITICAL** |
| BUG-005 | `classifier.py` | `is_thumb_extended()` assumes right hand — wrong for left | Medium |
| BUG-006 | `classifier.py` | No temporal context — gesture classification flickers every frame | **CRITICAL** |
| BUG-007 | `IpcServer.cpp` | Hand-rolled JSON parser fails on escaped characters | Medium |
| BUG-008 | `tracker.py` | `max_num_hands=1` hardcoded, blocks future dual-hand work | Low (design debt) |

### 5.3 What Is Completely Missing

The following were missing, incomplete or unverified in the 2026-10-28 audit. This is an as-built gap list, not a claim that no experimental code exists:

- Relative cursor movement / clutch model
- Temporal gesture classification (state machine with history)
- Confidence thresholding + hysteresis
- Multi-hand tracking
- Persisted, validated gaze calibration and reliable gaze pointer-source arbitration
- Local voice recognition, deterministic command parsing and safe target-aware action dispatch
- Safety engine (dwell, cooldown, confidence guard)
- Cross-device discovery and transfer
- Mobile companion
- ML classifier + dataset
- Dataset collection tool
- Performance benchmark harness
- Any automated tests that run
- Installer / packaging
- CI/CD
- Crash reporting / observability
- Accessibility features
- Onboarding / gesture teaching

### 5.4 Completion Estimate

> **~6–8% of a production-ready product.**

The remaining 92–94% is documented phase-by-phase in [ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md).

---

## 6. Research Context

GestureFlow is not being built in a vacuum. 43 GitHub repositories were researched across 8 categories (air mouse, gesture engine, object manipulation, file transfer, cross-device, presentation/media, zoom/rotate, ML classification). Key findings:

- The **clutch model** is universally used in mature gesture mouse implementations — absolute mapping is a prototype shortcut.
- The **1€ Filter** (Casiez et al., CHI 2012) is the gold standard for pointer smoothing in HCI research.
- **Gorilla arm fatigue** is a real, documented problem — gesture control is best positioned for specific contexts (accessibility, hygiene, demos), not all-day use.
- **Cross-device grab-carry-release** has been prototyped but never formally evaluated or security-hardened.
- **MediaPipe Hands** is the correct foundation — replacing it with a custom model would take months to match its quality.

Full research findings are in [RESEARCH_AND_UX.md](./07_RESEARCH_AND_UX.md).

---

## 7. Configuration Reference

The system reads from `gestureflow.json` (user config) and `gestureflow.default.json` (fallback).

```json
{
  "version": "0.1.0",
  "camera_index": 0,
  "daemon_port": 8787,
  "engine_port": 7878,
  "gesture": {
    "sensitivity": 1.0,
    "wake_gesture": "PEACE_SIGN",
    "enable_scroll": true,
    "enable_media_keys": true,
    "dead_zone": 0.005
  },
  "smoother": {
    "min_cutoff": 1.0,
    "beta": 0.007
  },
  "autostart": false,
  "show_debug": false
}
```

Config is persisted to `%LOCALAPPDATA%/GestureFlow/gestureflow.json` by the Rust daemon.

---

## 8. Getting Started (Development)

```powershell
# 1. Clone and enter the project
cd "d:\Final Year Project\GestureFlow"

# 2. Set up Python environment
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r ai/requirements.txt

# 3. Build C++ engine
cmake -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --config Release

# 4. Build Rust daemon
cargo build --manifest-path daemon/Cargo.toml

# 5. Build Next.js UI (after fixing BUG-004 first)
cd ui && npm install && npm run build

# 6. Run all components
.\scripts\run_dev.ps1
```

> **Note:** The UI currently cannot build until BUG-004 is fixed. Fix `ui/app/globals.css` first — move all `@import url(...)` statements to the very top of the file, before any Tailwind directives.

---

*Document 01 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*

---

## Plan amendment — Hand-first multimodal direction (2026-10-30)

This amendment supersedes older wording that treated voice as a non-goal or described GestureFlow as hand-only. Preserve the original sections as the historical vision baseline, but use this updated product contract for new work:

- **Hand gestures remain the primary interaction.** POINT/clutch movement, PINCH click/drag, FIST clutch release and two-finger scrolling remain the central user experience.
- **Gaze is retained only as smooth pointer tracking and target positioning.** It may own the pointer when deliberate hand control is not engaged. It does not perform clicks or any other action.
- **Voice becomes an important, explicit action layer.** The initial target flow is: gaze at or point to a button, say “click” / “click it”, validate the target and execute one click.
- No wink, blink, squint, eyelid, gaze-dwell or automatic gaze-click feature is in the current scope. Existing eye-gesture experiments are historical/reference material only.
- Physical mouse input overrides automated pointer movement. Voice never moves the pointer; it acts only at a fresh, stable target belonging to the active hand/gaze pointer source.
- Speech recognition is intended to be local/offline. Start with push-to-talk or an explicitly enabled listening session, visible listening state, no raw-audio retention, no transcript logging by default, and a deterministic allow-list rather than open-ended voice execution.

The audited implementation snapshot is not changed by this plan amendment. Gaze calibration, gaze source arbitration, local speech recognition, safe command dispatch and their UI are **planned work**, not claims about existing implementation. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) for full acceptance gates and failure semantics.
