# 13 — IPC Implementation Status and Follow-up Plan

**Status:** IMPLEMENTED AND REGRESSION-VALIDATED ON FEATURE BRANCH; MAIN INTEGRATION PENDING  
**Last updated:** 2026-11-03  
**Audience:** Developers, QA, project maintainers  
**Related docs:** [02_SYSTEM_ARCHITECTURE.md](./02_SYSTEM_ARCHITECTURE.md) · [08_ENGINEERING_QUALITY.md](./08_ENGINEERING_QUALITY.md) · [09_ROADMAP_AND_PHASES.md](./09_ROADMAP_AND_PHASES.md) · [12_CROSS_PLATFORM_ARCHITECTURE.md](./12_CROSS_PLATFORM_ARCHITECTURE.md)

---

## 1. Executive status

The cross-platform local IPC implementation has reached a stable implementation checkpoint. The current implementation has passed the recorded Linux and Windows build and regression-test matrix. The IPC feature work is therefore **frozen for now**; the team can move to another GLIDE subsystem while keeping a small, explicit hardening backlog.

This is not a claim that IPC is perfect, production-certified, or complete on every target operating system.

### Critical branch boundary

- Validated source branch: `feat/cross-platform-ipc-phase2`
- Validated source commit: `44f17e0b558d1ed15a33f4489613990461ce993a`
- Main branch at the time this documentation update was prepared: `70f69676633183a588f586d9b169d0b9bb0312fe`
- The validated IPC implementation has **not** been merged into `main`.
- This document and its cross-references are being added to `main` only, as requested. Documentation on `main` must not be interpreted as source-code integration.

Do not cherry-pick, merge, or force-update either branch as part of this documentation checkpoint.

---

## 2. Implemented and tested scope on the feature branch

The feature-branch implementation includes the following work:

| Area | Implementation checkpoint |
|---|---|
| Local transports | Windows named pipes; Linux Unix-domain sockets |
| Message framing | Newline-delimited JSON with bounded frame/line reading |
| Envelope validation | Protocol version, session ID, message type and payload validation |
| Sequence handling | Strict monotonic sequence validation; duplicate, stale, zero and negative sequence values rejected |
| Session handshake | Correlated `session.hello` / `session.ready` exchange |
| Command responses | ACK/error response correlation with session, sequence and request type |
| Daemon control path | Bounded response reads and propagated timeout-configuration failures |
| Windows pipe lifecycle | Removed blocking `FlushFileBuffers` from the disconnect path to avoid waiting indefinitely for unread buffered data |
| Failure handling | Regression coverage for lost ACK, fail-closed release, disconnect/reconnect, stalled peers, cancellation and shutdown |

The C++ server's message accumulator and the Rust daemon's line reader have explicit bounds. Their implementation limits are enforced in their respective components; keep the limits and protocol contract aligned when changing either side.

This table describes the validated feature-branch implementation, not the source currently present on `main`.

---

## 3. Validation evidence

All results below were supplied from local test runs against `44f17e0`. They are **not GitHub Actions results**.

### 3.1 Linux — WSL Ubuntu

| Check | Result |
|---|---:|
| C++ configure/build | Passed |
| CTest | 3/3 passed |
| Rust daemon unit tests | 17/17 passed |
| C++ ↔ Python IPC + IPC integration tests | 22/22 passed |
| Full `ai/tests` suite | 93/93 passed |

The 22 IPC tests included the real C++/Python lifecycle, lost-ACK fail-closed release, daemon-to-worker control routing, permission-denied handling, cursor readback, watchdog release, protocol hardening, queue/back-pressure behaviour, reconnect safety and the Windows-overlapped-I/O test functions present in the suite. A test passing under WSL is not equivalent to native Linux desktop/hardware acceptance.

### 3.2 Windows 11

| Check | Result |
|---|---:|
| C++ configure/build | Passed |
| CTest | 3/3 passed |
| C++ ↔ Python IPC + IPC integration tests | 12 passed, 10 skipped |
| Full `ai/tests` suite | 83 passed, 10 skipped |

The 10 IPC integration skips are expected platform-specific skips for tests that use an `AF_UNIX` mock server. The Windows-specific C++ test-host and named-pipe/overlapped-I/O tests ran and passed. The 10 full-suite skips are the corresponding expected platform-specific skips.

### 3.3 Coverage boundary

- No macOS build or runtime test has been performed.
- No native Linux desktop session (X11 or Wayland) hardware acceptance is claimed from the WSL runs.
- No sustained-load benchmark, latency percentile report, long-duration soak report, or formal security assessment is included in this checkpoint.
- GitHub Actions were deliberately not triggered during this validation because CI usage was being conserved.

---

## 4. Decision: freeze IPC and move forward

**Decision:** Do not schedule another IPC implementation sprint now. Treat the tested implementation as a stable checkpoint on its feature branch and move to the next GLIDE subsystem.

Reopen IPC work only when one of these conditions occurs:

1. A reproducible correctness or safety defect is found.
2. A security review identifies an actionable endpoint/protocol weakness.
3. Measurements show that latency, throughput, or resource usage misses an agreed target.
4. A new platform or runtime integration requires an explicit transport/protocol change.

The next product milestone should focus on end-to-end engine integration and real-world interaction validation, not speculative IPC redesign.

---

## 5. Deferred refinement backlog

These items are intentionally deferred. They are follow-up hardening tasks, not claims that the current regression suite failed.

### P1 — Security boundary verification

- Verify the Windows named-pipe security descriptor grants access only to the intended user/session.
- Verify Unix-domain socket parent-directory ownership, permissions, socket mode, stale-socket handling and symlink/path protections.
- Where supported, validate peer credentials and reject unexpected users/processes.
- Add negative tests for unauthorized peers and endpoint replacement/race scenarios.
- Revisit authentication/session-token requirements before supporting shared-machine or multi-user deployments.

**Exit evidence:** documented endpoint permission model plus automated unauthorized-peer tests on each supported OS.

### P2 — Parser and protocol robustness

- Add fuzz/property-based tests for malformed JSON, escaped strings, invalid UTF-8, deeply nested or wrong-typed payloads, oversized frames and unterminated frames.
- Add explicit tests for unsupported protocol versions, unknown message types, missing fields, duplicate/stale sequence values, mismatched session IDs and mismatched ACK request types.
- Document the message schema, error envelope, handshake state machine, frame limits and version-compatibility policy in one protocol reference.
- Keep C++ and Rust frame-size limits intentionally aligned or document why they differ.

**Exit evidence:** repeatable fuzz corpus/regression tests and a versioned protocol specification.

### P3 — Timing, cancellation and lifecycle

- Review whether the end-to-end deadline is preserved across connect, partial reads/writes, queue waits, response reads and cancellation.
- Test clients that connect and send partial frames, stop reading responses, disconnect mid-command, or reconnect with stale session data.
- Confirm all shutdown paths release held mouse buttons/keys and do not replay stale input.
- Specifically verify the Windows disconnect-without-flush behaviour under delayed ACK consumption and shutdown races.

**Exit evidence:** deterministic timeout/cancellation tests and repeated shutdown/reconnect stress runs without hangs, orphaned processes or held input.

### P4 — Performance and soak testing

- Add a reproducible benchmark for message throughput and end-to-end request/response latency.
- Record p50, p95 and p99 latency, CPU/RAM use, queue depth, rejected/coalesced movement messages and dropped/failed control messages.
- Run sustained-load and multi-hour soak tests on representative Windows and native Linux hardware.
- Establish numeric acceptance thresholds before optimisation; do not replace newline-delimited JSON with a binary protocol without benchmark evidence.

**Exit evidence:** checked-in benchmark procedure, machine/runtime metadata and dated results.

### P5 — Platform acceptance

- Run Linux X11 tests on a native desktop session and verify real input behaviour with a physical mouse override.
- Validate supported Wayland sessions separately; portal/EIS availability and user consent must be treated as runtime capabilities.
- Implement and test macOS transport and native input integration before claiming macOS support.
- Add daemon/Rust and Python IPC coverage to CI only when CI usage is approved and budget permits.

**Exit evidence:** dated per-platform acceptance reports. WSL-only testing is insufficient to claim native Linux desktop support.

### P6 — Windows warning cleanup

The Windows build emitted MSVC C4996 warnings for `getenv()` and `strcpy()` in `core/src/pipeline/IpcServer.cpp`. They did not fail the build.

- Review the exact call sites, buffer capacities and input constraints.
- Replace the calls with appropriate secure alternatives or document why the current use is safe.
- Do not silence the warning globally as a substitute for reviewing the code.
- Re-run Windows C++ build, CTest and IPC integration tests after the cleanup.

**Exit evidence:** warning-free relevant call sites and passing Windows regression tests.

---

## 6. Completion definition

The current IPC implementation checkpoint is complete for feature development when the tested feature-branch code is preserved and the validation evidence above remains reproducible.

A stronger **production acceptance** claim requires the additional security, performance, soak and native-platform evidence in §5. Those items are not prerequisites for moving on to unrelated GLIDE work, but they must be addressed before broad public deployment.

---

*Last updated: 2026-11-03*
