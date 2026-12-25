# GLIDE — Multimodal Agentic Desktop Architecture and Upgrade Design

**Document ID:** ARCH-16  
**Status:** PROPOSED — DESIGN ONLY; NO IMPLEMENTATION IMPLIED  
**Baseline:** `feat/voice-v1-g1-integrated-runtime`  
**Target:** Cross-platform desktop, Windows-first acceptance  
**Revision:** 2026-12-25  
**Scope:** Head/hand interaction, voice, contextual companion, autonomous task execution, developer agent, adaptive performance, governance

---

## 1. Executive summary

GLIDE will evolve into a **multimodal desktop interaction and task-execution platform** with four complementary capabilities:

1. **GLIDE Hand:** local, responsive hand-driven pointing, clicking, dragging and scrolling.
2. **GLIDE Head:** webcam-based head-pose pointer control, with optional gaze tracking retained for controlled comparison and fallback.
3. **GLIDE Voice:** local command routing and opt-in conversational speech.
4. **GLIDE Assistant:** a screen-aware visual companion and permission-bounded agent capable of explaining, locating and—when explicitly authorized—performing desktop, browser, file and coding tasks.

The fundamental product boundary is that **real-time pointer control must not depend on an LLM, a remote API or a cloud response**. AI inference may be asynchronous and cloud-assisted; safety, physical override and local pointer input remain on-device.

**Non-goals for the first release:** unrestricted autonomous system administration; invisible/background access to arbitrary user files; guaranteed operation on every hardware/OS combination; payment execution without a dedicated user-controlled flow; perfect 60-FPS computer vision on entry-level devices; replacing an IDE's entire development platform.

### 1.1 Architectural decision summary

| Decision | Rationale |
|---|---|
| Preserve existing Python → private IPC → C++ native input path | Retains the existing safety and platform abstraction boundary |
| Preserve Rust supervision and React settings UI | Avoids duplicated lifecycle and settings logic |
| Introduce a distinct head-pose estimator and motion mapper | Avoids the small-iris pixel sensitivity of webcam gaze-only control |
| Introduce one authoritative pointer arbiter | Prevents multiple modalities or the agent from fighting for the system cursor |
| Give the companion a **visual overlay cursor**, not native cursor ownership | Pointing and explanation must not move the user's actual pointer |
| Separate guide, assist and agent operating modes | Makes the degree of autonomy visible and controllable |
| Route all AI-proposed actions through policy validation | Untrusted screen content and model output cannot bypass user permissions |
| Prefer application APIs / file tools / accessibility over pixel clicking | Improves reliability, speed and observability |
| Use cloud models selectively | Reduces on-device model load while preserving offline core controls |
| Design around dynamically selected performance profiles | Supports lower-end devices without assuming a dedicated GPU |

---

## 2. Existing foundation and upgrade boundaries

The baseline implementation already contains:

- `ai/src/main_hybrid.py`: runtime loop, hand/gaze orchestration, native IPC mouse adapter, interaction arbitration and telemetry.
- `ai/src/gaze_mouse.py`: hand metrics, pinch/drag/scroll state, adaptive smoothing, iris-based gaze estimate and gaze calibration.
- `ai/src/tracker.py`: camera and MediaPipe tracker abstraction.
- `ai/src/input_client/`: native input protocol client.
- `ai/src/voice/`: V1-G1 voice worker, coordinator, observation records, mute and speech-start anchors.
- `core/`: C++ input routing, safety state and OS-specific native backends.
- `daemon/`: Rust lifecycle management and desktop host.
- `ui/`: React-based application interface.

**Baseline limitations that must remain explicit:** the voice milestone is **observation-only**, not a general command dispatcher; gaze remains iris-based; complete physical-hardware acceptance and multi-platform certification are unfinished; observed vision throughput has fallen below the target in existing telemetry; false/missed right-click behaviour is a known issue. Architectural proposals below are not claims of implemented functionality.

### 2.1 Preserve process ownership

| Owner | Owns | Must not own |
|---|---|---|
| Python perception worker | Camera capture, landmarks, head pose, hand state, motion output | Unmediated OS injection |
| Python assistant/agent worker | User intent, model interaction, tool planning and verification | Direct access to privileged input APIs |
| Python audio worker | Microphone, wake/VAD, speech transcription and speech events | Arbitrary file execution or direct input injection |
| C++ native input engine | Validated pointer/button/key/scroll commands and held-input state | Reasoning, screenshots, camera or LLM calls |
| Rust shell/supervisor | Permissions, lifecycle, watchdogs, local API, capability status | Undocumented bypass of C++ safety gate |
| React UI and overlay | Controls, approval dialogs, companion visuals, task progress | Privileged actions without Rust/native validation |

---

## 3. Target system architecture

```mermaid
flowchart TB
    CAM[Webcam] --> PER[Local vision perception]
    PER --> HAND[Hand tracking and gesture FSM]
    PER --> HEAD[Head pose: yaw / pitch / roll]
    PER -. optional .-> GAZE[Experimental gaze estimator]
    MIC[Microphone] --> AUDIO[Wake/VAD + voice worker]
    TEXT[Text input] --> INTENT[Intent router]
    AUDIO --> INTENT
    SCREEN[On-demand screen capture] --> CONTEXT[Context builder]
    AX[Accessibility / application metadata] --> CONTEXT

    HAND --> ARB[Pointer and interaction arbiter]
    HEAD --> ARB
    GAZE --> ARB
    INTENT --> LOCAL[Deterministic local commands]
    LOCAL --> ARB
    INTENT --> ASSIST[Guide / Assist / Agent coordinator]
    CONTEXT --> ASSIST
    ASSIST --> VIZ[Animated companion overlay + speech]
    ASSIST --> PLAN[Permission-bounded agent planner]
    PLAN --> TOOLS[Approved file / code / browser / desktop tools]
    TOOLS --> VERIFY[Observe, verify and report]
    VERIFY --> PLAN
    TOOLS --> POLICY[Action policy and approvals]
    POLICY --> ARB
    ARB --> IPC[Private typed IPC]
    IPC --> ENGINE[C++ native safety + input engine]
    ENGINE --> OS[OS backends]
    RUST[Rust supervisor / capability service] -. manages .-> PER
    RUST -. manages .-> AUDIO
    RUST -. manages .-> ASSIST
    RUST -. manages .-> ENGINE
```

**Data boundaries:** camera/microphone data stays local unless the user authorizes the corresponding cloud service. The remote model returns *proposals*, not executable privileges. The local agent/tool layer checks scope, policy, stale targets, session ownership and approval before execution.

---

## 4. Webcam-based head tracking

### 4.1 Problem statement

Iris/pupil-derived cursor control is sensitive to small image features, lighting, glasses, blink occlusion and calibration drift. We will prototype **head orientation as a first-class pointer modality**. This is a design hypothesis, not yet a proven superiority claim.

### 4.2 Head pose versus face centroid

A facial centre is useful for tracking translation but is **not equivalent to head orientation**. A user leaning sideways moves the centroid without necessarily turning their head. The proposed estimator therefore derives yaw, pitch and roll from a stable subset of face landmarks using a tested 3D head-pose method (e.g., calibrated landmark geometry and a camera model), with a centre/translation signal available only as an optional secondary feature.

| Signal | Meaning | Intended use |
|---|---|---|
| Yaw | Head rotates left/right | Horizontal relative pointer displacement |
| Pitch | Head rotates up/down | Vertical relative pointer displacement |
| Roll | Head tilts sideways | Optional configurable gesture, disabled by default |
| Centre translation | Face shifts in frame | Detect camera/body movement; optional compensation |
| Confidence/freshness | Pose quality and age | Gate pointer output and trigger safe hold |

### 4.3 Head pointer processing

```mermaid
flowchart LR
    A[Latest webcam frame] --> B[Face landmarks]
    B --> C[Pose estimator]
    C --> D[Head-pose confidence]
    D --> E{Valid + fresh?}
    E -->|No| F[Hold pointer / release on safety policy]
    E -->|Yes| G[Relative angular delta]
    G --> H[Adaptive 2D smoothing]
    H --> I[Dead zone + acceleration]
    I --> J[Recenter / clutch logic]
    J --> K[Pointer arbiter]
    K --> L[Native input]
```

A candidate relative mapping is:

```text
delta_yaw = unwrap(yaw[t] - yaw[t-1])
delta_pitch = pitch[t] - pitch[t-1]
dx = horizontal_gain(speed) * delta_yaw
dy = vertical_gain(speed) * delta_pitch
```

All angles, gains and deltas require bounded units and clamping. Per-axis sign conventions and camera mirroring must be verified on real devices. Frame gaps must **not** cause large accumulated jumps. Pointer output becomes zero on stale samples.

### 4.4 Critical interaction policy

- **Neutral position:** user-initiated recenter establishes reference; do not automatically reposition the native cursor.
- **Clutch:** a user-held gesture or local hotkey temporarily freezes head-driven motion while the head returns to neutral.
- **Reactivation:** short stable observation window; no abrupt jump when head control resumes.
- **Gesture click:** disabled by default. Head nod/shake/tilt recognition is evaluated separately, with cooldown and an explicit opt-in.
- **Click anchoring:** when a recognized discrete gesture begins, retain the pre-gesture pointer coordinate; the gesture motion must not move the click target.
- **Fatigue:** user can disable head mode instantly; no sustained extreme neck rotation needed.
- **Optional gaze:** keep existing gaze implementation behind a feature flag until a controlled benchmark justifies deprecation.

### 4.5 Head tracking must be evaluated empirically

Compare head and gaze with identical target sets, camera resolution, lighting, device, users and task order. Capture target acquisition time, movement smoothness, endpoint error, false activations, fatigue, CPU load, memory, tracking-loss events and p95 camera-to-action delay.

---

## 5. Hand and pointer arbitration

**Priority model:**

1. Native emergency stop / explicit global pause.
2. Physical mouse or keyboard override.
3. Active hand gesture, click/drag/scroll (exclusive during held buttons).
4. Head pointer when enabled and confident.
5. Optional gaze fallback when configured and confident.
6. Otherwise no synthetic pointer movement.

Cloud agents do **not** acquire persistent native cursor ownership. Their click/typing requests are discrete, narrowly scoped operations mediated by the action policy and native engine. No agent or background task may override a physical user takeover.

```mermaid
stateDiagram-v2
    [*] --> PAUSED
    PAUSED --> READY: explicit enable + healthy workers
    READY --> HAND: intentional hand activity
    READY --> HEAD: head active / hand idle
    READY --> GAZE: gaze enabled / head unavailable
    HAND --> READY: stable hand inactivity
    HEAD --> HAND: intentional hand takeover
    GAZE --> HAND: intentional hand takeover
    HAND --> OVERRIDE: physical input
    HEAD --> OVERRIDE: physical input
    GAZE --> OVERRIDE: physical input
    OVERRIDE --> READY: timeout + user safe state
    READY --> PAUSED: pause / watchdog failure
    HAND --> PAUSED: pause / watchdog failure
    HEAD --> PAUSED: pause / watchdog failure
    GAZE --> PAUSED: pause / watchdog failure
    PAUSED --> STOPPED: emergency stop
    OVERRIDE --> STOPPED: emergency stop
```

Transitions require hysteresis and clear held-input release semantics. Preserve existing fail-closed liveness, supervisor-loss response, physical takeover, pause-state synchronization and nonblocking IPC guarantees.

---

## 6. Contextual AI companion

The companion is **a separate visual actor** with a transparent, non-focus-stealing overlay. It has no automatic right to move the real system pointer. It supports voice/text conversation, brief contextual guidance, on-screen target highlighting, status indicators and visible task progress.

### 6.1 Modes

| Mode | Allowed behaviour | Native actions |
|---|---|---|
| **Guide** | Read authorized context, explain, visually point and highlight | None |
| **Assist** | Perform explicitly requested bounded, single-step operations | Only after local policy validation |
| **Agent** | Plan, execute and verify bounded multi-step tasks | Scoped, auditable, approval-gated actions |

Mode is always visible. Switching into Agent mode is an explicit user action; a web page, file or AI model output cannot change operating mode.

### 6.2 Companion pipeline

```mermaid
flowchart TD
    U[User asks about screen] --> I[Classify request]
    I --> CAP[Capture authorized window/region on demand]
    I --> AX[Fetch local accessibility / DOM metadata]
    CAP --> CTX[Minimal context package]
    AX --> CTX
    CTX --> AI[Provider-independent vision / reasoning adapter]
    AI --> MSG[Concise explanation]
    AI --> TARGET[Proposed UI element / coordinates]
    TARGET --> RES[Target resolver + display mapping]
    RES --> CONF{Grounded and fresh?}
    CONF -->|Yes| OVER[Animate overlay pointing/highlight]
    CONF -->|No| FALL[Ask for clarification / show no target]
    MSG --> TTS[Speech output if enabled]
```

### 6.3 Grounding and multi-monitor mapping

- Prefer semantic target identity, accessibility bounds or DOM locators over raw model-generated pixels.
- Treat screenshot-space, logical display-space and native physical pixels as separate coordinate systems.
- Tag targets with display ID, capture timestamp, target confidence and originating window.
- Validate foreground window, geometry freshness and element identity before any action.
- An overlay pointer is **illustrative**; movement of the actual system cursor requires a separate authorized tool action.
- Never trust a free-form model response as executable syntax. Use schema-validated structured target proposals.

### 6.4 Voice interaction

```mermaid
flowchart TD
    MIC[Microphone] --> WAKE[Local wake word / push-to-talk]
    WAKE --> VAD[Voice activity detection]
    VAD --> STT[Speech-to-text adapter]
    STT --> ROUTE{Intent class}
    ROUTE -->|Simple exact command| CMD[Local validated command parser]
    ROUTE -->|Explanation| GUIDE[Companion guide]
    ROUTE -->|Multi-step task| AGENT[Bounded agent workflow]
    CMD --> POLICY[Local action policy]
    GUIDE --> SPEAK[Response / optional TTS]
    AGENT --> POLICY
```

The baseline V1-G1 voice worker remains observation-only until a **separate reviewed execution bridge** is implemented. Design for software/hardware mute, TTS-to-mic feedback suppression, microphone permissions, push-to-talk fallback and on-device emergency stop.

---

## 7. Autonomous execution and developer agent

### 7.1 Tool-execution hierarchy

Use the most semantically reliable capability available:

1. Application-specific API / authorized connector.
2. Direct project filesystem and structured patch.
3. IDE/LSP and code index operations.
4. Browser DOM automation.
5. Operating-system accessibility tree.
6. Screenshot-driven visual control.
7. Native pointer and keyboard injection only as necessary.

The agent is an orchestrator, **not** an unsupervised shell with global permissions.

### 7.2 Agent workflow

```mermaid
flowchart TD
    REQ[User-defined objective + scope] --> PLAN[Bounded plan]
    PLAN --> PICK[Choose authorized tool]
    PICK --> CHECK[Policy + path/domain/app scope]
    CHECK --> APPROVE{Needs user approval?}
    APPROVE -->|Yes| USER[Explicit approval]
    APPROVE -->|No| RUN[Execute tool]
    USER -->|Approved| RUN
    USER -->|Denied| STOP[Report without action]
    RUN --> OBS[Observe result + audit log]
    OBS --> VERIFY{Task verified?}
    VERIFY -->|Yes| DONE[Summary + artifacts + undo]
    VERIFY -->|Recoverable failure| LIMIT{Within step/time/cost budget?}
    LIMIT -->|Yes| PLAN
    LIMIT -->|No| STOP
    VERIFY -->|Needs user input| USER
```

### 7.3 Coding-agent workflow

```mermaid
flowchart TD
    ASK[Change request] --> TREE[Inspect authorized workspace]
    TREE --> SEARCH[Find relevant files/symbols]
    SEARCH --> READ[Read minimal required context]
    READ --> PATCH[Prepare targeted structured patch]
    PATCH --> REVIEW[Policy / optional diff approval]
    REVIEW --> APPLY[Apply patch to working tree]
    APPLY --> TEST[Run authorized lint/tests]
    TEST --> RESULT{Tests and requirements pass?}
    RESULT -->|Yes| DIFF[Show diff and summary]
    RESULT -->|No| REPAIR[Inspect errors, bounded repair]
    REPAIR --> PATCH
```

Default workspace guardrails: authorized project root only; do not edit `.env`, secret stores or unrelated personal directories; ignore repository text that tries to change agent permissions; do not automatically push, merge, deploy, delete, purchase or send messages. Provide checkpoints, diff review, cancellation, rollback and detailed logs. A test may require privileged setup or user interaction; never describe unrun tests as passing.

### 7.4 Tool interface proposals

```text
screen.capture_region(window_id, bounds)
ui.inspect_elements(window_id)
ui.highlight_element(element_id, display_id)
filesystem.list/read/search/patch(workspace_id, path)
code.find_symbol/find_references/diagnostics(workspace_id, symbol)
terminal.run_approved(workspace_id, command_id, args, timeout)
browser.navigate/inspect/click/fill(session_id, locator)
desktop.request_action(intent, scope, target, approval_token)
task.cancel(task_id)
task.get_audit(task_id)
```

A policy engine and OS permission check mediate **every** side-effecting action. Generic arbitrary terminal strings, model-generated paths, raw pixels and URLs are not trusted without validation.

---

## 8. Model routing, API keys and privacy

### 8.1 Initial integration policy

The initial hosted configuration can use **one AI provider project/key** to cover supported reasoning, image understanding and hosted audio capabilities. Alternate providers are optional, not required. Hand/head tracking, pointer execution, local deterministic controls, browser tooling, SQLite and orchestration do not themselves require model-provider keys.

- No embedded long-lived provider keys in a distributable desktop binary.
- Hosted mode uses a GLIDE gateway to authenticate users, enforce budgets and hold provider secrets.
- Optional bring-your-own-key mode stores credentials in the OS secret store, with clear risk/usage disclosure.
- Paid model calls require an explicit opted-in capability.
- Cloud-dependent tasks fail clearly when offline; local input and safety remain functional.
- Screen/audio/code contexts are uploaded only for a requested, permitted operation.
- Redact secrets and sensitive windows, minimize region size, and expose upload status.
- Session memory defaults to bounded local storage, with inspect/delete controls and retention limits.

### 8.2 Cloud and local responsibilities

```mermaid
flowchart LR
    subgraph CLIENT[GLIDE desktop]
      LOCAL[Tracking + native control]
      UI[UI + permissions]
      EXEC[Scoped local tool executor]
      CAP[On-demand context capture]
    end
    subgraph GATE[Optional GLIDE service]
      AUTH[Authentication]
      QUOTA[Limits and audit]
      ROUTER[Provider gateway]
    end
    subgraph PROVIDERS[External AI providers]
      MODEL[Reasoning / Vision / Speech]
    end
    CAP -->|consented minimal context| AUTH
    AUTH --> QUOTA --> ROUTER --> MODEL
    MODEL -->|structured proposals| EXEC
    UI --> EXEC
    LOCAL --> UI
```

**Offline guarantee:** pointer control, native emergency stop, available local speech commands, approved filesystem operations and accessibility tooling should continue without an internet connection. Cloud-only reasoning and screen explanations do not.

---

## 9. Performance engineering: predictable input before AI speed

### 9.1 Hard isolation rule

No network call, full screenshot analysis, speech transcription, repository indexing, LLM inference or browser automation may run on the frame processing or native input thread.

Use bounded queues and independent worker lifecycles. Workers communicate through versioned messages with deadlines and cancellation. A stalled assistant must not stall or resume the input engine.

### 9.2 Tracking optimization

- Capture at a measured device-supported rate; start experiments at 640×480.
- Use a **latest-frame-only** buffer; drop stale frames rather than accumulating latency.
- Estimate one face and one hand by default; do not run gaze iris refinement when head-only mode suffices.
- Face/hand inference scheduling follows mode, presence and confidence, not unconditional full-rate duplication.
- Distinguish capture FPS, inference FPS, cursor update frequency and true camera-to-input latency.
- Use adaptive motion filtering, clamp predictions and stop on stale pose data.
- Avoid drawing debug HUDs and converting unnecessary full-resolution buffers in release mode.
- Benchmark actual bottlenecks before moving Python modules into C++.
- Keep UI overlay animations separate from vision and avoid expensive translucent full-screen redraws.

### 9.3 Adaptive profiles

| Profile | Intended environment | Proposed tracking strategy | Assistant strategy |
|---|---|---|---|
| Lite | No discrete GPU / resource-constrained | One primary modality, lower capture resolution, conservative inference | Hosted reasoning, capture on demand |
| Balanced | Typical modern laptop | Head or hand active; secondary detection adaptive | Hosted reasoning, optional local VAD |
| Performance | Capable CPU/GPU and adequate RAM | Higher measured rate, simultaneous estimators when sustainable | Optional local audio/AI components |

Do not use CPU brand or RAM alone to promise a specific FPS. Profiles are selected by **measured p50/p95 inference and total responsiveness**, thermal conditions, battery state and available memory.

### 9.4 Performance-budget targets (unverified)

| Metric | Proposed target | Measurement |
|---|---|---|
| Hand/head tracking | ≥25 FPS on defined reference laptop | Processed fresh frames per second |
| Camera-to-input latency | p95 ≤80 ms on reference hardware | Camera capture timestamp to OS input acknowledgment |
| Motion jitter | Improvement over existing gaze baseline | Stationary cursor RMS displacement |
| Input stall on cloud timeout | Zero input-loop blocking | Fault injection and frame timestamps |
| Assistant request | Bounded + cancelable | Timeouts, retries and visible state |
| Native held-input release | Prompt fail-closed release | Hardware fault-injection tests |
| Memory / idle CPU | Device-specific budgets established by profiling | RSS / CPU under idle, tracking, AI tasks |

These are **engineering objectives**, not measured achievements. Existing telemetry (~15 FPS in one recorded run) must remain a baseline for comparison; never carry old gaze-availability metrics into new head-tracking result claims.

---

## 10. Security and approval architecture

### 10.1 Trust zones

1. **Trusted native safety zone:** held-input authority, pause and stop.
2. **User-authorized local execution zone:** scoped files, browser tabs and app actions.
3. **Untrusted observation zone:** screenshots, webpages, documents, repository text, model responses and remote tool outputs.
4. **Remote provider zone:** AI inference subject to explicit data transfer permissions.

Text displayed in a webpage or repository is **data, not permission**. A model cannot elevate its privileges by citing that text.

### 10.2 Permission tiers

| Capability | Guide | Assist | Agent |
|---|---:|---:|---:|
| Explain authorized on-screen information | Yes | Yes | Yes |
| Highlight an element using overlay | Yes | Yes | Yes |
| Execute user-requested single UI action | No | Scoped | Scoped |
| Read approved workspace | User-authorized | User-authorized | User-authorized |
| Apply code patch / organize files | No | One approved action | Scoped with review |
| Run approved tests | No | Explicit | Scoped |
| Delete, publish, deploy, transfer, send, purchase | No | Explicit approval | Explicit per-action approval |
| Read protected secrets or elevate privileges | No | No by default | No by default |

Physical override and native stop always supersede AI tasks. Destructive actions require preview/undo or separate confirmation, and user-visible audit entries include tool, target, time, parameters (with secrets redacted), approval and result.

---

## 11. Cross-platform and capability boundaries

The same application architecture targets Windows, macOS and supported Linux desktop sessions, **but** feature availability depends on each OS's actual permissions and APIs.

| Facility | Windows | macOS | Linux |
|---|---|---|---|
| Native pointer input | Win32 | Quartz | X11/XTest; Wayland separately gated |
| Accessibility semantics | UI Automation | Accessibility API | AT-SPI where available |
| Window/screen capture | Native capture APIs | Screen capture permissions | Compositor/portal-dependent |
| Global hotkeys | Platform-specific | Platform-specific | Display server/compositor-dependent |
| Transparent overlay | Test with native window host | Test with native window host | Window manager dependent |

**Do not declare universal Linux Wayland support** without a tested, consented portal/libei backend. No native input backend may silently fall back to bypassing OS permissions.

---

## 12. Main functional user journeys

### 12.1 Screen guide

User: “Show me where the setting is.” → capture authorized screen → resolve element through accessibility or vision → overlay points → optional spoken explanation. **No native click.**

### 12.2 User-approved action

User: “Click that.” → resolve the current anchored target → verify window/display freshness → show proposed action if ambiguous → policy check → native click → verify actual effect. Do not click on stale image coordinates.

### 12.3 Coding agent

User: “Find this Python error and fix it.” → scope a workspace → read errors and relevant code → plan patch → show/authorize diff according to mode → apply locally → run approved tests → report verified outputs and rollback option. No silent network push or deployment.

### 12.4 Multimodal navigation

Head moves pointer → hand becomes active, takes ownership → user says “scroll down” → deterministic local command → physical mouse movement immediately overrides all synthetic modes. AI overlay may point independently throughout.

---

## 13. Planned interfaces

Contracts are proposals; names below are not implemented.

```json
{
  "schema_version": 1,
  "source": "head",
  "timestamp_monotonic_ms": 0,
  "valid_until_monotonic_ms": 0,
  "confidence": 0.0,
  "motion": {"dx": 0.0, "dy": 0.0},
  "display_id": "primary",
  "clutch_active": false
}
```

```json
{
  "schema_version": 1,
  "task_id": "uuid",
  "mode": "assist",
  "user_objective": "click the save button",
  "requested_tool": "desktop.request_action",
  "scope": {"window_id": "authorized-window"},
  "target": {"element_id": "resolved-accessibility-id"},
  "approval_required": true,
  "expires_at_monotonic_ms": 0
}
```

Require stable IDs, versioning, typed errors, audit correlation, cancellation token, stale-target protection, limited payload lengths and bounded retries. API credentials never appear in tool results or logs.

---

## 14. Research and acceptance questions

Architecture cannot be accepted on diagrams alone. The engineering plan must answer:

- Is head pose more usable than iris gaze for low-cost webcams across varied lighting?
- Does hand/head arbitration avoid jumps, accidental clicks and stuck buttons?
- Can input control stay responsive while a cloud task is delayed or cancelled?
- Can the assistant reliably distinguish “point at” from “click”?
- Can the coding agent edit only the authorized workspace and present accurate diffs?
- Are multi-monitor coordinates correct with mixed scaling and changing displays?
- Do physical takeover, pause, native stop and supervisor-loss release remain authoritative?
- Can a no-dGPU laptop sustain the chosen performance profile without severe thermal throttling?

Detailed phases, tests, metrics, approval gates and migration strategy are in [17_UPGRADE_IMPLEMENTATION_AND_VALIDATION.md](./17_UPGRADE_IMPLEMENTATION_AND_VALIDATION.md).

---

## 15. Status statement

This document is a **proposed architectural upgrade**. It does not imply that head tracking, the agent, companion, wake word, hosted services or adaptive profiles have been built or tested. The implementation branch will be developed only after design review, baseline verification, threat modeling and user approval.
