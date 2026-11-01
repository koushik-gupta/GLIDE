# IPC Command Lifecycle State Machine, Timeout Semantics & Fail-Closed Quarantine

This document specifies the formal command-delivery state machine, timeout-handling rules, bounded queue backpressure model, and fail-closed session quarantine protocol implemented in `ai/src/input_client/client.py` and `core/src/pipeline/IpcServer.cpp` (Phase 2.2 §2, §3, §9).

---

## 1. Command Delivery State Machine (`DeliveryState`)

Every outbound IPC command created by `InputClient` is represented by a `CommandRecord` that transitions deterministically through the following states:

| State | Meaning | Terminal? |
| :--- | :--- | :--- |
| `QUEUED` | Enqueued in `_send_queue`, awaiting dequeue by `_writer_loop`. Not yet assigned a wire `sequence` or transmitted. | No |
| `TRANSMITTING` | Dequeued by `_writer_loop`, assigned a strictly monotonic wire `sequence`, registered in `_pending[seq]`, and currently being written to the OS socket/pipe. | No |
| `SENT` | Complete JSON line written to the OS socket/pipe; awaiting correlated response from `_reader_loop`. | No |
| `ACCEPTED` | Intermediate state for multi-stage operations accepted by the transport. | No |
| `COMPLETED` | Server returned a correlated response (`ack`, `session.ready`, `display.info`, `cursor.info`, `health.status`) with `ok: true` and `status: "SUCCESS"`. | **Yes** |
| `REJECTED` | Rejected before send (`QUEUE_FULL`, oversized payload) or rejected by the C++ engine (`PAUSED`, `INVALID_REQUEST`, `INVALID_SESSION`, `PERMISSION_DENIED`, `UNSUPPORTED_CAPABILITY`, `RATE_LIMITED`, `EMERGENCY_STOPPED`). | **Yes** |
| `FAILED` | Local serialization failure, transport write/read disconnection (`DISCONNECTED`, `TRANSPORT_ERROR`, `QUEUE_SATURATED_FAIL_CLOSED`), or C++ `BACKEND_FAILURE` / `INTERNAL_ERROR`. | **Yes** |
| `TIMED_OUT` | Server explicitly reported `status: "TIMEOUT"` (e.g. heartbeat watchdog expiration). | **Yes** |
| `CANCELLED` | Caller's `send_command()` wait expired **while the command was still `QUEUED`**. Atomically removed from `_send_queue` under `_queue_cond`; **never transmitted**. | **Yes** |
| `DELIVERY_UNKNOWN` | Caller's `send_command()` wait expired **after transmission began (`TRANSMITTING` / `SENT` / `ACCEPTED`)** without receiving a correlated server response. Execution outcome on the C++ engine is uncertain. | **Yes** |

### 1.1 State Transition Diagram

```text
                      ┌──────────────────────────────────────────┐
                      │         _enqueue_command()               │
                      └────────────────────┬─────────────────────┘
                                           │
                          (capacity full)  │  (slot available)
                      ┌────────────────────┴────────────────────┐
                      ▼                                         ▼
                 [REJECTED]                                 [QUEUED]
               (QUEUE_FULL /                         (in _send_queue, seq=-1)
            COALESCED if move)                                  │
                                           ┌────────────────────┼────────────────────┐
                              (timeout     │                    │ (_writer_loop      │ (disconnect
                            before send)   │                    │  pops & assigns    │  before send)
                                           ▼                    │  monotonic seq)    ▼
                                      [CANCELLED]               ▼                 [FAILED]
                                   (removed atomically;   [TRANSMITTING]       (DISCONNECTED)
                                    never transmitted)          │
                                                                ├─── (sendall error) ──► [FAILED]
                                                                ▼
                                                             [SENT]
                                                                │
                     ┌─────────────────────┬────────────────────┼─────────────────────┐
        (server ack  │        (server err  │       (server      │        (wait timeout│
         SUCCESS)    │         PAUSED /    │        BACKEND_    │         after send) │
                     │         INVALID_*)  │        FAILURE)    │                     │
                     ▼                     ▼                    ▼                     ▼
                [COMPLETED]           [REJECTED]            [FAILED]         [DELIVERY_UNKNOWN]
                                                                            (seq recorded in
                                                                             _stale_sequences;
                                                                             triggers fail-closed
                                                                             session quarantine if
                                                                             state-changing)
```

---

## 2. Timeout Semantics & Late-Acknowledgement Protection

### 2.1 Timeout Before Transmission (`QUEUED` → `CANCELLED`)

1. If `rec.done_event.wait(timeout=wait_s)` expires while `rec.state == DeliveryState.QUEUED` (under `self._queue_cond`):
   - `rec` is atomically removed from `self._send_queue`.
   - `rec.state` is set to `DeliveryState.CANCELLED` (`status_code = "CANCELLED_BEFORE_SEND"`).
   - `rec.done_event.set()` is signaled.
2. In `_writer_loop()`, when popping the next command from `self._send_queue`, the writer verifies `cmd.state == DeliveryState.QUEUED and not cmd.done_event.is_set()` under `self._queue_cond` **before** allocating a `sequence` number or writing to the socket.
3. Consequently, a cancelled command is **never transmitted** and never consumes a wire sequence number.

### 2.2 Timeout After Transmission (`TRANSMITTING` / `SENT` → `DELIVERY_UNKNOWN`)

1. If `rec.done_event.wait(timeout=wait_s)` expires after `_writer_loop` has transitioned the command to `TRANSMITTING` or `SENT`:
   - `rec.sequence` is removed from `self._pending`.
   - `(rec.session_id, rec.sequence)` is appended to `self._stale_sequences` (a bounded `deque(maxlen=256)`).
   - `rec.state` is set to `DeliveryState.DELIVERY_UNKNOWN`.
2. **No Automatic Retry:** State-changing commands with `DELIVERY_UNKNOWN` are **never** retried automatically.
3. **Late Acknowledgement Filtering:** If a delayed response for `(session_id, sequence)` arrives after timeout, `_process_server_message()` detects `(self._session_id, seq) in self._stale_sequences` (or `msg_sid != self._session_id`), increments `late_acks_ignored_count`, and discards the frame without mutating any pending command or client state.

---

## 3. Fail-Closed Session Quarantine (`_quarantine_and_recover_session`)

When any state-changing or safety-critical command (`button.set`, `key.set`, `key.chord`, `control.pause`, `control.resume`, `input.release_all`) ends in `DELIVERY_UNKNOWN` — or when a release command (`button.set(down=False)`, `key.set(down=False)`, `control.pause`, `input.release_all`) fails while inputs are held or is blocked by queue saturation — local Python state and native C++ state may have diverged (for example, C++ pressed the mouse button or modifier key, but the `ack` was lost).

To guarantee that GLIDE **never leaves a stuck mouse drag or held keyboard modifier**:

1. **Immediate Transport Teardown:** `_quarantine_and_recover_session()` immediately closes the active socket/pipe via `_cleanup_connection(mark_stopped=False)`.
2. **Native Disconnect-Release Execution:** On the C++ side, `IpcServer::listen_loop()` detects peer EOF immediately and invokes `InputRouter::on_disconnect(session_id)`, which:
   - Unconditionally calls `m_backend->release_all()` (releasing every held mouse button and keyboard key at the OS level).
   - Transitions `InputRouter` to `SessionState::DISCONNECTED` (`m_enabled = false`).
   - Inserts the old `session_id` into `m_invalidated_sessions` so no stale commands from that session can ever be accepted again.
3. **Local Tracking Reset:** Python clears `_buttons_down` and `_keys_down` and fails any remaining in-flight commands for the old session.
4. **Fresh Paused Session Recovery:** When `auto_recover_quarantine=True` (default), `InputClient` establishes a brand-new connection with a fresh UUIDv4 `session_id`, completes the `session.hello` → `session.ready` handshake, and remains in **`SESSION_READY_PAUSED`** (`paused = True`).
5. **Zero State Replay:** Held buttons or keys from the quarantined session are **never** replayed on the new session, and automated input remains blocked until an explicit `resume()` is issued.

---

## 4. Truthful Local State Tracking

- **`_send_button(button, down)` & `key_set(key, down)`:** Local `_buttons_down` and `_keys_down` sets are mutated **only** inside the `on_complete` callback when `cmd.state == DeliveryState.COMPLETED`. A failed or timed-out `down=True` never pollutes `_buttons_down`/`_keys_down`, and a failed `down=False` for a currently held button/key triggers fail-closed session quarantine.
- **`pause()` & `release_all()`:** Neither method optimistically clears `_buttons_down`/`_keys_down` or reports `True` before the C++ server confirms `DeliveryState.COMPLETED`. If either command fails or times out while connected, `InputClient` fails closed by quarantining the session so native disconnect-release runs.

---

## 5. Bounded Queue Backpressure & Reserved Emergency Release Capacity

1. **Hard Queue Capacity (`_max_queue_size`):** `_send_queue` is strictly bounded. `_enqueue_command()` re-checks `len(self._send_queue) >= effective_limit` and `len(self._pending) >= self._max_pending_size` inside a `while` loop under `_queue_cond` and **never appends beyond capacity**.
2. **Reserved Emergency Release Slots (`_reserved_release_slots`):**
   - Normal commands are capped at `normal_limit = _max_queue_size - _reserved_release_slots`.
   - Emergency safety commands (`input.release_all`, `control.pause`, `session.shutdown`, `button.set(down=False)`, `key.set(down=False)`) are permitted to use the full `_max_queue_size` capacity.
3. **Pointer Coalescing & Eviction:** Low-priority `pointer.move` commands coalesce in-place by `coalesce_key` (`move:<display_id>`) and are evicted first if the queue reaches `effective_limit`.
4. **Fail-Closed Saturation Fallback:** If an emergency release or state-changing command cannot be enqueued within the wait budget because both normal and reserved slots (or `_pending`) are saturated, `_enqueue_command()` aborts and quarantines the session so native disconnect-release executes immediately.
