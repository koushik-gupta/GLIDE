# 13 — IPC Implementation Status & Runtime Safety Hardening

**Integrated target branch:** `feat/cross-platform-ipc-phase2`
**Merged PR:** [#52 — Integrate Argon runtime safety hardening (D1–D7)](https://github.com/koushik-gupta/GLIDE/pull/52)
**Merge commit:** `20a8a8bda157a42cfdea9914698dcd96cc6192d0`
**Last updated:** 2026-11-04
**Status:** D1–D7 implementation merged; automated component suites passed locally; physical interaction acceptance remains incomplete.

---

## 1. Runtime architecture

GLIDE's desktop input path is:

```text
Camera → Python vision/interaction core → private local IPC → C++ input engine → native OS backend
```

- **Python** owns camera acquisition, tracking, gesture/gaze arbitration, vision-loop liveness and the IPC client.
- **C++** owns protocol validation, authoritative input session state, held-input tracking, physical-input telemetry and native emergency-hotkey handling.
- **Rust** supervises the engine and worker processes and hosts the local application API.

## 2. Runtime safety workstreams

| ID | Area | Integrated mechanism | Current status |
|---|---|---|---|
| D1 | Vision-loop liveness and camera failure | Frame-status classification, stale-frame rejection, heartbeat tied to successful frame processing, safe recovery after camera interruption. | Implemented; automated tests passed. Physical camera interruption/recovery acceptance remains to be completed. |
| D2 | Supervisor-loss detection | Parent-process monitoring and control-input EOF/error handling; fail-closed cleanup and input release. | Implemented; Rust tests passed. Real process-loss acceptance remains separate. |
| D3 | Physical-input override | Physical button, scroll and key telemetry, with suppression of GLIDE-injected events. | Automated tests passed; partially accepted manually. Physical mouse takes control immediately and hand control resumes automatically after roughly 1–2 seconds. However, ghost right-clicks occur during ordinary hand movement, and intentional right-click pinches are sometimes missed. |
| D4 | Native emergency stop | Native hotkey polling, pause/resume toggle, emergency stop, held-input release and rejection of commands after stop. | Automated tests passed; full physical hotkey acceptance remains outstanding. |
| D5 | Pause-state synchronization | Native session state is propagated through IPC; queued input and gesture state are reconciled on pause transitions. | Implemented; automated tests passed. Manual pause-during-gesture acceptance remains outstanding. |
| D6 | Non-blocking camera-thread IPC | Coalesced background cursor queries and non-blocking movement dispatch to avoid stalling frame processing. | Implemented; automated tests passed. |
| D7 | Wink/blink/dwell action restrictions | Discrete wink/blink clicks and gaze-dwell jumps are disabled while smooth gaze movement remains available. | Implemented; automated tests passed. |

## 3. Local automated validation evidence

The following results were reported from local runs against the integration work:

| Component | Command / suite | Result |
|---|---|---:|
| Rust daemon | `cargo test --offline --manifest-path daemon/Cargo.toml` | **14 passed** |
| C++ | Windows Visual Studio build + CTest (`smoothing_filter`, `gesture_event_parser`, `input_backend`) | **3/3 tests passed** |
| Python | `python -m pytest ai/tests -q` under WSL Python 3.11.18 | **93 passed** |

These are separate component-suite results (110 test cases reported across the three suites), not a single unified test run. The Rust formatting/Clippy checks were reported passing earlier. GitHub Actions validation was not available during this work because the repository's Actions quota was exhausted.

## 4. Outstanding manual acceptance and known issues

Automated FakeBackend and mock-IPC tests do not prove real operating-system or camera behaviour. The following remain open:

1. **D3 — false and missed right-clicks:** ordinary hand movement can trigger unintended right-clicks; deliberate right-click pinches are sometimes not recognized. The gesture detector has not yet been isolated and corrected.
2. **D3 — override recovery feel:** physical mouse takeover is immediate, while hand-control recovery takes approximately 1–2 seconds. This was observed manually and should be evaluated after the right-click issue is addressed.
3. **D1:** test camera interruption, stale-frame rejection and safe recovery on the actual camera.
4. **D2:** verify supervisor termination causes the worker to fail closed and releases held input.
5. **D4:** verify native pause/resume and emergency-stop hotkeys on the target Windows machine.
6. **D5:** verify pause/resume during active gestures, including pinch/drag, with no stuck or replayed action.
7. **D6:** observe responsiveness under live camera load.
8. **D7:** confirm gaze remains smooth and continuous, with no wink/blink clicks or dwell-triggered jumps.

Use a harmless test window and keep the physical mouse available during acceptance. Do not claim the complete runtime is hardware-validated until these checks are completed.

## 5. Remaining validation policy

- FakeBackend coverage is not evidence of physical hardware acceptance.
- Native hotkeys, physical-input telemetry, camera recovery, permissions, multi-monitor behaviour and fail-safe release require testing on the relevant supported platforms.
- No latency or memory benchmark is certified by this document. Record commands, environment and raw measurements before publishing numerical performance claims.
- The right-click false-positive / missed-pinch issue is a known open defect and must remain visible in release notes and future test planning.
