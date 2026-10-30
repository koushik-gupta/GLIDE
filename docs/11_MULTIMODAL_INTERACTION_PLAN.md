# 11 — Multimodal Interaction Plan
## Hand-First Control, Gaze Pointer Tracking, and Voice Commands

**Status:** ✅ PRODUCT DIRECTION ACCEPTED — 2026-10-30  
**Document class:** Product and interaction amendment. This document adds the multimodal direction to the existing GestureFlow baseline; it does not claim that these capabilities are already implemented.  
**Applies to:** Product vision, runtime architecture, gesture engine, UI, research, quality, roadmap, and risk decisions.  
**Precedence:** Where an older design note conflicts with this plan, use this document for the intended product direction. Keep older material for historical context unless it is explicitly marked obsolete.

---

## 1. Product decision

GestureFlow remains a **hand-gesture-first desktop interaction system**. Gaze and voice are important supporting input modalities, but they do not replace the hand gesture experience.

The product has three cooperating input modalities:

1. **Hand gestures — primary control.** The user's hand provides deliberate, continuous control and direct gesture actions such as clutch release, pinch click/drag, and scrolling.
2. **Gaze — smooth pointer tracking and target pointing only.** Eye gaze estimates where the user is looking and moves the pointer smoothly. It is not an action language and must not trigger clicks through blinking, winking, squinting, or other eyelid/facial gestures.
3. **Voice — explicit command and confirmation layer.** The user can look at a UI control or point at it with the hand, then say a supported command such as **“click”** or **“click it”**. Voice confirms the action at the current, safely resolved pointer target; it does not independently guess which control the user means.

The modalities should complement one another rather than compete for the cursor or fire duplicate actions.

## 2. Interaction contract

### 2.1 Hand gestures stay primary

The existing hand gesture vocabulary and clutch interaction remain the foundation. Hand input is the preferred modality for deliberate cursor movement and direct actions. PINCH continues to provide the existing gesture-based click/drag interaction, subject to the safety and arming rules in `03_GESTURE_ENGINE.md`.

When deliberate hand control is active, the hand owns the pointer. Gaze must not fight the hand by moving the cursor at the same time. The implementation may keep gaze estimation running for readiness or target context, but it must not inject competing pointer movement.

### 2.2 Gaze is a pointer signal, not an action signal

Gaze-only scope:

- Estimate the user's point of regard.
- Map it to a pointer/target position using calibration.
- Smooth noisy samples and suppress small involuntary eye movements.
- Allow gaze to position the pointer over a control so a separate voice command can act on it.
- Yield pointer authority to deliberate hand control and physical mouse use.

Explicitly excluded from the current plan:

- Right-eye or left-eye wink clicks.
- Blink-to-click, double-blink, squint, or eyelid state commands.
- Gaze dwell auto-click or automatic activation without a separate command.
- Treating normal blinking as a command.
- Voice or gaze silently changing hand-gesture meanings.

Calibration and smoothing are required; raw iris coordinates must never be sent directly to OS input. If gaze confidence is poor, the pointer should hold its last safe position or yield control rather than jump unpredictably.

### 2.3 Voice confirms an action at the active target

The initial voice interaction is deliberately simple:

1. The user positions the pointer over a button/control using **gaze** or **hand pointing**.
2. The system confirms that a usable pointer target is present and stable enough.
3. The user issues a short supported voice command, initially **“click”** / **“click it”**.
4. The voice recogniser produces a command candidate; a deterministic command parser validates it.
5. The safety gate checks listening state, recognition confidence, command freshness, target stability, and input arbitration.
6. The system performs exactly one ordinary click at the resolved pointer position and gives visible/audible feedback.

The first release should support a narrow allow-list, not arbitrary natural-language execution. Additional commands (for example, double-click, right-click, scroll, pause, resume, and cancel) may be added after the click path is reliable and each command has explicit tests. They are candidates, not a promise that all are in the first milestone.

The voice layer is not a general-purpose assistant, dictation engine, shell, or unrestricted LLM tool executor.

### 2.4 Pointer authority and action arbitration

Use one authoritative pointer position at a time:

| Priority | Source | Behaviour |
|---|---|---|
| 1 | Physical mouse / explicit user override | Immediately suppresses automated pointer movement and prevents a stale voice target from being activated |
| 2 | Deliberate hand control | Primary GestureFlow pointer source while the user is actively using hand gestures |
| 3 | Gaze tracking | Smooth pointer source when hand control is not actively engaged and gaze tracking is enabled |
| Action layer | Voice command | Does not move the pointer; requests a whitelisted action at the current resolved target |

A voice command must never combine a stale gaze position with a newer hand position. The arbiter records which source owns the target and its timestamp. If ownership changes, the target must be revalidated before a voice action can execute.

PINCH remains a direct hand action. Voice is an additional way to invoke supported actions at a hand- or gaze-positioned target, not a requirement for ordinary gesture operation.

## 3. Voice subsystem design

### 3.1 Pipeline

```
Microphone (explicitly enabled/listening state)
        |
        v
Local speech recognition adapter
        |
        v
Command normalisation
        |
        v
Deterministic allow-listed intent parser
        |
        v
Multimodal safety gate
  - listening is active
  - command confidence is adequate
  - phrase is fresh and not a duplicate
  - pointer source/target is current and stable
  - no physical-mouse override or unsafe state
        |
        v
Existing input/action dispatcher
        |
        v
One action + UI feedback + audit-safe event log
```

Keep the speech recogniser behind an adapter so the project can compare offline engines without coupling the interaction logic to one vendor or library. Evaluate recognition quality, latency, Windows compatibility, packaging size, CPU/RAM usage, and language/accent performance before selecting an implementation.

### 3.2 Listening and privacy defaults

- Use push-to-talk or a clearly enabled, visibly indicated listening session as the initial default. Do not ship always-on microphone capture as the default.
- Speech recognition should run locally/offline for the product's privacy promise. Cloud speech APIs are out of scope unless the product privacy model is deliberately revised.
- Do not persist raw audio. Do not upload audio, transcripts, or voiceprints.
- Do not build speaker identification or infer identity from voice.
- Show an unmistakable microphone/listening indicator and a clear way to stop listening.
- A microphone permission/device failure must not disable hand or gaze control.
- Log command category, outcome, and non-sensitive diagnostics only; do not log full transcripts by default.

### 3.3 Safe command semantics

- Accept only documented commands and aliases.
- Unknown, low-confidence, ambiguous, stale, or repeated commands are ignored with feedback.
- One utterance can produce at most one action.
- No command may execute arbitrary code, open a shell, run a URL, or invoke unrestricted tools.
- “Click” requires a current target position from the active pointer source. If there is no stable target, do not click.
- For the initial implementation, issue a normal OS pointer click at the resolved coordinates. Where UI Automation metadata is available, it may be used for target validation and feedback; it must not be a hard dependency for every application.
- The system must release held buttons and cancel pending voice actions on emergency stop, application shutdown, or loss of a required safety condition.

## 4. Gaze tracking requirements

Gaze is retained as a meaningful capability, but its responsibility is narrowed to pointer tracking.

- Calibrate screen mapping and persist calibration per user/device profile.
- Use confidence/quality checks and temporal smoothing; evaluate the 1€ filter or an appropriate gaze-specific filter rather than assuming the hand filter parameters are correct.
- Account for screen resolution, display scaling, monitor selection, camera position, and head movement.
- Prevent cursor drift when the user is not intentionally directing gaze at the screen; evaluate fixation stability and a configurable neutral/hold behaviour.
- Do not require the user to suppress natural blinking.
- Never map eye openness, wink, or blink events to clicks or other actions.
- Validate gaze accuracy and stability separately from hand pointer accuracy.
- When tracking confidence falls below the validated threshold, hold or gracefully yield pointer authority; never teleport the cursor.

Gaze accuracy is inherently less precise than a physical mouse on many webcams. The UI should communicate readiness and calibration quality honestly and should not promise pixel-perfect pointing.

## 5. Hand and voice target interaction examples

| User behaviour | Expected result |
|---|---|
| POINT and move hand | Hand controls pointer |
| PINCH while tracking | Existing hand click/drag behaviour |
| FIST | Existing clutch release/freeze behaviour |
| Hold gaze over a control while hand is inactive | Gaze positions the pointer smoothly; no action occurs |
| Gaze at a control and say “click” | One click, only after voice and target safety checks pass |
| POINT at a control and say “click it” | One click at the hand-owned pointer position |
| Blink or wink while looking at a control | No command and no click |
| Say “click” while no valid target is resolved | No click; explain that a target is not ready |
| Speak while listening is off | No action |
| Move a physical mouse during a pending voice command | Cancel/revalidate the pending target; do not act on stale coordinates |

## 6. UI implications

The product UI should present three clear but distinct controls:

- **Gestures:** primary input surface, gesture status, calibration and sensitivity.
- **Gaze:** tracking status, calibration, smoothing/hold behaviour, monitor selection and pointer-source status. No wink/blink action settings.
- **Voice:** microphone permission/device, push-to-talk or listening control, recognition status, supported command reference, confidence/error feedback, and a visible privacy indicator.

The home/system surfaces should communicate which pointer source currently has authority (Hand, Gaze, or Physical Mouse) and whether voice listening is enabled. Do not show recognition or target metrics as real unless they come from the active runtime. Keep “not available” distinct from “ready”.

## 7. Safety and failure handling

| Failure | Required behaviour |
|---|---|
| Gaze confidence drops | Hold last safe pointer position or yield; no click |
| Hand tracking drops | Release held buttons safely; do not let gaze create an unintended click |
| Voice confidence/intent is ambiguous | Ignore command and request a repeat |
| No target / target changed recently | Do not execute voice action |
| Duplicate speech event | Deduplicate; at most one action per utterance |
| Physical mouse override | Suppress automated pointer movement and cancel stale pending voice action |
| Microphone unavailable | Disable voice only; hand and gaze remain available |
| Speech engine crashes | Fail closed for voice; report status; other inputs continue |
| Emergency stop | Stop all automated input, release held buttons, cancel voice actions and stop microphone capture |

The hand safety engine and voice safety gate must be tested together. A command being recognised is not sufficient proof that it is safe to execute.

## 8. Research and acceptance gates

Do not select numeric confidence, dwell, or latency thresholds by intuition. Determine them using recorded data and user testing.

Minimum acceptance evidence before enabling voice click by default:

- No action while the microphone is disabled.
- No action from ordinary conversation, background media, or unsupported phrases in the negative test set.
- No duplicate click for one utterance.
- No click when gaze/hand target is missing, stale, unstable, or has changed ownership.
- Correct click on the intended control across supported applications and display scaling.
- Measured false activation rate, missed-command rate, command-to-action latency, and CPU/RAM cost.
- Clear indication when the microphone is listening and when a command was accepted or rejected.
- No raw audio or full transcript persisted or transmitted.
- Hand gesture click/drag/scroll still works independently when voice is unavailable.
- Gaze tracking is evaluated for median/p90 pointing error, precision/jitter, loss/recovery, and fatigue; blink/wink does not trigger actions.

A narrow pilot should precede expanding the command vocabulary.

## 9. Scope boundaries

**In scope for the new direction:** hand gesture control as the primary interaction, gaze-only smooth pointer tracking, and voice-confirmed actions at a gaze- or hand-positioned target.

**Not in the initial scope:** eye-blink/wink gestures, gaze dwell-click, always-on listening, cloud speech recognition, free-form voice assistant, dictation, speaker recognition, arbitrary voice-triggered OS commands, and automatic target activation without an explicit supported command.

**Deferred:** expanded voice command vocabulary, wake-word activation, semantic UI element selection by spoken name, and application-specific voice workflows. Consider these only after the initial multimodal path is measured and safe.

## 10. Implementation sequence

1. Confirm one supported hand-control runtime and preserve its safety guarantees.
2. Stabilise gaze as a pointer source with explicit calibration, confidence, smoothing and source arbitration; remove/disable all eye-action triggers from the product path.
3. Add a voice adapter and local speech-recognition evaluation; do not bind the app to a recogniser before measurement.
4. Implement a deterministic command parser for “click” / “click it”.
5. Add target freshness/stability checks and one-shot dispatch through the existing input layer.
6. Add UI listening/privacy/status surfaces and failure feedback.
7. Test hand-only, gaze-plus-voice, hand-plus-voice, and physical-mouse override scenarios.
8. Expand command vocabulary only through separately tested additions.

---

*This document records the product direction accepted on 2026-10-30. It supplements, and where explicitly stated supersedes, older design notes without erasing the historical implementation record.*
