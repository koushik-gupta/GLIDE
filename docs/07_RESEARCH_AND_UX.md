# 07 — Research and UX
## Research Findings, Formal Experiments, UX Studies, Novelty Assessment

> **Document class: research and study design baseline.** Findings, hypotheses and study protocols are not claims that formal experiments or user studies have been completed. Consult the [audit report](./GESTUREFLOW_FULL_AUDIT_REPORT.md) for evidence. Phase 0 documentation review was closed on 2026-10-28.

**Status:** 🔧 IN PROGRESS (studies planned, some findings already validated)  
**Last updated:** 2026-10-30  
**Audience:** Researchers, Designers, Product  
**Related docs:** [04_ML_AND_DATASET](./04_ML_AND_DATASET.md) · [03_GESTURE_ENGINE](./03_GESTURE_ENGINE.md)

---

## 1. Research Findings Summary

### 1.1 Hand Tracking and MediaPipe

**Source:** Lugaresi et al. (2019) "MediaPipe: A Framework for Building Perception Pipelines" — Google Research  
**Source:** Multiple comparative studies, 2022–2024

**Key findings:**
- MediaPipe Hands CPU inference: <30ms for single-hand tracking on commodity hardware
- 21 3D landmarks, normalised to [0,1], with detection confidence score
- Accuracy in controlled conditions: >95% for simple poses
- Accuracy degrades with: occlusion (fingers crossing), extreme rotation (>45°), dim lighting (<100 lux), distance >1.5m, partial hand visibility
- The newer **Tasks API** (`mediapipe.tasks.vision.GestureRecognizer`) is more stable than the legacy `solutions.hands` API

**Architectural implications:**
- MediaPipe is the correct and sufficient foundation — do not attempt to replace it with a custom model
- Environmental pre-checks at startup are necessary (camera brightness, hand distance check)
- Gesture vocabulary must be designed around poses MediaPipe handles reliably
- Avoid gestures requiring precise z-coordinate (depth) discrimination — monocular depth is noisy
- Consider migrating to the Tasks API in V2

**Confidence:** HIGH — in active use, verified in this project

---

### 1.2 The 1€ Filter

**Source:** Casiez, G., Roussel, N., Vogel, D. (2012). "1€ Filter: A Simple Speed-based Low-pass Filter for Noisy Input in Interactive Systems." *Proceedings of CHI 2012*, ACM.

**Key findings:**
- Adaptive: heavy smoothing at rest (reduces jitter at low speed), lighter smoothing during fast movement (reduces lag at high speed)
- Outperforms simple low-pass filters and is easier to tune than Kalman filters
- Two parameters: `min_cutoff` (rest smoothing) and `beta` (speed adaptation)
- Computational cost: O(1), ~10 floating-point operations — negligible

**Status:** VALIDATED — correctly implemented in `core/src/utils/SmoothingFilter`. Parameters must be user-tunable and calibrated.

---

### 1.3 Rule-Based vs. ML Gesture Classification

**Source:** Multiple HCI/gesture recognition papers, 2022–2023

**Comparison summary:**

| Dimension | Rule-Based | ML (MLP/LSTM) |
|---|---|---|
| Accuracy — controlled environment | ≥90% for simple poses | ≥90% for simple poses |
| Accuracy — user-independent test | 60–85% (varies widely) | 85–97% (with enough data) |
| Adaptation to hand angle variation | Poor | Good |
| Scalability to many gestures | Poor (exponential rule complexity) | Good |
| Temporal / dynamic gesture support | Requires explicit state code | LSTM handles naturally |
| Transparency | High | Low |
| Data requirement | Zero | ≥500 samples/class from ≥20 users |

**Architectural implication:** Rule-based for MVP; ML if EXPERIMENT A shows ≥15% improvement on user-independent data. See [ML_AND_DATASET.md](./04_ML_AND_DATASET.md).

---

### 1.4 Gorilla Arm and Interaction Fatigue

**Source:** Multiple HCI papers, 2021–2023. Original observation: Ware & Mikaelian (1983).

**Key findings:**
- Mid-air gesture interaction causes measurable arm/shoulder fatigue significantly faster than mouse interaction
- Studies report discomfort beginning at 10–15 minutes of continuous use
- The "gorilla arm" effect: holding arms at shoulder height for extended periods causes shoulder/deltoid strain
- Users find gesture interaction enjoyable and novel — but abandon it for sustained work in favour of the mouse
- Best-positioned as a specialised tool, not an all-day mouse replacement

**Architectural implications:**
1. The clutch model is mandatory — it allows the arm to drop when not actively tracking
2. The system must display a usage timer and suggest a break after 10 minutes
3. Onboarding must explicitly set expectations — gesture control is for specific contexts, not all-day work
4. Maximum recommended continuous session: 15 minutes (soft warning at 10 minutes)

**Confidence:** HIGH — validated by independent research

---

### 1.5 Absolute vs. Relative Cursor Mapping

**Source:** Literature review + analysis of 14 reference gesture mouse repositories

**Key findings:**
- **Absolute mapping:** cursor position = f(hand position in camera frame). Requires precise arm positioning to reach screen edges. Causes cursor jumps when hand re-enters frame.
- **Relative mapping (clutch):** cursor movement = f(hand delta since last clutch engage). Hand can be repositioned freely. Mirrors touchpad behaviour.
- Every mature gesture mouse implementation in the research library uses relative/clutch mapping.
- Absolute mapping causes rapid user abandonment in testing.

**Architectural implication:** The current absolute mapping in `InputRouter.cpp` is a prototype shortcut — it must be replaced with the clutch model before any user testing (Phase 5, critical path).

**Confidence:** HIGH — validated by both research and all reference implementations

---

### 1.6 Gesture Disambiguation and False Activations

**Source:** Multiple HCI papers + practical observation of the current implementation

**Key findings:**
- False activations are the #1 source of user frustration in gesture systems
- Primary causes: transient poses during natural movement; gesture transitions through ambiguous intermediate states; low-confidence detections treated as high-confidence
- Validated mitigation strategies:
  - **Confidence threshold:** reject gestures with classification confidence <0.70
  - **Dwell time:** gesture must persist for ≥3 consecutive frames (~100ms at 30fps) before triggering
  - **Cooldown:** suppress click events for 400ms after each trigger
  - **Hysteresis:** require passing through NONE state when transitioning between gestures
  - **Explicit activation:** require a wake gesture (PEACE_SIGN) before any input is processed

**Architectural implication:** The Safety Engine is not optional. The current implementation has none of these — it fires false activations constantly in real use.

---

### 1.7 Cross-Device Transfer Research

**Source:** Analysis of `aaswat0104/Gesture`, `Iamzain804/gesture-transfer`, `prutxvi/gesture-drop`, `siwalikm/Vicinity`  
**Source:** Security design research, 2023–2024

**Key findings:**
- The grab-carry-release metaphor for cross-device transfer has been prototyped in multiple research projects
- Common patterns: UDP broadcast for discovery, TCP for transfer, no security in any implementation
- Local LAN transfer must not be treated as implicitly secure — TLS 1.3 + device verification is required
- Apple AirDrop and Samsung Quick Share demonstrate that mDNS + explicit Accept/Decline is the correct UX pattern

**Architectural implication:** Cross-device transfer is an original contribution if implemented with production-quality security and formal usability evaluation. Phase 15–18.

---

### 1.8 Physical Spatial Targeting (Monocular)

**Finding:** Determining the precise 3D position of a phone using a standard monocular RGB webcam is not reliably possible without additional infrastructure.
- Monocular depth estimation (MiDAS, ZoeDepth) gives relative depth, not absolute positions with centimetre-level accuracy
- ArUco marker-based positioning (`solvePnP()`) can provide absolute 3D coordinates but requires the phone to display the marker

**Architectural implication:** Physical targeting is a Phase 19 research experiment, not V1. Device selection in V1 must be explicit (list of discovered devices). Do not promise spatial targeting to users.

---

## 2. Reference Repository Analysis

43 GitHub repositories were studied across 8 categories. All licenses verified.

### 2.1 Category Summary

| Category | Count | Best Reference |
|---|---|---|
| Core Air Mouse | 14 | `harrynoble/Gesture-Cursor` — cleanest 4-layer architecture |
| Object Manipulation | 2 | `Vin124/handy` (MIT) — best grab/resize state machine |
| Cross-Device Transfer | 4 | `aaswat0104/Gesture` (Apache 2.0) — best transfer + identity design |
| File Transfer Networking | 4 | `Iamzain804/gesture-transfer` — UDP discovery + TCP + checksum |
| ML Classification | 1 | `kinivi/hand-gesture-recognition-mediapipe` (Apache 2.0) — complete TFLite pipeline |
| Presentation/Media | 5 | `snehajadhav22/gesture-controlled-presentation` — simple mode extension |
| Zoom/Rotate | 1 | `meet-2621/gesture-canvas` — two-hand math |
| Air Drawing | 2 | `d4min/aircanvas` — optional annotation mode |

### 2.2 License Audit

| Repository | License | Usage permission |
|---|---|---|
| `Vin124/handy` | MIT | ✅ Study and inspire |
| `gokulmc/tactyle-touch` | Apache 2.0 | ✅ Study and inspire |
| `aaswat0104/Gesture` | Apache 2.0 | ✅ Study and inspire |
| `kinivi/hand-gesture-recognition-mediapipe` | Apache 2.0 | ✅ Study and inspire |
| `prutxvi/gesture-drop` | MIT | ✅ Study and inspire |
| `Jyothireddy-pula/AirXfer` | No license | ❌ Do NOT use — all rights reserved |
| `siwalikm/Vicinity` | Restricts commercial | ❌ Do NOT use without permission |

When using Apache 2.0 reference code: include the NOTICE file, preserve copyright headers, state any modifications.

---

## 3. Research Novelty Assessment

> **Rule:** Only claim novelty after researching prior work. Do not falsely claim novelty.

| Domain | Prior Work | Our Position | Potential Contribution |
|---|---|---|---|
| Webcam gesture mouse | Dozens of implementations | Not novel | None |
| 1€ filter in gesture systems | Casiez 2012, widely applied | Following established practice | None |
| Rule-based landmark classification | Standard across the field | We implement it | None |
| ML landmark classification | kinivi pipeline, multiple papers | We will experiment | Comparison study for our specific vocabulary |
| Cross-device grab-carry-release | aaswat0104, Vicinity, AirXfer | We build on prior prototypes | **Potentially: first formally evaluated, security-hardened, packaged implementation** |
| Gesture safety engine (formalised) | Not formalised as a standalone subsystem in literature | We define and formalise it | **A reusable safety engine design pattern for gesture interaction systems** |
| Formal usability evaluation of clutch-model gesture cursor | Gesture usability studies exist; clutch-specific studies less common | We evaluate our specific model | **Contributes evidence for the clutch model in gesture interaction** |
| Physical monocular phone targeting | ArUco-based approaches exist in robotics | We do not claim this | None unless Phase 19 produces validated results |

**Honest research position:** The primary contribution of this project is the **engineering of a production-quality gesture interaction system** with formal safety architecture, calibration, and usability evaluation — not a novel algorithm. This is a valid and useful contribution to applied HCI engineering.

---

## 4. Formal Experiments

### EXPERIMENT A — Rule-Based vs. ML Gesture Classifier

**Phase:** 11–12  
**Hypothesis:** An MLP classifier trained on user-independent Phase 10 data will outperform the rule-based classifier by ≥15% absolute accuracy on the held-out test set.

**Method:**
- Independent variable: classifier type (rule-based vs. MLP)
- Dependent variables: per-class accuracy, overall accuracy, false positive rate, inference latency
- Evaluation set: Phase 10 dataset, participants 18–20 (user-independent test split — never seen during training)
- Statistical test: McNemar's test on paired per-frame predictions (correct/incorrect for each frame)

**Reporting:**
- Confusion matrix for each classifier
- Per-class precision, recall, F1
- Statistical significance: McNemar's χ² and p-value

**Decision rule:**
- ML wins by ≥15% AND p < 0.05 → Replace rule-based in production
- ML wins by <15% OR p ≥ 0.05 → Retain rule-based (simpler, more transparent)

---

### EXPERIMENT B — Clutch Model vs. Absolute Cursor Mapping

**Phase:** 5 (baseline with absolute mapping) + 6 (comparison with clutch model)  
**Hypothesis:** The clutch model results in significantly lower fatigue (Borg score) and fewer overshooting errors than absolute mapping, at equivalent task completion time.

**Design:** Within-subjects, counterbalanced order (8 participants: 4 do absolute first, 4 do clutch first)

**Tasks:**
1. Click 10 targets of varying sizes (ISO 9241-9 pointing task)
2. Scroll through a 1000-line document to the bottom
3. 15-minute free navigation of a web browser

**Measures:**
- Task completion time (per task)
- Number of overshooting errors (cursor passes target without clicking)
- Borg CR10 fatigue at 5, 10, 15 minutes
- Subjective preference (7-point Likert: "Which mode did you prefer?")

**Statistical test:** Wilcoxon signed-rank test (non-parametric, within-subjects, small N)

---

### EXPERIMENT C — Gesture Vocabulary Size vs. Learning Curve

**Phase:** 9  
**Hypothesis:** Users learning a 4-gesture vocabulary will achieve stable performance faster (lower error rate after 5 minutes) than users learning an 8-gesture vocabulary.

**Design:** Between-subjects (10 participants: 5 learn 4 gestures, 5 learn 8 gestures)

**Vocabulary A (4 gestures):** POINT, PINCH, TWO_FINGER_SCROLL, FIST  
**Vocabulary B (8 gestures):** Above + PEACE_SIGN, THREE_FINGER_SWIPE, THUMBS_UP, THUMBS_DOWN

**Measure:** Error rate (wrong gesture or no gesture when prompted) at 1, 5, 10 minutes

**Decision criterion:** If 4-gesture vocabulary performs significantly faster without meaningful capability loss → consider offering a "simple mode" preset for new users.

---

### EXPERIMENT D — Gesture File Transfer vs. Manual Methods

**Phase:** 17–18 (after transfer feature is built)  
**Hypothesis:** Gesture-triggered file transfer (grab-carry-release) completes transfer initiation in comparable time to conventional methods (USB, email, AirDrop/Quick Share) while being rated significantly higher for naturalness and intuitiveness.

**Design:** Within-subjects, 4 conditions, counterbalanced order (10 participants)

**Conditions:**
1. GestureFlow grab-carry-release
2. USB cable drag-and-drop
3. Email attachment
4. System share sheet (AirDrop / Quick Share)

**Task:** Transfer a specific file to a specific device, 5 repetitions per condition

**Measures:**
- Time from "start" signal to file appearing on target device
- Error rate (wrong file, wrong device, cancelled transfer)
- NASA-TLX workload (6-dimension questionnaire)
- Naturalness rating (7-point Likert)

---

### EXPERIMENT E — Physical Phone Targeting Accuracy (ArUco)

**Phase:** 19 (Research Prototype only)  
**Hypothesis:** ArUco-marker-based phone targeting achieves <10cm position accuracy at 1m camera-to-phone distance.

**Method:**
- Phone displays a 10×10cm ArUco marker on screen
- Laptop camera (standard 1080p integrated webcam) positioned at 0.5m, 1m, 1.5m from phone
- 20 estimates per distance
- Position error computed as Euclidean distance from ground truth

**Decision criterion:** If median error <10cm at 1m → Phase 19 continues; invest in V2 spatial targeting. Otherwise → abandon spatial targeting; retain explicit device list selection.

---

## 5. UX Studies

### Study 1 — Learning Curve Benchmark

**Phase:** 6  
**Participants:** 10 first-time users (no prior experience with gesture interfaces)  
**Design:** Within-subjects (each participant also does the mouse condition)  
**Counterbalancing:** 5 participants start with gesture, 5 start with mouse  

**Tasks:**
- T1: Move cursor from the leftmost to the rightmost side of the screen
- T2: Click the "Test Click" button that appears at a random position
- T3: Scroll a long document to reach the word "FINISH" at the bottom
- T4: Drag a file icon from the desktop to the trash

**Measures:**
- Time to complete each task (seconds)
- Number of false activations during task
- Number of retries required
- Borg CR10 perceived exertion after 10 minutes
- SUS questionnaire after the gesture condition

**Acceptance criteria:**
- Gesture control reaches ≥70% of mouse speed for T1–T3 within 10 minutes of practice
- SUS score ≥60 after first exposure

---

### Study 2 — False Activation Rate Measurement

**Phase:** 6 (after Safety Engine is implemented)  
**Method:** Observer records all gesture events during a 15-minute free-use session. Each event is classified as: intentional (matches user's stated intention) or false activation (no corresponding intention).

**Acceptance criteria:** False activation rate <5% in Phase 6; <2% in final V1.

---

### Study 3 — Fatigue Assessment (Borg CR10)

**Phase:** 22  
**Participants:** 8 participants  
**Protocol:** 20-minute continuous gesture cursor use session (web browsing + file navigation tasks). No breaks unless participant requests.  
**Measure:** Borg CR10 rating at 5, 10, 15, 20 minutes.

**Borg CR10 Scale Reference:**
| Score | Description |
|---|---|
| 0 | Nothing at all |
| 1 | Very weak |
| 2 | Weak |
| 3 | Moderate |
| 4 | Somewhat strong |
| 5 | Strong |
| 7 | Very strong |
| 10 | Maximal |

**Acceptance criteria:** Mean Borg score ≤4 ("somewhat strong") at 20 minutes with the clutch model.

**Expected finding (hypothesis):** Fatigue will be lower than absolute mapping but higher than conventional mouse. The clutch model should keep it below 4 at 20 minutes.

---

### SUS Questionnaire (Standard Items)

Administer after the gesture condition in Studies 1 and 2:

1. I think that I would like to use this system frequently.
2. I found the system unnecessarily complex.
3. I thought the system was easy to use.
4. I think that I would need the support of a technical person to use this system.
5. I found the various functions in this system were well integrated.
6. I thought there was too much inconsistency in this system.
7. I would imagine that most people would learn to use this system very quickly.
8. I found the system very cumbersome to use.
9. I felt very confident using the system.
10. I needed to learn a lot of things before I could get going with this system.

Score: Items 1,3,5,7,9 → (response-1)×2.5; Items 2,4,6,8,10 → (5-response)×2.5; Sum = SUS score (0–100).

**Benchmarks:** ≥70 = "Good", ≥80 = "Excellent", <50 = "Unacceptable"

---

*Document 07 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*

---

## Plan amendment — Gaze pointer and voice-command research (2026-10-30)

The interaction study plan must now evaluate the intended **hand-first, gaze-pointer, voice-action** model. Existing hand-gesture experiments (classifier comparison, clutch, gesture vocabulary, transfer) remain relevant and are not removed.

### New research questions
- Can webcam gaze provide sufficiently stable pointer positioning after per-user calibration and smoothing, including head movement, ordinary blinking, glasses/glare, different screen sizes and display scaling?
- Does explicit voice confirmation at a gaze- or hand-positioned target improve task completion or reduce hand effort without increasing accidental actions?
- Which local/offline speech recogniser performs best for a small command vocabulary across supported microphones, accents, room noise and background speech?
- Does source arbitration (physical mouse > active hand > gaze) behave predictably and avoid cursor jumps or stale target activation?

### New pilot study: gaze and voice interaction
Measure gaze median/p90 pointing error, within-target precision/jitter, tracking loss/recovery, calibration time, head-pose sensitivity and pointer-source transitions. Separately measure voice command precision/recall, false activation rate on negative speech/background audio, missed-command rate, command-to-action latency, duplicate-action rate, CPU/RAM and microphone failure recovery.

Test at least these conditions: hand-only, gaze pointer without action, gaze + “click”, hand point + “click”, ordinary conversation near the microphone, background media, ambiguous phrases, repeated “click” utterances, target movement during speech, physical mouse override, and microphone disconnect. Include a negative trial for natural blink/wink: it must never trigger an action.

Do not decide numeric thresholds before collecting pilot baselines. Report participants, hardware, microphone, lighting, display resolution/scaling, room-noise context, raw counts, confidence intervals where appropriate, and all unverified conditions. Do not record/store raw voice samples for this product evaluation unless a separate consent and retention protocol is approved; prefer local ephemeral processing and aggregate outcome metrics.

Voice recognition quality and gaze pointing quality are independent metrics. A good recogniser cannot compensate for an unstable gaze target, and a good gaze estimate cannot justify an action without an explicit command. See [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md).

