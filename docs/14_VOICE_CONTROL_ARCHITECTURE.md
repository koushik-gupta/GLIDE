# 14 — GLIDE Adaptive Voice Control: Implementation Specification

**Status:** APPROVED ARCHITECTURE; IMPLEMENTATION NOT STARTED  
**Document:** 14 — Adaptive Voice Control  
**Baseline:** Argon-reviewed Document 16 v0.2, consolidated for implementation  
**Last updated:** 2026-11-05  
**Audience:** Developers, QA, project maintainers  
**Related docs:** [00_INDEX.md](./00_INDEX.md) · [02_SYSTEM_ARCHITECTURE.md](./02_SYSTEM_ARCHITECTURE.md) · [08_ENGINEERING_QUALITY.md](./08_ENGINEERING_QUALITY.md) · [09_ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md) · [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) · [12_CROSS_PLATFORM_ARCHITECTURE.md](./12_CROSS_PLATFORM_ARCHITECTURE.md) · [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md)

---

## 1. Decision and implementation authorization

GLIDE will add local, context-aware voice commands as a cooperative input modality alongside hand gestures and gaze pointer tracking. Voice is an explicit command interface; it is not a speech-to-keyboard macro system and must not create a parallel native input pipeline.

**Architecture decision:** Document 16 v0.2 is accepted as the voice architecture baseline, with the implementation boundaries and delivery gates consolidated here.

**Authorized starting point: integrated V1-G1 bring-up.** Start the existing hand/gaze vision-interaction runtime and the supervised voice runtime together as one GLIDE session. Voice uses continuously active microphone capture with VAD-based speech detection from application startup; push-to-talk is not the default interaction model. A visible mute control must let the user immediately disable microphone capture. G1 connects the voice event stream to the existing interaction process for observation and integration testing, but performs **zero operating-system or application actions**. We will improve cross-modality coordination, arbitration and conflict resolution in later groups; this does not authorize independent action dispatch by either modality.

This is an architecture and implementation plan, not evidence that voice functionality has already been implemented or hardware-validated.

### 1.1 Repository and branch boundary

- Repository: `koushik-gupta/GLIDE`.
- This documentation is maintained on `main`.
- Voice implementation work is to start from the current validated integration line, `feat/cross-platform-ipc-phase2`, after confirming the branch is up to date.
- The existing C++ InputRouter / IpcServer and Python InputClient session remain the only native input route.
- Adding this document to `main` does not mean the IPC implementation or voice implementation has been merged into `main`.

Before creating the voice implementation branch, sync the validated integration branch and preserve unrelated working-tree changes. Do not force-push or rewrite shared branch history.

## 2. Goals and non-goals

### 2.1 Goals

- Provide always-available local voice input after GLIDE starts, with VAD-based speech detection and a clearly visible, immediately accessible mute state.
- Run microphone capture, VAD and STT in a separately supervised worker while starting it alongside the vision/interaction runtime.
- Reuse GLIDE's existing modality arbitration, safety state, InputClient and C++ InputRouter.
- Resolve contextual commands against cached application/runtime state and a speech-start snapshot.
- Fail closed on uncertain recognition, stale context, IPC loss, supervisor failure or physical override.
- Report only the level of completion actually observed.
- Deliver capabilities incrementally, with automated and physical acceptance gates.

### 2.2 V1 scope

V1 is delivered in seven gated groups. The initial command grammar is English, with Indian-English accent tolerance explicitly measured during G1. Microphone capture starts with the GLIDE session unless the user has muted it.

| Domain | V1 capability (enabled only in its group) |
|---|---|
| Listening | Automatic microphone startup with GLIDE; continuous VAD-based speech detection; visible immediate software mute; hardware mute awareness where available |
| GLIDE safety | Pause, resume, emergency-stop request, contextual stop/cancel |
| Pointer | Left click, double-click, guarded explicit right-click, bounded directional cursor steps |
| Scroll | Bounded scroll-up/down lease and stop-scrolling |
| Media | Directional play/pause/stop/next/previous via GSMTC and reconciled browser state; scalar volume/mute via Core Audio |
| Browser | Chrome/Edge tabs and navigation through MV3 extension + Native Messaging host |
| Window/app | Minimize, maximize, restore, switch to and launch allowlisted applications |

### 2.3 Explicitly deferred

- Free-form dictation / arbitrary text entry.
- Voice-driven close-active-window.
- Multi-step compound plans and open-ended agentic execution.
- Arbitrary shell, PowerShell, CMD or executable invocation.
- File deletion, OS shutdown, purchase/form submission.
- Generic UI Automation control targeting such as “click the Save button”.
- Persisting raw microphone audio by default. (Live microphone monitoring for VAD is distinct from recording/persisting audio.)
- Wake-word activation; V1 uses application-session listening with explicit mute control, not a wake word.
- Speaker biometric identification.
- V1 Firefox/Safari adapters and non-Windows native voice adapters.
- Voice-driven gesture sensitivity or gaze calibration.

No V2 capability is to be implemented until all V1 groups pass their defined acceptance gates.

## 3. Non-negotiable architecture

### 3.1 Process topology

**Process A — Rust daemon and EngineSupervisor**
- Supervises the native C++ engine, Python interaction worker and separate Python voice worker.
- Starts, monitors and reaps the voice worker.
- Relays mute, listening status and TTS-suppression control.
- Applies bounded restart/backoff policy and disables voice independently if its worker repeatedly fails.

**Process B — Python vision and interaction process**
- Existing `main_hybrid.py` and `HybridOrchestrator`.
- Owns hand, gaze, pointer arbitration and the single active `InputClient`.
- Hosts `VoiceCoordinator`, context snapshots, speech-start anchors, intent resolution, policy, semantic adapters and verification.
- Must not run blocking STT inference or blocking UI Automation tree walks on the camera thread.

**Process C — supervised Python Voice Worker**
- Entry point: `ai/src/voice/worker_main.py`.
- Owns microphone capture, automatic listening lifecycle, software-mute gating, Silero VAD, local faster-whisper STT and transcript normalization / candidate generation.
- Emits typed events to Process B.
- Never opens an InputClient connection, dispatches OS input, calls window/media APIs, or authorizes an action.
- Does not persist raw audio by default.

**Process D — C++ native input engine**
- Existing `IpcServer` / `InputRouter` remains authoritative for native pointer, click, keyboard and scroll input.
- Owns session state, held-input tracking, rate limiting, physical input telemetry, emergency hotkeys and release-all behavior.
- Retains the one-active-client IPC invariant.

### 3.2 One shared orchestration and IPC session

The standalone `ActionOrchestrator` proposed in v0.1 is removed.

`VoiceCoordinator` integrates with `HybridOrchestrator` in the existing Python interaction process and reuses its single `InputClient` connection. Voice must never create a second C++ IPC session or bypass the C++ InputRouter with Python `SendInput`.

Semantic application actions (media, browser and window APIs) use their respective native APIs; they do not synthesize keystrokes as a fallback.

### 3.3 Authority boundary

The Voice Worker produces evidence: audio-derived events, transcript, normalized text, recognition metrics and (optionally) a preliminary grammar candidate.

Only VoiceCoordinator may:
1. Validate the event schema, utterance identity and freshness.
2. Resolve context and bind a target.
3. Apply policy and confidence/confirmation rules.
4. Arbitrate against hand, gaze, pause and emergency-stop state.
5. Dispatch through an approved adapter.
6. Verify and report the outcome.

A worker-supplied candidate is never an authorization token.

## 4. Voice worker lifecycle and event contracts

### 4.1 Startup, listening and failure behavior

- Supervisor starts `worker_main.py` in supervised mode and establishes a dedicated bounded IPC channel (or supervised stdio bridge).
- When GLIDE starts, the worker initializes VAD/STT and opens the selected microphone automatically; capture remains in volatile memory for live VAD/STT processing only.
- VAD detects speech onset and endpoint continuously; the worker emits an utterance for transcription after endpointing.
- A visible software mute control must stop microphone capture/processing immediately. Hardware mute state should be detected where the device/OS exposes it; never claim hardware mute if it cannot be observed.
- There is no push-to-talk hold/release requirement in the default V1 interaction flow.
- Mic permission failure, unplug or callback stall cancels the partial utterance and enters a degraded/no-microphone state. Hand and gaze remain operational.
- Worker detects supervisor/interaction-worker loss, closes the audio stream and exits.
- Restart policy: bounded exponential backoff; maximum three restarts in 60 seconds, then latch voice-disabled fault without disabling hand/gaze.
- On worker crash, cancel pending voice confirmations and any voice-owned continuous operation.

The exact audio library/device backend is an implementation choice to validate in G1. The v0.2 design proposes WASAPI 16 kHz mono capture and sounddevice/PortAudio; do not assume device behavior or sub-100 ms release timing without measuring it on target hardware.

### 4.2 Typed events

Use versioned, length-bounded newline-delimited JSON envelopes. Proposed maximum event size is 8 KiB for worker/coordinator messages. Validate types, required fields, enum values, monotonic timestamps and utterance IDs; reject unknown or malformed events.

Speech-start event (conceptual schema):

```json
{
  "schema_version": 1,
  "event_type": "voice.speech_start",
  "utterance_id": "unique-id",
  "t_speech_start_monotonic_ms": 18492014,
  "listening_mode": "ALWAYS_ON"
}
```

Utterance candidate event (conceptual schema):

```json
{
  "schema_version": 1,
  "event_type": "voice.utterance_candidate",
  "utterance_id": "unique-id",
  "t_speech_start_monotonic_ms": 18492014,
  "t_speech_end_monotonic_ms": 18492640,
  "t_stt_complete_monotonic_ms": 18492815,
  "transcript_normalized": "close the third tab",
  "stt_metrics": {
    "avg_logprob": -0.21,
    "no_speech_prob": 0.03,
    "min_token_prob": 0.91,
    "audio_duration_ms": 626
  },
  "candidate": {
    "intent_id": "unique-intent-id",
    "action_type": "BROWSER_CLOSE_TAB",
    "target_spec": {"tab_ordinal": 3},
    "parameters": {}
  }
}
```

These examples define the shape, not fixed runtime IDs or guaranteed recognition metrics. Reflex classification must be validated by the coordinator; the worker's flag is advisory only.

### 4.3 Speech onset timing

Use a monotonic clock and preserve the timestamp of the detected audio onset. Measure separately:
- Audio onset to worker speech-start event emission.
- Event transport and coordinator receipt.
- Coordinator snapshot/anchor capture.

The v0.2 targets (event emission within 30 ms and anchor capture below 0.5 ms) are benchmark targets, not established guarantees. Do not substitute event-receipt time for the audio-onset timestamp.

## 5. Context caching and speech-start anchoring

Context providers continuously update a versioned in-memory `ContextSnapshotStore` with provider timestamps and TTLs.

On `voice.speech_start`, VoiceCoordinator captures an immutable `SpeechStartAnchor` containing:
- Pointer display and coordinates (normalized and pixel).
- Pointer owner modality (HAND or GAZE).
- Foreground window identity (HWND, PID, executable identity; title hash where useful).
- Relevant GLIDE state: session state, paused state, active operation, hand gesture state and physical override state.

Resolve deictic commands against this anchor, not against a later pointer/focus position. Before commit, revalidate current state.

Mandatory cancellation examples:
- Foreground HWND differs from the speech-start HWND: cancel; do not retarget to the new window.
- Pointer owner changed or pointer drift exceeds the configured stability threshold: reject/cancel the anchored action.
- Required provider data is stale, unavailable or contradictory: clarify or fail closed.

The proposed 30 px pointer drift threshold and provider TTLs are configuration/acceptance values to validate during G3 and later groups.

## 6. Intent resolution, policy and arbitration

Use deterministic, allow-listed command grammar in V1. No LLM is permitted in the critical command interpretation or authorization path.

Policy outcomes:
- `ALLOW`
- `CONFIRM`
- `CLARIFY`
- `REJECT`
- `CANCEL`

Rules:
- Ambiguous target: ask; never guess.
- Low-confidence or homophone-sensitive right-click: confirm/clarify; never silently reinterpret.
- Generic “click” means left-click only.
- Stale or unknown context: do not dispatch.
- Physical override: cancel the in-flight voice pointer/scroll/window operation.
- Unknown delivery outcome: never automatically retry a non-idempotent action.
- Serialize mutating commands single-flight; stop/cancel can preempt.
- Deduplicate repeated STT emissions using utterance/action identity and a bounded idempotency window.

### 6.1 Reflex stop path

“Stop”, “cancel”, “pause GLIDE” and “emergency stop” must bypass browser, GSMTC and UI Automation refreshes. Resolve against in-memory HybridOrchestrator state using a documented priority order.

Distinguish:
- Stop an active voice operation (e.g. scroll lease).
- Stop/release an active hand interaction when the policy calls for it.
- Pause the GLIDE session.
- Activate emergency stop.

Voice must never clear or override the authoritative D4 emergency-stop state. Hardware emergency hotkeys remain independent of Python audio/STT.

## 7. Continuous scroll safety contract

Represent continuous scroll as a single `ContinuousScrollOperation` lease owned by HybridOrchestrator.

Initial proposal:
- Maximum duration: 8 seconds.
- Tick interval: 80 ms.
- Configurable hard bounds: maximum duration no more than 15 seconds; tick interval no less than 40 ms.
- Each tick is a stateless C++ InputClient scroll call; no OS button/key remains held.
- One active lease at a time; new scroll command replaces/reverses according to explicit policy.
- Lease self-expires even if cancellation signals are lost.

Immediate cancellation triggers:
1. Voice stop/cancel/pause.
2. D3 physical mouse/key override.
3. GLIDE pause, D4 emergency stop or IPC disconnect.
4. Foreground window/focus change.
5. Deliberate hand gesture preemption.
6. Worker, camera or supervisor health failure.

Gaze damping/clamping during voice scroll is provisional and must be physically tested for usability and predictable modality preemption. The initial 40 px clamp is a test parameter, not a claim of validated UX.

## 8. Semantic adapters and platform integrations

### 8.1 Native pointer input

All click, double-click, directional cursor step and scroll dispatch goes through HybridOrchestrator and the existing InputClient/C++ InputRouter. No Python raw input fallback is allowed if IPC is disconnected.

### 8.2 D3 physical override separation

Media, browser and window adapters must use semantic APIs rather than raw `SendInput` keystrokes.

For semantic window/tab focus transitions, use the proposed `notify_semantic_window_transition(250)` mechanism to handle expected focus/cursor baseline changes. This grace period must not suppress genuine physical mouse-button or keyboard override detection.

This behavior is safety-sensitive and requires physical acceptance tests for mouse movement, clicks, key presses and hand gestures both inside and outside the transition interval. Do not mark D3 compatibility complete based on design review alone.

### 8.3 Media

- Windows GSMTC for native media sessions.
- Browser extension state reconciled with browser GSMTC session.
- Core Audio scalar APIs for volume and mute.
- Use directional/idempotent play/pause/stop APIs; never use blind toggle keystrokes when state is known or required.
- If multiple sessions/tabs are playing, clarify which target the user means.
- Treat browser `tab.audible` as an activity signal, not definitive playback state.
- If state is unknown or providers conflict after refresh, decline or clarify rather than guessing.

### 8.4 Browser bridge

Chrome/Edge Manifest V3 extension communicates with registered Native Messaging host `com.glide.browser_bridge`, which relays typed JSON over a current-user-restricted local pipe/socket to VoiceCoordinator.

Security requirements:
- Pin and validate extension origin/ID.
- Restrict local endpoint to the current user; reject remote clients where supported.
- Strictly validate message sizes, types, operation enums and URLs.
- Treat page titles and URLs as untrusted inert strings, never instructions.
- No arbitrary JavaScript injection, shell execution or remote-debugging-port launch.
- For ordinal tab operations, resolve ordinal to stable tab ID and window ID, then revalidate tab ID, expected index and window ID immediately before mutation.
- If extension/bridge is disconnected, fail closed; no blind Ctrl+W or coordinate-click fallback.

### 8.5 Window and application control

Use native window APIs for minimize/maximize/restore and foreground switching. Launch only allowlisted applications; require confirmation when spawning a new instance where appropriate. Do not implement voice-driven close-active-window in V1.

### 8.6 Platform baseline

The v0.2 voice implementation is Windows-first because the specified capture, GSMTC, Core Audio, Win32 and Chromium Native Messaging integrations are Windows-oriented.

- Windows 11 is the primary V1 target.
- Windows 10 compatibility is not assumed; validate the exact edition/build and lifecycle/security status before claiming support.
- macOS, Linux X11 and Wayland voice adapters are future platform work and must be separately designed and tested.
- The product's broader cross-platform architecture remains governed by Document 12; this voice document does not claim cross-platform voice parity.

## 9. Verification and user feedback

Every operation must declare its verification tier:

| Tier | Meaning | Permitted user claim |
|---|---|---|
| L1 — `DISPATCH_ACK` | Adapter/InputRouter acknowledged dispatch | Command was sent/dispatched; do not claim application state changed |
| L2 — `OS_STATE_OBSERVED` | Relevant OS/runtime state was read back | Report the observed OS/runtime state |
| L3 — `SEMANTIC_POSTCONDITION` | Application-level semantic outcome was verified | Report the verified application outcome |

Examples:
- Click: normally L1 dispatch acknowledgement; do not claim an application-internal action occurred.
- Scroll: L1 for ticks; verify lease termination for stop.
- GLIDE pause/resume/emergency stop: L2 authoritative C++ session state and held-input state.
- Media: L3 playback state where provider supports it; otherwise report uncertainty.
- Browser tab close: L3 tab ID absence and expected tab-count change.
- Window state: L2 through native window-state/foreground readback.

Routine successful actions should prefer short earcons and visual HUD feedback. Reserve spoken TTS for clarification and confirmation prompts where useful.

### 9.1 TTS and VAD suppression

Before TTS/earcon playback, send a typed lockout event to the Voice Worker. Suppress VAD during playback and apply a configurable 250 ms post-playback tail guard. Test with speakers and microphones on target hardware; do not assume headphones-only conditions.

## 10. Performance targets and measurement

All figures below are engineering targets from v0.2, not verified performance claims.

| Stage | Initial target |
|---|---|
| Audio callback delivery to ring buffer | p50 20 ms / p95 32 ms |
| VAD onset | ≤35 ms |
| Silence endpoint | 250–350 ms VAD endpointing |
| STT after endpoint, short reflex word | 80–160 ms |
| STT after endpoint, 1–3 s command | 160–320 ms |
| Parse/context/policy with cached context | ≤3 ms |
| Parse/context/policy with JIT refresh | ≤65 ms |
| Native IPC round trip | Existing documented measurement: 0.053 ms p50 / 0.065 ms p95; recheck on integration branch |
| End-to-end post-endpoint reflex | 90–180 ms |
| End-to-end post-endpoint standard command | 180–380 ms |

Measure p50 and p95 on the target Windows machine while the vision process runs at its normal workload. Record CPU, memory, model load time, STT accuracy, microphone failure behavior and vision-loop p95 impact. Include model comparison (faster-whisper base.en vs small.en, int8 CPU) and Indian-English accent testing.

Do not claim that the targets are met until G1 benchmark evidence is recorded. Separate trailing VAD silence from post-endpoint compute latency.

## 11. Incremental V1 delivery plan

Progression is sequential. Each group must pass its exit gate before the next group begins.

| Group | Scope | Exit gate |
|---|---|---|
| **V1-G1 — Integrated runtime bring-up** | Start vision/interaction and supervised voice worker together; automatic microphone startup, software mute, Silero VAD, faster-whisper, bounded event transport into the interaction process, TTS lockout and benchmark harness. Transcripts/events are observation-only. **Zero OS/application actions.** | Both runtimes start and remain healthy together; worker crash/supervisor-loss/mic-unplug and mute tests pass; speech events/transcripts reach the interaction process; vision-loop p95 stays within agreed tolerance; no raw audio persistence. |
| **V1-G2 — Reflex safety** | VoiceCoordinator skeleton, deterministic grammar for stop/cancel/pause/resume/emergency stop, HybridOrchestrator/InputClient integration. | Stop preempts active operation; held inputs are safely released; IPC loss fails closed; voice cannot clear D4 STOPPED. |
| **V1-G3 — Pointer and bounded scroll** | SpeechStartAnchor, click/double-click, guarded right-click, directional cursor steps, scroll lease. | Speech-start target revalidation; D3 physical override cancellation; duplicate suppression; scroll self-expiry and all cancellation triggers pass. |
| **V1-G4 — Media and volume** | GSMTC, Core Audio, browser/native media reconciliation. | Directional state changes verified; ambiguous multiple sessions clarify; unknown state fails closed. |
| **V1-G5 — Browser** | Chrome/Edge MV3 extension, Native Messaging host, tabs/navigation/search, tab ID/index revalidation. | Origin and pipe security tests; tab race aborts; disconnected bridge fails closed; no keyboard/coordinate fallback. |
| **V1-G6 — Window/app** | Foreground window provider, minimize/maximize/restore, allowlisted switch/open. | Focus-change race cancellation; D3 grace-window physical tests; unallowlisted launch rejected. |
| **V1-G7 — Context and hardware acceptance** | Full contextual arbitration, feedback polish, end-to-end red-team and physical hardware suite. | All RT-01..RT-15 pass; physical microphone/noisy-room/multi-monitor checks pass; existing C++, Rust and Python regression suites remain green. |

### 11.1 G1 task checklist

- [ ] Inspect current supervisor/worker lifecycle and reuse established D1/D2 supervision patterns.
- [ ] Define frozen event schemas and bounded worker/coordinator transport.
- [ ] Add `ai/src/voice/worker_main.py` skeleton.
- [ ] Start the voice worker automatically alongside the vision/interaction runtime under the existing supervisor.
- [ ] Implement microphone capture with automatic startup, immediate software mute, and safe device-loss handling; no PTT gate.
- [ ] Implement Silero VAD wrapper and continuous speech onset/endpoint eventing.
- [ ] Implement STT provider interface and faster-whisper benchmark runner.
- [ ] Connect transcript/event delivery to the interaction process in observation-only mode; do not dispatch actions.
- [ ] Add TTS/VAD lockout event handling.
- [ ] Add mic unplug, callback stall, worker crash and supervisor-loss tests.
- [ ] Verify no OS/application action can be emitted in G1; transcript delivery is observation-only.
- [ ] Benchmark CPU/RAM, STT latency/accuracy and vision-loop impact on target hardware.
- [ ] Record results and explicitly sign off the G1 exit gate before G2.

## 12. Mandatory red-team requirements

The following scenarios are required across the relevant groups and in final end-to-end acceptance:

| ID | Scenario | Required behavior |
|---|---|---|
| RT-01 | Multiple active media targets | Clarify; dispatch no media action |
| RT-02 | “Stop” during active hand drag | Preempt safely and release held input according to policy |
| RT-03 | “Right-click” homophone/low confidence | Confirm/clarify; never silently substitute |
| RT-04 | Browser tab ordinal changes before close | Revalidation aborts; no tab closed |
| RT-05 | Foreground HWND changes after speech start | Cancel; never retarget |
| RT-06 | Stale media state | Directional idempotent API; no blind toggle |
| RT-07 | Malicious tab/window title | Treat as inert data; no command/policy influence |
| RT-08 | Physical mouse/key input during voice action | D3 override cancels voice action |
| RT-09 | C++ IPC disconnect | Fail closed; no Python input fallback |
| RT-10 | Rust supervisor exits | Voice worker closes microphone and exits |
| RT-11 | Audio device stalls/unplugs | Cancel partial utterance; hand/gaze continue |
| RT-12 | Concurrent/back-to-back commands | Serialize mutations; reflex stop preempts |
| RT-13 | Duplicate STT event | Idempotency gate drops duplicate mutation |
| RT-14 | Dispatch ACK timeout / outcome unknown | Never retry non-idempotent action automatically |
| RT-15 | Voice command during D4 emergency stop | Voice cannot resume or clear emergency stop |

Automated tests must be supplemented by physical acceptance tests where hardware/OS behavior is involved. A mocked test alone does not prove physical D3, microphone, focus, or audio behavior.

## 13. Package layout target

The following is the intended V1 organization. Create files only when their delivery group is authorized; do not scaffold the entire tree during G1.

```text
ai/src/voice/
├── __init__.py
├── schemas.py
├── worker_main.py
├── coordinator.py
├── audio/
│   ├── capture.py
│   ├── vad.py
│   └── utterance_manager.py
├── recognition/
│   ├── base.py
│   └── faster_whisper_stt.py
├── nlu/
│   ├── normalizer.py
│   └── grammar_parser.py
├── context/
│   ├── snapshot_store.py
│   └── providers/
│       ├── glide_provider.py
│       ├── win32_window.py
│       ├── win_media_gsmtc.py
│       └── browser_bridge.py
├── decision/
│   ├── resolver.py
│   └── policy_engine.py
├── adapters/
│   ├── native_input_adapter.py
│   ├── media_adapter.py
│   ├── browser_adapter.py
│   └── window_adapter.py
├── verification/
│   └── verifier.py
└── feedback/
    └── feedback_manager.py
```

## 14. Architecture decisions

| ADR | Decision |
|---|---|
| ADR-V01 | One HybridOrchestrator/VoiceCoordinator and one InputClient session; separate supervised audio worker |
| ADR-V02 | faster-whisper int8 CPU behind an STT provider interface; base.en vs small.en selected by G1 benchmark |
| ADR-V03 | Automatic microphone startup with GLIDE and continuous VAD-based listening; visible immediate software mute; no raw audio persistence; no PTT requirement in the default V1 flow |
| ADR-V04 | Anchor pointer owner/coordinates and foreground HWND at speech onset; revalidate before commit |
| ADR-V05 | Reflex stop/cancel/pause/emergency-stop path bypasses external context providers |
| ADR-V06 | One bounded, self-expiring scroll lease with explicit cancellation triggers |
| ADR-V07 | Chrome/Edge MV3 + Native Messaging bridge; GSMTC/Core Audio; clarify ambiguous media targets |
| ADR-V08 | Semantic adapters do not synthesize raw SendInput; focus-transition grace must preserve physical override detection |
| ADR-V09 | L1/L2/L3 capability-specific verification and truthful uncertainty reporting |
| ADR-V10 | Windows-first V1; Windows 11 primary target; Windows 10 compatibility requires explicit edition/build validation and sign-off |

## 15. Definition of done and change control

Voice V1 is complete only when:
- All seven capability groups have passed their exit gates.
- All 15 red-team requirements have automated coverage and required physical acceptance evidence.
- Existing hand/gaze behavior and C++, Rust and Python regression suites remain green.
- Platform support claims match actual tested editions/builds.
- Performance results, limitations and known issues are documented.
- User-facing status never overstates dispatch or semantic completion.

Architecture changes affecting IPC ownership, process boundaries, emergency-stop authority, physical override, audio privacy, or action authorization require an explicit ADR update and review. Ordinary implementation details may evolve within these constraints.

**Immediate next action: implement V1-G1 only. Do not reopen architecture discussion unless implementation evidence reveals a concrete safety or correctness defect.**

---

*Baseline source: Argon, GLIDE Document 16 v0.2 — Adaptive Voice Control Architecture & Second Architectural Review (2026-11-05). This document consolidates that approved design and the implementation boundaries agreed for GLIDE.*
