# 09 — Roadmap and Phases
## 31-Phase Roadmap, Dependency Graph, MVP/V1/V2 Boundaries, Phase Table

**Status:** 📋 PLANNING  
**Last updated:** 2026-11-03  
**Audience:** Everyone  
**Related docs:** [01_PROJECT_OVERVIEW](./01_PROJECT_OVERVIEW.md) · [10_RISK_AND_DECISIONS](./10_RISK_AND_DECISIONS.md)

---

## 1. Boundaries: MVP / V1 / V2 / Research

> **Roadmap status note (2026-10-28):** Phase 0 is **100% complete** because its documentation-library review exit gate is closed; closure evidence is in [PHASE_0_BASELINE_REVIEW.md](./PHASE_0_BASELINE_REVIEW.md). Later phase checkmarks are historical claims and must be read against the evidence-based [audit report](./GESTUREFLOW_FULL_AUDIT_REPORT.md); they are not re-certified by this Phase-0 closure.

| Milestone | Phases | What it includes |
|---|---|---|
| **Hand-control MVP (foundation)** | 0–6 | Working hand-gesture cursor control. Safety engine. Calibration. No packaging, transfer or ML. |
| **Multimodal interaction MVP** | 0–7A | Hand gestures remain primary; gaze provides smooth pointer tracking only; local voice confirms an explicit action such as “click” at a stable hand/gaze target. No blink/wink actions. |
| **V1** | 0–25 (including 7A) | Packaged .msi installer. Multimodal interaction. Cross-device file transfer. Mobile PWA. Security hardened. Formally evaluated. |
| **V2** | Future | C++ monolith (no Python). ML hand-gesture classifier. Physical phone targeting (if validated). |
| **Research** | Concurrent | Hand-gesture ML experiments, gaze/voice interaction validation, transfer experiments and usability studies. |
| **Future / Don't build** | — | Free-form voice assistant, dictation, speaker recognition, arbitrary voice-triggered code execution, virtual keyboard, air drawing, macOS, cloud, AR overlay |

---

## 2. Critical Path to Hand-Control MVP (Phases 0–6)

```
Phase 0 (Architecture)
  ↓
Phase 1 (Stabilise — fix 8 known bugs, setup script)
  ↓
Phase 2 (Camera Reliability — brightness check, reconnect, FPS baseline)
  ↓
Phase 3 (Normalisation — wrist-origin, palm-scale, temporal buffer)
  ↓
Phase 4 (Gesture Engine — fix classifier, 90% accuracy target)
  ↓
Phase 5 (Air Mouse MVP — CLUTCH MODEL, relative cursor, drag, scroll)
  ↓
Phase 6 (Safety + Calibration — safety engine, wizard, user study)
  ↓
MVP ✓
```

The clutch model (Phase 5) is the most critical single implementation item. Everything else is secondary.

**Next product milestone:** after the hand-control foundation is stable, Phase 7 formalises interaction state and Phase 7A adds the gaze pointer + voice command path. Completion of Phase 7A is the exit gate for the **Multimodal Interaction MVP**; do not describe Phase 0–6 alone as the complete multimodal product. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) for command, privacy and safety details.


---

## 3. Full Dependency Graph

```
P0 → P1 → P2 → P3 → P4 → P5 → P6    ← hand-control foundation
                               ↓
                         P7 (State Machine)
                               ↓
                         P7A (Gaze + Voice multimodal track)
                         ↓
              ┌──────────┴──────────┐
              ↓                     ↓
         P8 (Two-Hand)         P15 (Device Discovery)
              ↓                     ↓
         P9 (Onboarding)       P16 (Pairing)
              ↓                     ↓
         P10 (Dataset)         P17 (File Transfer)
              ↓                     ↓
         P11 (ML Classifier)   P18 (Mobile PWA)
              ↓                     ↓
         P12 (ML Eval)         P19 (Spatial Targeting — Research)
              ↓                     ↓
         P13 (Intent Engine)   P20 (Security Hardening)
              ↓
         P14 (Object Manip.)

         P6 → P22 (UX Studies) → P23 (Accessibility)
         P12 → P21 (Performance)
         P23 + P21 + P20 → P24 (Production Frontend)
         P24 → P25 (Packaging)
         P25 → P26 (CI/CD) → P27 (Observability)
         P26 + P27 + P20 → P28 (Release Candidate)
         P28 → P29 (Beta) → P30 (Public Release) → P31 (Post-Release)
```

---

## 4. Phase Descriptions

### PHASE 0 — Architecture + Research Baseline ✅ COMPLETE
**Objective:** Understand the problem space. Research 43 reference repositories. Produce this documentation library.  
**Exit gate:** Documentation library reviewed by the team.  
**Completion:** **100%** — reviewed and closed on 2026-10-28; see [PHASE_0_BASELINE_REVIEW.md](./PHASE_0_BASELINE_REVIEW.md).

---

### PHASE 1 — Dependency and Environment Stabilisation ✅ COMPLETE
**Objective:** All three layers (Python, C++, Rust) build and run without manual intervention on a fresh clone.

**Tasks:**
- [x] Fix BUG-004: `@import url(...)` — resolved by Tailwind v4 upgrade (no longer needed)
- [x] Verify UI builds: `cd ui && npm run build` — passes cleanly
- [x] Fix BUG-001: Initialise `m_last_y = -1.0f` sentinel in `InputRouter.cpp`
- [x] Fix BUG-002: Replace `SM_CXSCREEN` with `SM_CXVIRTUALSCREEN` in `MouseController.cpp`
- [x] Fix BUG-005: Handedness-aware `is_thumb_extended()` in `classifier.py`
- [x] Fix BUG-006: `TemporalClassifier` (5-frame majority vote) in `classifier.py`
- [x] Fix BUG-007: Replace deprecated `inet_addr` with `InetPton()` in `IpcServer.cpp`

**Exit gate:** ✅ C++ core builds with zero warnings. Python tests pass 34/34.

---

### PHASE 2 — Camera and Hand Tracking Reliability ✅ COMPLETE
**Objective:** The hand tracker reliably detects hands under household conditions.

**Tasks:**
- [x] Add camera brightness estimation at startup (warn if frame mean < 50) — `tracker.py`
- [x] Add graceful camera reconnect on prolonged failure (exponential back-off 0.5s→30s) — `tracker.py`
- [x] Expose `camera_index` in `gestureflow.json` config — `config.py` + `main.py`
- [x] Log actual FPS every 5 seconds in `main.py`
- [x] Set `CAP_PROP_BUFFERSIZE=1` to prevent frame-lag accumulation

**Exit gate:** ✅ Tracker reconnects on camera failure; brightness warning fires in dark frames.

---

### PHASE 3 — Landmark Normalisation and Feature Engine ✅ COMPLETE
**Objective:** Produce stable, normalised landmark features invariant to hand position and camera distance.

**Tasks:**
- [x] Implement `normalize_landmarks()`: wrist-origin + palm-size scale — `tracker.py`
- [x] `FrameResult.norm_landmarks` field carries normalized 21-pt landmarks
- [x] `TemporalClassifier` with N=5 frame buffer, 4/5 majority vote — `classifier.py`
- [x] MediaPipe detection confidence propagated end-to-end to C++ engine
- [x] Unit tests for all normalisation functions — `ai/tests/test_classifier.py` (5 tests)

**Exit gate:** ✅ 34/34 unit tests pass including scale-invariance and wrist-origin tests.

---

### PHASE 4 — Improved Rule-Based Gesture Engine ✅ COMPLETE
**Objective:** Reliable classification of the full gesture vocabulary.

**Tasks:**
- [x] BUG-005: Handedness-aware `is_thumb_extended()` — right vs left hand direction
- [x] `TemporalClassifier` integrated in `main.py` — no more per-frame flicker
- [x] Palm-size-normalised pinch distance threshold (`PINCH_RATIO = 0.35`)
- [x] `OPEN_PALM` gesture added — all 4 fingers extended (needed for drag release)
- [x] `PEACE_SIGN` improved — requires thumb NOT extended (avoid false positives)
- [x] `THUMBS_UP/DOWN` improved — uses wrist-relative thumb tip Y position
- [x] `INDEX_MCP` anchor for non-precision gestures; `INDEX_TIP` for POINT/PINCH
- [x] Parametric unit tests for every gesture class — 34 passing tests

**Exit gate:** ✅ All 9 gesture classes have passing unit tests. BUG-005 confirmed fixed.

---

### PHASE 5 — Air Mouse MVP (Clutch Model) ✅ COMPLETE
**Objective:** Relative clutch-model cursor control. Eliminating absolute cursor mapping.

**Tasks:**
- [x] `FIST` → `CLUTCH_RELEASED`: freeze cursor, reset tracking baseline — `InputRouter.cpp`
- [x] `POINT` → `CLUTCH_ENGAGED`: set new baseline at current hand + cursor, begin delta tracking
- [x] Delta cursor: `target = baseline_cursor + (current_lm - baseline_lm) × screen × sensitivity × 2`
- [x] 1€ filter applied to raw hand position before delta computation — `SmoothingFilter`
- [x] Drag state machine: `PINCH` → `mouse_down(LEFT)`, `OPEN_PALM` → `mouse_up(LEFT)`
- [x] Scroll: delta-Y of `TWO_FINGER_SWIPE` → `SendInput(MOUSEEVENTF_WHEEL)` with velocity scaling
- [x] Scroll dead zone: `|dy| > 0.005` threshold before scroll fires
- [x] `CLUTCH_RELEASED` state: POINT/PINCH re-engages with new baseline (no cursor jump)

**Exit gate:** ✅ Clutch model fully implemented. FIST freezes cursor. POINT re-engages cleanly.

---

### PHASE 6 — Safety Engine, Filtering, and Calibration ✅ COMPLETE
**Objective:** Safety engine eliminates false activations. Formal state machine replaces implicit flags.

**Tasks:**
- [x] Layer 1 — Confidence guard (threshold 0.70) in `InputRouter::apply_confidence_guard()`
- [x] Layer 2 — Dwell counter (≥3 consecutive frames) in `InputRouter::apply_dwell()`
- [x] Layer 3 — Hysteresis (A→NONE→B required) in `InputRouter::apply_hysteresis()`
- [x] Layer 4 — Click cooldown (400ms) in `InputRouter::can_click_now()`
- [x] Formal 6-state machine: `INACTIVE/ACTIVE/TRACKING/CLICKING/SCROLLING/CLUTCH_RELEASED`
- [x] `PEACE_SIGN` hold timer: 1s → ACTIVE, 2s → INACTIVE (in `handle_peace_sign()`)
- [x] Session timer: log warning after 10 minutes of active use
- [x] All state transitions log to stdout for observability
- [x] `set_enabled(false)` safely releases held buttons before disabling

**Exit gate:** ✅ All safety layers implemented and building. Zero-warning C++ build confirmed.

---

### PHASE 7 — Interaction State Machine (C++ Formalisation)
**Objective:** Replace the implicit state in `InputRouter.cpp` with a formally designed and tested state machine.

**Tasks:**
- [ ] Design `InteractionStateMachine` class in C++ with all states and transitions from `GESTURE_ENGINE.md §7`
- [ ] Log every state transition to the observability layer
- [ ] Write unit tests for all valid state transitions
- [ ] Write unit tests verifying invalid transitions are rejected
- [ ] Handle multi-hand input routing (if two hands are present, use dominant hand for cursor, both for gestures)

**Exit gate:** State machine passes all unit tests. No unexpected state transitions observed in a 5-minute test session.

---

### PHASE 7A — Gaze Pointer and Voice Command Integration (New Product Track)
**Objective:** Add gaze-only smooth pointer tracking and safe voice-confirmed actions without displacing hand gestures as the primary input method. This is a new sub-phase; the existing Phase 0–31 numbering is preserved.

**Prerequisites:** The active hand-control runtime and its safety guarantees must be stable enough to serve as the primary interaction path. Resolve the runtime split and ensure physical-mouse override / held-button release work before adding another pointer source.

**Tasks:**
- [ ] Define a single pointer arbiter: physical mouse override → active hand control → gaze tracking. Verify that only one source injects cursor movement at a time.
- [ ] Complete gaze calibration persistence, confidence/quality checks, monitor/DPI mapping, head-movement validation and gaze-specific smoothing. Gaze may move the pointer only; it never clicks.
- [ ] Disable/remove wink, blink, squint, eyelid and gaze-dwell action triggers from the active product path. Natural blinking must remain harmless.
- [ ] Evaluate local/offline speech-recognition engines behind a replaceable adapter; compare recognition accuracy, false activations, command latency, CPU/RAM, Windows packaging and language/accent behaviour before selecting one.
- [ ] Implement an explicit listening state (push-to-talk or deliberate listening session), visible microphone indicator and stop control; microphone unavailable must not disable hand or gaze.
- [ ] Implement a deterministic command allow-list with the initial “click” / “click it” intent. Do not use free-form LLM-to-action execution.
- [ ] Require command confidence, freshness, one-shot deduplication, active pointer-source ownership and stable target checks before sending one click to the shared action dispatcher.
- [ ] Cancel pending voice actions on pointer-source changes, physical mouse override, emergency stop, target loss or app shutdown.
- [ ] Add UI surfaces for Gaze and Voice status/settings/help; show actual source ownership and never fabricate telemetry.
- [ ] Test hand-only, gaze-only tracking, gaze+voice click, hand+voice click, physical-mouse override, background speech, ordinary conversation, duplicate commands and microphone failure.
- [ ] Document privacy behaviour: local speech processing, no raw-audio persistence/upload, no voiceprints and no transcript logging by default.

**Exit gate:** Hand gestures still work as the primary control with no regressions; gaze tracking meets a measured accuracy/jitter/recovery target; “click” produces exactly one correct action at a fresh gaze- or hand-positioned target; negative speech/target tests produce zero actions; no blink/wink triggers; all voice processing remains local; the UI accurately reports listening and pointer ownership. Numeric thresholds must be set from pilot measurements rather than guessed.

### PHASE 8 — Advanced Interaction (Two-Hand, Context)
**Objective:** Enable two-hand gesture prototypes and add application context awareness.

**Tasks:**
- [ ] Enable `max_num_hands=2` in tracker (already supported by BUG-008 fix)
- [ ] Extend IPC protocol to send both hand events per frame
- [ ] Implement two-hand pinch distance → zoom prototype
- [ ] Read active application name via Win32 `GetForegroundWindow()` + `GetWindowText()`
- [ ] Add `app_context` field to `GestureEvent` payload

**Exit gate:** Zoom gesture works in Windows Photo Viewer. `app_context` field populated in events.

---

### PHASE 9 — Onboarding and Gesture Tutorial
**Objective:** Build the interactive onboarding flow that teaches new users the gesture vocabulary.

**Tasks:**
- [ ] Create `/onboarding` route in Next.js
- [ ] Implement animated gesture illustrations for all 8 gestures (Canvas 2D)
- [ ] Implement live detection feedback during practice (requires landmark WebSocket stream)
- [ ] Link onboarding to first-run detection (redirect if no config exists)
- [ ] Conduct Experiment C (vocabulary size vs. learning curve, see `RESEARCH_AND_UX.md §4.3`)

**Exit gate:** 8 of 10 first-time users complete onboarding successfully within 10 minutes.

---

### PHASE 10 — Dataset Collection
**Objective:** Collect a 10,000-sample labelled gesture dataset from 20 participants.

**Tasks:**
- [ ] Build `tools/dataset_collector.py` (gesture prompt → countdown → record 50 frames)
- [ ] Recruit 20 participants with varied skin tones, handedness, lighting, distances
- [ ] Export normalised CSV with all metadata columns (see `ML_AND_DATASET.md §6.3`)
- [ ] Verify no participant data leaks across train/val/test split
- [ ] Create dataset version `gestures_ds_v0.1` with SHA-256 checksums

**Exit gate:** 10,000+ samples collected, verified, split correctly by participant_id.

---

### PHASE 11 — ML Gesture Classifier
**Objective:** Train and evaluate ML classifiers using the Phase 10 dataset.

**Tasks:**
- [ ] Implement normalisation and augmentation pipeline (`ai/training/preprocess.py`)
- [ ] Train SVM baseline (`ai/training/train_svm.py`)
- [ ] Train MLP classifier (`ai/training/train_mlp.py`)
- [ ] Train LSTM for dynamic gestures (`ai/training/train_lstm.py`)
- [ ] Export best model to ONNX (`ai/training/export_onnx.py`)
- [ ] Integrate `MLClassifier` (ONNX Runtime) into Python AI layer
- [ ] Run Experiment A A/B comparison (see Phase 12)

**Exit gate:** At least one ML model trained, evaluated on test set, and exported to ONNX.

---

### PHASE 12 — ML Evaluation Decision
**Objective:** Formal go/no-go decision on replacing rule-based with ML.

**Tasks:**
- [ ] Run Experiment A (McNemar's test on test set — see `RESEARCH_AND_UX.md §4.1`)
- [ ] Write evaluation report: methodology, confusion matrix, per-class metrics, statistical significance
- [ ] Document decision: `rules_v1.0` retained OR `mlp_v1.0` promoted to production
- [ ] Update `ai/models/registry.json` with production model designation

**Exit gate:** Evaluation report complete. Decision documented in `registry.json` and `TECHNICAL_DEBT.md`.

---

### PHASE 13 — Intent Engine (Research)
**Objective:** Prototype context-aware gesture interpretation using application focus.

**Tasks:**
- [ ] Implement Win32 UI Automation element detection under cursor
- [ ] Add element type to intent resolution logic
- [ ] Prototype: PINCH over a button → CLICK; PINCH over a file → GRAB FILE
- [ ] Document findings: which element types work reliably, which don't

**Exit gate:** Research findings report. No production commitment without validation.

---

### PHASE 14 — Object Manipulation (Research)
**Objective:** Prototype OS-level window and file manipulation via gesture.

**Tasks:**
- [ ] Implement window drag via FIST + motion on titlebar
- [ ] Implement file drag-and-drop in Windows Explorer
- [ ] Document limitations: application-specific manipulation is not feasible through OS APIs

**Exit gate:** Window drag and file drag work in Windows Explorer. Limitations clearly documented.

---

### PHASE 15 — Cross-Device Network (Peer Discovery)
**Objective:** Local network peer discovery proof-of-concept.

**Tasks:**
- [ ] Implement mDNS advertisement in Python using `zeroconf` library
- [ ] Implement device list scanning
- [ ] Display discovered devices in the `/system` UI page
- [ ] Add manual IP entry fallback for enterprise firewalls

**Exit gate:** Two machines on the same Wi-Fi network discover each other within 5 seconds.

---

### PHASE 16 — Device Identity and Pairing
**Objective:** Secure, persistent device identity and PIN-based pairing.

**Tasks:**
- [ ] Generate persistent UUID on first run (stored in `%LOCALAPPDATA%/GestureFlow/device_id.txt`)
- [ ] Implement 6-digit PIN pairing flow (UI on sender + receiver)
- [ ] Implement ECDH (X25519) key exchange for session key derivation
- [ ] Store trusted devices in `%LOCALAPPDATA%/GestureFlow/trusted_devices.json`
- [ ] Test: MitM simulation with wrong PIN → expect rejection

**Exit gate:** Two devices pair via PIN. MitM test fails as expected.

---

### PHASE 17 — File Transfer
**Objective:** Secure, integrity-verified file transfer between paired devices.

**Tasks:**
- [ ] Implement TLS 1.3 file receiver server in Rust daemon (self-signed cert, TOFU)
- [ ] Implement SHA-256 integrity check on received file
- [ ] Implement MIME type filtering (block executables — see `CROSS_DEVICE_TRANSFER.md §7.4`)
- [ ] Implement quarantine directory for received files
- [ ] Implement progress reporting (bytes_sent / total_bytes)
- [ ] Implement cancellation (both sides) and retry on failure
- [ ] Implement file size limit (configurable, default 500MB)

**Exit gate:** 500MB file transfers successfully. SHA-256 verified. Executable MIME types are blocked.

---

### PHASE 18 — Mobile Companion (PWA)
**Objective:** A Progressive Web App that receives files from the desktop.

**Tasks:**
- [ ] Rust daemon serves PWA over HTTPS on port 9878
- [ ] Implement PWA pages: `/receive`, `/receive/incoming`, `/receive/progress`, `/receive/complete`
- [ ] Service worker caches PWA shell for offline display
- [ ] Test on Android Chrome and iOS Safari

**Exit gate:** File transfers successfully to an Android phone and an iPhone via the PWA.

---

### PHASE 19 — Spatial Targeting Research (ArUco)
**Objective:** Evaluate whether ArUco-marker-based phone targeting is feasible.

**Tasks:**
- [ ] Phone displays ArUco marker on screen
- [ ] Laptop camera detects marker via OpenCV `detectMarkers()`
- [ ] Compute phone position via `solvePnP()`
- [ ] FIST aimed at phone position → initiate transfer to that device
- [ ] Measure position error at 0.5m, 1m, 1.5m

**Decision criterion:** If median error <10cm at 1m → invest in V2 spatial targeting. Otherwise → retain explicit device list.

---

### PHASE 20 — Security Hardening
**Objective:** Audit and harden all security boundaries before any public release.

**Tasks:**
- [ ] Penetration test: unauthorised mDNS peer spoofing
- [ ] Penetration test: malicious file with path traversal in filename
- [ ] Penetration test: file with dangerous MIME type disguised as PDF
- [ ] Penetration test: MitM with wrong PIN
- [ ] Penetration test: oversized file (>500MB)
- [ ] Add CSRF protection for settings API (port 8787)
- [ ] Implement rate limiting on transfer API (3 requests / 60s per peer)
- [ ] Run pip-audit, cargo audit, npm audit on all dependencies
- [ ] Write and review threat model document

**Exit gate:** All penetration tests pass with expected rejection. All critical findings resolved.

---

### PHASE 21 — Performance Engineering
**Objective:** Measure all performance metrics and hit defined targets on minimum spec hardware.

**Tasks:**
- [ ] Build `tools/benchmark.py` (see `ENGINEERING_QUALITY.md §5.2`)
- [ ] Measure all 9 metrics from `ENGINEERING_QUALITY.md §5`
- [ ] Test on minimum spec hardware (Intel i5-8th gen, 8GB RAM, integrated GPU)
- [ ] If any target missed: investigate and optimise

**Exit gate:** All performance targets met on minimum spec hardware.

---

### PHASE 22 — UX and Usability Studies
**Objective:** Conduct formal user studies. Act on results.

**Tasks:**
- [ ] Study 1: Learning curve (10 participants) — see `RESEARCH_AND_UX.md §5.1`
- [ ] Study 3: Fatigue assessment (8 participants, 20 minutes) — see `RESEARCH_AND_UX.md §5.3`
- [ ] Experiment D: File transfer vs. manual methods — see `RESEARCH_AND_UX.md §4.4`
- [ ] Analyse all data, write report
- [ ] Iterate on design based on findings

**Exit gate:** Usability report complete. SUS score ≥70. Borg fatigue ≤4 at 20 minutes.

---

### PHASE 23 — Accessibility
**Objective:** Ensure the system is usable by people with limited mobility and meets WCAG 2.1 AA.

**Tasks:**
- [ ] Implement sensitivity multiplier (high sensitivity for reduced-arm-mobility users)
- [ ] Implement gesture remapping UI (assign custom hand shapes to actions)
- [ ] Test with users who have tremor (1€ filter validation)
- [ ] WCAG 2.1 AA audit of Next.js UI (colour contrast, keyboard nav, screen reader)
- [ ] Document left-handed configuration

**Exit gate:** WCAG 2.1 AA confirmed via audit tool. Reduced-mobility user can control cursor.

---

### PHASE 24 — Production Frontend
**Objective:** Complete and polish the Next.js UI for production quality.

**Tasks:**
- [ ] Fix all remaining UI bugs
- [ ] Implement `/onboarding` and `/calibration` routes (from Phases 9 and 6)
- [ ] Add live status WebSocket stream to `/system` page
- [ ] Complete gesture tutorial animations for all 8 gestures
- [ ] WCAG 2.1 AA audit

**Exit gate:** UI builds without errors. All pages functional. WCAG 2.1 AA confirmed.

---

### PHASE 25 — Packaging and Installer
**Objective:** A single `.msi` installer that non-technical users can run.

**Tasks:**
- [ ] PyInstaller bundle for Python AI layer
- [ ] WiX Toolset MSI configuration (see `ENGINEERING_QUALITY.md §8`)
- [ ] Test on clean Windows 10 VM
- [ ] Test on clean Windows 11 VM
- [ ] Non-technical user installs and runs within 5 minutes (observed test)

**Exit gate:** Observed non-technical user installs from `.msi` and uses gesture control within 5 minutes.

---

### PHASE 26 — CI/CD
**Objective:** All tests run automatically on every commit. No merge without CI passing.

**Tasks:**
- [ ] Configure GitHub Actions (see `ENGINEERING_QUALITY.md §7.1`)
- [ ] Python tests, C++ build+test, Rust tests, UI build, security audit in CI
- [ ] Branch protection: require all checks to pass before merge to `main`
- [ ] Artifact upload: built `.msi` on tagged releases

**Exit gate:** All CI checks pass on a fresh commit to `main`.

---

### PHASE 27 — Observability
**Objective:** Rotating logs and crash reports in all three layers.

**Tasks:**
- [ ] Python rotating log handler (see `ENGINEERING_QUALITY.md §6.2`)
- [ ] Python crash report writer (see `ENGINEERING_QUALITY.md §6.3`)
- [ ] Rust daemon logging (via `tracing` crate)
- [ ] C++ logging (via spdlog or custom lightweight logger)
- [ ] Startup self-check: camera found, ports available, processes running

**Exit gate:** A crash in any layer produces a readable crash report in `%LOCALAPPDATA%/GestureFlow/`.

---

### PHASE 28 — Release Candidate
**Objective:** All components integrated, tested, reviewed, and ready for limited beta.

**Tasks:**
- [ ] Run full test suite (all unit + integration tests)
- [ ] Run all performance benchmarks on minimum spec hardware
- [ ] Pass all security penetration tests
- [ ] Complete all items in `01_PROJECT_OVERVIEW.md §3` (or equivalent production checklist)
- [ ] Code review sign-off from at least one other team member

**Exit gate:** Production checklist fully checked. Team signs off.

---

### PHASE 29 — Beta (Limited External)
**Objective:** Validate the release candidate with a small group of external beta users.

**Tasks:**
- [ ] Recruit 20 beta users (outside the development team)
- [ ] Distribute `.msi` installer
- [ ] Collect: crash reports, usability feedback, gesture reliability feedback
- [ ] Fix all P0 (crash/data loss) bugs
- [ ] Fix P1 (major usability) bugs

**Exit gate:** No P0 crashes in a 48-hour period. SUS score ≥70 from beta users.

---

### PHASE 30 — Public Release
**Objective:** Publish the installer and documentation publicly.

**Tasks:**
- [ ] Publish `.msi` to GitHub Releases
- [ ] Publish user documentation website or README
- [ ] Enable public issue tracker
- [ ] Monitor crash reports and issues for 48 hours post-release

**Exit gate:** Installer published. Monitoring active.

---

### PHASE 31 — Post-Release Iteration
**Objective:** Continuous improvement based on real-world use feedback.

**Focus areas:**
- Gesture recognition accuracy improvements (more diverse dataset → ML upgrade)
- Performance optimisation (if users report high CPU/latency)
- New gesture types (based on user demand, not guesswork)
- Cross-platform investigation (macOS) — only if user demand justifies the effort
- C++ monolith migration (V2) — eliminates Python runtime dependency, reduces installer size

---

## 5. Master Phase Table

| Phase | Objective | MVP? | Exit Criteria |
|---|---|---|---|
| 0 | Architecture | ✓ | This documentation library reviewed |
| 1 | Stabilise | ✓ | All processes run from fresh clone |
| 2 | Camera reliability | ✓ | >95% hand detection uptime in 5-min test |
| 3 | Normalisation | ✓ | Unit tests pass; stable at 40–100cm |
| 4 | Gesture engine | ✓ | ≥90% per-gesture accuracy in controlled test |
| 5 | Air Mouse + Clutch | ✓ | User navigates/clicks/scrolls in 10-min session |
| 6 | Safety + Calibration | ✓ | False activation <5%; SUS >60 |
| 7 | State machine | | All transitions unit-tested |
| 7A | Gaze pointer + voice command integration | | Gaze-only pointer validated; local “click” command safely acts once at current hand/gaze target; no blink actions |
| 8 | Two-hand + context | | Zoom works in photo viewer |
| 9 | Onboarding | | 8/10 first-timers succeed in 10 minutes |
| 10 | Dataset collection | | 10,000 samples, correct split |
| 11 | ML classifier | | Trained + evaluated |
| 12 | ML evaluation decision | | Report complete, decision documented |
| 13 | Intent engine | | Research report |
| 14 | Object manipulation | | Drag works in Explorer; limits documented |
| 15 | Device discovery | | Discovery within 5 seconds |
| 16 | Pairing | | MitM test fails as expected |
| 17 | File transfer | | 500MB transferred; executables blocked |
| 18 | Mobile PWA | | Works on Android + iOS |
| 19 | Spatial targeting | | Research report; go/no-go decision |
| 20 | Security hardening | | All pen tests pass |
| 21 | Performance | | All targets met on min spec hardware |
| 22 | UX studies | | SUS ≥70; Borg ≤4 at 20 minutes |
| 23 | Accessibility | | WCAG 2.1 AA confirmed |
| 24 | Production frontend | | All pages functional; WCAG confirmed |
| 25 | Packaging | | Non-tech user installs in <5 minutes |
| 26 | CI/CD | | All tests pass on main |
| 27 | Observability | | Crashes produce readable reports |
| 28 | Release Candidate | | Full checklist passed; team signs off |
| 29 | Beta | | No P0 crashes in 48h; SUS ≥70 |
| 30 | Public release | | Installer published |
| 31 | Post-release | | Ongoing |

---

*Document 09 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*


---

## Cross-platform IPC implementation checkpoint — 2026-11-03

**Checkpoint status:** Implementation and regression testing completed on the feature branch; integration into `main` remains pending and is a separate decision.

The local IPC work on `feat/cross-platform-ipc-phase2` at `44f17e0` passed the Linux and Windows validation matrix recorded in [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md). This checkpoint does not mark the complete GLIDE runtime or every platform backend as complete.

**Deferred IPC refinements (non-blocking for the next product milestone):**
- Replace the remaining MSVC-flagged `getenv()` / `strcpy()` usage and review the surrounding buffer handling.
- Add parser/frame fuzzing and property-based protocol tests.
- Measure p50/p95/p99 latency, throughput, queue pressure, and long-running stability.
- Verify Windows named-pipe ACLs and Unix-socket directory/file permissions against the current-user-only security requirement.
- Perform native desktop/hardware testing; WSL validation is not a substitute for a native Linux desktop session.
- Add macOS transport implementation and validation only when macOS becomes an active target.
- Review strict end-to-end deadlines, disconnect/reconnect behaviour, and shutdown when a peer stalls or stops reading.

These are follow-up hardening and platform-acceptance tasks. Do not reopen the IPC implementation without a reproducible defect, a security gap, or a measured performance issue. Do not infer that these refinements block work on unrelated GLIDE components.
