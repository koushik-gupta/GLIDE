# ADR 0013 — Authenticated Daemon-to-Worker Control Routing for Single-Session IPC

- **Status:** Accepted & Implemented (Phase 2.2)
- **Date:** 2026-04-12
- **Components:** `daemon/src/ipc/api_server.rs`, `daemon/src/engine_supervisor.rs`, `ai/src/main_hybrid.py`, `ai/src/input_client/client.py`, `core/src/pipeline/IpcServer.cpp`

---

## 1. Context & Problem Statement

GLIDE's native input security architecture enforces a **single active control session** invariant on the C++ `IpcServer`:

- **Windows:** `CreateNamedPipeA` is configured with `nMaxInstances = 1`, `FILE_FLAG_FIRST_PIPE_INSTANCE`, `PIPE_REJECT_REMOTE_CLIENTS`, and a current-user SID DACL.
- **Linux / macOS:** The Unix-domain socket listener (`0600` inside a `0700` per-user runtime directory) accepts a single active client session and immediately rejects any secondary connection with `session.reject` (`status: "INVALID_SESSION", error: "Another active input session is already connected"`).

During normal operation, the Python vision/interaction worker (`ai/src/main_hybrid.py`) owns that single active IPC connection via `InputClient`.

In Phase 2.1, the Rust HTTP API handlers (`POST /api/action/pause` and `POST /api/action/resume` in `daemon/src/ipc/api_server.rs`) attempted to call `send_engine_control_command()`, which opened a *second* transient IPC connection to the C++ engine, sent `session.hello` + `control.pause`/`control.resume`, and ignored the result (`let _ = ...`). Because the Python worker already held the single active session:

1. On Unix, the C++ `IpcServer` rejected the daemon's second connection with `session.reject`.
2. On Windows, opening the single-instance named pipe failed with `ERROR_PIPE_BUSY`.
3. The HTTP endpoints unconditionally returned `200 OK` (`{"status": "pause_sent"}` / `{"status": "resume_sent"}`), masking the failure from the desktop UI.

---

## 2. Decision

We adopt **Option 1: Authenticated Daemon-to-Worker Control Channel (`GLIDE_CTRL_REQ` / `GLIDE_CTRL_RESP`)** routed through `EngineSupervisor` to the Python worker's active `InputClient` session, while retaining direct `send_engine_control_command_with_timeout()` strictly for supervisor-owned lifecycle operations when the Python worker is not connected (startup readiness probes and post-worker shutdown cleanup).

### 2.1 Why Option 1 Was Chosen Over Alternatives

| Option | Description | Evaluation |
| :--- | :--- | :--- |
| **Option 1 (Selected)** | **Daemon → Worker → C++ Engine** via supervised `stdin`/`stdout` control framing (`GLIDE_CTRL_REQ` / `GLIDE_CTRL_RESP`) | Preserves the single-session C++ IPC security invariant, keeps `InputClient` and `HybridOrchestrator` state synchronized with the C++ `InputRouter`, requires no additional OS sockets/pipes, and works identically on Windows, macOS, and Linux. |
| **Option 2 (Rejected)** | **Separate privileged control channel in C++** | Expands the C++ local IPC attack surface with a second listener endpoint, introduces split-brain state between the Python worker's `HybridOrchestrator` and the C++ `InputRouter` (e.g., camera loop attempting mouse-override resume while UI paused), and complicates Windows single-instance pipe lifecycle. |

---

## 3. Protocol & Execution Flow

```text
React UI / Tray
   │  POST /api/v1/action/pause (or /resume)
   ▼
Rust Axum API (`api_server.rs`)
   │  EngineSupervisor::dispatch_control_action(action, timeout=1500ms)
   ▼
Rust Supervisor (`engine_supervisor.rs`)
   │  Writes: GLIDE_CTRL_REQ {"request_id":"ctrl-<uuid>","action":"pause","timeout_s":1.5}
   ▼  (piped child stdin)
Python Worker (`main_hybrid.py` / `input_client/client.py`)
   │  1. Updates HybridOrchestrator.set_external_pause(...)
   │  2. Sends authenticated `control.pause` / `control.resume` over active InputClient
   │     session using current `session_id` and next monotonic `sequence`
   ▼
C++ Native Engine (`IpcServer` → `InputRouter` → `IInputBackend`)
   │  Validates session_id & sequence, transitions SessionState, calls release_all() on pause,
   │  and returns correlated `ack` or `error` frame with truthful `session_state`
   ▼
Python Worker → Rust Supervisor (`stdout`)
   │  Emits: GLIDE_CTRL_RESP {"request_id":"ctrl-<uuid>","action":"pause","ok":true,
   │         "status":"SUCCESS","session_state":"SESSION_READY_PAUSED","paused":true,
   │         "session_id":"<sid>","error":""}
   ▼
Rust Axum API (`api_server.rs`)
      Returns truthful HTTP status code (200 / 409 / 503 / 504) + structured JSON body
```

### 3.1 HTTP Status Code Mapping (`daemon/src/ipc/api_server.rs`)

| Runtime Condition | `ControlDispatchError` Variant | HTTP Status Code | JSON `ok` |
| :--- | :--- | :--- | :--- |
| Confirmed by C++ `InputRouter` (`ack`) | `Ok(WorkerControlOutcome)` | `200 OK` | `true` |
| Engine not running / not ready | `EngineNotReady` | `503 Service Unavailable` | `false` |
| Worker disconnected / crashed | `WorkerNotConnected` | `503 Service Unavailable` | `false` |
| Worker or C++ engine timed out | `Timeout` | `504 Gateway Timeout` | `false` |
| C++ engine rejected request (e.g. `PERMISSION_DENIED`) | `Rejected { status, message }` | `409 Conflict` | `false` |
| Transport framing error | `TransportError` | `502 Bad Gateway` | `false` |

---

## 4. Safety & Concurrency Guarantees

1. **Single Authoritative Native Input Owner:** Only the C++ `InputRouter` owns `SessionState`. Neither Rust nor Python claims pause/resume success until the C++ engine returns a correlated `ack` (`status == "SUCCESS"`).
2. **Request Correlation & Bounded Wait:** Every `GLIDE_CTRL_REQ` carries a collision-resistant `request_id` (`generate_unique_session_id("ctrl")`) registered in `EngineSupervisor::pending_ctrl_requests`. If the worker exits while a request is in flight, the worker stdout reader thread immediately drains `pending_ctrl_requests`, waking waiting callers with `ControlDispatchError::WorkerNotConnected` instead of hanging until timeout.
3. **Orchestrator Synchronization:** When paused via the daemon control channel, `HybridOrchestrator.set_external_pause(True)` suppresses hand/gaze injection and prevents physical-mouse-override expiration from auto-resuming the session until an explicit `resume` command succeeds.
