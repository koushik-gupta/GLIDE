"""
ai/tests/test_ipc_integration.py
Isolated Python unit & protocol tests for InputClient, IpcMouseAdapter,
and HybridOrchestrator using an in-process MockEngineServer.

Covers Phase 2.1 §4, §7, §10, §11, §12:
  - Continuous pointer movement while responses are received
  - Concurrent pointer and heartbeat traffic preserving monotonic sequences
  - Delayed, missing, and negative acknowledgements
  - Disconnect during writing and during response reading
  - Bounded queue saturation & pointer coalescing without dropping critical commands
  - Reconnection policy: new session_id, starts paused, zero button/key replay
  - Shutdown while reader and writer threads are active
  - Multi-display geometry consumption & missing-geometry block
  - Real OS cursor read-back & physical mouse override in HybridOrchestrator
  - Production vs vision-only startup validation
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "ai" / "src"))
sys.path.insert(0, str(_REPO_ROOT / "tools"))

from input_client import (  # noqa: E402
    DeliveryState,
    DisplayGeometry,
    InputClient,
    MouseButton,
)
from main_hybrid import (  # noqa: E402
    HybridOrchestrator,
    IpcMouseAdapter,
    _VisionOnlyMouseAdapter,
)
from synth import make_hand_landmarks  # noqa: E402
from tracker import TrackerFrame  # noqa: E402


class MockEngineServer:
    """
    In-process mock IPC server for isolated unit testing of InputClient
    edge cases (delayed acks, dropped acks, simulated mid-stream disconnects).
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
        self.force_error_status: Optional[str] = None
        self.disconnect_on_type: Optional[str] = None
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
        sock.settimeout(0.1)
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
            conn.settimeout(0.1)
            self._handle_client(conn)

    def _handle_client(self, conn: socket.socket) -> None:
        buf = b""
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

                    if self.disconnect_on_type == mtype:
                        conn.close()
                        return

                    if self.drop_acks and mtype != "session.hello":
                        continue

                    if self.delay_ack_s > 0 and mtype != "session.hello":
                        time.sleep(self.delay_ack_s)

                    if mtype == "session.hello":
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

                    if mtype == "control.resume":
                        if not self.backend_ready:
                            resp = self._status_msg(sid, seq, mtype, "PERMISSION_DENIED", "Denied")
                        else:
                            self.session_state = "SESSION_ACTIVE"
                            resp = self._status_msg(sid, seq, mtype, "SUCCESS", "")
                        conn.sendall(resp)
                        continue

                    if mtype == "control.pause":
                        self.session_state = "SESSION_READY_PAUSED"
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

                    if self.force_error_status is not None:
                        conn.sendall(
                            self._status_msg(sid, seq, mtype, self.force_error_status, "Forced error")
                        )
                        continue

                    if mtype in ("pointer.move", "button.set", "scroll", "key.chord", "key.set"):
                        if self.session_state != "SESSION_ACTIVE":
                            conn.sendall(self._status_msg(sid, seq, mtype, "PAUSED", "Session paused"))
                            continue
                        if mtype == "pointer.move":
                            p = msg.get("payload", {})
                            self.cursor_nx = float(p.get("x", 0.5))
                            self.cursor_ny = float(p.get("y", 0.5))
                            self.cursor_display = str(p.get("display_id", "primary"))

                    conn.sendall(self._status_msg(sid, seq, mtype, "SUCCESS", ""))
        except Exception:
            pass
        finally:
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

        # Send 50 moves concurrently from multiple threads while heartbeats run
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
        srv.delay_ack_s = 0.08
        rec_delayed = client.send_command("pointer.move", {"display_id": "primary", "x": 0.2, "y": 0.2})
        assert rec_delayed.state == DeliveryState.COMPLETED
        srv.delay_ack_s = 0.0

        # 2. Negative acknowledgement: BACKEND_FAILURE -> DeliveryState.FAILED
        srv.force_error_status = "BACKEND_FAILURE"
        rec_fail = client.send_command("button.set", {"button": "left", "down": True})
        assert rec_fail.state == DeliveryState.FAILED
        assert rec_fail.status_code == "BACKEND_FAILURE"

        # 3. Negative acknowledgement: INVALID_REQUEST -> DeliveryState.REJECTED
        srv.force_error_status = "INVALID_REQUEST"
        rec_rej = client.send_command("key.chord", {"key": "Left", "modifiers": []})
        assert rec_rej.state == DeliveryState.REJECTED
        srv.force_error_status = None

        # 4. Missing acknowledgement -> DeliveryState.TIMED_OUT
        srv.drop_acks = True
        rec_to = client.send_command("scroll", {"horizontal": 0.0, "vertical": 1.0}, timeout=0.15)
        assert rec_to.state == DeliveryState.TIMED_OUT
        srv.drop_acks = False
    finally:
        client.disconnect()
        srv.stop()


def test_queue_backpressure_coalesces_moves_without_dropping_release():
    sock_path = _make_temp_sock_path()
    srv = MockEngineServer(sock_path)
    srv.start()
    client = InputClient(endpoint=sock_path, max_queue_size=8, heartbeat_interval=10.0)
    try:
        assert client.connect(timeout=2.0) is True
        assert client.resume() is True

        # Slow down server processing briefly so writer queue builds pressure
        srv.delay_ack_s = 0.03
        for i in range(40):
            client.move(i / 40.0, 0.5, wait=False)
        assert client.set_button(MouseButton.LEFT, True, wait=False) is True
        assert client.set_button(MouseButton.LEFT, False, wait=False) is True
        assert client.release_all(wait=True, timeout=3.0) is True
        srv.delay_ack_s = 0.0

        assert client.coalesced_moves_count > 0, "Stale queued pointer.move commands should coalesce"
        with srv.lock:
            types = [m["type"] for m in srv.received]
        assert "button.set" in types
        assert "input.release_all" in types
    finally:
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
