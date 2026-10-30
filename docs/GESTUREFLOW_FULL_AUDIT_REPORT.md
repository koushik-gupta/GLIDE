# GestureFlow - Evidence-Based Project Audit

**Audit date:** 2026-10-28  
**Scope:** documentation, source code, launch paths, generated artifacts, and locally runnable automated checks.  
**Standard:** a feature is only called complete when its source exists, is wired into the intended runtime, and has appropriate verification. Source-only work is explicitly marked as partial.

---

## Executive verdict

GestureFlow is a substantial prototype with a polished settings UI and meaningful hand/gaze-control code. It is **not yet a dependable end-to-end MVP**. The repository contains two competing runtime designs:

1. The documented Python -> C++ IPC -> Win32 pipeline (`main.py` + `InputRouter`).
2. The active Python hybrid pipeline (`main_hybrid.py`) that injects Win32 input directly and bypasses C++ IPC.

The second path is the one launchers attempt to run, but the documented launchers currently supply unsupported CLI flags and prevent the AI process from starting. The UI does make real HTTP calls to the Rust daemon, but the daemon reports the AI/core state as `unknown` and pause/resume actions are no-ops. No webcam, multi-monitor, or full three-process end-to-end session was available to validate in this audit.

### Completion estimates

| Measure | Done | Left | Meaning |
|---|---:|---:|---|
| Written MVP (Phases 0-6), code/artifact implementation | **~48%** | ~52% | Weighted against the phase exit criteria, not merely files present. |
| Verified, demonstrable MVP | **~25-30%** | ~70-75% | Discounted for the broken launch path, one failing test, no hardware E2E proof, and bypassed safety path. |
| Full 31-phase roadmap | **~10-15%** | ~85-90% | Phases 7-31 are almost entirely unstarted; this is the honest project-wide figure. |

Do not report this project as “MVP complete,” “all tests passing,” or “one-click runnable.”

---

## What was actually checked

| Check | Result | Evidence / limitation |
|---|---|---|
| Python tests | **70 passed, 1 failed** | `python -m pytest ai/tests -q` collected 71 tests. The failure is `test_resting_hand_returns_to_gaze_and_zero_wander`: measured wander was `1.5733456826242804`, expected exactly `0.0`. |
| UI production build | **Pass** | `cmd /c npm run build` completed with Vite 7.3.7. |
| Rust daemon tests/build | **Compiles; 0 tests** | `cargo test` passed but reported `running 0 tests`. This is compilation confidence, not daemon behaviour coverage. |
| C++ existing unit executable | **Pass: 4/4 assertions** | `build/bin/Debug/test_smoothing_filter.exe` completed successfully. |
| Fresh C++ rebuild / CTest | **Not verified** | `cmake` and `ctest` are not on this shell's PATH. Existing binaries are not proof of a clean build. |
| Launcher CLI contract | **Fail** | `main_hybrid.py --skip-calib` and `--gaze-only` both exit 2: arguments are unrecognised. |
| Webcam / Windows input / three-process workflow | **Not verified** | Not safe or practical to claim from static inspection; it needs a controlled manual test. |

The previous report's claim of **61/61 passing** is obsolete and internally contradicted by that same report. The current total is 71, not 61, and the suite is not green.

---

## Phase-by-phase assessment against `09_ROADMAP_AND_PHASES.md`

| Phase | Roadmap claim | Audit assessment | Complete |
|---|---|---|---:|
| 0 - Architecture and research | **Complete** | Documentation/research baseline reviewed, source-of-truth rules established, and conflicts explicitly recorded in `PHASE_0_BASELINE_REVIEW.md`. | **100%** |
| 1 - Environment stabilisation | Complete | UI builds; Rust compiles; C++ fixes are present in source. A fresh C++ build was not reproduced, Python is not green, and launchers are broken. | 55% |
| 2 - Camera reliability | Complete | Buffer size and basic reopen-on-read exist. No brightness warning, exponential backoff, hybrid config loading, or measured FPS logging. | 25% |
| 3 - Normalisation/features | Complete | Normalisation and 34 classifier tests exist. The active hybrid runtime does not consume this classifier/IPC feature path. | 65% |
| 4 - Rule gesture engine | Complete | Classifier and unit tests exist, but it is not the active control path. Real gesture reliability remains unproven. | 55% |
| 5 - Air mouse MVP | Complete | Relative hand control, pinch FSM, scrolling and filtering exist in the active path; C++ clutch path also exists but is bypassed. No hardware E2E evidence. | 60% |
| 6 - Safety and calibration | Complete | C++ safeguards exist only on the bypassed path. Python has partial safety; calibration is opt-in and not persisted; no UI wizard/API wiring. | 25% |
| 7-31 | Unstarted / future | State-machine formalisation, two-hand work, ML/data, transfer, PWA, security, CI, packaging, studies, release work are not implemented. | 0-5% |

Using the stated MVP phase weights, these values produce **~48% implemented MVP scope**. That is deliberately more conservative than the old report's charitable 53% because later phase exit gates are not met.

---

## Confirmed implementation facts

### Working or substantially implemented

- `tracker.py` supplies `HybridTracker`, `TrackerFrame`, normalisation compatibility types, lazy CV imports, and `CAP_PROP_BUFFERSIZE = 1`.
- `classifier.py` and `test_classifier.py` are importable again; the classifier test module passes **34/34**.
- `gaze_mouse.py`/`main_hybrid.py` implement direct Win32 hand/gaze orchestration, 1 Euro filtering, pinch handling, dwell/fixation, scrolling, swipes, and an interactive five-point calibration routine.
- The former C++ defects claimed open in the old report are **fixed in source**: virtual-desktop dimensions/origin, `m_last_y` sentinel handling, and `InetPton()` replacement for `inet_addr()`.
- The Rust daemon serves Vite output, exposes `/api/config` and `/api/status`, and persists the supported configuration fields.
- The React/Vite UI polls the daemon every four seconds and can submit supported config changes. It is not “zero live connection” as the prior report said.

### Implemented but not proven as a product feature

- C++ `InputRouter` contains clutch/safety/state logic, but `main_hybrid.py` uses `Win32Mouse` directly rather than `IpcClient`; this makes its safety logic non-operative in the intended current runtime.
- The UI's daemon connection is real, but `/api/status` hardcodes core and AI status as `unknown`; it is not control telemetry.
- `/api/action/pause` and `/api/action/resume` acknowledge requests without sending any command to the core or AI process.
- Calibration modifies the in-memory gaze calibrator only. It is lost on restart.
- Existing C++ test coverage is a single smoothing-filter executable; the manually written test has a TODO for a proper framework.

---

## Detailed phase audit

### Phase 0 - Architecture and research baseline (100% complete)

**What exists:** the numbered design library (`00_INDEX.md` to `10_RISK_AND_DECISIONS.md`), architecture notes, UI architecture/prompt documents, risk/debt material, and a roadmap. The documents are unusually thorough for a student prototype and do give a useful product vision, gesture vocabulary, ADRs, and release criteria.

**What is wrong:** documents written on 2026-10-04 describe a Next.js/static-export UI and the old `main.py -> IPC -> C++` runtime as if it were live. The current maintained UI is React/Vite and the active launcher points to `main_hybrid.py`, which directly invokes Win32 mouse input. The phase checkmarks therefore represent intended design work, not verified implementation. The report and technical-debt tracker also contradicted one another.

**Closure:** Phase 0 is complete because its stated exit gate is a reviewed documentation library. `PHASE_0_BASELINE_REVIEW.md` establishes the source-of-truth hierarchy and maintenance rules. The implementation map remains a later-phase concern and is explicitly separated from Phase-0 completion.

### Phase 1 - Dependency and environment stabilisation

**Confirmed in source:**

- `MouseController.cpp` uses `SM_CXVIRTUALSCREEN`, `SM_CYVIRTUALSCREEN`, `SM_XVIRTUALSCREEN`, and `SM_YVIRTUALSCREEN`.
- `InputRouter.hpp` initialises `m_last_y = -1.0f`, and `InputRouter.cpp` guards its first scroll frame.
- `IpcServer.cpp` uses `InetPton()` rather than deprecated `inet_addr()`.
- The classifier compatibility/test path works: `test_classifier.py` passes 34 tests.
- The Vite production build passes and the Rust daemon compiles.

**Unmet exit conditions:**

- The all-Python suite is still red (70/71, not 34/34 or 61/61).
- The C++ binary was tested only from an existing build directory; a clean rebuild was not reproduced in this environment because `cmake`/`ctest` are absent from PATH.
- The launchers do not run the stated active AI command successfully. `START.bat`, `start_gestureflow.py`, and `run_dev.ps1` are not suitable evidence of a fresh-clone workflow.
- `main.py`, still named as the primary Quick Start entry point, constructs `HandTracker` with old parameter names that `HybridTracker` does not accept. It is a legacy entry point, not a supported runtime.

**Verdict:** fixes are present, but environment stabilisation is incomplete until there is one tested entry point and a reproducible toolchain.

### Phase 2 - Camera and hand-tracking reliability

**Implemented:** `HybridTracker` attempts DirectShow then the generic OpenCV backend; `read()` reopens the capture when it is absent/not open; capture buffer size is set to one; camera index and dimensions are CLI-configurable in the hybrid entry point.

**Missing or inadequate:**

- No startup frame-brightness measurement/warning (`mean < 50`) exists.
- Failure handling immediately retries through `start()`; there is no exponential 0.5s-to-30s backoff, retry telemetry, or maximum retry policy.
- The active hybrid process does not read the daemon's saved config, so changing `camera_index` in the UI does not configure a running hybrid process.
- `StageTimer` records stage timing, but the audited hybrid loop does not log actual capture/processing FPS every five seconds.
- There is no camera-recovery test using a fake/released capture source and no hardware recovery result recorded.

**Verdict:** basic capture is implemented, not reliable-camera engineering.

### Phase 3 - Landmark normalisation and feature engine

**Implemented:** `normalize_landmarks()` is wrist-origin and palm-scale based; it has a zero-scale guard. The compatibility `FrameResult`, `Landmark`, landmark-index constants, and `HandTracker` alias make the older classifier tests runnable. `TemporalClassifier` has its five-frame voting behaviour covered by the classifier suite.

**Integration problem:** the active hybrid loop consumes raw `TrackerFrame.hand_landmarks` through `HandController`; it does not route normalised landmarks through `TemporalClassifier` or send a `GestureEvent` via `IpcClient`. Thus the feature engine is a tested library branch, not the behaviour exercised by the main product path.

**Verdict:** good library-level implementation; only partial system implementation.

### Phase 4 - Rule-based gesture engine

**Implemented:** `classifier.py` contains rule-based gesture classes, handedness-aware thumb logic, palm-normalised pinch logic, temporal voting and unit coverage. The test module passes 34/34 tests.

**Not demonstrated:** no real-trace accuracy, false-activation rate, per-gesture confusion matrix, latency result, or current-runtime use exists. The old report called this code dead; after compatibility work it is importable and tested, but it remains inactive in `main_hybrid.py`.

**Verdict:** classifier implementation exists; the product cannot claim reliable gesture recognition until it is selected as the runtime path and measured with recordings/users.

### Phase 5 - air mouse and clutch interaction

**Active Python path:** `HandController` provides relative/delta movement, 1 Euro filtering, leash deadband, transfer gain, pinch state handling, drag logic, two-finger scroll, and optional swipe navigation. It uses `Win32Mouse` directly. The pipeline tests exercise this code, but one resting-hand stability case fails.

**C++ path:** `InputRouter` also contains a clutch/state implementation using baseline cursor/hand locations and virtual-desktop dimensions. This path is not currently driven by the hybrid application.

**Risks:** there is no evidence from a real camera that pointer speed, deadband, click suppression, scroll, clutch/re-entry, and multi-monitor transitions feel reliable. Direct input on a virtual desktop has not been validated independently of the C++ fixes.

**Verdict:** the most visible prototype behaviour is here, but it still needs a repeatable acceptance test and a single implementation owner.

### Phase 6 - safety, filtering and calibration

**C++ source contains:** confidence guard, dwell handling, hysteresis, click cooldown, router states, PEACE_SIGN hold logic, session timing, state logging and held-button release. These should not be called active protection while the hybrid process bypasses the router.

**Python source contains:** movement filtering, a pose tracker, pinch FSM, click arming, hand border/size gates, gaze fixation logic, mouse override handling, optional winks, and a five-point calibration interaction. These are meaningful safeguards but do not constitute a documented equivalence to the C++ safety model.

**Remaining defects:** calibration is transient; there is no calibration wizard/API; no persisted quality/error metric; no active-path PEACE_SIGN enable/disable state machine; no bounded session policy; and no safety behaviour acceptance test.

**Verdict:** partial safety features exist, but the release-critical safety story is fragmented.

### Phases 7-31 - status by capability

| Capability area | Phase(s) | Evidence | Status |
|---|---:|---|---|
| Formal interaction state machine | 7 | Router code has states, but no separate formalised state-machine class or state-transition coverage. | Not started as scoped |
| Two-hand/context interaction | 8 | Tracker defaults to one hand; no two-hand runtime. | Not started |
| Onboarding/tutorial | 9 | No route or completion flow. | Not started |
| Dataset collection and ML | 10-12 | No collector, dataset, training notebooks/scripts, model export, or evaluation results. | Not started |
| Intent/object manipulation | 13-14 | Design only. | Not started |
| Discovery/pairing/transfer | 15-17 | No mDNS, ECDH, TLS transfer, peer model, or quarantine flow. | Not started |
| Mobile PWA and spatial targeting | 18-19 | No PWA/mobile or ArUco implementation. | Not started |
| Security hardening | 20 | Local C++ IPC is unauthenticated; no hardening programme. | Not started |
| Performance, UX, accessibility | 21-23 | No benchmark, user study, accessibility audit, or empirical report. | Not started |
| Production UI, packaging, CI/CD | 24-27 | UI exists but not production-integrated; no installer, workflows, logging pipeline, or crash reporting. | Mostly not started |
| RC, beta, release, iteration | 28-31 | No release gates, beta process, or release artefacts. | Not started |

---

## Component-by-component audit

### Python AI layer (`ai/src/`)

| File | Current role | Evidence of completion | Material gaps |
|---|---|---|---|
| `tracker.py` | Hybrid MediaPipe hand/face capture | Lazy imports, DirectShow fallback, tracker frame, buffer size, normalisation compatibility. | No brightness check/backoff/FPS; one hand by default; config not wired to hybrid runtime. |
| `gaze_mouse.py` | Direct cursor/gaze/hand control primitives | Core filters, pointer transfer, mouse wrapper, gaze extractor/detector, hand controller. | Hardware behaviour unverified; resting drift test fails; platform safety needs E2E verification. |
| `gestures.py` | Pose/pinch/arming/timing helpers | Present and used by hybrid-related control code. | No dedicated regression test module. |
| `main_hybrid.py` | Current intended interactive runtime | CLI, tracker loop, HUD, trace option, optional calibration, direct Win32 orchestration. | Bypasses IPC/C++ safety; ignores daemon config; no process/status API; calibration is non-persistent. |
| `classifier.py` | Legacy rule/temporal classifier route | 34 passing classifier tests. | Not invoked by hybrid runtime. |
| `main.py` | Legacy IPC entry point | Describes the documented target pipeline. | Uses stale tracker constructor interface; should not be presented as runnable until repaired. |
| `ipc_client.py` | Python-to-C++ TCP client | Reconnection-oriented client code exists. | Not used by `main_hybrid.py`; no active-path integration test. |
| `config.py` | Legacy Python configuration wrapper | Exists. | Hybrid runtime does not use it, so UI/daemon config is not end-to-end. |
| `direct_mouse.py` | Earlier prototype path | File remains. | Competing legacy implementation; archive or remove after deciding the supported path. |

### Automated tests

| Test target | Current result | What it proves | What it does not prove |
|---|---:|---|---|
| `ai/tests/test_classifier.py` | 34 passed | Normalisation/classifier rules and temporal behaviour under synthetic landmarks. | Webcam accuracy, runtime wiring, OS input. |
| `ai/tests/test_gaze.py` | 27 passed | Gaze, fixation and hand-control helper behaviour under synthetic inputs. | Calibration quality on a person/display. |
| `ai/tests/test_pipeline.py` | 9 passed, 1 failed | Several orchestration behaviours with mocked input. | A green release gate; the resting drift regression is open. |
| C++ smoothing executable | 4 assertions passed | Basic OneEuro/SmoothingFilter convergence/reset. | Router, IPC, input injection, and multi-monitor safety. |
| Rust daemon | 0 tests | It compiles. | API behaviour, config persistence, static serving, health checks or actions. |
| UI | Build passed | Imports and production bundling. | Route/UI interaction correctness, API failure states, accessibility, or browser/WebView behaviour. |

The Python suite is valuable but mostly synthetic. It should be extended with recorded traces and an explicit acceptance matrix before its pass count is used as product-quality evidence.

### C++ engine (`core/`)

| Area | Audit finding |
|---|---|
| `InputRouter` | Contains relative clutch mapping, dwell/hysteresis/cooldown logic, drag/scroll and peace-sign handling. Its runtime effect is currently nil under the hybrid direct-input route. |
| `IpcServer` | Still parses newline-delimited JSON with hand-written string extraction; `nlohmann/json` replacement is not implemented. Local port remains unauthenticated. |
| `MouseController` | Virtual-desktop dimensions/origin fixes are present in source. Hardware/multi-monitor verification is missing. |
| `KeyboardController` | Exists, but no current E2E or focused test evidence was found. |
| Build/test system | Existing Debug artefacts run; clean compile and CTest discovery were not reproduced in this audit. |

### Rust daemon (`daemon/`)

| Area | Audit finding |
|---|---|
| Tray/WebView host | Implemented in source and compiles. |
| Static serving | Serves `ui/dist` from loopback port 8787. |
| Configuration API | Read/update/save support exists for selected fields only. |
| Status API | Returns daemon metadata, but C++ and AI liveness are placeholders (`unknown`). |
| Pause/resume API | Endpoints reply successfully but do not command a process. |
| Process supervision | No spawn/restart/log management for AI/core. Separate launch scripts start processes. |
| Tests | None. |

### React/Vite UI (`ui/`)

| Surface | Audit finding |
|---|---|
| Build technology | React 19 + Vite, not Next.js. Rust serves the production build into a WebView. |
| Screens | Home, Gestures, Eyes, Profile and a reusable visual component system are implemented. |
| Daemon integration | A shared `useSystemStatus` store polls `/api/status` and `/api/config` every four seconds and can save supported draft changes. |
| Truthfulness gap | The connection indicates daemon availability, not vision-engine health. Several labels/metrics fall back to mock/reference values and pause/resume are not implemented server-side. |
| Missing product routes | No dedicated calibration wizard or onboarding route; no real-time AI telemetry stream. |
| Quality evidence | Build only. No UI unit/e2e tests, WebView test, WCAG audit, keyboard audit, or responsive test report. |

### Tools, scripts, and repository hygiene

| Area | Audit finding |
|---|---|
| `tools/synth.py` | Supports synthetic tests; it is not an offline replay/benchmark/dataset collector. |
| Missing tools | No checked `replay.py`, `dataset_collector.py`, `benchmark.py`, or gaze-validation tool. |
| `run_dev.ps1` | Starts three processes but calls invalid hybrid flags; hardcodes `D:\Final Year Project\GestureFlow`. |
| `START.bat` / `start_gestureflow.py` | Same invalid `--skip-calib` issue and hardcoded project location. |
| Generated/duplicate files | `ai.zip`, `ai/src.zip`, 20 MB `gestureflow_src.txt`, `ui/out`, build outputs and traces make the checkout noisy. Archive/remove only after confirming submission needs. |
| Version control | No usable `.git` directory was present in the audited project folder, so source provenance, uncommitted changes, and regression history could not be verified. |

---

## Claim reconciliation: old report/roadmap versus evidence

| Earlier claim | Audit result |
|---|---|
| “61/61 total passing” | False today: 71 collected, 70 passed, 1 failed. The old report also contradicted itself elsewhere. |
| “No test file collects” | Obsolete: all three Python test files collect. |
| BUG-001/002/007 are open | Source now shows the requested C++ fixes. Mark code-level fixes resolved only after a clean rebuild and appropriate tests. |
| “UI has zero live data connection” | Too strong: it polls real daemon REST endpoints and writes supported config. It does not receive real AI/core telemetry. |
| “Next.js UI/static export” | Incorrect for the maintained source: it is Vite. Old `ui/out` output is stale/generated artefact. |
| “All three layers build and run without manual intervention” | Not established: launchers invoke unsupported flags; C++ clean build unavailable in this shell; no full run was verified. |
| “C++ bypass is intentional, not a bug” | Intentional may describe the history, but it is still a release blocker because documented safety guarantees do not protect the active path. |

---

## Bugs and debt register for the next revision

| ID | Severity | Status | Evidence and required action |
|---|---|---|---|
| RUN-001 | Critical | Open | Launchers pass unsupported `--skip-calib`; `run_dev.ps1` also passes unsupported `--gaze-only`. Repair and test launch paths. |
| RUN-002 | Critical | Open | Active direct Python and documented IPC/C++ runtimes diverge. Select and implement one supported architecture. |
| TEST-001 | High | Open | Resting-hand pipeline test fails due non-zero cursor wander. Define a jitter requirement and fix code/test accordingly. |
| SAFE-001 | High | Open | C++ safety layers are bypassed by `main_hybrid.py`; prove equivalent active-path protection or integrate IPC. |
| CAM-001 | High | Open | No brightness warning, backoff policy, hardware recovery result, or active config integration. |
| CAL-001 | High | Open | Calibration is not persisted, validated, or surfaced through UI/API. |
| UI-001 | High | Open | Daemon status is not core/AI telemetry and actions are no-ops. |
| TEST-002 | High | Open | Rust has zero tests; C++ coverage is limited to smoothing. |
| IPC-001 | Medium | Open | Hand-rolled JSON parser remains. Replace it before relying on C++ IPC state transitions. |
| IPC-002 | Medium | Accepted only for local prototype | Port 7878 has no authentication. Keep it loopback-only and add a token before shared/multi-user distribution. |
| CFG-001 | Medium | Open | Daemon UI configuration is not demonstrably consumed by the running hybrid controller. |
| DOC-001 | Medium | Open | Docs/README/roadmap mix old and new architectures, stale test counts, obsolete technology claims and inaccurate phase checkmarks. |
| TD-004 | Low for MVP | Open | `max_num_hands=1` blocks Phase 8, but is reasonable for a narrow first MVP. |
| REPO-001 | Low | Open | Generated archives/source dumps and hardcoded absolute launch paths reduce reproducibility. |

Items that the old technical-debt file should mark as **code-level resolved, pending build verification**: C++ scroll sentinel, virtual desktop metrics/origin, deprecated `inet_addr`, handedness-aware thumb comparison, and temporal classifier buffer. The debt file must not retain duplicate TD numbers or say “None yet” under resolved items.

---

## Release blockers (fix before calling this an MVP demo)

1. **Repair every launcher.** `START.bat`, `start_gestureflow.py`, and `scripts/run_dev.ps1` pass `--skip-calib`; the latter also passes `--gaze-only`. Neither argument exists in `main_hybrid.py`. Decide whether to add compatible flags or remove them, then test each launcher from a clean shell.
2. **Choose one runtime architecture.** Either wire `main_hybrid.py` to the C++ IPC/safety engine, or formally retire the obsolete C++ control route and move equivalent safety guarantees into the direct Python route. Starting an unused core process is not integration.
3. **Make the test suite green.** Investigate whether the non-zero resting drift is intended tolerance, a `HandController` defect, or an over-strict test. Do not weaken the assertion without defining the intended jitter budget.
4. **Perform and record an E2E test.** Verify camera acquisition/recovery, hand movement, click/drag/scroll, emergency stop/release, calibration, daemon status, and shutdown on a Windows machine. Include multi-monitor coverage if supported.
5. **Make UI actions truthful.** Implement core/AI health probes and real pause/resume, or disable those controls and clearly label the status as unavailable.

---

## Important remaining MVP work

### Reliability and safety

- Add startup brightness estimation, bounded exponential reconnect backoff, actual FPS reporting, and tests for each.
- Persist/load gaze calibration, define validity/expiry, and expose calibration status to the UI.
- Add a deliberate activation/deactivation model to the active hybrid path; currently it is not equivalent to the documented C++ PEACE_SIGN state machine.
- Add a physical emergency-stop test and ensure held buttons release on all crash/exit paths.
- Validate direct Python input on virtual desktops; C++ multi-monitor fixes do not automatically prove `Win32Mouse` correct.

### Integration and test engineering

- Add daemon tests and API tests; `cargo test` currently runs zero tests.
- Replace the C++ ad-hoc executable test with CTest-integrated coverage for router state transitions, IPC parsing, scroll sentinel and virtual-desktop mapping.
- Build replay/trace-driven integration tests. `--trace` exists, but there is no checked replay tool or benchmark harness.
- Add tests for the currently untested `gestures.py` safety components and for launcher argument compatibility.
- Restore a clean CMake build in a documented developer environment and capture the exact toolchain/version.

### Product surface

- Define a supported configuration contract. The daemon persists only selected fields; the hybrid runtime mostly reads CLI defaults, so many UI edits do not affect running control.
- Add a calibration/onboarding flow rather than presenting static or fallback UI values as telemetry.
- Do accessibility, performance, latency, false-activation and fatigue measurements before user testing claims.

---

## Documentation revision required

The documentation library is useful design material, but it currently blends design intent, historical implementation, and verified facts. That is the main documentation failure.

| Document / claim | Required correction |
|---|---|
| `09_ROADMAP_AND_PHASES.md` | Remove completed checkmarks for phases 1-6 or replace them with the audited partial percentages and unmet exit gates. |
| `README.md` | It says HTML/CSS/JS and starts `main.py`; current UI is React/Vite and current launchers target `main_hybrid.py`. State the architecture decision explicitly. |
| `02_SYSTEM_ARCHITECTURE.md`, `03_GESTURE_ENGINE.md` | Label the Python -> C++ IPC path as legacy/target until it is actually active, and document the direct Python Win32 path. |
| `06_FRONTEND_AND_UI.md` | Replace Next.js/static-export wording with Vite/daemon WebView reality; distinguish daemon polling from live AI telemetry. |
| `08_ENGINEERING_QUALITY.md` | Replace stale 61/61 claims with 70/71; state that Rust has no tests and C++ clean rebuild was not verified in this audit. |
| `TECHNICAL_DEBT.md` | Mark confirmed C++ fixes resolved, remove duplicated/misnumbered TD-006/TD-007 entries, and add runtime split, broken launcher flags, non-persistent calibration, unimplemented daemon actions, and test drift. |
| `GESTUREFLOW_FULL_AUDIT_REPORT.md` | This document supersedes the 2026-10-27 audit and its contradictory test/UI claims. |

Also remove or explicitly archive generated/duplicate artifacts (`ai.zip`, `ai/src.zip`, `gestureflow_src.txt`, stale `ui/out`) after confirming they are not submission deliverables. They obscure the maintained source. The existing `.gitignore` already ignores build outputs, but this checkout has no usable Git metadata, so change history and cleanliness cannot be audited.

---

## Recommended delivery order

1. Fix the launcher flags and make `python -m pytest ai/tests -q` green.
2. Decide and document the single supported runtime path; stop launching components that the active path cannot use.
3. Connect daemon health/actions and runtime configuration to that path.
4. Persist calibration; add camera recovery/FPS/brightness safeguards.
5. Add C++/Rust/integration coverage and run a controlled hardware acceptance checklist.
6. Only then begin the post-MVP roadmap (two-hand, datasets/ML, transfer, PWA, packaging, CI/CD, formal user studies).

**Bottom line:** about half of the MVP's code-level building blocks exist, but roughly three quarters of the work needed for a credible, tested, user-runnable MVP remains. The full 31-phase product is still in its early prototype stage.

---

## Product direction note added after this audit (2026-10-30)

This report remains an **as-built evidence snapshot dated 2026-10-28**. Its test counts, implementation findings, runtime wiring observations and limitations have not been retroactively changed by the product-plan update.

On 2026-10-30, the product direction was amended: hand gestures remain primary; gaze is restricted to calibrated/smoothed pointer tracking only; voice becomes an explicit local command layer, initially “click” / “click it” at a stable target positioned by gaze or hand. Eye-blink/wink/dwell action triggers are out of scope. The new design is documented in [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) and is **planned work**, not verified implementation. Consequently, the audit's earlier gaze/eye-control findings should be read as observations about the historical prototype, not as permission to retain wink-click features in the future product.

