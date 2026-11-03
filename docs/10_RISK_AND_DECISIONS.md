# 10 — Risk, Decisions, and Feature Prioritisation
## Risk Register, Feature Matrix, License Inventory, Architectural Verdict

> **Document class: living risk/decision baseline.** Historical risk statuses are retained for traceability; current code/test status is governed by the [audit report](./GESTUREFLOW_FULL_AUDIT_REPORT.md). Phase 0 documentation review was closed on 2026-10-28.

**Status:** 🔧 LIVING DOCUMENT — update when new risks or decisions are identified  
**Last updated:** 2026-11-03  
**Audience:** Everyone — especially useful at project decision points  
**Related docs:** [09_ROADMAP_AND_PHASES](./09_ROADMAP_AND_PHASES.md) · [02_SYSTEM_ARCHITECTURE](./02_SYSTEM_ARCHITECTURE.md)

---

## 1. Risk Register

All known risks are listed here. Probability and impact are rated H/M/L (High/Medium/Low). **Risks are sorted by combined severity.**

### 1.1 Technical Risks

| ID | Risk | Prob | Impact | Status | Mitigation |
|---|---|---|---|---|---|
| R-01 | Gesture recognition is unreliable under real-world lighting — system misfires constantly | HIGH | HIGH | 🔴 ACTIVE | Safety engine (Phase 6): confidence threshold + dwell + cooldown + hysteresis |
| R-02 | Absolute cursor mapping (current) causes immediate poor UX in user testing | HIGH | HIGH | 🔴 ACTIVE | Clutch model MUST be implemented in Phase 5 before ANY user testing |
| R-03 | MediaPipe accuracy drops significantly at >1m camera distance | HIGH | MED | 🟡 KNOWN | Define supported range: 40–100cm. Document as system requirement. |
| R-04 | No temporal context in classifier → gesture flickers every frame | HIGH | HIGH | 🔴 ACTIVE (BUG-006) | Phase 3: temporal buffer, N=5 frame majority vote |
| R-05 | Hand-rolled JSON parser in IpcServer fails on escaped characters | MED | MED | 🟡 KNOWN (BUG-007) | Phase 1: replace with nlohmann/json |
| R-06 | Single-monitor assumption in MouseController breaks multi-monitor setups | MED | MED | 🟡 KNOWN (BUG-002) | Phase 1: replace SM_CXSCREEN with SM_CXVIRTUALSCREEN |
| R-07 | CSS @import bug prevents Next.js UI from building at all | HIGH | HIGH | 🔴 ACTIVE (BUG-004) | Fix immediately: move @import to top of globals.css |
| R-08 | Python runtime in installer inflates package to >200MB | MED | MED | 🟡 FUTURE | Evaluate PyInstaller size; mediapipe-lite if needed; V2 C++ migration reduces to <10MB |
| R-09 | MediaPipe GPU inference (DirectML) not yet tested on all hardware | MED | MED | 🟡 FUTURE | Phase 21: performance test on minimum spec; GPU acceleration if CPU target missed |
| R-10 | Port 7878 open on localhost allows any local process to inject cursor input | LOW | HIGH | 🟢 ACCEPTED V1 | Localhost-only binding; add auth token in V2 if multi-user scenarios arise |
| R-11 | zeroconf/mDNS library blocked by enterprise/university firewalls | MED | LOW | 🟡 MITIGATED | Fallback: manual IP entry in device selection UI |
| R-12 | TLS certificate management complexity for self-signed cert + TOFU | MED | MED | 🟡 FUTURE (Phase 16) | Use rustls; TOFU model (fingerprint per device); document clearly |
| R-13 | Physical phone targeting (monocular) is not reliable without depth sensor | HIGH | MED | 🟢 ACCEPTED | Monocular targeting deferred to Phase 19 (research only). V1 uses explicit device list. |
| R-14 | Rust tray icon rendering broken on some Windows themes | LOW | LOW | 🟡 FUTURE | Test on Windows 10/11, light/dark mode in Phase 27 |
| R-15 | PyInstaller bundle size causes slow installer download / disk concerns | MED | MED | 🟡 FUTURE | Measure actual PyInstaller output in Phase 25; compare mediapipe-lite |

### 1.2 Product / UX Risks

| ID | Risk | Prob | Impact | Status | Mitigation |
|---|---|---|---|---|---|
| R-16 | Gorilla arm fatigue causes users to abandon the system after 5 minutes | HIGH | HIGH | 🔴 ACTIVE | Clutch model (Phase 5); session timer + rest prompt (Phase 6); set correct expectations in onboarding |
| R-17 | Users cannot learn the gesture vocabulary without structured onboarding | HIGH | MED | 🟡 KNOWN | Phase 9: interactive onboarding flow with live gesture feedback |
| R-18 | SUS score below 60 after first exposure — system is confusing | MED | HIGH | 🟡 UNKNOWN | Phase 6 Study 1 will measure; safety engine reduces frustration; onboarding sets expectations |
| R-19 | Vocabulary of 8 gestures is too many for users to learn quickly | MED | MED | 🟡 UNKNOWN | Experiment C (Phase 9): test 4 vs 8 gestures; consider "simple mode" preset |
| R-20 | Onboarding flow is too long — users abandon before using the system | MED | MED | 🟡 FUTURE | Keep onboarding ≤5 minutes; allow skipping with easy re-access |

### 1.3 Research Risks

| ID | Risk | Prob | Impact | Status | Mitigation |
|---|---|---|---|---|---|
| R-21 | ML classifier does NOT outperform rule-based by ≥15% — ML work is wasted | MED | MED | 🟡 FUTURE | Decision criterion is explicit: if ML doesn't win by ≥15%, retain rules. No wasted work. |
| R-22 | Dataset collected in Phase 10 is insufficiently diverse — ML overfits to team members | HIGH | HIGH | 🟡 FUTURE | Strictly enforce ≥20 participants, ≥8 skin tones, varied conditions; audit distribution before training |
| R-23 | ArUco phone targeting accuracy is >10cm — research investment is wasted | HIGH | LOW | 🟡 FUTURE | Phase 19 has explicit decision criterion. Low impact because V1 does not depend on it. |
| R-24 | Usability study participants are not representative (all students, similar backgrounds) | MED | MED | 🟡 FUTURE | Recruit from diverse pools; include older adults, people with disabilities for Study 3 |

### 1.4 Risk Status Key

```
🔴 ACTIVE — Known, unresolved, blocking
🟡 KNOWN  — Known, mitigated or deferred to a later phase
🟢 ACCEPTED — Risk accepted; low enough to not act on in V1
```

---

## 2. Feature Prioritisation Matrix

Every feature is evaluated on these dimensions (1–10):

| Dimension | Definition |
|---|---|
| **Value** | How much value does this bring to users? |
| **Feasibility** | How technically feasible is this with current team/time? |
| **Reliability** | How reliably can this be implemented to production quality? |
| **Differentiation** | Does this differentiate from existing gesture mouse projects? |

### 2.1 Matrix (Sorted by Priority)

| Feature | Value | Feasibility | Reliability | Differentiation | Decision | Phase |
|---|---|---|---|---|---|---|
| Fix CSS @import bug (BUG-004) | 10 | 10 | 10 | 1 | **FIX NOW** | 1 |
| Relative cursor / clutch model | 10 | 8 | 9 | 3 | **BUILD NOW** | 5 |
| Safety engine (confidence+dwell+cooldown) | 10 | 9 | 10 | 2 | **BUILD NOW** | 6 |
| Temporal gesture buffer (BUG-006 fix) | 10 | 9 | 9 | 2 | **BUILD NOW** | 3 |
| Calibration wizard | 9 | 8 | 9 | 4 | **BUILD** | 6 |
| Improved rule-based classifier | 8 | 9 | 8 | 2 | **BUILD** | 4 |
| Interaction state machine (C++) | 9 | 8 | 9 | 3 | **BUILD** | 7 |
| Onboarding flow | 8 | 8 | 8 | 3 | **BUILD** | 9 |
| Packaging / .msi installer | 9 | 6 | 8 | 1 | **BUILD** | 25 |
| Cross-device file transfer | 8 | 5 | 5 | **9** | **BUILD** | 17 |
| ML gesture classifier | 7 | 7 | 8 | 5 | **BUILD (after data)** | 11 |
| Mobile companion PWA | 7 | 7 | 7 | 5 | **BUILD** | 18 |
| Two-hand gestures | 6 | 6 | 6 | 6 | **BUILD** | 8 |
| Intent engine | 7 | 4 | 5 | **8** | **EXPERIMENT** | 13 |
| Object manipulation (OS-level) | 6 | 5 | 5 | 5 | **EXPERIMENT** | 14 |
| Physical phone targeting | 4 | 2 | 2 | **9** | **RESEARCH ONLY** | 19 |
| Virtual keyboard | 3 | 7 | 5 | 2 | **DO NOT BUILD V1** | — |
| Air drawing | 3 | 7 | 6 | 2 | **DO NOT BUILD V1** | — |
| macOS / Linux support | 5 | 3 | 4 | 3 | **DO NOT BUILD V1** | — |
| Voice integration | 4 | 5 | 6 | 3 | **DO NOT BUILD** | — |

---

## 3. Architecture Decision Records (ADR) Index

All ADRs are documented in [SYSTEM_ARCHITECTURE.md §6](./02_SYSTEM_ARCHITECTURE.md). Summary:

| ADR | Decision | Status |
|---|---|---|
| ADR-001 | Three-process architecture (Python + C++ + Rust) for V1; C++ monolith in V2 | ✅ Decided |
| ADR-002 | Rule-based classifier for MVP; ML only if EXPERIMENT A shows ≥15% improvement | ✅ Decided |
| ADR-003 | Relative (clutch) cursor model — mandatory before user testing | ✅ Decided |
| ADR-004 | Newline-delimited JSON over TCP localhost for IPC | ✅ Decided |
| ADR-005 | Next.js + Tailwind v4 static export served by Rust daemon | ✅ Decided |
| ADR-006 | mDNS discovery + TLS 1.3 + SHA-256 + PIN pairing for transfer | ✅ Decided |
| ADR-007 | Progressive Web App (PWA) for mobile companion | ✅ Decided |
| ADR-008 | Update mechanism | 📋 Pending (Phase 25) |
| ADR-009 | Logging framework selection | 📋 Pending (Phase 27) |
| ADR-010 | Model versioning and registry schema | 📋 Pending (Phase 11) |
| ADR-011 | Hand-first modality roles: hand primary, gaze pointer-only, voice explicit action layer; physical mouse overrides | ✅ Accepted 2026-10-30 |
| ADR-012 | Local, replaceable speech-recognition adapter and deterministic allow-listed commands; start with click | ✅ Accepted 2026-10-30 |
| ADR-013 | Gaze has no blink/wink/dwell action mapping; use calibrated/smoothed pointer tracking only | ✅ Accepted 2026-10-30 |

---

## 4. Technical Debt Rules

### 4.1 What Is Acceptable Debt in a Prototype

These shortcuts are acceptable IF documented in `TECHNICAL_DEBT.md`:
- Hardcoded port numbers with a TODO comment
- Hand-rolled JSON parsers with a documented replacement plan
- Single-monitor assumptions with a documented fix phase
- Absolute cursor mapping (in prototype only — must be removed before any user testing)

### 4.2 What Is NEVER Acceptable

These are blocking defects, not "debt":
- No safety engine before user testing (will cause false activations that invalidate study results)
- No clutch model before user testing (will cause gorilla arm fatigue that biases Study 1)
- No error handling for camera disconnect (daemon crashes = lost data in long sessions)
- Storing user biometric data (landmark patterns) without consent

### 4.3 What Must Be Fixed Before V1 Public Release

| Debt Item | Priority | Blocks |
|---|---|---|
| Hand-rolled JSON parser → nlohmann/json (BUG-007) | High | Production stability |
| Single monitor → virtual desktop (BUG-002) | High | Multi-monitor users |
| Hardcoded port in main.cpp → config (BUG-003) | Med | Config-driven architecture |
| Python runtime → PyInstaller pipeline | High | V1 packaging |
| Zero automated tests → full test suite in CI | High | Release confidence |
| CSS @import bug → fix globals.css (BUG-004) | Critical | UI builds |
| No temporal context → temporal buffer (BUG-006) | Critical | Usable classifier |
| Thumb detection handedness → fix (BUG-005) | High | Left-hand users |

---

## 5. License and Dependency Inventory

### 5.1 Python Dependencies (`ai/requirements.txt`)

| Package | Version Pinned | License | Risk | Notes |
|---|---|---|---|---|
| `mediapipe` | 0.10.14 | Apache 2.0 | Low | Google-maintained; well-supported |
| `opencv-python` | 4.10.0.84 | Apache 2.0 | Low | Standard CV library |
| `numpy` | ≥1.26.0 | BSD 3-Clause | Low | Numerical foundation |
| `pytest` | ≥8.3.0 | MIT | Low | Dev only |
| `pytest-cov` | — | MIT | Low | Dev only |
| `zeroconf` | — | LGPL 2.1 | Med | For mDNS (Phase 15); check LGPL implications for static linking |
| `onnxruntime` | — | MIT | Low | For ML inference (Phase 11) |

> **zeroconf LGPL note:** LGPL 2.1 allows use in proprietary software as a shared library. Since we are not statically linking, this is acceptable. Confirm before packaging.

### 5.2 C++ Dependencies (`core/`)

| Library | License | Current status | Notes |
|---|---|---|---|
| Win32 API / Winsock | Microsoft | In use | Platform dependency, fine for Windows-only |
| `nlohmann/json` | MIT | **Not yet added — BUG-007** | Header-only; add to CMake FetchContent |
| Google Test (gtest) | BSD 3-Clause | Not yet added | Add to CMake FetchContent for testing |

### 5.3 Rust Dependencies (`daemon/Cargo.toml`)

| Crate | License | Risk | Notes |
|---|---|---|---|
| `axum` | MIT | Low | HTTP framework |
| `tokio` | MIT | Low | Async runtime |
| `serde` / `serde_json` | MIT + Apache 2.0 | Low | Serialisation |
| `tray-icon` | Apache 2.0 + MIT | Low | System tray |
| `uuid` | MIT + Apache 2.0 | Low | For device identity (Phase 16) |
| `rustls` / `tokio-rustls` | MIT + Apache 2.0 | Low | TLS (Phase 17) |
| `zeroconf` (Rust) | MIT | Low | mDNS (Phase 15) — different from Python version |
| `tracing` | MIT | Low | Structured logging (Phase 27) |

### 5.4 JavaScript / Node.js Dependencies (`ui/package.json`)

| Package | License | Risk | Notes |
|---|---|---|---|
| `next` | MIT | Low | UI framework |
| `react` / `react-dom` | MIT | Low | |
| `lucide-react` | ISC | Low | Icons |
| `tailwindcss` (v4) | MIT | Low | |

### 5.5 Reference Code (Study / Inspire — Do NOT Copy)

| Repository | License | Use |
|---|---|---|
| `Vin124/handy` | MIT | Study grab/resize state machine |
| `gokulmc/tactyle-touch` | Apache 2.0 | Study clutch interaction model |
| `aaswat0104/Gesture` | Apache 2.0 | Study transfer + identity design |
| `kinivi/hand-gesture-recognition-mediapipe` | Apache 2.0 | Study TFLite ML pipeline |
| `prutxvi/gesture-drop` | MIT | Study transfer state machine |
| `Jyothireddy-pula/AirXfer` | **No license** | ❌ Do NOT use — all rights reserved |
| `siwalikm/Vicinity` | **Restricts commercial** | ❌ Do NOT use without permission |

**Apache 2.0 obligations when using reference code:**
- Include the original `NOTICE` file in the project
- Preserve all copyright headers in any adapted file
- Clearly state what modifications were made

---

## 6. Production Release Checklist

The product is NOT production-ready until ALL boxes are checked. This list is the final gate.

### Core Functionality
- [ ] Cursor control reliable in normal household lighting at 70cm
- [ ] False activation rate <2% in a controlled observer test
- [ ] Clutch model implemented, tested, and user-validated
- [ ] Safety engine: confidence + dwell + cooldown + hysteresis all active
- [ ] Emergency stop (Ctrl+Shift+Q) always terminates immediately
- [ ] System enters INACTIVE on PEACE_SIGN (2s) hold

### Bug Tracker — All 8 Known Bugs
- [ ] BUG-001 resolved: `m_last_y` initialised
- [ ] BUG-002 resolved: SM_CXVIRTUALSCREEN for multi-monitor
- [ ] BUG-003 resolved: port read from config, not hardcoded
- [ ] BUG-004 resolved: CSS @import at top of globals.css
- [ ] BUG-005 resolved: handedness-aware thumb detection
- [ ] BUG-006 resolved: temporal buffer with majority vote
- [ ] BUG-007 resolved: nlohmann/json replaces hand-rolled parser
- [ ] BUG-008 resolved: max_num_hands configurable

### Reliability
- [ ] Camera disconnect handled gracefully (reconnect + user notification)
- [ ] C++ engine survives Python AI crash and reconnects automatically
- [ ] 1-hour continuous use session without crash (3 runs, 3 testers)

### Security (Transfer Feature)
- [ ] TLS 1.3 mandatory — no plaintext fallback
- [ ] SHA-256 integrity check on every received file
- [ ] Executable MIME types blocked
- [ ] Quarantine directory enforced
- [ ] PIN pairing implemented and tested
- [ ] MitM attack test: wrong PIN → connection rejected
- [ ] Oversized file (>500MB): rejected before transfer starts
- [ ] Path traversal: filename sanitised to basename only

### Performance
- [ ] End-to-end latency ≤80ms on minimum spec hardware (i5-8th gen)
- [ ] AI layer CPU usage ≤20% sustained
- [ ] Total RAM ≤250MB (all processes combined)
- [ ] Startup time ≤5 seconds

### Accessibility
- [ ] WCAG 2.1 AA confirmed via automated + manual audit
- [ ] Left-handed mode works correctly
- [ ] High-sensitivity mode available for reduced-mobility users
- [ ] Gesture remapping UI available

### Testing
- [ ] All Python unit tests pass
- [ ] All C++ unit tests pass
- [ ] All Rust unit tests pass
- [ ] All integration tests pass
- [ ] CI pipeline passes on main branch
- [ ] Security penetration tests pass

### Packaging
- [ ] .msi installer tested on clean Windows 10 VM
- [ ] .msi installer tested on clean Windows 11 VM
- [ ] Uninstaller removes all files (confirm by checking directories)
- [ ] Non-technical user installs and runs within 5 minutes (observed test)

### Documentation
- [ ] User quick-start guide (PDF or web page)
- [ ] Minimum hardware specifications published
- [ ] Known limitations documented (lighting, distance, gorilla arm)
- [ ] Privacy statement: local-only processing, no cloud, no camera data transmitted

### UX Research
- [ ] Study 1 (learning curve) completed with ≥10 participants; SUS ≥70
- [ ] Study 2 (false activation rate) completed; rate <2%
- [ ] Study 3 (fatigue) completed; Borg ≤4 at 20 minutes with clutch model
- [ ] All study data archived; analysis report written

---

## 7. Final Architectural Verdict

This section answers the most important questions a new engineer would ask.

### Q1: What architecture are we actually building?

Three-process Windows desktop application:
1. **Python AI** — MediaPipe hand tracking + gesture classification
2. **C++ Engine** — Win32 OS input injection (SendInput) + cursor smoothing
3. **Rust Daemon** — config REST API + system tray + static file server for the Next.js settings UI

In V2 the Python layer is absorbed into a C++ monolith (removing the Python runtime dependency and reducing installer size from ~180MB to <10MB).

### Q2: What must be built FIRST, before anything else?

In this exact order:
1. Fix BUG-004 (CSS @import) — so the UI can actually build
2. Implement the clutch model (Phase 5) — without this, no user testing is valid
3. Implement the safety engine (Phase 6) — without this, false activations make the system unusable

### Q3: What are the greatest TECHNICAL risks?

1. Gesture recognition unreliability under real-world conditions (rule-based classifier has no temporal context, no confidence filtering, absolute thresholds)
2. Absolute cursor mapping (current implementation) will cause rapid user frustration and invalidate any user study
3. No automated tests means regressions will go undetected indefinitely

### Q4: What are the greatest PRODUCT risks?

1. Interaction fatigue — if users tire in 5 minutes, they won't adopt the system. The clutch model is the primary mitigation.
2. False activations — if the system clicks, scrolls, or activates randomly, users will distrust it and stop using it within hours. The safety engine is the primary mitigation.

### Q5: What features genuinely differentiate this project?

1. **Cross-device grab-carry-release transfer** — no other project in the research library is formally evaluated AND security-hardened AND packaged.
2. **Production engineering quality** — calibration system, safety engine, formal usability evaluation. These are absent from all 43 reference repositories.
3. **Formal research contribution** — Experiments A–E with published methodology and results.

### Q6: What will NOT be built?

macOS/Linux support, free-form voice assistant/dictation, speaker recognition, arbitrary voice-triggered code execution, virtual keyboard, air drawing, cloud gesture recognition, physical phone targeting (unless Phase 19 validates it), real-time camera video stream to UI. Narrow local allow-listed voice commands are in scope under the 2026-10-30 plan amendment.

### Q7: What could cause the project to FAIL?

1. All time spent on advanced features (ML, cross-device) before the fundamental cursor control is reliable
2. No formal user testing conducted — building in the wrong direction without feedback
3. The gesture recognition remains too unreliable for real use and this is never fixed
4. Packaging is never completed — the system exists only as a developer tool

### Q8: What would make the product genuinely excellent?

- Reliable gesture recognition at <2% false activation rate
- A clutch model that makes interaction feel natural and non-fatiguing
- An installer that works for non-technical users within 5 minutes
- Formal published evidence from usability studies that it works
- The cross-device transfer feature, properly secured and evaluated

### Q9: What is the honest completion estimate?

**~6–8% of a production-ready product.** The core pipeline works in a developer environment. The remaining 92–94% is documented phase-by-phase in [ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md).

### Q10: What must be true before calling it production-ready?

All items in Section 6 (Production Release Checklist) must be checked. There are no shortcuts.

---

## 8. Glossary

| Term | Definition |
|---|---|
| 1€ Filter | One Euro Filter — adaptive low-pass filter for interactive pointer smoothing (Casiez, Roussel, Vogel — CHI 2012). Two parameters: `min_cutoff` and `beta`. |
| ADR | Architecture Decision Record — a document explaining why a specific technical decision was made, with alternatives considered. |
| Clutch model | Cursor control model where an explicit gesture (FIST) releases the cursor lock, allowing hand repositioning. POINT re-engages tracking from the new hand position. Mirrors a touchpad. |
| Confidence | A 0–1 score from MediaPipe indicating how certain the hand landmark detection is. Below 0.70, the system treats the gesture as NONE. |
| Dwell | A safety mechanism: a gesture must be held for ≥3 consecutive frames before it triggers an action. Prevents transient false activations. |
| GestureEvent | A data structure containing: `{gesture_type, cursor_x, cursor_y, confidence, is_right_hand, timestamp_ms}`. Sent over TCP from Python to C++. |
| Gorilla arm | Arm and shoulder fatigue from holding limbs raised in mid-air for extended periods during gesture interaction. First documented 1983. Mitigated by the clutch model. |
| Hysteresis | A safety mechanism: transitions between gesture types (A → B) require passing through NONE first. Prevents rapid oscillation between similar poses. |
| IPC | Inter-process communication. In GestureFlow: TCP socket, localhost only, port 7878. Python sends JSON events to C++. |
| Landmark | A 3D point (x, y, z normalised to [0,1]) representing a joint or fingertip on a hand, as detected by MediaPipe Hands. 21 landmarks per hand. |
| mDNS | Multicast DNS — a protocol for zero-configuration service discovery on a local network. Used in Phase 15 for device discovery. No central server required. |
| MVP | Minimum Viable Product — the smallest set of features that constitute a usable system. For GestureFlow: reliable gesture cursor control with clutch model and safety engine. |
| ONNX | Open Neural Network Exchange — an open format for ML models. Allows training in PyTorch and inference in ONNX Runtime. Used in Phase 11. |
| Palm size | Euclidean distance from the wrist (landmark 0) to the middle finger MCP joint (landmark 9). Used as the scale normalisation factor for all gesture thresholds. |
| PWA | Progressive Web App — a web application installable from the browser. Used as the mobile file transfer receiver (Phase 18). Works on Android and iOS. |
| Quarantine directory | A dedicated folder where all received files are placed. Files are not auto-opened; users must explicitly access them. Security requirement for file transfer. |
| SendInput | The Win32 API for injecting synthetic mouse and keyboard events into the Windows OS. The only correct, UAC-aware method for global input injection. |
| SUS | System Usability Scale — a 10-question standardised usability questionnaire. Score ≥70 = "Good", ≥80 = "Excellent", <50 = "Unacceptable". |
| TOFU | Trust On First Use — a security model where a device's identity (TLS certificate fingerprint) is stored after the first successful verified connection. No certificate authority required. |
| WCAG | Web Content Accessibility Guidelines — the international standard for web accessibility. GestureFlow targets WCAG 2.1 Level AA. |
| Win32 | The Windows API — the C-language interface for operating system services on Windows. Required for SendInput, window enumeration, hotkey registration. |
| WiX | Windows Installer XML Toolset — an open-source toolchain for building Windows .msi installers. Used in Phase 25. |

---

*Document 10 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*  
*This document must be updated whenever a risk is resolved, a new risk is identified, or a prioritisation decision changes.*

---

## Plan amendment — Multimodal decisions and new risks (2026-10-30)

### Accepted product decisions
- Hand gestures remain the primary control modality.
- Gaze is limited to calibrated, smoothed pointer tracking and target positioning; no eye-blink/wink/dwell actions.
- Voice is an important explicit command layer. Initial command: “click” / “click it” at the current stable hand- or gaze-positioned target.
- Physical mouse override has pointer priority; deliberate hand control takes priority over gaze. Voice does not own or move the pointer.
- Local/offline speech recognition is required by the current privacy direction. Push-to-talk or an explicitly enabled listening session is preferred initially; no raw-audio retention or upload.

### New risk register entries
| ID | Risk | Prob | Impact | Mitigation |
|---|---|---|---|---|
| R-25 | Gaze noise or calibration drift causes pointer jitter or incorrect target positioning | HIGH | HIGH | Per-user calibration, confidence/quality gates, gaze-specific smoothing, measured hold/yield behaviour and head-movement validation |
| R-26 | Hand and gaze compete for pointer authority, producing jumps or conflicting events | MED | HIGH | Single pointer arbiter; physical mouse > active hand > gaze; explicit ownership and transition tests |
| R-27 | Background speech or false recognition causes unintended clicks | MED | VERY HIGH | Explicit listening state, local recogniser evaluation, deterministic allow-list, target freshness checks, one-shot deduplication and fail-closed behaviour |
| R-28 | Voice click executes at a stale or moving pointer target | MED | VERY HIGH | Bind target to source and timestamp; require stable target and revalidate when source changes |
| R-29 | Microphone capture creates privacy or user-trust concerns | MED | HIGH | Visible listening state, push-to-talk/explicit enable, local processing, no raw-audio persistence/upload, no speaker identification |
| R-30 | Speech engine dependency increases packaging size or degrades performance | MED | MED | Benchmark candidate local engines for accuracy, latency, CPU/RAM, licence and Windows packaging before selection |
| R-31 | Eye-blink/wink logic accidentally remains connected to action dispatch | MED | HIGH | Keep legacy examples out of active runtime; add negative tests proving blink/wink never issues actions |

### Architecture decision records
| ADR | Decision | Status |
|---|---|---|
| ADR-011 | Hand-first modality roles: hand primary, gaze pointer-only, voice explicit action layer; physical mouse overrides | ✅ Accepted 2026-10-30 |
| ADR-012 | Local, replaceable speech-recognition adapter and deterministic allow-listed commands; start with click | ✅ Accepted 2026-10-30 |
| ADR-013 | Gaze has no blink/wink/dwell action mapping; use calibrated/smoothed pointer tracking only | ✅ Accepted 2026-10-30 |

The pre-existing ADR-008/009/010 decisions (update mechanism, logging framework, model registry) retain their original identifiers. This amendment does not mark the new modalities as implemented. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) for the accepted scope and implementation gates.




---

## 5. IPC implementation decision and follow-up risks — 2026-11-03

**Decision:** Freeze the current IPC implementation for feature development and move on to the next GLIDE subsystem. The implementation on `feat/cross-platform-ipc-phase2` at `44f17e0` passed the recorded Linux and Windows regression matrix. This is a feature-branch result; it is not evidence that the implementation has been merged into `main`.

| Follow-up risk | Priority | Mitigation / exit evidence |
|---|---|---|
| Local IPC endpoint permissions may be broader than intended | High before shared-machine deployment | Verify current-user-only named-pipe security descriptor, Unix socket mode and parent-directory ownership; add negative tests for unauthorized peers |
| Parser and frame edge cases beyond current fixtures | Medium | Add fuzz/property tests for malformed JSON, invalid UTF-8, oversized and unterminated frames, replayed sequences and unexpected response envelopes |
| Timing guarantees under slow or malicious peers | Medium | Measure and test end-to-end deadlines across connect, partial read/write, timeout, cancellation and shutdown paths |
| Sustained load and tail latency are not quantified | Medium | Add reproducible throughput and p50/p95/p99 latency benchmarks, queue saturation tests and soak runs |
| Platform coverage is incomplete | High before claiming full cross-platform support | Keep macOS unvalidated until implemented; test Linux on a native X11 desktop and supported Wayland session, not only WSL |
| MSVC secure-CRT warnings remain in `IpcServer.cpp` | Low / maintenance | Replace or justify `getenv()` and `strcpy()` usage; preserve explicit bounds and rerun Windows build/tests |

The Windows test-host build emitted MSVC C4996 warnings for `getenv()` and `strcpy()` in `core/src/pipeline/IpcServer.cpp`. They did not fail the build, but should be cleaned up in a separate maintenance change. The warnings are not proof of an exploitable defect; review the actual buffer sizes and call sites before selecting replacements.

See [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md) for the exact validation record and branch boundary.
