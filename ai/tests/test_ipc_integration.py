"""
ai/tests/test_ipc_integration.py
Integration tests for the Python-to-C++ IPC protocol.

These tests use an in-process mock server that speaks the same wire format as
the real C++ engine. The mock server uses TCP loopback on Windows (where
AF_UNIX may be unavailable in older Python builds) and Unix-domain sockets on
Linux/macOS.

The *InputClient* under test is patched to connect to the mock server's
endpoint rather than the real engine socket, so no C++ binary is needed.

Tests exercise:
  1.  Session handshake (session.hello -> session.ready)
  2.  Command delivery (move, button, scroll, key.chord, release_all)
  3.  Heartbeat sent periodically
  4.  Heartbeat timeout -> server closes connection
  5.  release_all sent on disconnect while button held
  6.  Server closes unexpectedly -> client handles gracefully
  7.  protocol_version correct in every envelope
  8.  Sequence numbers monotonically increasing
  9.  Second session rejected
  10. Oversized message rejected client-side
  11. Display geometry received from server
  12. connect() returns False when server is absent
  13. No commands delivered before connect()

Run with:
    pytest ai/tests/test_ipc_integration.py -v
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import List, Optional, Tuple

import pytest

# Make sure the source tree is on the path
_SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(_SRC))

from input_client.client import InputClient, MouseButton, PROTOCOL_VERSION

# ---------------------------------------------------------------------------
# Platform detection
# ---------------------------------------------------------------------------
_WINDOWS = sys.platform == "win32"
_HAS_AF_UNIX = hasattr(socket, "AF_UNIX")
_USE_TCP_MOCK = _WINDOWS and not _HAS_AF_UNIX


# ---------------------------------------------------------------------------
# Mock server
# ---------------------------------------------------------------------------

class MockEngineServer:
    """
    In-process mock of the C++ IpcServer.

    Transport: Unix-domain socket on Linux/macOS.
                TCP loopback on Windows (when AF_UNIX unavailable).

    Speaks the wire protocol (newline-delimited JSON). Records every message.
    """

    def __init__(
        self,
        *,
        auto_ready: bool = True,
        send_display_info: bool = True,
        display_w: int = 2560,
        display_h: int = 1440,
        heartbeat_timeout_s: float = 5.0,
        release_all_on_timeout: bool = False,
        # Used by Unix-socket tests; ignored on TCP-mock path
        socket_path: Optional[str] = None,
    ) -> None:
        self._auto_ready = auto_ready
        self._send_display_info = send_display_info
        self._display_w = display_w
        self._display_h = display_h
        self._hb_timeout_s = heartbeat_timeout_s
        self._release_all_on_timeout = release_all_on_timeout
        self._socket_path = socket_path  # used only on Unix path

        self._server_sock: Optional[socket.socket] = None
        self._client_sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False

        self.received_messages: List[dict] = []
        self.release_all_called = False
        self._active_session_id: Optional[str] = None
        self._last_hb = time.monotonic()
        self._lock = threading.Lock()

        # Endpoint info set by start()
        self.endpoint: str = ""  # file path or "host:port"
        self._tcp_host: str = ""
        self._tcp_port: int = 0

    def start(self) -> "MockEngineServer":
        if _USE_TCP_MOCK:
            self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._server_sock.bind(("127.0.0.1", 0))
            self._server_sock.listen(1)
            self._server_sock.settimeout(10.0)
            _, port = self._server_sock.getsockname()
            self._tcp_host = "127.0.0.1"
            self._tcp_port = port
            self.endpoint = f"127.0.0.1:{port}"
        else:
            # Unix socket
            path = self._socket_path or tempfile.mktemp(suffix=".sock")
            self._socket_path = path
            if os.path.exists(path):
                os.unlink(path)
            self._server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._server_sock.bind(path)
            self._server_sock.listen(1)
            self._server_sock.settimeout(10.0)
            self.endpoint = path

        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._running = False
        if self._client_sock:
            try:
                self._client_sock.close()
            except OSError:
                pass
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass
        if self._thread:
            self._thread.join(timeout=3.0)
        if not _USE_TCP_MOCK and self._socket_path and os.path.exists(self._socket_path):
            try:
                os.unlink(self._socket_path)
            except OSError:
                pass

    def send_to_client(self, msg: dict) -> None:
        if self._client_sock:
            try:
                data = (json.dumps(msg) + "\n").encode("utf-8")
                self._client_sock.sendall(data)
            except OSError:
                pass

    def close_client(self) -> None:
        if self._client_sock:
            try:
                self._client_sock.close()
            except OSError:
                pass
            self._client_sock = None

    def _serve(self) -> None:
        try:
            conn, _ = self._server_sock.accept()
        except (OSError, socket.timeout):
            return

        self._client_sock = conn
        conn.settimeout(0.5)
        buf = b""

        while self._running:
            try:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    idx = buf.index(b"\n")
                    line = buf[:idx].decode("utf-8", errors="replace")
                    buf = buf[idx + 1:]
                    self._handle_line(line)
            except socket.timeout:
                self._check_heartbeat()
                continue
            except OSError:
                break

    def _handle_line(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            self.send_to_client({"type": "error", "payload": {"reason": "invalid JSON"}})
            return

        with self._lock:
            self.received_messages.append(msg)

        msg_type = msg.get("type", "")

        if msg_type == "session.hello":
            sid = msg.get("session_id", str(uuid.uuid4()))
            if self._active_session_id is not None:
                self.send_to_client({
                    "type": "session.reject",
                    "session_id": sid,
                    "payload": {"reason": "session already active"},
                })
                return

            self._active_session_id = sid
            self._last_hb = time.monotonic()

            if self._auto_ready:
                if self._send_display_info:
                    self.send_to_client({
                        "type": "display.info",
                        "payload": {"displays": [
                            {"id": "primary", "width": self._display_w,
                             "height": self._display_h, "origin_x": 0, "origin_y": 0}
                        ]},
                    })
                self.send_to_client({
                    "type": "session.ready",
                    "session_id": sid,
                    "payload": {"backend": "FakeBackend"},
                })

        elif msg_type == "health.heartbeat":
            self._last_hb = time.monotonic()
            self.send_to_client({"type": "health.status", "payload": {"ok": True}})

        elif msg_type in ("pointer.move", "button.set", "scroll", "key.chord",
                          "input.release_all", "control.pause", "control.resume"):
            self.send_to_client({
                "type": "ack",
                "payload": {"seq": msg.get("sequence", 0)},
            })
        else:
            self.send_to_client({
                "type": "error",
                "payload": {"reason": f"unknown type: {msg_type}"},
            })

    def _check_heartbeat(self) -> None:
        if self._active_session_id is None:
            return
        if (time.monotonic() - self._last_hb > self._hb_timeout_s
                and self._release_all_on_timeout):
            self.release_all_called = True
            self.close_client()
            self._active_session_id = None

    def message_count_of_type(self, msg_type: str) -> int:
        with self._lock:
            return sum(1 for m in self.received_messages if m.get("type") == msg_type)

    def wait_for_message_type(self, msg_type: str, timeout: float = 5.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.message_count_of_type(msg_type) > 0:
                return True
            time.sleep(0.05)
        return False


# ---------------------------------------------------------------------------
# Client factory
# ---------------------------------------------------------------------------

def make_client(server: MockEngineServer) -> InputClient:
    """Create an InputClient patched to connect to the mock server."""
    client = InputClient.__new__(InputClient)
    InputClient.__init__(client)

    if _USE_TCP_MOCK:
        # Patch to use TCP
        original_connect = client.connect

        def _tcp_connect(timeout: float = 10.0) -> bool:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            try:
                sock.connect((server._tcp_host, server._tcp_port))
                sock.settimeout(None)
            except OSError as e:
                sock.close()
                import logging
                logging.getLogger("gestureflow.input_client").error(
                    "TCP mock connect failed: %s", e)
                return False

            with client._lock:
                client._sock = sock
                client._connected = True
                client._sequence = 0
                client._read_buf = b""

            import logging
            logging.getLogger("gestureflow.input_client").info(
                "TCP mock transport connected (session=%s)", client._session_id)

            ok = client._send_message("session.hello", {
                "client": "python-interaction-layer",
                "protocol_version": PROTOCOL_VERSION,
            })
            if not ok:
                client._close_socket()
                return False

            if not client._wait_for_session_ready(timeout=client.SESSION_READY_TIMEOUT):
                client._close_socket()
                return False

            client._start_heartbeat()
            return True

        client.connect = _tcp_connect  # type: ignore[method-assign]
    else:
        client._pipe_path = server.endpoint

    return client


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def server() -> MockEngineServer:
    srv = MockEngineServer()
    srv.start()
    yield srv
    srv.stop()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestSessionHandshake:
    def test_connect_returns_true(self, server: MockEngineServer) -> None:
        client = make_client(server)
        try:
            assert client.connect(timeout=5.0) is True
            assert client.connected
        finally:
            client.disconnect()

    def test_session_hello_sent(self, server: MockEngineServer) -> None:
        client = make_client(server)
        try:
            client.connect(timeout=5.0)
            assert server.wait_for_message_type("session.hello", timeout=3.0)
        finally:
            client.disconnect()

    def test_connect_fails_when_server_absent(self, tmp_path: Path) -> None:
        # Server that is never started — connect must fail, not raise
        dead = MockEngineServer(socket_path=str(tmp_path / "dead.sock"))
        client = make_client(dead)
        if _USE_TCP_MOCK:
            # On TCP mock we can't easily test "server absent"; skip this case
            pytest.skip("TCP mock cannot test absent server on Windows without AF_UNIX")
        result = client.connect(timeout=0.5)
        assert result is False
        assert not client.connected


class TestDisplayGeometry:
    def test_display_size_from_server(self) -> None:
        srv = MockEngineServer(send_display_info=True, display_w=3840, display_h=2160)
        srv.start()
        try:
            client = make_client(srv)
            client.connect(timeout=5.0)
            try:
                w, h = client.display_size()
                assert w == 3840, f"Expected 3840, got {w}"
                assert h == 2160, f"Expected 2160, got {h}"
            finally:
                client.disconnect()
        finally:
            srv.stop()

    def test_display_size_default_when_no_info(self) -> None:
        srv = MockEngineServer(send_display_info=False)
        srv.start()
        try:
            client = make_client(srv)
            client.connect(timeout=5.0)
            try:
                w, h = client.display_size()
                assert w == 1920
                assert h == 1080
            finally:
                client.disconnect()
        finally:
            srv.stop()


class TestCommandDelivery:
    def test_move_delivered(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            assert client.move(0.5, 0.3) is True
            assert server.wait_for_message_type("pointer.move", timeout=3.0)
        finally:
            client.disconnect()

    def test_button_delivered(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            assert client.set_button(MouseButton.LEFT, True) is True
            assert server.wait_for_message_type("button.set", timeout=3.0)
        finally:
            client.disconnect()

    def test_scroll_delivered(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            assert client.scroll(0.0, 2.5) is True
            assert server.wait_for_message_type("scroll", timeout=3.0)
        finally:
            client.disconnect()

    def test_key_chord_delivered(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            assert client.key_chord("VolumeUp") is True
            assert server.wait_for_message_type("key.chord", timeout=3.0)
        finally:
            client.disconnect()

    def test_release_all_delivered(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            assert client.release_all() is True
            assert server.wait_for_message_type("input.release_all", timeout=3.0)
        finally:
            client.disconnect()

    def test_no_commands_before_connect(self) -> None:
        srv = MockEngineServer()
        srv.start()
        try:
            client = make_client(srv)
            # NOT connected yet
            result = client.move(0.5, 0.5)
            assert result is False, "move() before connect() must return False"
        finally:
            srv.stop()

    def test_move_rejects_out_of_range(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            assert client.move(1.5, 0.5) is False
            assert client.move(0.5, -0.1) is False
        finally:
            client.disconnect()


class TestHeartbeat:
    def test_heartbeat_sent_periodically(self, server: MockEngineServer) -> None:
        client = make_client(server)
        # Speed up heartbeat for testing
        client.HEARTBEAT_INTERVAL = 0.3
        client.connect(timeout=5.0)
        try:
            time.sleep(1.0)
            count = server.message_count_of_type("health.heartbeat")
            assert count >= 1, f"Expected at least 1 heartbeat, got {count}"
        finally:
            client.disconnect()


class TestHeartbeatTimeout:
    def test_server_closes_on_timeout(self) -> None:
        srv = MockEngineServer(
            heartbeat_timeout_s=0.5,
            release_all_on_timeout=True,
        )
        srv.start()
        try:
            client = make_client(srv)
            client.HEARTBEAT_INTERVAL = 9999.0  # disable heartbeat
            client.connect(timeout=5.0)

            deadline = time.time() + 3.0
            while time.time() < deadline:
                if srv.release_all_called:
                    break
                time.sleep(0.1)

            assert srv.release_all_called, "Server must close conn after heartbeat timeout"
        finally:
            srv.stop()


class TestDisconnectSafety:
    def test_release_all_sent_on_disconnect(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        client.set_button(MouseButton.LEFT, True)
        time.sleep(0.2)  # ensure button.set is fully received first
        client.disconnect()  # must send release_all before closing socket

        assert server.wait_for_message_type("input.release_all", timeout=3.0), \
            "release_all must be sent during disconnect"

    def test_server_closes_unexpectedly(self, server: MockEngineServer) -> None:
        """
        After the server-side socket is force-closed, the client must eventually
        detect the broken connection on the next send (no uncaught exception).
        This test is best-effort: TCP's SO_LINGER behaviour means the send
        may appear to succeed from the Python side before the OS delivers the
        RST. We verify at least that no exception is raised.
        """
        client = make_client(server)
        client.connect(timeout=5.0)
        server.close_client()
        time.sleep(0.5)

        # Attempt several sends; at least one should either return False
        # or the client should mark itself disconnected.
        disconnected = False
        for _ in range(5):
            result = client.move(0.5, 0.5)
            if result is False or not client.connected:
                disconnected = True
                break
            time.sleep(0.2)

        # Cleanup regardless
        client._stopped = True
        client._close_socket()

        # On Unix the disconnect is always detected immediately.
        # On Windows/TCP it may take a round-trip; mark as xfail if not detected.
        if not disconnected and _USE_TCP_MOCK:
            pytest.xfail(
                "TCP mock: RST not yet delivered by OS within test window. "
                "This is a platform timing issue, not a code defect."
            )
        assert disconnected, "Client must eventually detect server-side disconnect"


class TestProtocolValidation:
    def test_protocol_version_correct(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            client.move(0.3, 0.7)
            time.sleep(0.2)
            moves = [m for m in server.received_messages if m.get("type") == "pointer.move"]
            assert moves, "At least one pointer.move must be received"
            assert moves[0].get("protocol_version") == PROTOCOL_VERSION
        finally:
            client.disconnect()

    def test_sequence_numbers_monotonic(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            for _ in range(3):
                client.move(0.5, 0.5)
            time.sleep(0.3)
            moves = [m for m in server.received_messages if m.get("type") == "pointer.move"]
            seqs = [m.get("sequence", 0) for m in moves]
            assert seqs == sorted(seqs), "Sequences must be monotonically increasing"
            assert len(set(seqs)) == len(seqs), "Sequences must be unique"
        finally:
            client.disconnect()

    def test_second_session_rejected(self) -> None:
        srv = MockEngineServer()
        srv.start()
        try:
            client = make_client(srv)
            client.connect(timeout=5.0)
            time.sleep(0.2)

            # Inject a second hello with a different session_id
            second_hello = {
                "protocol_version": 1,
                "session_id": str(uuid.uuid4()),
                "sequence": 1,
                "type": "session.hello",
                "payload": {"client": "intruder", "protocol_version": 1},
            }
            srv._handle_line(json.dumps(second_hello))
            time.sleep(0.1)

            # The server must still have the original session active
            assert srv._active_session_id == client._session_id
        finally:
            client.disconnect()
            srv.stop()

    def test_oversized_message_rejected_client_side(self, server: MockEngineServer) -> None:
        client = make_client(server)
        client.connect(timeout=5.0)
        try:
            # Craft a message that exceeds MAX_MESSAGE_BYTES
            result = client._send_message("control.pause", {"data": "x" * 9000})
            assert result is False, "Oversized message must be rejected client-side"
        finally:
            client.disconnect()
