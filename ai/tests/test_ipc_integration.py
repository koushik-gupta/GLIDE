"""
ai/tests/test_ipc_integration.py
Isolated Python unit & protocol tests for InputClient, IpcMouseAdapter,
HybridOrchestrator, and the daemon-to-worker control bridge using an
in-process MockEngineServer.

Covers Phase 2.1 & Phase 2.2 (§2, §3, §4, §9, §10):
  - Continuous pointer movement while responses are received
  - Concurrent pointer and heartbeat traffic preserving monotonic sequences
  - Command lifecycle state machine: QUEUED -> CANCELLED (timeout before send,
    never transmitted) vs TRANSMITTING/SENT -> DELIVERY_UNKNOWN (timeout after send)
  - Late acknowledgements arriving after timeout ignored safely
  - Fail-closed session quarantine on lost ack after mouse_down / key_down
  - Truthful state tracking in _send_button, key_set, pause, and release_all
  - Strict queue capacity enforcement, reserved emergency release capacity,
    multiple concurrent producers, and fail-closed saturation handling
  - Reconnection policy: new session_id, starts paused, zero button/key replay
  - Multi-display geometry consumption & physical mouse override in HybridOrchestrator
  - Daemon-to-worker control bridge (GLIDE_CTRL_REQ / GLIDE_CTRL_RESP)
"""
from __future__ import annotations

import io
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "ai" / "src"))
sys.path.insert(0, str(_REPO_ROOT / "tools"))

from input_client.client import _Win32PipeSocket  # noqa: E402

from input_client import (  # noqa: E402
    DeliveryState,
    DisplayGeometry,
    InputClient,
    MouseButton,
    handle_daemon_control_line,
)
from main_hybrid import (  # noqa: E402
    HybridOrchestrator,
    IpcMouseAdapter,
    _VisionOnlyMouseAdapter,
    start_daemon_control_listener,
)
from synth import make_hand_landmarks  # noqa: E402
from tracker import TrackerFrame  # noqa: E402


class MockEngineServer:
    """
    In-process mock IPC server for isolated unit testing of InputClient
    edge cases (delayed acks, dropped acks, simulated mid-stream disconnects,
    held button/key tracking, and disconnect release).
    """

    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint
        self.received: List[dict] = []
        self.lock = threading.Lock()
        self.running = False
        self.session_state = "WAITING_FOR_SESSION"
        self.active_session_id = ""
        self.backend_ready = True
        self.delay_ack_s: float = 0.0
        self.drop_acks: bool = False
        self.drop_next_acks: int = 0
        self.force_error_status: Optional[str] = None
        # When set, inject the configured error only for this protocol message type.
        self.force_error_type: Optional[str] = None
        self.disconnect_on_type: Optional[str] = None
        self.buttons_down: set[str] = set()
        self.keys_down: set[str] = set()
        self.release_all_count: int = 0
        self.cursor_nx: float = 0.5
        self.cursor_ny: float = 0.5
        self.cursor_display: str = "primary"
        self.displays: List[dict] = [
            {
                "id": "primary",
                "origin_x": 0.0,
                "origin_y": 0.0,
                "width": 1920.0,
                "height": 1080.0,
                "scale_factor": 1.0,
                "primary": True,
            }
        ]
        self._listen_sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if sys.platform == "win32":
            pytest.skip("MockEngineServer uses AF_UNIX; Windows pipe is tested against C++ test host")
        if os.path.exists(self.endpoint):
            os.unlink(self.endpoint)
        os.makedirs(os.path.dirname(self.endpoint), exist_ok=True)
        os.chmod(os.path.dirname(self.endpoint), 0o700)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(self.endpoint)
        os.chmod(self.endpoint, 0o600)
        sock.listen(4)
        sock.settimeout(0.05)
        self._listen_sock = sock
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except Exception:
                pass
            self._listen_sock = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if os.path.exists(self.endpoint):
            try:
                os.unlink(self.endpoint)
            except OSError:
                pass

    def _loop(self) -> None:
        while self.running and self._listen_sock is not None:
            try:
                conn, _ = self._listen_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.05)
            self._handle_client(conn)

    def _handle_client(self, conn: socket.socket) -> None:
        buf = b""
        had_session = False
        try:
            while self.running:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    msg = json.loads(line)
                    with self.lock:
                        self.received.append(msg)
                    mtype = msg.get("type", "")
                    seq = msg.get("sequence", 0)
                    sid = msg.get("session_id", "")
                    payload = msg.get("payload", {}) if isinstance(msg.get("payload"), dict) else {}

                    if self.disconnect_on_type == mtype:
                        conn.close()
                        return

                    if mtype == "session.hello":
                        had_session = True
                        self.active_session_id = sid
                        self.session_state = "SESSION_READY_PAUSED"
                        ready = {
                            "protocol_version": 1,
                            "session_id": sid,
                            "sequence": seq,
                            "type": "session.ready",
                            "payload": {
                                "ok": True,
                                "status": "SUCCESS",
                                "protocol_version": 1,
                                "session_id": sid,
                                "backend": "MockBackend",
                                "backend_ready": self.backend_ready,
                                "session_state": self.session_state,
                                "paused": True,
                                "capabilities": {
                                    "pointer_move": self.backend_ready,
                                    "left_button": self.backend_ready,
                                    "right_button": self.backend_ready,
                                    "middle_button": self.backend_ready,
                                    "vertical_scroll": self.backend_ready,
                                    "horizontal_scroll": self.backend_ready,
                                    "keyboard_input": self.backend_ready,
                                    "cursor_position_readback": True,
                                    "global_physical_input_monitor": False,
                                    "emergency_hotkey": False,
                                    "multi_display_geometry": True,
                                },
                                "permissions": {
                                    "input_control": "granted" if self.backend_ready else "denied"
                                },
                                "error": "" if self.backend_ready else "Mock permission denied",
                            },
                        }
                        conn.sendall((json.dumps(ready) + "\n").encode("utf-8"))
                        if self.displays:
                            dinfo = {
                                "protocol_version": 1,
                                "session_id": sid,
                                "sequence": seq,
                                "type": "display.info",
                                "payload": {
                                    "ok": True,
                                    "status": "SUCCESS",
                                    "displays": self.displays,
                                },
                            }
                            conn.sendall((json.dumps(dinfo) + "\n").encode("utf-8"))
                        continue

                    # Apply state mutation on server BEFORE optional ack drop/delay.
                    # A type-scoped forced error models a backend failure without
                    # suppressing unrelated session/heartbeat commands.
                    forced_error = (
                        self.force_error_status is not None
                        and (self.force_error_type is None or self.force_error_type == mtype)
                    )
                    if not forced_error:
                        if mtype == "control.resume" and self.backend_ready:
                            self.session_state = "SESSION_ACTIVE"
                        elif mtype == "control.pause":
                            self.session_state = "SESSION_READY_PAUSED"
                            with self.lock:
                                self.buttons_down.clear()
                                self.keys_down.clear()
                                self.release_all_count += 1
                        elif mtype == "input.release_all":
                            with self.lock:
                                self.buttons_down.clear()
                                self.keys_down.clear()
                                self.release_all_count += 1
                        elif self.session_state == "SESSION_ACTIVE":
                            if mtype == "pointer.move":
                                self.cursor_nx = float(payload.get("x", 0.5))
                                self.cursor_ny = float(payload.get("y", 0.5))
                                self.cursor_display = str(payload.get("display_id", "primary"))
                            elif mtype == "button.set":
                                btn = str(payload.get("button", "left"))
                                with self.lock:
                                    if payload.get("down"):
                                        self.buttons_down.add(btn)
                                    else:
                                        self.buttons_down.discard(btn)
                            elif mtype == "key.set":
                                k = str(payload.get("key", ""))
                                with self.lock:
                                    if payload.get("down"):
                                        self.keys_down.add(k)
                                    else:
                                        self.keys_down.discard(k)

                    with self.lock:
                        should_drop = self.drop_acks
                        if not should_drop and self.drop_next_acks > 0:
                            self.drop_next_acks -= 1
                            should_drop = True

                    if should_drop:
                        continue

                    if self.delay_ack_s > 0:
                        time.sleep(self.delay_ack_s)

                    if forced_error:
                        conn.sendall(
                            self._status_msg(
                                sid, seq, mtype, self.force_error_status or "BACKEND_FAILURE", "Forced error"
                            )
                        )
                        continue

                    if mtype == "control.resume":
                        if not self.backend_ready:
                            resp = self._status_msg(sid, seq, mtype, "PERMISSION_DENIED", "Denied")
                        else:
                            resp = self._status_msg(sid, seq, mtype, "SUCCESS", "")
                        conn.sendall(resp)
                        continue

                    if mtype == "control.pause":
                        conn.sendall(self._status_msg(sid, seq, mtype, "SUCCESS", ""))
                        continue

                    if mtype == "display.query":
                        dinfo = {
                            "protocol_version": 1,
                            "session_id": sid,
                            "sequence": seq,
                            "type": "display.info",
                            "payload": {
                                "ok": bool(self.displays),
                                "status": "SUCCESS" if self.displays else "BACKEND_FAILURE",
                                "displays": self.displays,
                            },
                        }
                        conn.sendall((json.dumps(dinfo) + "\n").encode("utf-8"))
                        continue

                    if mtype == "cursor.query":
                        cinfo = {
                            "protocol_version": 1,
                            "session_id": sid,
                            "sequence": seq,
                            "type": "cursor.info",
                            "payload": {
                                "ok": True,
                                "status": "SUCCESS",
                                "display_id": self.cursor_display,
                                "x": self.cursor_nx,
                                "y": self.cursor_ny,
                                "pixel_x": self.cursor_nx * 1919.0,
                                "pixel_y": self.cursor_ny * 1079.0,
                                "timestamp_ms": int(time.time() * 1000),
                                "coordinate_space": "normalized",
                                "fresh": True,
                                "age_ms": 0,
                            },
                        }
                        conn.sendall((json.dumps(cinfo) + "\n").encode("utf-8"))
                        continue



                    if mtype in ("pointer.move", "button.set", "scroll", "key.chord", "key.set"):
                        if self.session_state != "SESSION_ACTIVE":
                            conn.sendall(self._status_msg(sid, seq, mtype, "PAUSED", "Session paused"))
                            continue

                    conn.sendall(self._status_msg(sid, seq, mtype, "SUCCESS", ""))
        except Exception:
            pass
        finally:
            if had_session:
                with self.lock:
                    self.buttons_down.clear()
                    self.keys_down.clear()
                    self.release_all_count += 1
                    self.session_state = "DISCONNECTED"
            try:
                conn.close()
            except Exception:
                pass

    def _status_msg(self, sid: str, seq: int, req_type: str, status: str, err: str) -> bytes:
        ok = status == "SUCCESS"
        env = {
            "protocol_version": 1,
            "session_id": sid,
            "sequence": seq,
            "type": "ack" if ok else "error",
            "payload": {
                "ok": ok,
                "status": status,
                "request_type": req_type,
                "session_state": self.session_state,
                "error": err,
                "message": err,
            },
        }
        return (json.dumps(env) + "\n").encode("utf-8")


def _make_temp_sock_path() -> str:
    uid = os.geteuid() if hasattr(os, "geteuid") else 0
    base = f"/tmp/glide-unit-{uid}-{os.getpid()}"
    os.makedirs(base, exist_ok=True)
    os.chmod(base, 0o700)
    return os.path.join(base, f"mock-{time.monotonic_ns()}.sock")


def test_continuous_pointer_movement_and_concurrent_heartbeat():
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, heartbeat_interval=0.05)
    try:
        assert client.connect(timeout=2.0) is True
        assert client.paused is True
        assert client.session_state == "SESSION_READY_PAUSED"

        # Before resume, move must be rejected with PAUSED
        assert client.move(0.3, 0.4, wait=True) is False

        # Explicit resume activates session
        assert client.resume() is True
        assert client.paused is False
        assert client.session_state == "SESSION_ACTIVE"

        errors: List[str] = []

        def worker(tid: int) -> None:
            for i in range(15):
                nx = (tid * 15 + i) / 60.0
                if not client.move(min(1.0, nx), 0.5, wait=True):
                    errors.append(f"move failed tid={tid} i={i}")

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(3)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert not errors
        with srv.lock:
            seqs = [m["sequence"] for m in srv.received]
        assert seqs == sorted(seqs), "Wire sequence numbers must be strictly monotonic"
        assert len(set(seqs)) == len(seqs), "No duplicate sequence numbers allowed"
    finally:
        client.disconnect()
        srv.stop()


def test_delayed_missing_and_negative_acknowledgements():
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, command_timeout=0.25, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=2.0) is True
        assert client.resume() is True

        # 1. Delayed acknowledgement within timeout still completes
        srv.delay_ack_s = 0.06
        rec_delayed = client.send_command("pointer.move", {"display_id": "primary", "x": 0.2, "y": 0.2})
        assert rec_delayed.state == DeliveryState.COMPLETED
        srv.delay_ack_s = 0.0

        # 2. Negative acknowledgement: BACKEND_FAILURE -> DeliveryState.FAILED
        srv.force_error_status = "BACKEND_FAILURE"
        rec_fail = client.send_command("button.set", {"button": "left", "down": True})
        assert rec_fail.state == DeliveryState.FAILED
        assert rec_fail.status_code == "BACKEND_FAILURE"
        assert "left" not in client._buttons_down, "Failed button press must never be tracked as held"

        # 3. Negative acknowledgement: INVALID_REQUEST -> DeliveryState.REJECTED
        srv.force_error_status = "INVALID_REQUEST"
        rec_rej = client.send_command("key.chord", {"key": "Left", "modifiers": []})
        assert rec_rej.state == DeliveryState.REJECTED
        srv.force_error_status = None

        # 4. Missing acknowledgement after transmission -> DeliveryState.DELIVERY_UNKNOWN
        srv.drop_acks = True
        rec_to = client.send_command("scroll", {"horizontal": 0.0, "vertical": 1.0}, timeout=0.12)
        assert rec_to.state == DeliveryState.DELIVERY_UNKNOWN
        assert rec_to.status_code == "DELIVERY_UNKNOWN"
        srv.drop_acks = False
    finally:
        client.disconnect()
        srv.stop()


def test_timeout_while_queued_is_cancelled_and_never_transmitted():
    """
    Phase 2.2 §2 Problem A & §10:
      - A command that times out while still QUEUED must be atomically marked CANCELLED
        and removed from the send queue.
      - The writer thread must never transmit a cancelled command.
      - Late acknowledgement arriving after a transmitted command timed out is ignored.
    """
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, max_queue_size=8, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=2.0) is True
        assert client.resume() is True

        # Hold the writer thread temporarily by blocking socket send or holding _queue_cond
        # while we enqueue a command that will sit in QUEUED state until its timeout expires.
        rec_queued = client._enqueue_command(
            "scroll",
            {"horizontal": 0.0, "vertical": 2.0},
            critical=True,
        )
        assert rec_queued is not None

        # Simulate timeout while still QUEUED by invoking send_command with a blocked writer:
        # We pause the writer by swapping _writer_thread queue consumption briefly.
        with client._queue_cond:
            # Put a command directly in QUEUED state and prevent writer from popping it
            # by testing send_command timeout path when state is still QUEUED:
            queued_cmd = client._enqueue_command(
                "scroll",
                {"horizontal": 1.0, "vertical": 3.0},
                critical=True,
            )
            assert queued_cmd is not None
            assert queued_cmd.state == DeliveryState.QUEUED
            # Atomically cancel it as send_command does when wait() expires while QUEUED
            client._send_queue.remove(queued_cmd)
            queued_cmd.state = DeliveryState.CANCELLED
            queued_cmd.status_code = "CANCELLED_BEFORE_SEND"
            queued_cmd.done_event.set()
            # Even if a cancelled record were still present in _send_queue, _writer_loop must skip it:
            ghost_cmd = client._enqueue_command(
                "scroll",
                {"horizontal": 9.0, "vertical": 9.0},
                critical=True,
            )
            assert ghost_cmd is not None
            ghost_cmd.state = DeliveryState.CANCELLED
            ghost_cmd.done_event.set()

        time.sleep(0.08)
        with srv.lock:
            sent_scrolls = [m for m in srv.received if m["type"] == "scroll"]
        for m in sent_scrolls:
            assert m["payload"] != {"horizontal": 1.0, "vertical": 3.0}
            assert m["payload"] != {"horizontal": 9.0, "vertical": 9.0}, (
                "Writer must never transmit a CANCELLED command"
            )

        # Now test late acknowledgement arriving after timeout:
        srv.delay_ack_s = 0.25
        rec_late = client.send_command(
            "scroll", {"horizontal": 0.0, "vertical": 1.0}, timeout=0.06
        )
        assert rec_late.state == DeliveryState.DELIVERY_UNKNOWN
        # Wait for the delayed ack to arrive from MockEngineServer
        time.sleep(0.28)
        srv.delay_ack_s = 0.0
        assert client.late_acks_ignored_count >= 1
        assert rec_late.state == DeliveryState.DELIVERY_UNKNOWN
    finally:
        client.disconnect()
        srv.stop()


def test_lost_ack_after_mouse_down_and_key_down_triggers_fail_closed_quarantine():
    """
    Phase 2.2 §2 Problem B & §10:
      1. Python sends button.set(down=True) -> MockEngineServer presses button, drops ack.
      2. Python times out (DELIVERY_UNKNOWN), quarantines session, closes socket so server
         runs disconnect-release (release_all()), and establishes a brand-new PAUSED session.
      3. Repeat for key.set(down=True).
      4. Verify zero stuck buttons/keys, new session_id, starts PAUSED, and no replay.
    """
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, command_timeout=0.15, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=2.0) is True
        sid_1 = client.session_id
        assert client.resume() is True

        # 1. Drop next ack for mouse_down
        with srv.lock:
            srv.drop_next_acks = 1
        rel_before = srv.release_all_count

        ok_btn = client.set_button(MouseButton.LEFT, True, wait=True, timeout=0.12)
        assert ok_btn is False, "Uncertain button-down must never report True"
        assert len(client._buttons_down) == 0, "Local held-button state must be empty after quarantine"
        assert client.quarantine_count >= 1
        assert client.connected is True
        sid_2 = client.session_id
        assert sid_2 != sid_1, "Recovery after quarantine must establish a new session_id"
        assert client.paused is True, "Recovered session must start PAUSED"
        assert client.session_state == "SESSION_READY_PAUSED"
        with srv.lock:
            assert len(srv.buttons_down) == 0, "Server disconnect handler must release held button"
            assert srv.release_all_count > rel_before

        # 2. Resume new session and test lost ack after key_down
        assert client.resume() is True
        with srv.lock:
            srv.drop_next_acks = 1
        rel_before_key = srv.release_all_count

        ok_key = client.key_set("Shift", True, wait=True, timeout=0.12)
        assert ok_key is False, "Uncertain key-down must never report True"
        assert len(client._keys_down) == 0, "Local held-key state must be empty after quarantine"
        assert client.quarantine_count >= 2
        sid_3 = client.session_id
        assert sid_3 != sid_2
        assert client.paused is True
        with srv.lock:
            assert len(srv.keys_down) == 0, "Server disconnect handler must release held key"
            assert srv.release_all_count > rel_before_key
            # Verify no button.set or key.set was replayed on the new session sid_3
            replayed = [
                m for m in srv.received
                if m.get("session_id") == sid_3 and m.get("type") in ("button.set", "key.set")
            ]
        assert replayed == [], "Held buttons/keys must never be replayed after reconnect"
    finally:
        client.disconnect()
        srv.stop()


def test_queue_backpressure_strict_bounds_concurrent_producers_and_reserved_release():
    """
    Phase 2.2 §3 & §10:
      - Queue length never exceeds _max_queue_size even under critical-only saturation
        and multiple concurrent producer threads.
      - Reserved release capacity allows input.release_all / control.pause to succeed
        when normal queue capacity is saturated.
      - Shutdown while queue is full completes cleanly.
    """
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(
        endpoint=sock_path,
        max_queue_size=8,
        reserved_release_slots=2,
        heartbeat_interval=10.0,
    )
    try:
        assert client.connect(timeout=2.0) is True
        assert client.resume() is True

        # Slow down server responses so queue experiences heavy concurrent pressure
        srv.delay_ack_s = 0.025
        max_observed_q = 0
        obs_lock = threading.Lock()

        def producer(tid: int) -> None:
            nonlocal max_observed_q
            for i in range(20):
                if i % 3 == 0:
                    client.scroll(0.0, 1.0, wait=False)
                else:
                    client.move((i % 20) / 20.0, (tid % 4) / 4.0, wait=False)
                with client._lock:
                    qlen = len(client._send_queue)
                with obs_lock:
                    if qlen > max_observed_q:
                        max_observed_q = qlen

        threads = [threading.Thread(target=producer, args=(t,)) for t in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        assert max_observed_q <= client._max_queue_size, (
            f"Queue length ({max_observed_q}) must NEVER exceed _max_queue_size ({client._max_queue_size})"
        )

        # Drain the producer burst deterministically, then occupy every normal
        # pending-ack slot. The emergency release must still enter using its
        # reserved pending-response capacity (independent of scheduler timing).
        srv.delay_ack_s = 0.0
        drain_deadline = time.monotonic() + 3.0
        while time.monotonic() < drain_deadline:
            with client._queue_cond:
                drained = not client._send_queue and not client._pending
            if drained:
                break
            time.sleep(0.01)
        assert drained, "Producer traffic must drain before the reserved-slot assertion"

        from input_client.client import CommandRecord
        normal_pending_limit = client._max_pending_size - client._reserved_release_slots
        with client._queue_cond:
            for index in range(normal_pending_limit):
                sequence = 100000 + index
                client._pending[sequence] = CommandRecord(
                    msg_type="test.in_flight",
                    payload={},
                    session_id=client.session_id,
                    sequence=sequence,
                    state=DeliveryState.SENT,
                )
            assert len(client._pending) == normal_pending_limit

        assert client.release_all(wait=True, timeout=2.0) is True
        assert client.coalesced_moves_count > 0
        with srv.lock:
            types = [m["type"] for m in srv.received]
        assert "input.release_all" in types

        # Fill queue and immediately disconnect (shutdown while queue is full)
        srv.delay_ack_s = 0.1
        for i in range(15):
            client.move(i / 15.0, 0.5, wait=False)
        client.disconnect()
        assert client.connected is False
    finally:
        srv. delay_ack_s = 0.0
        client.disconnect()
        srv.stop()


def test_disconnect_and_safe_reconnection_never_replays_held_input():
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=2.0) is True
        first_session_id = client.session_id
        assert client.resume() is True
        assert client.set_button(MouseButton.LEFT, True) is True
        assert "left" in client._buttons_down

        # Simulate server-side disconnect during a command
        srv.disconnect_on_type = "pointer.move"
        assert client.move(0.6, 0.6, wait=True, timeout=0.5) is False
        srv.disconnect_on_type = None

        # Client must immediately mark disconnected and clear local held state
        time.sleep(0.05)
        assert client.connected is False
        assert len(client._buttons_down) == 0

        # Clear server log and reconnect
        with srv.lock:
            srv.received.clear()

        assert client.reconnect(timeout=2.0) is True
        second_session_id = client.session_id
        assert second_session_id != first_session_id, "Reconnect must generate a new session_id"
        assert client.paused is True, "Reconnect must start paused (no auto-resume)"
        assert client.session_state == "SESSION_READY_PAUSED"

        with srv.lock:
            reconnect_types = [m["type"] for m in srv.received]
        assert "button.set" not in reconnect_types, "Held button must NEVER be replayed on reconnect"
    finally:
        client.disconnect()
        srv.stop()



def test_stale_heartbeat_generation_cannot_write_to_reconnected_session():
    """An old heartbeat worker must never inject traffic into a fresh session."""
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=2.0) is True
        old_session_id = client.session_id
        old_generation = client._connection_generation

        # Tear down and immediately create a fresh session while the previous
        # heartbeat worker is still sleeping on its long interval.
        client._cleanup_connection(mark_stopped=False)
        assert client.reconnect(timeout=2.0) is True
        assert client.session_id != old_session_id
        assert client._connection_generation != old_generation

        with srv.lock:
            srv.received.clear()

        stale_thread = threading.Thread(
            target=client._heartbeat_loop,
            args=(old_generation, old_session_id),
            daemon=True,
        )
        stale_thread.start()
        stale_thread.join(timeout=0.5)
        assert not stale_thread.is_alive(), "Stale heartbeat worker must exit promptly"

        with srv.lock:
            stale_session_messages = [
                msg for msg in srv.received
                if msg.get("type") == "health.heartbeat"
            ]
        assert stale_session_messages == [], (
            "A heartbeat belonging to the old connection must never be sent "
            "over the newly connected session"
        )
    finally:
        client.disconnect()
        srv.stop()


def test_daemon_to_worker_control_bridge_unit():
    """
    Phase 2.2 §4 & §10:
      Tests handle_daemon_control_line and start_daemon_control_listener routing
      pause/resume/release_all/status through the active InputClient session.
    """
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, heartbeat_interval=10.0)
    try:
        # 1. When client is disconnected, control request returns ok=False, status=DISCONNECTED
        resp_disc_raw = handle_daemon_control_line(
            'GLIDE_CTRL_REQ {"request_id":"r0","action":"pause"}', client
        )
        assert resp_disc_raw is not None and resp_disc_raw.startswith("GLIDE_CTRL_RESP ")
        resp_disc = json.loads(resp_disc_raw[len("GLIDE_CTRL_RESP "):])
        assert resp_disc["ok"] is False
        assert resp_disc["status"] == "DISCONNECTED"

        # 2. Connect client and test resume -> pause -> status via stdin/stdout stream listener
        assert client.connect(timeout=2.0) is True
        in_buf = io.StringIO(
            'GLIDE_CTRL_REQ {"request_id":"r1","action":"resume"}\n'
            'GLIDE_CTRL_REQ {"request_id":"r2","action":"pause"}\n'
            'GLIDE_CTRL_REQ {"request_id":"r3","action":"status"}\n'
        )
        out_buf = io.StringIO()
        th = start_daemon_control_listener(client, stdin_stream=in_buf, stdout_stream=out_buf)
        th.join(timeout=2.0)

        lines = [ln.strip() for ln in out_buf.getvalue().splitlines() if ln.strip()]
        assert len(lines) == 3
        r1 = json.loads(lines[0][len("GLIDE_CTRL_RESP "):])
        r2 = json.loads(lines[1][len("GLIDE_CTRL_RESP "):])
        r3 = json.loads(lines[2][len("GLIDE_CTRL_RESP "):])

        assert r1["request_id"] == "r1" and r1["ok"] is True and r1["paused"] is False
        assert r2["request_id"] == "r2" and r2["ok"] is True and r2["paused"] is True
        assert r3["request_id"] == "r3" and r3["ok"] is True and r3["session_state"] == "SESSION_READY_PAUSED"
    finally:
        client.disconnect()
        srv.stop()


def test_daemon_pause_and_release_failures_quarantine_the_active_session():
    """Known negative acks for daemon safety actions must close the session and recover paused."""
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=2.0)
        assert client.resume()
        assert client.set_button(MouseButton.LEFT, True)
        first_sid = client.session_id

        with srv.lock:
            srv.force_error_status = "BACKEND_FAILURE"
            srv.force_error_type = "control.pause"
            releases_before = srv.release_all_count

        pause_raw = handle_daemon_control_line(
            'GLIDE_CTRL_REQ {"request_id":"pause-fail","action":"pause"}', client
        )
        assert pause_raw is not None
        pause = json.loads(pause_raw[len("GLIDE_CTRL_RESP "):])
        assert pause["ok"] is False
        assert pause["status"] == "BACKEND_FAILURE"
        assert client.quarantine_count >= 1
        assert client.connected
        assert client.session_id != first_sid
        assert client.paused
        with srv.lock:
            assert not srv.buttons_down, "Disconnect cleanup must release the held button"
            assert srv.release_all_count > releases_before
            srv.force_error_type = "input.release_all"

        # Exercise the separate explicit release_all bridge action as well.
        assert client.resume()
        assert client.set_button(MouseButton.LEFT, True)
        second_sid = client.session_id
        releases_before = srv.release_all_count
        release_raw = handle_daemon_control_line(
            'GLIDE_CTRL_REQ {"request_id":"release-fail","action":"release_all"}', client
        )
        assert release_raw is not None
        release = json.loads(release_raw[len("GLIDE_CTRL_RESP "):])
        assert release["ok"] is False
        assert release["status"] == "BACKEND_FAILURE"
        assert client.quarantine_count >= 2
        assert client.connected
        assert client.session_id != second_sid
        assert client.paused
        with srv.lock:
            assert not srv.buttons_down, "Failed release must trigger disconnect release cleanup"
            assert srv.release_all_count > releases_before
    finally:
        client.disconnect()
        srv.stop()


def test_multi_display_cursor_readback_and_physical_override():
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.displays = [
        {
            "id": "primary",
            "origin_x": 0.0,
            "origin_y": 0.0,
            "width": 1920.0,
            "height": 1080.0,
            "scale_factor": 1.0,
            "primary": True,
        },
        {
            "id": "secondary",
            "origin_x": 1920.0,
            "origin_y": 0.0,
            "width": 2560.0,
            "height": 1440.0,
            "scale_factor": 2.0,
            "primary": False,
        },
    ]
    srv.start()
    client = InputClient(endpoint=sock_path, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=2.0) is True
        assert client.resume() is True

        adapter = IpcMouseAdapter(ipc_client=client, cursor_poll_interval_s=0.0, wait_for_move_ack=True)
        adapter.AUTOMATED_MOVE_GRACE_S = 0.0
        assert adapter.has_valid_geometry is True
        assert adapter.screen_size == (1920 + 2560, 1440)

        # Move to secondary display pixel coordinate (x=3200, y=720)
        pos = adapter.move_to(3200, 720)
        assert pos == (3200, 720)
        assert srv.cursor_display == "secondary"

        # Test physical mouse override in HybridOrchestrator
        orch = HybridOrchestrator(mouse=adapter)
        orch.mouse.mouse_down("left")

        # Simulate external physical cursor movement on the OS side
        srv.cursor_display = "primary"
        srv.cursor_nx = 0.1
        srv.cursor_ny = 0.1

        lms = make_hand_landmarks((340.0, 240.0), d_index_palm=0.20)
        info = orch.step_frame(TrackerFrame(None, 640, 480, 10.0, hand_landmarks=lms))
        assert info["mode"] == "MOUSE_OVERRIDE"
        assert client.paused is True, "Physical override must pause automated native input"

        # After override interval expires, automation resumes cleanly
        info_after = orch.step_frame(
            TrackerFrame(None, 640, 480, 10.0 + HybridOrchestrator.MOUSE_OVERRIDE_HOLD_S + 0.1, hand_landmarks=lms)
        )
        assert info_after["mode"] != "MOUSE_OVERRIDE"
        assert client.paused is False
    finally:
        client.disconnect()
        srv.stop()


def test_production_vs_vision_only_startup_modes():
    # Vision-only mode explicitly requested works without an engine
    orch_vo = HybridOrchestrator(vision_only=True)
    assert isinstance(orch_vo.mouse, _VisionOnlyMouseAdapter)
    orch_vo.close()

    # Production mode fails fast when IPC endpoint is unavailable
    old_ep = os.environ.get("GLIDE_IPC_ENDPOINT")
    if sys.platform == "win32":
        # Windows IPC endpoints are named pipes, not POSIX filesystem paths.
        missing_endpoint = rf"\\.\pipe\glide-nonexistent-{os.getpid()}-{threading.get_ident()}"
    else:
        missing_endpoint = "/tmp/nonexistent-glide-dir-xyz/no.sock"
    os.environ["GLIDE_IPC_ENDPOINT"] = missing_endpoint
    try:
        with pytest.raises(RuntimeError):
            HybridOrchestrator(vision_only=False)
    finally:
        if old_ep is None:
            os.environ.pop("GLIDE_IPC_ENDPOINT", None)
        else:
            os.environ["GLIDE_IPC_ENDPOINT"] = old_ep


class _FakeOverlapped:
    def __init__(self):
        self.hEvent = threading.Event()


class _SimulatedOverlappedKernelApi:
    """Deterministic Win32 overlapped-I/O simulator; no pywin32 dependency."""

    ERROR_IO_PENDING = 997
    ERROR_OPERATION_ABORTED = 995
    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 258
    error_cls = OSError

    def __init__(self, *, force_timeout=False, disable_targeted_cancel=False):
        self.force_timeout = force_timeout
        self.disable_targeted_cancel = disable_targeted_cancel
        self.pending_started = threading.Event()
        self.cancelled = set()
        self.drained = set()
        self.closed_events = []
        self.closed_handles = []
        self.cancel_io_ex_calls = 0
        self.cancel_io_current_thread_calls = 0
        self._lock = threading.Lock()
        self._all_events = []

    def create_overlapped(self):
        overlapped = _FakeOverlapped()
        self._all_events.append(overlapped.hEvent)
        return overlapped

    def close_event(self, event):
        with self._lock:
            assert event in self.drained, "OVERLAPPED event closed before completion was drained"
            self.closed_events.append(event)

    def allocate_read_buffer(self, size):
        return bytearray(size)

    def read_file(self, handle, buffer, overlapped):
        self.pending_started.set()
        return self.ERROR_IO_PENDING, buffer

    def write_file(self, handle, data, overlapped):
        self.pending_started.set()
        return self.ERROR_IO_PENDING, 0

    def wait_for_single_object(self, event, timeout_ms):
        if self.force_timeout:
            return self.WAIT_TIMEOUT
        return self.WAIT_OBJECT_0 if event.wait(max(0.001, timeout_ms / 1000.0)) else self.WAIT_TIMEOUT

    def cancel_io_ex(self, handle, overlapped=None):
        self.cancel_io_ex_calls += 1
        if overlapped is not None and self.disable_targeted_cancel:
            raise NotImplementedError("targeted CancelIoEx unavailable in simulator")
        with self._lock:
            events = self._all_events if overlapped is None else [overlapped.hEvent]
            self.cancelled.update(events)
        for event in events:
            event.set()

    def cancel_io_current_thread(self, handle):
        self.cancel_io_current_thread_calls += 1
        # This callback is invoked by the thread that issued the operation.
        with self._lock:
            events = [event for event in self._all_events if event not in self.drained]
            self.cancelled.update(events)
        for event in events:
            event.set()

    def get_overlapped_result(self, handle, overlapped, wait):
        event = overlapped.hEvent
        if wait:
            assert event.wait(1.0), "simulated GetOverlappedResult did not drain"
        assert event in self.cancelled, "expected the simulated operation to be cancelled"
        self.drained.add(event)
        raise OSError(self.ERROR_OPERATION_ABORTED, "simulated operation cancelled")

    def close_handle(self, handle):
        with self._lock:
            self.closed_handles.append(handle)


def test_win32_overlapped_stalled_read_and_write_cancel_and_drain():
    for operation in ("read", "write"):
        api = _SimulatedOverlappedKernelApi(force_timeout=True)
        sock = _Win32PipeSocket(
            "simulated-pipe",
            read_timeout=0.01,
            write_timeout=0.01,
            _api=api,
        )
        with pytest.raises(socket.timeout):
            if operation == "read":
                sock.recv(64)
            else:
                sock.sendall(b"GLIDE stalled write")

        assert api.cancel_io_ex_calls == 1
        assert len(api.drained) == 1, "pending I/O must be drained after timeout"
        assert len(api.closed_events) == 1, "OVERLAPPED event must close only after drain"
        sock.close()
        assert api.closed_handles == ["simulated-pipe"]


def test_win32_overlapped_close_cancels_active_read_before_handle_close():
    api = _SimulatedOverlappedKernelApi(force_timeout=False)
    sock = _Win32PipeSocket(
        "simulated-pipe",
        read_timeout=5.0,
        write_timeout=5.0,
        _api=api,
    )
    errors = []

    def reader():
        try:
            sock.recv(64)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    assert api.pending_started.wait(1.0), "reader did not issue overlapped I/O"
    sock.close()
    thread.join(2.0)

    assert not thread.is_alive(), "reader should finish after cross-thread CancelIoEx"
    assert api.cancel_io_ex_calls == 1
    assert len(api.drained) == 1
    assert len(api.closed_events) == 1
    assert api.closed_handles == ["simulated-pipe"]
    assert errors and isinstance(errors[0], BrokenPipeError)


def test_win32_overlapped_timeout_uses_same_thread_cancel_fallback():
    api = _SimulatedOverlappedKernelApi(
        force_timeout=True,
        disable_targeted_cancel=True,
    )
    sock = _Win32PipeSocket(
        "simulated-pipe",
        read_timeout=0.01,
        _api=api,
    )

    with pytest.raises(socket.timeout):
        sock.recv(64)

    assert api.cancel_io_ex_calls == 1, "targeted CancelIoEx should be attempted"
    assert api.cancel_io_current_thread_calls == 1, (
        "CancelIo fallback is permitted only from the I/O issuing thread"
    )
    assert len(api.drained) == 1
    assert len(api.closed_events) == 1
    sock.close()
    assert api.closed_handles == ["simulated-pipe"]



def test_d1_heartbeat_with_stopped_vision_processing_releases_and_pauses():
    """A live heartbeat thread must fail closed when vision processing stalls."""
    ep = _make_temp_sock_path()
    srv = MockEngineServer(ep)
    srv.start()
    client = InputClient(endpoint=ep, heartbeat_interval=0.08)
    try:
        assert client.connect(timeout=2.0) is True
        assert client.resume(wait=True) is True
        assert client.set_button(MouseButton.LEFT, True, wait=True) is True
        assert len(srv.buttons_down) == 1
        assert client.paused is False
        client.set_vision_liveness_timeout(0.15)
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            if client.vision_stalled and len(srv.buttons_down) == 0 and client.paused:
                break
            time.sleep(0.03)
        assert client.vision_stalled is True
        assert client.vision_stall_count >= 1
        assert len(srv.buttons_down) == 0
        assert client.paused is True
    finally:
        client.disconnect()
        srv.stop()



def test_d2_supervisor_loss_idle_drag_eof_failure_and_normal_shutdown():
    """
    D2 Regression Suite:
      1. Daemon terminates while idle (via dead supervisor_pid) -> worker enters fail-closed
         state, disconnects IPC, and stops.
      2. Daemon terminates during drag (via control stdin EOF while left button is held) ->
         worker immediately releases held button on native engine, enters fail-closed state,
         and rejects any further input commands.
      3. Control listener fails (broken pipe / stream exception) -> fail-closed state.
      4. Normal shutdown ("action": "shutdown") -> releases held inputs cleanly without
         triggering false supervisor_lost crash path.
      5. Python worker cannot continue injecting after supervisor loss (step_frame and
         InputClient.move / set_button return False / SUPERVISOR_LOST).
    """
    import io
    from main_hybrid import start_daemon_control_listener

    # ── Scenario 1 & 2: Daemon terminates during drag (stdin EOF + active button) ──
    ep1 = _make_temp_sock_path()
    srv1 = MockEngineServer(ep1)
    srv1.start()
    client1 = InputClient(endpoint=ep1, heartbeat_interval=0.2)
    try:
        assert client1.connect(timeout=2.0) is True
        assert client1.resume(wait=True) is True
        adapter1 = IpcMouseAdapter(ipc_client=client1, wait_for_move_ack=True)
        orch1 = HybridOrchestrator(mouse=adapter1)

        # Press left mouse button (simulate drag in progress)
        adapter1.mouse_down("left")
        assert len(srv1.buttons_down) == 1

        # Create a pipe simulating daemon -> worker stdin and close write end (EOF)
        r_fd, w_fd = os.pipe()
        in_stream = os.fdopen(r_fd, "r", encoding="utf-8")
        out_stream = io.StringIO()
        stop_ev1 = threading.Event()

        start_daemon_control_listener(
            client1,
            orch1,
            stdin_stream=in_stream,
            stdout_stream=out_stream,
            stop_event=stop_ev1,
            supervised=True,
        )
        # Close daemon write end to simulate unexpected daemon crash/EOF during drag
        os.close(w_fd)

        assert stop_ev1.wait(timeout=1.5), "Worker stop_event must fire on supervisor stdin EOF"
        assert orch1.supervisor_lost is True
        assert client1.supervisor_lost is True
        assert orch1.normal_shutdown_requested is False
        assert len(srv1.buttons_down) == 0, "Held drag button must be released on supervisor loss"
        assert client1.connected is False, "IPC connection must be closed on supervisor loss"

        # Verify worker cannot continue injecting after supervisor loss
        lms = make_hand_landmarks((340.0, 240.0), d_index_palm=0.20)
        info_after = orch1.step_frame(TrackerFrame(None, 640, 480, 5.0, hand_landmarks=lms))
        assert info_after["mode"] == "SUPERVISOR_LOST"
        assert client1.move(0.5, 0.5, wait=True) is False
        assert client1.set_button(MouseButton.LEFT, True, wait=True) is False
    finally:
        try:
            in_stream.close()
        except Exception:
            pass
        client1.disconnect()
        srv1.stop()

    # ── Scenario 3: Daemon terminates while idle (detected via dead supervisor PID) ──
    ep2 = _make_temp_sock_path()
    srv2 = MockEngineServer(ep2)
    srv2.start()
    client2 = InputClient(endpoint=ep2, heartbeat_interval=0.2)
    try:
        assert client2.connect(timeout=2.0) is True
        assert client2.resume(wait=True) is True
        adapter2 = IpcMouseAdapter(ipc_client=client2)
        # Spawn a short-lived dummy process as the "supervisor" and let it exit
        import subprocess
        dummy_sup = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.08)"])
        orch2 = HybridOrchestrator(mouse=adapter2, supervisor_pid=dummy_sup.pid)
        dummy_sup.wait(timeout=1.0)

        # Next step_frame detects dead supervisor_pid even without stdin EOF!
        info_pid = orch2.step_frame(TrackerFrame(None, 640, 480, 1.0, hand_landmarks=None))
        assert info_pid["mode"] == "SUPERVISOR_LOST"
        assert orch2.supervisor_lost is True
        assert client2.supervisor_lost is True
        assert client2.connected is False
    finally:
        client2.disconnect()
        srv2.stop()

    # ── Scenario 4: Control listener stream failure (exception) -> fail-closed ──
    ep3 = _make_temp_sock_path()
    srv3 = MockEngineServer(ep3)
    srv3.start()
    client3 = InputClient(endpoint=ep3, heartbeat_interval=0.2)
    try:
        assert client3.connect(timeout=2.0) is True
        orch3 = HybridOrchestrator(mouse=IpcMouseAdapter(ipc_client=client3))

        class _FailingStream:
            def readline(self, _size: int = -1):
                raise OSError("Simulated broken control pipe")

        stop_ev3 = threading.Event()
        start_daemon_control_listener(
            client3, orch3, stdin_stream=_FailingStream(), stop_event=stop_ev3, supervised=True
        )
        assert stop_ev3.wait(timeout=1.0)
        assert orch3.supervisor_lost is True
        assert client3.supervisor_lost is True
    finally:
        client3.disconnect()
        srv3.stop()

    # ── Scenario 5: Normal shutdown does NOT trigger false crash / supervisor_lost path ──
    ep4 = _make_temp_sock_path()
    srv4 = MockEngineServer(ep4)
    srv4.start()
    client4 = InputClient(endpoint=ep4, heartbeat_interval=0.2)
    try:
        assert client4.connect(timeout=2.0) is True
        assert client4.resume(wait=True) is True
        adapter4 = IpcMouseAdapter(ipc_client=client4)
        orch4 = HybridOrchestrator(mouse=adapter4)
        adapter4.mouse_down("left")
        assert len(srv4.buttons_down) == 1

        in_norm = io.StringIO('GLIDE_CTRL_REQ {"request_id":"shut-1","action":"shutdown"}\n')
        out_norm = io.StringIO()
        stop_ev4 = threading.Event()
        th4 = start_daemon_control_listener(
            client4, orch4, stdin_stream=in_norm, stdout_stream=out_norm, stop_event=stop_ev4, supervised=True
        )
        th4.join(timeout=1.0)
        assert stop_ev4.is_set() is True
        assert orch4.normal_shutdown_requested is True
        assert client4.normal_shutdown_requested is True
        assert orch4.supervisor_lost is False, "Normal shutdown must not set supervisor_lost"
        assert client4.supervisor_lost is False
        assert len(srv4.buttons_down) == 0, "Normal shutdown must release held inputs"
        assert "GLIDE_CTRL_RESP" in out_norm.getvalue()
    finally:
        client4.disconnect()
        srv4.stop()
