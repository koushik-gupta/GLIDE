# V1-G1 Integrated Runtime Implementation Plan

**Target branch:** feat/voice-v1-g1-integrated-runtime  
**Base:** feat/cross-platform-ipc-phase2 at 2c7bde0c2d0ba2a09fa29cf1ca63070deedea35c  
**Authority:** GLIDE_V1_G1_IMPLEMENTATION_BLUEPRINT(1).pdf (70 pages), docs/14_VOICE_CONTROL_ARCHITECTURE.md  
**Scope:** V1-G1 only. OBSERVATION_ONLY_G1 = True; no OS, pointer, keyboard, scroll, media, browser, or window dispatch.

## Verified branch state

The feature branch initially pointed at the IPC checkpoint with zero commits ahead of it. No implementation or test changes were present. This plan is the first tracked change on the feature branch.

## Implementation sequence (Superpowers TDD)

1. Protocol tests first: versioned event/control envelopes, strict enum and timestamp validation, 8192-byte framing limit, malformed/oversized frame rejection, monotonic sequence IDs.
2. Transport and watchdog: bounded line reader, thread-safe event/control writers, parent-process liveness and EOF fail-safe.
3. Audio foundation: 16 kHz mono float32 capture, bounded volatile ring, immediate software mute and purge, honest hardware mute status, device failure and callback stall handling.
4. VAD and segmentation: Silero ONNX CPU inference, deterministic test-only fallback, recurrent-state reset, TTS lockout and 250 ms tail guard, exact speech-onset timestamp and bounded utterance duration.
5. Local STT: faster-whisper CPU/int8 provider, in-memory audio only, normalized transcript and measured STT metadata.
6. Supervised worker: stdin control listener, stdout event framing, parent watchdog, clean shutdown, fault-isolated degraded states.
7. Coordinator: capture speech-start context, retain observation records, enforce observation-only mode, standalone restart policy without creating a second InputClient.
8. Vision integration: attach coordinator without blocking the 60 Hz loop; preserve existing InputClient and control listener; support external Rust supervision.
9. Rust integration: preserve AppConfig and loopback-origin middleware; supervise voice worker after engine and vision worker; forward validated events and controls; restart circuit breaker; ordered shutdown.
10. API and benchmark: voice status/mute/unmute endpoints; benchmark VAD, STT, memory, anchor capture and vision-loop impact.
11. Verification: Python unit/integration tests, Rust fmt/clippy/tests, dependency installation checks, Windows microphone smoke test, 60 Hz non-interference benchmark and GitHub Actions results.

## Required compatibility and safety corrections

- Extend existing configuration structs with serde defaults; do not replace the current JSON schema.
- Extend the current API router and retain validate_local_mutation_origin middleware on all mutating routes.
- Keep the existing EngineSupervisor lifecycle lock, child reaping, worker control pipe, and shutdown ordering.
- Keep the single authenticated InputClient in main_hybrid.py; voice worker must never instantiate InputClient.
- Voice worker events are observations only in G1. Reject any attempt to dispatch an action.
- Hardware mute is UNKNOWN unless the platform API returns a reliable state.
- Microphone audio remains in volatile memory and is purged immediately on software mute or shutdown.

## Acceptance gates

- No voice-driven OS or pointer dispatch in any G1 path.
- Muted/PTT-off state produces zero frames for VAD/STT.
- Software mute stops capture and clears the ring buffer immediately.
- Parent death/EOF stops capture and exits within the specified watchdog budget.
- Vision loop step_frame p95 remains within the blueprint's allowed regression.
- All protocol, audio, VAD, lockout, timestamp, restart, and zero-action tests pass.
- Rust formatting, linting, and tests pass; Windows runtime smoke test is recorded separately from CI.

## Status

- [x] Dedicated branch created.
- [x] Blueprint and existing integration boundaries inspected.
- [ ] Implementation and tests committed.
- [ ] Local and CI verification complete.
- [ ] G1 acceptance evidence recorded.

No later G2-G7 capability is authorized by this plan.
