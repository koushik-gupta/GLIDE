# 13 — IPC Implementation Status & Runtime Safety Hardening

**Integration branch:** `integrate/argon-runtime-safety-upload`
**Target branch:** `feat/cross-platform-ipc-phase2`
**Last updated:** 2026-11-04
**Validation status:** Implementation integrated; full cross-language validation is still pending.

---

## 1. Runtime architecture

GLIDE's desktop input path is:

```text
Camera → Python vision/interaction core → private local IPC → C++ input engine → native OS backend
```

- **Python** owns camera acquisition, tracking, gesture/gaze arbitration, vision-loop liveness and the IPC client.
- **C++** owns protocol validation, the authoritative input session state, held-input tracking, physical-input telemetry and native emergency-hotkey handling.
- **Rust** supervises the engine and worker processes and hosts the local application API.

## 2. Runtime safety workstreams

| ID | Area | Integrated mechanism | Relevant validation |
|---|---|---|---|
| D1 | Vision-loop liveness and camera failure | Frame-status classification, stale-frame rejection, heartbeat tied to successful frame processing, safe recovery after camera interruption. | Python pipeline and IPC integration tests; execution pending in this integration pass. |
| D2 | Supervisor-loss detection | Parent-process monitoring and control-input EOF/error handling; fail-closed cleanup and input release. | Rust supervisor lifecycle tests; 17 passed in the recorded local run. |
| D3 | Physical-input override | Physical button, scroll and key telemetry, with fake-backend coverage for distinguishing external input from GLIDE-injected input. | New C++ telemetry test added; execution pending. Python and real-process integration validation pending. |
| D4 | Native emergency stop | Native hotkey polling, pause/resume toggle, emergency stop, held-input release and rejection of commands after stop. | New C++ hotkey lifecycle test added; execution pending. Cross-platform hardware validation remains necessary. |
| D5 | Pause-state synchronization | Native session state is propagated through IPC; queued input and gesture state are reconciled on pause transitions. | Python and subprocess integration tests; execution pending in this integration pass. |
| D6 | Non-blocking camera-thread IPC | Coalesced background cursor queries and non-blocking movement dispatch to avoid stalling frame processing. | Python latency/order tests; execution pending in this integration pass. |
| D7 | Wink/blink/dwell action restrictions | Discrete wink/blink clicks and gaze-dwell jumps are disabled while smooth gaze movement remains available. | Gaze and pipeline tests; execution pending in this integration pass. |

## 3. Validation evidence and limitations

The recorded local Rust daemon run reports **17 tests passed, 0 failed**. Rust formatting and Clippy were also reported passing after the integration fixes.

The D3/D4 C++ tests have now been added to `core/tests/test_input_backend.cpp`, but they have not yet been executed in the current validation pass. Python, full C++ and cross-process integration suites must also be run before this branch is considered merge-ready.

Synthetic FakeBackend tests do not replace physical hardware acceptance. Native hotkeys, physical input detection, permissions, multi-monitor behaviour and OS-specific input release require validation on the relevant operating systems.

No latency or memory benchmark is certified by this document. Record benchmark commands, environment and raw results before publishing numerical performance claims.

## 4. Merge gate

Do not merge this branch until:
1. C++ targets build and all C++ tests pass.
2. Python tests pass.
3. Rust tests, formatting and Clippy pass on the final branch head.
4. The complete diff is reviewed for accidental changes and stale documentation claims.
5. Remaining platform-specific hardware limitations are documented honestly.
