# GLIDE — Upgrade Implementation, Validation and Rollout Plan

**Document ID:** ARCH-17  
**Status:** PROPOSED / READ-ONLY PLANNING  
**Baseline branch:** `feat/voice-v1-g1-integrated-runtime`  
**Architecture:** [16_MULTIMODAL_AGENTIC_UPGRADE_ARCHITECTURE.md](./16_MULTIMODAL_AGENTIC_UPGRADE_ARCHITECTURE.md)  
**Revision:** 2026-12-25

---

## 1. Purpose and change policy

This plan translates the multimodal-agentic target architecture into a **reviewable, incremental, cross-platform engineering program**. The current change is **documentation only**. It does not authorize code edits, workflow modifications, dependency installation, automated desktop operation or a merge into any existing branch.

Every implementation phase must use a separate feature branch from a verified integration baseline, carry automated tests, identify risk and rollback criteria, and preserve native input safety. Existing worktree and Git changes must not be overwritten by an AI agent without explicit user approval.

## 2. Existing code integration map

| Existing module | Proposed upgrade | Preservation rule |
|---|---|---|
| `ai/src/tracker.py` | Reusable camera/face/hand samples, head estimation scheduling | One camera acquisition owner; avoid duplicate pipelines |
| `ai/src/gaze_mouse.py` | Keep hand FSM; isolate optional iris gaze; reuse smoothing primitives selectively | Do not regress pinch/drag release and physical override |
| `ai/src/main_hybrid.py` | Replace hardwired hand/gaze decisions with a modality arbiter | Preserve IPC-only production output and liveness guarantees |
| `ai/src/input_client/` | Bounded validated intents and native cursor synchronization | No direct AI or voice access to raw privileged IPC |
| `ai/src/voice/` | Typed transcript → intent bridge, preserving isolated capture | V1-G1 remains observation-only until new policy gate is tested |
| `core/` | Optional action types, acknowledgement and native safety extensions | No remote-origin path bypasses C++ authority |
| `daemon/` | Supervise assistant worker and expose permission/capability state | Shutdown and supervisor loss release held inputs |
| `ui/` | Companion overlay, task panel, approval dialogs, resource profiles | UI never directly injects native input |
| `docs/` | Architecture decision records, evidence, support matrix | Claims must distinguish proposed, tested and accepted |

### 2.1 First design verification tasks

Before feature work, verify current branch heads, actual dependencies, supported build targets, voice-worker tests, native input contract and current CI status. The cross-platform design document may describe capabilities planned rather than fully accepted; implementation claims must come from checked code and test evidence.

---

## 3. Implementation phases and exit gates

### Phase 0 — Consolidate and baseline

**Objective:** establish a reproducible starting point.

- Choose the integration branch based on verified features and commits, not branch naming.
- Resolve differences between current `main`, IPC Phase 2 and voice integration.
- Record Python/C++/Rust dependency versions and platform-specific permission requirements.
- Re-run available tests locally and record exact commands, environment and results.
- Profile camera capture, face inference, hand inference, logic, IPC and display feedback separately.
- Reproduce and isolate the known false/missed right-click behaviour.

**Exit gate:** reference builds, automated tests and key defects documented; native pause/stop and held-input release verified on the target Windows test machine.

### Phase 1 — Head tracking prototype (no system input by default)

**Objective:** compare head pose to the existing iris gaze estimator without changing live cursor ownership.

- Add isolated estimator for yaw, pitch, roll, confidence and freshness.
- Implement absolute and relative mapping as benchmarkable alternatives.
- Implement dead zone, clutch/recenter, activity threshold, sampling-gap protection and bounded smoothing.
- Write deterministic synthetic motion traces and tests for drift, reacquisition and loss.
- Capture real headset-free webcam traces under lighting and distance changes.
- Gate all prototype output behind a debug overlay; do not inject into the OS yet.

**Exit gate:** measured stable orientation, no infinite/NaN movement, no jump on reacquisition, and an evidence-backed mapping selection.

### Phase 2 — Pointer arbitration and local command mode

**Objective:** add head as a safely switchable modality.

- Introduce one explicit, versioned modality arbiter.
- Encode priority: emergency stop > physical takeover > hand > head > optional gaze.
- Keep native hold/release state authoritative and synchronize pause epochs.
- Implement recenter/clutch and optional local voice controls.
- Add transition tests: hand→head, head→hand, physical takeover, camera loss, supervised worker loss, pause during drag.
- Keep head nod/shake clicking disabled until a separate false-positive study.

**Exit gate:** no stuck input, no involuntary large cursor jump across mode switches; physical override always takes priority.

### Phase 3 — Companion overlay and screen context

**Objective:** show a distinct visual guide without taking over the real system cursor.

- Build click-through overlay, animated indicator and progress/status components.
- Capture the foreground window or user-selected region only on demand.
- Add OS capability adapters for UI Automation / macOS Accessibility / AT-SPI where supported.
- Implement semantic target matching and coordinate conversion with display ID and expiry.
- Never use an LLM's pixel response directly as an actionable native input.
- Add guide-mode explanations and optional TTS.

**Exit gate:** accurate overlays on primary and mixed-DPI multi-monitor arrangements; overlay does not steal focus or degrade tracking.

### Phase 4 — Voice intent and model-provider gateway

**Objective:** support local commands and optional hosted natural-language assistance.

- Evolve the observation-only voice sidecar via a separate, reviewed transcript dispatcher.
- Implement a local command grammar for pause/resume/recenter/scroll/click with explicit action-context checks.
- Add provider-independent interface for text, vision, transcription and speech output.
- Use backend-held API keys for managed releases; support clear user consent and per-provider cost limits.
- Implement mute, TTS lockout and predictable session termination.
- Enforce local/cloud feature differentiation and clear offline behaviour.

**Exit gate:** no voice worker can directly inject input; privacy controls, consent and command policy are tested; voice failure cannot stall tracking.

### Phase 5 — Read-only assistant and target resolver

**Objective:** understand the screen and guide the user.

- Combine screenshot crops with sanitized accessibility metadata.
- Limit context to approved windows, appropriate size and task-specific details.
- Introduce typed target proposals: element identity, window, display, timestamp, confidence and expiry.
- Implement explicit `point` operation using the overlay only.
- Use structured validation to reject malicious or malformed model outputs.
- Expose source of screen context, request log and clear cancellation.

**Exit gate:** guides correctly identify elements in a representative multi-app benchmark; no side effects in Guide Mode.

### Phase 6 — Assist mode: bounded actions

**Objective:** execute single user-approved actions.

- Add policy-checked tool registry for browser, accessibility, filesystem and native fallback.
- Verify target freshness and session ownership immediately before action.
- Distinguish “show/point” from “click/activate.”
- Log outcomes, errors and undo information.
- Handle denial, timeout and stale screen state without executing fallback clicks blindly.

**Exit gate:** negative permission tests pass; authorization applies to the exact action, target and current window; physical takeover cancels any pending native injection.

### Phase 7 — Agent mode: multi-step tasks

**Objective:** autonomous but bounded planning and execution.

- Add task planner, budget/step/time limits, checkpoint state and cancellation.
- Prefer semantic APIs, direct file tools, browser DOM and OS accessibility before screenshot-driven input.
- Add tool call schemas, allowlists and approval gates for destructive/external operations.
- Implement observe→verify→repair with bounded retries and precise run logs.
- Add security tests for prompt injection from webpages, code comments and documents.

**Exit gate:** end-to-end tasks complete or fail safely; the agent accurately reports actual tool results and never claims unperformed work.

### Phase 8 — Developer agent

**Objective:** edit source code in an explicitly selected workspace.

- Use file search, symbol indexes, LSP diagnostics and targeted context selection.
- Produce structured patches with precondition hashes.
- Show diffs and request approval according to user setting/risk.
- Run allowlisted tests in the workspace with resource/time limits.
- Provide Git checkpoints, local undo and per-file change history.
- Guard `.env`, keys, system files, Git remotes and deployment credentials.
- Require separate approval for network pushes, publishing, installations and arbitrary shell commands.

**Exit gate:** coding tasks verified by actual local test output; no cross-workspace edits or unauthorized process execution.

### Phase 9 — Adaptive resource management and release readiness

**Objective:** improve performance and validate supported hardware.

- Implement measured profiles: Lite, Balanced and Performance.
- Start with lower-resolution camera input, maximum one hand and one face, and adaptive modality scheduling.
- Use latest-frame buffering and discard stale camera frames.
- Quantify CPU, RSS, GPU, thermals, power, network and interactive responsiveness.
- Capture user/device permissions, fallback behaviour and regression results in a support matrix.
- Test signed packaging, upgrades, uninstall and crash recovery.

**Exit gate:** publish honest hardware requirements and per-platform feature matrix based on empirical results.

---

## 4. Resource scheduler specification

```mermaid
flowchart TD
    START[Session start] --> BENCH[Short local capability benchmark]
    BENCH --> PROFILE[Select Lite / Balanced / Performance]
    PROFILE --> STATE{Current activity}
    STATE -->|Idle| IDLE[Stop remote sessions; reduce local inference]
    STATE -->|Head pointing| HEAD[Full head; low-duty hand presence]
    STATE -->|Hand gesture| HAND[Full hand; suppress unnecessary gaze]
    STATE -->|Assistant task| AI[Asynchronous AI / tools]
    AI --> TRACK[Keep native safety + selected local tracking responsive]
    HEAD --> WATCH[Observe p95 latency, battery, heat, memory]
    HAND --> WATCH
    TRACK --> WATCH
    WATCH --> DEG{Budget exceeded?}
    DEG -->|Yes| DOWN[Lower resolution / inference duty]
    DEG -->|No| STATE
    DOWN --> STATE
```

The resource scheduler cannot compromise prompt emergency stop, held-input release or user-requested pause to save CPU. Low-power mode must never silently disable a modality on which a physically dependent user relies, without visible state and an accessible fallback.

### 4.1 Queue and scheduling rules

- Camera capture owns one replaceable latest-frame slot; consumers do not maintain unbounded frame FIFOs.
- Audio processing runs in separate worker(s) with bounded frame queues.
- AI context capture and screenshot encoding use asynchronous and memory-bounded jobs.
- Agent steps have timeouts and cancellation tokens; external provider outages don't block the input engine.
- C++ input queue coalesces pointer movements only; it must not silently drop discrete button release and emergency events.
- Overlay renders asynchronously and may reduce animation detail under load without altering input state.
- On device sleep/wake, camera unplug, display reconfiguration, lost permission or crashed worker, input release and safe rearm remain mandatory.

---

## 5. API and secrets strategy

**Minimum model-provider credential for initial hosted prototype:** one provider API project/key if its selected models cover text/vision and speech; otherwise additional service credentials may be introduced by deliberate design. Local hand/head, deterministic voice grammar, file operations, browser automation, OS accessibility and native input require no AI keys.

Production introduces separate infrastructure credentials as applicable: user authentication, gateway deployment, billing/quotas, encryption/key management and optional provider-specific TTS or transcription. Counts are not fixed independently of the chosen deployment.

```mermaid
sequenceDiagram
    actor User
    participant Desktop as GLIDE Desktop
    participant Gateway as Authenticated GLIDE Gateway
    participant AI as AI Provider
    User->>Desktop: Ask contextual question
    Desktop->>Desktop: Request screen/audio permission + minimize content
    Desktop->>Gateway: Authenticated task + approved minimal context
    Gateway->>Gateway: Quota, policy, key management
    Gateway->>AI: Provider request using server key
    AI-->>Gateway: Structured response
    Gateway-->>Desktop: Sanitized response
    Desktop->>Desktop: Resolve target / local policy
    Desktop-->>User: Explain, point or ask approval
```

Do not commit `.env` files, raw tokens, credentials or user screenshots to source control. Redact secrets in logs. Local BYOK keys must use the OS secret store; public releases must not embed a shared production key.

---

## 6. Benchmark plan and experimental reproducibility

### 6.1 Test profiles and workloads

Run on at least one no-dGPU entry-level Windows laptop, one mid-range Windows laptop and one more capable device. Include alternate webcam resolutions, normal/dim lighting, glasses where participants consent, one/two displays and mixed DPI. Extend to macOS/Linux only after their backends are runnable and user-permission requirements are documented.

| Experiment | Setup | Measurements |
|---|---|---|
| Idle footprint | All optional features disabled; 5 minutes idle | CPU%, RSS MB, GPU use, battery drain |
| Head tracking | Static, controlled yaw/pitch, recenter and loss | RMS jitter, cursor delta, loss %, reacquire jumps |
| Hand tracking | Pointer, pinch, right-click, drag, scroll | False/missed gestures, completion rate, delay |
| Modality arbitration | Hand/head/physical input switching | Ownership errors, transitions, stuck buttons |
| Responsiveness | 5-minute active session | Capture/inference/logic/IPC p50/p95/p99, fresh FPS |
| Cloud disruption | Delay/reject model requests, disconnect internet | Native loop stalls, recovery, user feedback |
| Screen grounding | Multiple application UIs, resolutions and monitors | Target identity accuracy, coordinate error |
| Browser agent | Bounded scripted tasks | Success %, wrong action %, tool calls and duration |
| Coding agent | Scoped repository tasks with expected tests | Patch quality, test success, unintended edits |
| Security | Malicious web page/code prompt, restricted path | Policy bypasses, scope leaks, approval correctness |
| Extended use | 15–30 min with consent | Fatigue feedback, unintended actions, thermal state |

### 6.2 Mandatory telemetry fields

```text
session_id, device_profile, platform, os_version,
camera_resolution, capture_t, inference_start_t, inference_end_t,
input_intent_t, native_ack_t, display_id,
modality, tracker_confidence, stale_frame_flag,
pointer_dx, pointer_dy, gesture_state,
cpu_percent, process_rss_mb, gpu_utilization_optional,
agent_task_id_optional, tool_name_optional, tool_duration_ms_optional,
approval_state_optional, outcome_optional
```

Keep personally identifying content and raw screenshots **out of default telemetry**; make raw recording a separate opt-in debug workflow. Use monotonic clocks for local latency calculations and identify whether the native acknowledgment is a protocol acceptance or measured OS effect.

### 6.3 Acceptance mathematics

- **Processed FPS** = valid fresh processed frames / elapsed time.
- **Latency p95** = 95th percentile of valid capture-to-verified-input timing samples; report unavailable if true OS effect cannot be observed.
- **Jitter** = RMS deviation of pointer positions during a stationary target task; report sample count.
- **Target error** = distance between selected target centre and actual resulting pointer/click position.
- **Gesture precision** = true activated gestures / all activated gestures against hand-labelled intent.
- **Gesture recall** = correctly activated intended gestures / all intended gestures.
- **Task success** = completed and verified tasks / all attempted tasks, with fixed task definitions.
- **Latency overhead** = paired sample distributions; do not subtract unrelated percentile values.
- **Resource consumption** = median and p95 load with hardware and power state stated.

Do not mix software assertion counts with hardware acceptance, or equate gaze/head availability with ground-truth pointing accuracy. Historical CSV telemetry and synthetic voice microbenchmarks remain specific to their recorded configuration and cannot certify new features.

### 6.4 Baseline reports required per change

Every performance PR should include: source commit, exact commands, OS, CPU/RAM/GPU, webcam type, input resolution, benchmark duration, number of samples, environment conditions, raw metrics, statistical summary, test status and known limitations. Performance improvement must be derived from comparable before/after runs.

---

## 7. Failure response and safety testing

```mermaid
flowchart TD
    HEALTH{Health or permission loss?}
    HEALTH -->|Camera stale| STOP[Stop synthetic pointer movement]
    HEALTH -->|Worker dies| STOP
    HEALTH -->|Physical override| STOP
    HEALTH -->|Emergency hotkey| RELEASE[Release held input + latch stop]
    STOP --> RELEASE
    RELEASE --> USER[Show status and safe recovery requirements]
    USER --> ARM{Explicit safe rearm satisfied?}
    ARM -->|No| RELEASE
    ARM -->|Yes| READY[Return to ready without cursor jump]
```

**Must-pass safety scenarios:** camera unplug mid-drag; model produces NaN; worker loss mid-click; OS input rejection; physical mouse movement during head control; modal desktop permission prompt; display disappears; window changes between screenshot and action; model suggests destructive command; malicious webpage claims permission to run tools; agent requests secrets; user says stop while remote request is in-flight.

Model, assistant and UI processes cannot override native emergency-stop state. A “stop” spoken command is helpful but not the sole emergency mechanism.

---

## 8. Feature acceptance matrix

| Feature | Software tests | Hardware acceptance | Product status before acceptance |
|---|---|---|---|
| Head pose estimator | Synthetic pose + invalid inputs | Controlled real-webcam calibration | Experimental |
| Head pointer | Motion bounds, deadband, loss | Target selection and fatigue | Experimental |
| Hand/head arbitration | State transition + release | Physical overrides and handoff | Experimental |
| Companion overlay | UI coordinate and focus tests | Multi-monitor DPI and window focus | Experimental |
| Read-only screen guide | Schema and target resolution | Real application benchmark | Preview |
| Voice direct commands | Grammar, mute and safety | Microphone/environment tests | Preview |
| AI single-action assistant | Policy and validation | User-scoped app actions | Preview |
| Autonomous task agent | Mock tools and negative tests | Reproducible sandbox task trials | Preview |
| Coding agent | Patch and workspace-scope tests | Actual repo/test runner evaluation | Preview |
| Cross-platform deployment | Platform CI | Permission and device tests per OS | Not universally supported |

---

## 9. Release scope and milestones

**Milestone A — Useful core:** safe hand/head cursor switching and reliable native safety on Windows.

**Milestone B — Contextual companion:** on-demand screen explanation, distinct animated pointer, no agentic side effects.

**Milestone C — Assistant:** approved single actions, local voice commands and clear undo/audit.

**Milestone D — Developer agent:** authorized workspace editing, diffs, tests, cancellation and rollback.

**Milestone E — General task agent:** bounded browser/desktop workflows with approvals and verified outcomes.

**Milestone F — Broader platform readiness:** device profiles, support matrix, signed installers and documented OS limitations.

Do not promote Milestone E over Milestone A: autonomous capabilities depend on trusted local controls, reliable permission boundaries and accurate screen mapping.

---

## 10. Design-review checklist

- [ ] Confirm chosen integration baseline and source branch history.
- [ ] Inspect actual camera and model ownership to avoid duplicate inference.
- [ ] Approve head-pose coordinate conventions and clutch user experience.
- [ ] Preserve the native safety state machine and explicit physical override.
- [ ] Decide default privacy/data-retention posture and on-demand capture rules.
- [ ] Choose provider interface and hosted API credential custody.
- [ ] Define exact permissions and approval conditions for Guide/Assist/Agent.
- [ ] Define agent task timeout, cancellation and recovery semantics.
- [ ] Design overlay implementation for windows, macOS and supported Linux environments.
- [ ] Establish actual low-end device baseline before claiming smooth performance.
- [ ] Obtain review approval for any implementation or dependency changes.

**This document is a plan. No feature implementation or empirical acceptance is represented by its publication.**
