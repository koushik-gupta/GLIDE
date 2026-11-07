# 14 — GLIDE Adaptive Voice Control: Implementation Specification

**Status:** APPROVED V1-G1 ARCHITECTURE; V1-G1 SOURCE ON FEATURE BRANCH; MAIN REMAINS DOCUMENTATION-ONLY  
**Document:** 14 — Adaptive Voice Control  
**Baseline:** Argon-reviewed Document 16 v0.2, consolidated V1-G1 design, plus the 2026-11-07 context-aware NLU and target-resolution amendment  
**Last updated:** 2026-11-07  
**Audience:** Developers, QA, project maintainers  
**Related docs:** [00_INDEX.md](./00_INDEX.md) · [02_SYSTEM_ARCHITECTURE.md](./02_SYSTEM_ARCHITECTURE.md) · [08_ENGINEERING_QUALITY.md](./08_ENGINEERING_QUALITY.md) · [09_ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md) · [11_MULTIMODAL_INTERACTION_PLAN.md](./11_MULTIMODAL_INTERACTION_PLAN.md) · [12_CROSS_PLATFORM_ARCHITECTURE.md](./12_CROSS_PLATFORM_ARCHITECTURE.md) · [13_IPC_IMPLEMENTATION_STATUS.md](./13_IPC_IMPLEMENTATION_STATUS.md)

---

## 1. Decision and implementation authorization

GLIDE will add local, context-aware voice commands as a cooperative input modality alongside hand gestures and gaze pointer tracking. Voice is an explicit command interface; it is not a speech-to-keyboard macro system and must not create a parallel native input pipeline.

**Architecture decision:** Document 16 v0.2 is accepted as the voice architecture baseline, with the implementation boundaries and delivery gates consolidated here.

**Authorized starting point: integrated V1-G1 bring-up.** Start the existing hand/gaze vision-interaction runtime and the supervised voice runtime together as one GLIDE session. Voice uses continuously active microphone capture with VAD-based speech detection from application startup; push-to-talk is not the default interaction model. A visible mute control must let the user immediately disable microphone capture. G1 connects the voice event stream to the existing interaction process for observation and integration testing, but performs **zero operating-system or application actions**. We will improve cross-modality coordination, arbitration and conflict resolution in later groups; this does not authorize independent action dispatch by either modality.

The V1-G1 voice worker implementation exists on the feature branch noted in §1.1; that branch status is not a claim that the broader NLU, desktop-context, clarification, media/window action or hardware-acceptance work is complete. This documentation amendment does not merge source code into main.

### 1.1 Repository and branch boundary

- Repository: `koushik-gupta/GLIDE`.
- This documentation is maintained on `main`.
- Voice source work is currently tracked on `feat/voice-v1-g1-integrated-runtime` (observed branch head: `599805980802dc497188b2f5ec64ec75f76081a5`). The branch contains the V1-G1 voice implementation work; it is not merged into `main`.
- At this documentation revision, `main` contains the voice architecture documents but does not contain the `ai/src/voice/` implementation tree. This document update does not merge or copy feature-branch source code.
- `feat/cross-platform-ipc-phase2` remains the separately documented IPC integration line. Before further voice implementation, verify the voice branch's actual merge base and required IPC commits rather than assuming that branch names imply integration.
- The existing C++ InputRouter / IpcServer and Python InputClient session remain the only native pointer/keyboard input route.
- Documentation on `main` is the architecture reference; implementation and validation status must be reported from the branch and test evidence that actually contain the source.

Preserve unrelated working-tree changes. Do not force-push or rewrite shared branch history. A documentation-only commit on `main` must not imply that voice actions are enabled or that the feature branch has been merged.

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


---

## 16. Context-aware command understanding: closed intents, slots, and staged offline NLU

This section extends the V1 architecture without turning GLIDE into a conversational assistant. The user-facing product remains a command-and-control system: understand an allowed desktop operation, resolve its target, validate it, and execute or abstain. Natural-language flexibility applies within a closed and versioned action ontology; it does not authorize arbitrary actions.

### 16.1 Separate intent from target

Every command is interpreted in two distinct steps:

1. **Intent resolution:** determine the canonical operation the user is requesting.
2. **Target and slot resolution:** determine which window, application, browser tab, media session, UI element, monitor, pointer target, or GLIDE subsystem the operation applies to.

For example, “Pause the Barcelona match on the right monitor” should first produce an intent such as `PAUSE_MEDIA`, plus slots such as `media_query=Barcelona match` and `spatial_monitor=right`. The Desktop Context Manager then resolves those slots against live OS/application state. The language model or parser must never invent a target identifier.

Use a typed `IntentFrame` (name illustrative; freeze the actual schema before implementation) with at least:

- `utterance_id` and schema version.
- Canonical `intent`.
- `target_kind` or unresolved `target_query`.
- Named entity, application, title, tab, monitor, spatial, ordinal, scope, direction and temporal slots where applicable.
- Negation, cancellation and self-correction markers.
- ASR metrics and freshness timestamps.
- Parser/model provenance and calibrated intent/slot confidence where available.
- An explicit outcome: `RESOLVED`, `AMBIGUOUS`, `OUT_OF_DOMAIN` or `LOW_CONFIDENCE`.

The frame is a candidate interpretation, not permission to act. The VoiceCoordinator remains the authorization boundary.

Example:

~~~json
{
  "schema_version": 1,
  "utterance_id": "utt-example",
  "intent": "PAUSE_MEDIA",
  "slots": {
    "media_query": "Barcelona match",
    "spatial_monitor": "right",
    "target_app": null,
    "scope": "media_session"
  },
  "interpretation_status": "RESOLVED",
  "provenance": "DETERMINISTIC_RULES"
}
~~~

The example is illustrative, not a frozen wire contract. Use stable enum values and strict schema validation when the implementation contract is approved.

### 16.2 NLU strategy: deterministic first, learned components only when measured

Adopt a staged offline cascade, not an immediate commitment to a custom model:

**Tier 0 — deterministic parser (initial implementation).**
- Closed intent catalogue, explicit grammar, synonym/alias tables and slot extraction.
- Recognize high-frequency reflex commands and clear explicit targets.
- Handle negation, cancellation, temporal qualifiers and self-corrections explicitly.
- Return `AMBIGUOUS` or `OUT_OF_DOMAIN` instead of forcing every sentence into an action.
- Keep rules small, testable and operation-specific. Do not rely on a large regex collection as a substitute for defined grammar.

**Tier 1 — pretrained local semantic matching (evaluate after the deterministic baseline).**
- Evaluate a compact sentence-embedding/bi-encoder model locally, for example a MiniLM-class model exported or run through ONNX Runtime.
- Compare utterances against curated examples for the supported intents.
- Use semantic similarity only to propose candidate intents or paraphrase matches; it must not authorize a target or action.
- Add explicit negation, antonym, polarity, scope and hard-negative checks. Embedding similarity alone is unsafe for pairs such as “maximize” / “do not maximize”, “close” / “do not close”, or “minimize” / “close”.
- Extract named targets and spatial qualifiers separately; similarity scores are not a replacement for slot extraction.

**Tier 2 — fine-tuned lightweight intent-and-slot classifier (conditional future step).**
- Consider a compact pretrained encoder with intent classification and token/span slot tagging only if the evaluation corpus shows that Tier 0 plus Tier 1 misses a meaningful class of natural expressions.
- Fine-tune an existing backbone; do not train an acoustic ASR model or a language model from scratch for this problem.
- Require held-out speaker/template evaluation, negative examples, calibration and a measurable improvement over the simpler baseline before accepting it.
- Export and run offline (for example, quantized ONNX) only after hardware, latency, memory and licensing checks.

**Local SLM/LLM:** deferred and not part of the initial execution path. It may be researched later for difficult compound phrasing, but it must not select OS targets, generate executable commands, override a deterministic safety decision, or sit on latency-critical reflex actions. It is not required for the architecture to be flexible.

No performance figures, model size, confidence threshold or accuracy percentage from a proposal is an established GLIDE result. Benchmark candidate models on the actual deployment hardware while the vision loop is running. A larger model is not automatically more accurate or safer.

### 16.3 Closed ontology and language boundaries

Maintain a versioned list of supported intents, grouped by domain:

- GLIDE control: pause, resume, stop, cancel and emergency-stop request (subject to the existing native safety authority).
- Pointer/gesture-adjacent operations: click variants, bounded cursor movement and scroll operations already authorized by the relevant V1 group.
- Media: directional play, pause, stop, next, previous, mute and volume operations supported by the relevant adapter.
- Browser: allow-listed tab and navigation operations supported by the approved extension bridge.
- Window/application: minimize, maximize, restore, switch and allow-listed launch operations.
- Future-only intents: close tab/window, quit application, arbitrary UI-element activation and compound plans remain disabled until their own policy and acceptance gates are approved.

Do not silently map an unsupported request to the nearest supported action. For example:
- “Put this away for now” may propose `MINIMIZE_WINDOW`.
- “I don't need this anymore” is not sufficiently precise to choose between minimize and close; return `AMBIGUOUS`.
- “Give this the whole screen” may mean maximize or application full-screen mode; resolve using application capability and explicit context, otherwise clarify.
- “Bring this down” may mean minimize, scroll down or lower volume; use the object and operation context, not the phrase alone.

Treat ordinary conversation, dictation fragments, quoted speech and unsupported commands as non-actions. Preserve the distinction between ignored background speech and a clearly addressed but unsupported command.

---

## 17. Desktop Context Manager and versioned desktop scene

The Desktop Context Manager is the authoritative source of *observable desktop facts* used by target resolution. It does not infer hidden application content. It maintains a bounded, in-memory, versioned context assembled from OS providers, approved browser integration and GLIDE's own interaction state.

### 17.1 Context entities

The initial context model should support the following entity types:

| Entity | Minimum useful attributes | Purpose |
|---|---|---|
| Display | Stable runtime ID, bounds, work area, scale/DPI, primary flag, spatial alias, topology epoch | Resolve monitor references and coordinate systems |
| Window | Native handle, PID/process identity, creation/start identity, title, app identity, bounds, visibility/state, foreground/focus, Z-order, workspace and permission status where available | Resolve window/application operations |
| Browser tab | Browser window ID, stable tab ID, title/URL origin as permitted, index, audible/activity signal, supported media metadata | Distinguish tabs within a browser window |
| Media session | Provider/session ID, application/process, correlated window/tab if known, title/artist where exposed, playback state and provider timestamp | Resolve media operations |
| UI element | Accessibility provider ID, role/control type, name, bounds, enabled/visible state and parent window | Resolve a specifically named or spatially referenced control |
| Interaction anchor | Speech-onset pointer/gaze coordinates, owning modality, display ID, focused/hovered window identities, hand/pinch state and physical-override state | Resolve “this”, “that” and pointer/gaze commands |
| Recent interaction | Short-lived references to the last resolved entity/action and candidate set | Resolve limited follow-ups such as “the other one” |

Use native window/session identifiers plus process identity and, where needed, creation time/generation data to guard against recycled OS handles. A title string or PID alone is not a stable target ID.

### 17.2 Snapshot freshness and collection strategy

- Keep lightweight, event-driven context current where platform APIs support notifications.
- Perform bounded on-demand refreshes when a transcript arrives and immediately before dispatch.
- Store provider timestamps, snapshot version and a monitor-topology epoch.
- Do not walk an entire browser DOM or accessibility tree on every utterance. Query UI Automation/AT-SPI lazily and scope it to the relevant window, tab strip or pointer/gaze region.
- Keep the camera/vision frame loop non-blocking. UI Automation and platform calls run on a bounded worker or provider thread; the orchestrator consumes cached results with explicit freshness.
- If a provider is unavailable, timed out or contradictory, represent that fact as `UNKNOWN`; do not substitute a guessed value.
- Keep context in memory by default. Logs should avoid raw audio, full private window titles, URLs or document names unless the user explicitly opts into a diagnostic capture.

### 17.3 Multi-monitor correctness

- Use the existing GLIDE display geometry/coordinate contract as the shared source for physical desktop bounds and normalized coordinates.
- Assign runtime display IDs from current monitor topology; compute “left”, “right”, “top”, “bottom” and “primary” from actual geometry, not assumptions about HDMI order or monitor numbering.
- Preserve negative virtual-desktop coordinates and per-monitor DPI/scale. Normalize UIA and native coordinates through one documented coordinate transform before hit-testing or pointer dispatch.
- A window spanning monitors may belong to more than one display region. Keep its full bounds and per-display intersection; do not arbitrarily assign it to one monitor when the user refers to a sub-region.
- Monitor connect/disconnect, resolution, orientation or scaling changes increment the topology epoch and invalidate anchors/pending coordinate operations created under the old topology.
- Inactive virtual desktops/workspaces and cloaked/hidden windows are excluded from ordinary visible-target selection unless the user explicitly references that workspace.

The first implementation target remains Windows 11, consistent with `8.6. Linux X11/Wayland support requires separate provider work and capability reporting; the context model must not pretend all platforms expose identical information.

---

## 18. Operation-specific target resolution

Target resolution is a matching and policy problem against the live Desktop Context, not a language-model guess. Keep a single generic framework but use different candidate filters and signal priorities for each action family.

### 18.1 Candidate-resolution sequence

1. Parse the intent and slots; reject low-confidence, negated, cancelled or out-of-domain commands.
2. Select the required target kind for the intent (window, tab, media session, UI element, monitor, pointer location or GLIDE subsystem).
3. Filter candidates by operation preconditions (for example, `PAUSE_MEDIA` requires an eligible playing session; `RESUME_MEDIA` requires a paused session).
4. Apply explicit target information (application/title/team/tab name, ordinal, monitor or spatial qualifier).
5. Apply the correct speech-start anchor and modality context for deictic expressions such as “this” or “that”.
6. Use operation-specific defaults such as foreground window or unique playing session only where the wording and policy permit.
7. If exactly one eligible candidate remains and all required confidence/freshness checks pass, create a candidate operation for validation.
8. If multiple plausible candidates remain, or context signals conflict, request clarification. If no candidate exists, reject or report unsupported capability; never substitute a different target.

Scoring may help rank candidates, but a numerical winner is not permission to act. Thresholds and tie margins must be calibrated against target-resolution fixtures and real desktop scenarios. Do not copy Argon's illustrative `0.20` margin or confidence cutoffs as validated production constants.

### 18.2 Context signals are distinct

Track these signals independently with their own timestamps and confidence/validity:

- Keyboard-focused/foreground window.
- Window under the pointer at speech onset.
- Window/UI element under the gaze fixation at speech onset.
- Explicitly named monitor or spatial region.
- Active media session and audio activity.
- Current hand/pinch state and physical mouse/keyboard override.
- Recent interaction history, used only for short-lived anaphoric references.

Do not use one universal priority order. Examples:
- “Minimize this window” may resolve from the speech-start deictic anchor and the active pointer/gaze owner.
- “Minimize the active window” explicitly refers to foreground focus.
- “Pause Barcelona” resolves against media title/tab metadata, not keyboard focus.
- “Click that” requires a current, stable pointer/gaze/accessible-element target and must yield to physical input override.
- Bare “pause” must distinguish media pause from pausing GLIDE or stopping an active GLIDE operation. If more than one plausible subsystem/action is active, clarify rather than guess.

Recent interaction history may support “the other one” only when there is a single, still-valid candidate set and a short, explicit expiry. Do not let conversation history silently override current desktop state.

---

## 19. Media-session resolution and browser limitations

Media control is a distinct target domain. A browser window, browser tab, media session and process audio stream are related but are not interchangeable.

### 19.1 Media discovery layers

Use a layered provider model:

1. **OS media transport:** Windows GSMTC/SMTC and, on a future Linux adapter, MPRIS2. Use session IDs, application identity, title/metadata when populated and playback state.
2. **Application/browser integration:** the approved Chrome/Edge MV3 extension and Native Messaging bridge can report per-tab metadata/state and perform supported tab-scoped operations. A browser window title alone only identifies the active tab of that window; it cannot enumerate all background tabs.
3. **Audio activity:** Core Audio/PipeWire per-process or per-session output activity can indicate that a process is producing audio. This is an activity hint, not proof of which video or tab is playing.
4. **Window/accessibility metadata:** use title, application identity, tab-strip accessibility metadata and monitor association where exposed.
5. **Opaque content:** if the title/content is not exposed through approved metadata, GLIDE does not know which match/video is playing. Do not infer video identity through process audio alone or assume OCR/screen understanding is available.

A browser may expose only an aggregated or most-recent media session even when multiple tabs are playing. Two tabs within the same browser process can share a PID and one OS media session. Per-tab identification therefore requires explicit browser integration; OS audio metering alone cannot reliably separate those tabs.

### 19.2 Required media behavior

| Desktop state | User command | Required behavior |
|---|---|---|
| One eligible media session is playing | “Pause” | Pause that session if no competing GLIDE action makes the command ambiguous |
| Two sessions exist; only one is playing | “Pause” | Filter out paused/stopped sessions and pause the unique playing session |
| Two eligible sessions are playing | “Pause” | Ask which session; do not choose by monitor order or stale focus |
| Two sessions are playing | “Pause Barcelona” | Match the title/tab metadata; execute only if one target is uniquely identified |
| Title is unavailable | “Pause Barcelona” | Explain that the title is unavailable and offer verifiable application/monitor choices |
| Media state is unknown or providers disagree | “Pause” | Refresh once within a bounded deadline; otherwise clarify or abstain |
| Selected session stops or changes incompatibly during clarification | “Barcelona” | Revalidate the stable session identity and playback precondition; abort if no longer eligible |

For the two-match example (Mohun Bagan vs East Bengal on one display, Barcelona vs Real Madrid on another), GLIDE must ask which match when both sessions are playing and neither is uniquely named. “Barcelona” is then interpreted as a selection from the pending candidate set, not as a new standalone command.

Do not use a global media toggle or blind Space/media-key press when more than one target is possible. Prefer directional, session-specific operations. Audio muting is not equivalent to pausing media. Browser “audible” flags and output meters are supporting signals, not definitive playback truth.

### 19.3 Media and GLIDE control are separate intents

Keep `PAUSE_MEDIA`, `RESUME_MEDIA`, `PAUSE_GLIDE` and `STOP_ACTIVE_GLIDE_OPERATION` distinct. Explicit subsystem nouns take precedence. If the user's wording and current state do not distinguish them, use bounded clarification. Voice must never pause or override the native emergency-stop mechanism.

---

## 20. Window, application, pointer and multimodal target semantics

### 20.1 Do not collapse similar operations

Maintain explicit distinctions between:
- Minimize vs. close vs. hide.
- Maximize vs. application full-screen mode.
- Restore vs. maximize.
- Close tab vs. close window vs. quit application.
- Pause media vs. mute media vs. mute GLIDE's microphone.
- Pause GLIDE session vs. stop a continuous operation.

“Put this away for now” may suggest minimize; “I don't need this anymore” is permanence-ambiguous and must not be mapped directly to close. A future close/quit capability requires its own authorization, unsaved-work/modal-dialog handling and confirmation policy. The existing V1 decision to defer voice-driven close-active-window remains in force.

### 20.2 Pointer and UI-element targets

- Bind deictic pointer commands to a speech-start anchor, not a coordinate sampled after STT.
- Respect the actual pointer owner modality (hand or gaze) and the existing physical-input override priority.
- Query accessibility elements lazily and within a bounded target window/region. A visual pixel coordinate alone is not proof that the intended control is present.
- If several accessible controls plausibly match “the button on the right”, label/clarify rather than click an arbitrary nearby element.
- Immediately re-check the target's accessible identity, bounds, visibility and hit-test result before dispatch.
- If a notification, popup or overlapping window now covers the coordinate, abort the click.
- Do not dispatch a voice pointer action while a hand pinch/drag is holding an input unless the utterance explicitly resolves that drag operation (for example, a supported “drop here” or “cancel drag”).
- A physical mouse/keyboard override or a change in modality ownership cancels an in-flight voice pointer action.

### 20.3 Additional real-world ambiguity and failure scenarios

The football-video example is one instance of a general target/context problem. The following scenarios belong in the voice red-team suite. This list is not exhaustive; add newly discovered cases during testing.

| Scenario | Why a naive system fails | Required context / resolution | Safe fallback |
|---|---|---|---|
| Two or more monitors with active windows | Keyboard focus may be on a different monitor from the object the user means | Monitor topology, speech-start pointer/gaze anchor, focus and explicit spatial words | Clarify which monitor/window |
| Same application, multiple windows or profiles | App name or PID identifies more than one candidate | Stable window IDs, titles, process identity and monitor position | Offer labelled candidates |
| Browser window with multiple tabs | Top-level window title only identifies the active tab; OS media can be aggregated | Approved extension, stable tab/window IDs and tab metadata | Ask which tab/window; no blind keyboard fallback |
| Picture-in-Picture overlay | PiP and parent browser may share a process but represent different targets | Distinguish floating overlay from parent browser/tab where OS metadata permits | Ask whether to close PiP or affect the browser |
| Inactive virtual desktop/workspace | Enumeration may include hidden/cloaked windows | Current workspace and visibility state | Exclude unless explicitly named |
| Two media sources, or audio vs. video ambiguity | Global pause may affect the wrong session; audio activity does not identify content | Media type, playback state, session IDs, app/tab/monitor correlation | Ask which source |
| Opaque/DRM/custom video player | No title or accessible media controls may be exposed | Use only available app/window/monitor metadata | Say title is unavailable; offer spatial/app choice |
| Screen-sharing mirror or remote video of desktop | Pixels in a meeting window are not the original OS window | Resolve native OS window handles; do not use image similarity as identity | Target the real window or abstain |
| Video/audio speaker says a command | Media playback can trigger VAD/STT and cause unintended actions | Acoustic echo handling, playback-aware safeguards, OOD checks and risk-gated activation | Reject/confirm suspicious destructive candidates |
| Hand drag/pinch active during voice | Concurrent modalities can corrupt a held-button drag | Hand state, held-input state, modality owner and override | Defer/cancel incompatible voice action |
| RDP/VM/full-screen app captures keyboard | Synthetic shortcut may be consumed by guest rather than host | Native target-window operation and platform adapter | Fail closed if host target cannot be controlled |
| Modal dialog blocks parent application | Action sent to disabled parent is ineffective or hits the wrong UI | Owner/modal relationship and focused dialog | Ask about the modal choice; do not bypass it |
| Identical titles/folder names | String match ties multiple windows | Full path or additional accessible metadata, process/window ID, monitor | Label by monitor/path where safe |
| Mixed-DPI monitor boundary | Logical/physical coordinate mismatch clicks a different location | Unified DPI-aware coordinate transform | Abort on inconsistent geometry |
| Notification or popup appears after speech onset | Original coordinate is now covered | Compare speech-start and pre-dispatch hit-test/window identity | Abort as occluded |
| Monitor disconnect/rearrangement | Old coordinates and display aliases become invalid | Topology epoch and fresh display snapshot | Invalidate pending spatial operation |
| Target changes during clarification | User's answer may refer to a target that no longer exists or has changed state | Stable target ID plus current state revalidation | Expire/reject; never redirect to another candidate |
| Playlist/track advances in same player | Title changes although the media session remains the same | Stable provider session identity plus current playback state | Continue only if operation semantics still apply to that session |
| Elevated/admin window or permission boundary | OS blocks control across privilege levels | Process integrity/permission capability check | Explain unsupported privilege boundary; never retry blindly |
| User self-corrects (“Chrome—no, Edge”) | Parser may merge both names or act on the first phrase | Discourse repair marker and final corrected slot | Discard repaired prefix; clarify if the correction is incomplete |
| Duplicate/delayed transcript | Same mutation may execute twice or execute much later | Utterance ID, freshness and idempotency key | Drop stale/duplicate event |
| “The other one” | No reliable referent without recent candidate history | Short-lived, uniquely identified prior candidate set | Ask which one if history is missing or stale |

A high-level scenario list is not proof of platform support. For each platform-specific case, implement only the API capability that has been verified on the supported OS/version.

---

## 21. Bounded clarification manager

Clarification is a narrow command-resolution mechanism, not a general chat interface. It should be used only after intent is known but the target or operation remains ambiguous, or when policy requires confirmation.

### 21.1 Minimal lifecycle

Use a small, explicit state machine. The logical states may be represented with fewer implementation states if invariants remain clear:

1. `IDLE`
2. `COMMAND_RECEIVED`
3. `INTENT_RESOLVED`
4. `TARGET_RESOLUTION_PENDING`
5. `AWAITING_CLARIFICATION`
6. `TARGET_VALIDATED`
7. `EXECUTING`
8. Terminal outcome: `COMPLETED`, `CANCELLED`, `REJECTED` or `EXPIRED`

Do not add a state merely to match a proposed state count. Define allowed transitions, timeout behavior and invariants in tests.

### 21.2 Pending operation record

When clarification is required, preserve an immutable pending record containing:

- Operation/request ID and originating utterance ID.
- Canonical intent and all resolved slots.
- Speech-start anchor and context/topology snapshot versions.
- Candidate list (stable target IDs, not only labels), candidate display labels and allowed voice/HUD aliases.
- Reason for ambiguity or confirmation.
- Creation and monotonic expiry timestamps.
- Required action preconditions and safety tier.

A single pending clarification should own the response context. Candidate choices should normally be limited to three concise options. If there are more candidates, group or narrow them (for example, ask which monitor/application first) rather than presenting an unmanageable list.

### 21.3 Response and cancellation behavior

Accept short, bounded replies such as:
- Ordinal: “one”, “two”, “the second”.
- Candidate alias: “Barcelona”, “Chrome”, “the right monitor”.
- Spatial label: “left”, “right”.
- Operation refinement: “minimize it” when asked “minimize or close?”.
- Cancellation: “cancel”, “neither”, “never mind”, or HUD Escape.

The reply is interpreted only against the active candidate set and pending operation. If it matches multiple choices or none, ask once more only if the policy allows; otherwise expire/reject and let the user issue a fresh command.

A new self-contained command pre-empts and cancels the pending request. A cancellation never executes the original action. When the pending request expires, dismiss the HUD and clear the record. The proposed 8-second TTL is an initial UX parameter, not a validated invariant; make it configurable and measure it.

### 21.4 HUD and optional TTS

- A compact, non-focus-stealing HUD is the preferred clarification surface; it must not steal focus from the target application.
- HUD choices should show the best verified labels available, such as title, application and monitor. Never fabricate a media title.
- Optional offline TTS may be considered where visual feedback is insufficient. It is not required for the initial implementation.
- If TTS is enabled, use the existing TTS/VAD lockout contract, a short post-playback guard and tests against speaker-to-microphone self-triggering.
- Support voice reply and, where the HUD implementation allows it, explicit HUD/keyboard selection. Do not require a general speech dialogue loop.

---

## 22. Safety, target revalidation and execution authority

False execution is more costly than an honest abstention. Keep authorization deterministic and independent from NLU model output.

### 22.1 Risk classes

Use operation-specific risk policy rather than one global confidence threshold:

| Class | Examples | Policy |
|---|---|---|
| Protective | Emergency stop, stop/cancel active operation, mute voice input | Must remain available and must not be delayed by expensive context providers; cannot clear the native emergency-stop latch |
| Reversible | Pause/resume media, minimize/maximize/restore window, bounded scroll | Execute only with a unique valid target and satisfied state preconditions; clarify on ties |
| Potentially destructive or consequential | Close tab/window, quit app, pointer click on a destructive control, drag/drop or external submission | Separate authorization and stronger target checks; confirmation where required; keep disabled until the operation's own acceptance gate passes |

A generic `CLICK` is not inherently safe or destructive; the risk depends on the resolved UI target and application consequence. The same click mechanism must not bypass application-specific safety policy.

### 22.2 Immediate pre-dispatch revalidation

Immediately before dispatch, re-check the minimum invariants relevant to the operation:

- Pending operation is current, not cancelled, expired, duplicated or pre-empted.
- Stable target identifier still resolves to the same window/process/session/tab identity.
- Target still exists, is visible/eligible and supports the requested operation.
- Current playback/window/UI state still requires the requested transition.
- Monitor topology and coordinate transform still match the snapshot.
- Pointer/UI element geometry and hit-test have not become stale or occluded for coordinate-based actions.
- No physical mouse/keyboard override or incompatible hand pinch/drag has taken ownership.
- Required permission/capability is available; elevated/secure surfaces are not bypassed.
- Native InputClient/C++ session is healthy for actions routed through it.
- The action is permitted by the current GLIDE session/emergency-stop state.

“Atomic” OS validation cannot guarantee that the desktop will not change between a check and the underlying OS call. Describe this as immediate pre-dispatch revalidation, minimize the check/dispatch interval, use stable handles and verify the postcondition. Never claim a universal 20 ms atomicity guarantee.

If any invariant fails, abort with a typed reason. Do not retarget to the next-scoring candidate and do not automatically retry a non-idempotent operation.

### 22.3 Dispatch and verification

Preserve the existing authority boundaries:
- Voice Worker provides audio/transcript evidence only.
- VoiceCoordinator/HybridOrchestrator resolves and authorizes.
- Native pointer/keyboard actions go through the existing single InputClient/C++ InputRouter session.
- Media, browser and window semantic operations use approved, typed platform adapters controlled by the coordinator.
- Rust remains responsible for process supervision and hosting the bounded HUD/TTS surface.
- No worker or local model may execute arbitrary shell commands, PowerShell, JavaScript, raw SendInput or an unvalidated OS action.

Verify outcomes using the L1/L2/L3 model in `9. An acknowledgement is not proof that an application state changed.

---

## 23. Dataset, evaluation and production-readiness evidence

Use data to reveal failures before deciding to train. Maintain four independent evaluation boundaries so that an ASR error is not mistaken for target-resolution failure.

### 23.1 Dataset types

| Dataset | Purpose | Training required initially? |
|---|---|---|
| Recorded audio + gold transcript | ASR WER, entity/name recall and accent/noise evaluation | No; evaluation first |
| Text utterance + gold intent/slots | Natural-language intent, paraphrase, negation and OOD evaluation | No for rule/embedding baseline; later training only if justified |
| IntentFrame + DesktopContextSnapshot + expected result | Target resolver must return the correct target ID or clarification/abstention | No; deterministic evaluation only |
| End-to-end audio + mock/live context + expected operation | Validate ASR → NLU → resolver → clarification → safety → adapter | No; integration/system evaluation |

Start with a representative pilot corpus and grow it based on observed error categories and learning curves. Do not treat any proposed count such as 3,000, 4,500 or 5,000 utterances as a prerequisite before baseline evidence exists.

Include:
- Multiple speakers and English accent varieties, including Indian English.
- Natural paraphrases, speaking rates and microphone distances.
- Quiet and noisy recordings (keyboard, fan, room speech, TV/video audio).
- Negation, self-correction, incomplete phrases and homophones.
- Hard negatives: background conversation, quoted instructions, dictation, “clickbait”, “pause for thought”, “close friend”.
- Named application/window/media titles, including unfamiliar names.
- Opaque or unavailable targets and ambiguous multi-target snapshots.

Split evaluation by speaker and paraphrase/template family. Do not allow near-identical recordings or sentence templates to leak between training and held-out test sets.

Raw microphone data remains volatile by default. Any collection of real audio for the corpus requires explicit user consent, a documented retention policy and local-only handling.

### 23.2 Measure four separate stages

1. **ASR:** WER, command entity recall and slot-token preservation on recorded audio.
2. **NLU:** intent macro-F1, slot-span F1, held-out paraphrase recall, negation/hard-negative errors, OOD false-positive rate and confidence calibration.
3. **Target resolution:** exact target-ID top-1 accuracy when unique; ambiguity detection precision/recall when multiple candidates tie; abstention correctness when metadata is insufficient.
4. **Execution/safety:** verified postcondition, false execution rate, stale-target block rate, duplicate suppression, cancellation and clarification success.

Also record end-to-end p50/p95 latency, CPU/RAM overhead and vision-loop impact on representative hardware. Measure long-running stability and multi-monitor hot-plug behavior.

Acceptance values must be agreed after baseline measurement. Do not use illustrative accuracy, confidence or latency figures from an external proposal as if GLIDE had achieved them.

---

## 24. Revised implementation sequence and architecture decisions

This amendment adds target-resolution prerequisites to the existing V1-G1 through V1-G7 delivery gates; it does not authorize skipping a gate or enabling all voice actions at once.

| Work stage | Focus | Required exit evidence |
|---|---|---|
| G1 — Existing integrated observation baseline | Supervised voice runtime, VAD/STT, event delivery; zero OS/application actions | Existing G1 acceptance evidence; no action dispatch |
| G2 — Intent schema and deterministic parser | Canonical closed ontology, slot schema, negation/OOD/repair handling, shadow-mode IntentFrame | Unit tests and labelled text corpus; no target-dependent action enabled solely by a parser result |
| G3 — Speech anchor, desktop context foundation and bounded resolution | Correct display/pointer/gaze/hand/focus anchors; versioned context; initial Windows window/monitor provider; operation-specific resolver; basic clarification manager; pointer/scroll safety | Mocked and hardware-backed snapshots; stale context/override tests; ambiguous targets produce clarification or abstention |
| G4 — Media | GSMTC discovery, session state, multi-session candidate resolution | Unique session executes; multiple sessions clarify; stale/unknown media state fails closed |
| G5 — Browser | MV3 extension and Native Messaging bridge; stable per-tab/window context and target IDs | Per-tab discovery/control where supported; bridge security and tab mutation race tests |
| G6 — Window/application | Native window context and approved minimize/maximize/restore/switch/allow-listed launch | Correct window selection across monitors/multiple instances; permission/modal/virtual-desktop tests |
| G7 — Full context, arbitration and acceptance | Additional ambiguity scenarios, multimodal conflicts, feedback, physical and long-run tests | Full red-team matrix and per-platform acceptance evidence |

If the existing implementation group boundaries require adjustment, update the table and acceptance gates together through an architecture decision; do not implement media/window actions before their required context and clarification foundations exist.

### 24.1 Explicitly deferred architecture choices

- Custom intent-model fine-tuning until held-out evaluation demonstrates a material gap in deterministic rules plus pretrained semantic matching.
- Local SLM/LLM fallback, especially on the critical path.
- General-purpose conversational behaviour or compound agentic desktop plans.
- Arbitrary screen OCR/VLM as the default target resolver.
- Broad accessibility-tree crawling.
- Full cross-platform window/media parity before Windows 11 behavior is validated.
- Closing windows, quitting applications and other destructive actions until their own safety gates are approved.
- Persisting raw audio or private desktop context by default.

### 24.2 Decision summary

| Decision | Current direction |
|---|---|
| Language understanding | Closed intent ontology; deterministic parser first; optional offline embeddings after benchmark |
| Model training | Not required to begin; fine-tune a compact intent/slot model only if evaluation justifies it |
| Local LLM | Deferred; never an action authority |
| Target selection | Deterministic, operation-specific matching against fresh desktop context |
| Multi-monitor handling | Real display geometry, stable window/session IDs, topology epoch and explicit spatial qualifiers |
| Media targeting | OS media sessions plus approved browser per-tab integration; audio meters are activity hints only |
| Ambiguity | Bounded one-request clarification; no guessing |
| Safety | Risk-tiered deterministic policy and immediate pre-dispatch revalidation |
| Process topology | Preserve existing voice worker, Rust supervisor, Python orchestration and C++ input authority |
| Platform rollout | Windows 11 first; other desktop environments require separately verified adapters |

**Architecture rule:** GLIDE must determine what operation the user intends, what exact observable desktop entity that operation applies to, and whether the evidence is sufficient to proceed. If the target cannot be identified, GLIDE must ask a bounded question or abstain. It must never invent desktop state or choose a target merely because one candidate has the highest score.

---

## 25. Amendment record — 2026-11-07

This amendment consolidates the useful engineering recommendations from the Claude architecture review and Argon's 20-page proposal with the existing GLIDE voice baseline. It intentionally adopts the shared core (intent/target separation, live desktop context, operation-specific target resolution, bounded clarification and pre-dispatch safety) while deferring premature model training, an always-on local SLM, unvalidated numeric thresholds and broad cross-platform implementation.

This amendment is documentation only. It does not enable voice action dispatch, change the V1-G1 observation-only boundary, merge feature-branch source into main, or claim that any proposed context provider, classifier, HUD clarification flow or media/window adapter has been implemented or hardware-validated.
