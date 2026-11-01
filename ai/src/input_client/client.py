"""
ai/src/input_client/client.py
Bidirectional versioned IPC client for the GLIDE native C++ input engine.

Implements Phase 2.1 §4, §5, §7, §8, §9, §10, §11, §12:
  - Dedicated continuously running response reader thread consuming:
    session.ready, session.reject, ack, error, health.status,
    display.info, cursor.info, and disconnect notifications.
  - Dedicated serialized writer thread with a bounded queue, consistent
    sequence allocation/transmission ordering, and pointer.move coalescing
    that never drops critical release, button-up, pause, or shutdown commands.
  - Explicit command lifecycle states:
    QUEUED, SENT, ACCEPTED, COMPLETED, REJECTED, FAILED, TIMED_OUT.
  - Safe disconnect & reconnection policy:
    never replays held buttons or keys, invalidates old session, generates a
    new session_id on reconnect, starts paused, and requires explicit resume.
  - Secure local IPC transport (Windows duplex Named Pipe via pywin32,
    Linux/macOS private Unix-domain socket) with no silent TCP fallback.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import enum
import json
import logging
import math
import os
import socket
import stat
import sys
import threading
import time
from typing import Callable, Deque, Dict, List, Optional, Tuple
import uuid

log = logging.getLogger("gestureflow.input_client")

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 8192


class MouseButton(enum.Enum):
    LEFT   = "left"
    RIGHT  = "right"
    MIDDLE = "middle"


class DeliveryState(enum.Enum):
    QUEUED    = "QUEUED"
    SENT      = "SENT"
    ACCEPTED  = "ACCEPTED"
    COMPLETED = "COMPLETED"
    REJECTED  = "REJECTED"
    FAILED    = "FAILED"
    TIMED_OUT = "TIMED_OUT"


@dataclass
class DisplayGeometry:
    id: str = "primary"
    origin_x: float = 0.0
    origin_y: float = 0.0
    width: float = 0.0
    height: float = 0.0
    scale_factor: float = 1.0
    primary: bool = True


@dataclass
class CursorInfo:
    display_id: str = "primary"
    x: float = 0.5
    y: float = 0.5
    pixel_x: float = 0.0
    pixel_y: float = 0.0
    timestamp_ms: int = 0
    coordinate_space: str = "normalized"
    ok: bool = False
    status: str = "UNSUPPORTED_CAPABILITY"
    error: str = ""
    fresh: bool = False
    age_ms: int = 0
    received_monotonic: float = 0.0


@dataclass
class CommandRecord:
    msg_type: str
    payload: dict
    critical: bool = True
    coalesce_key: Optional[str] = None
    sequence: int = -1
    session_id: str = ""
    state: DeliveryState = DeliveryState.QUEUED
    status_code: str = ""
    error_message: str = ""
    response_payload: dict = field(default_factory=dict)
    done_event: threading.Event = field(default_factory=threading.Event)


# ─────────────────────────────────────────────────────────────────────────────
# Secure Transport Helpers (§9)
# ─────────────────────────────────────────────────────────────────────────────

def _verify_private_unix_dir(dir_path: str) -> bool:
    try:
        st = os.lstat(dir_path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return False
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        return False
    if (st.st_mode & 0o077) != 0:
        return False
    return True


def _get_default_ipc_endpoint() -> str:
    """Return the secure local IPC endpoint path for the current OS."""
    env_ep = os.environ.get("GLIDE_IPC_ENDPOINT", "").strip()
    if env_ep:
        return env_ep

    if sys.platform == "win32":
        username = os.environ.get("USERNAME") or "user"
        try:
            import win32api
            username = win32api.GetUserName() or username
        except Exception:
            pass
        return f"\\\\.\\pipe\\gestureflow-input-{username}"

    uid = os.geteuid() if hasattr(os, "geteuid") else os.getuid()
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg and _verify_private_unix_dir(xdg):
        sub = os.path.join(xdg, "glide")
        if _verify_private_unix_dir(sub):
            candidate = os.path.join(sub, "gestureflow-input.sock")
            if len(candidate) < 104:
                return candidate

    return f"/tmp/glide-runtime-{uid}/gestureflow-input.sock"


class _Win32PipeSocket:
    """
    Duplex socket-compatible wrapper around a synchronous Win32 named-pipe handle.
    Uses PeekNamedPipe before ReadFile so reads never block concurrent WriteFile
    calls on the same synchronous handle.
    """

    def __init__(self, handle) -> None:
        self._handle = handle
        self._closed = False
        self._timeout: Optional[float] = 2.0
        self._write_lock = threading.Lock()

    def settimeout(self, timeout: Optional[float]) -> None:
        self._timeout = timeout

    def sendall(self, data: bytes) -> None:
        if self._closed:
            raise BrokenPipeError("Named pipe is closed")
        import pywintypes
        import win32file

        view = memoryview(data)
        total = len(view)
        sent = 0
        with self._write_lock:
            while sent < total:
                chunk = bytes(view[sent : min(total, sent + 65536)])
                try:
                    _err, written = win32file.WriteFile(self._handle, chunk)
                except pywintypes.error as exc:
                    raise BrokenPipeError(f"Win32 pipe WriteFile failed: {exc}") from exc
                if written <= 0:
                    raise BrokenPipeError("Win32 pipe WriteFile wrote 0 bytes")
                sent += written

    def recv(self, bufsize: int) -> bytes:
        if self._closed:
            return b""
        import pywintypes
        import win32file
        import win32pipe

        deadline = None if self._timeout is None else (time.monotonic() + self._timeout)
        while not self._closed:
            try:
                _buf, avail, _left = win32pipe.PeekNamedPipe(self._handle, 0)
            except pywintypes.error as exc:
                # ERROR_BROKEN_PIPE (109) or ERROR_PIPE_NOT_CONNECTED (233)
                if exc.args and exc.args[0] in (109, 233, 6):
                    return b""
                raise OSError(f"Win32 PeekNamedPipe failed: {exc}") from exc

            if avail > 0:
                to_read = max(1, min(int(bufsize), int(avail)))
                try:
                    _hr, data = win32file.ReadFile(self._handle, to_read)
                    return bytes(data)
                except pywintypes.error as exc:
                    if exc.args and exc.args[0] in (109, 233, 6):
                        return b""
                    raise OSError(f"Win32 ReadFile failed: {exc}") from exc

            if deadline is not None and time.monotonic() >= deadline:
                raise socket.timeout("Win32 named pipe read timed out")
            time.sleep(0.005)
        return b""

    def shutdown(self, _how: int) -> None:
        self._closed = True

    def close(self) -> None:
        self._closed = True
        import win32file
        h = self._handle
        self._handle = None
        if h is not None:
            try:
                win32file.CloseHandle(h)
            except Exception:
                pass


def _connect_pipe_or_socket(path: str, timeout: float):
    """
    Connect to a synchronous duplex named pipe (Windows) or private Unix socket (macOS/Linux).
    Never falls back to TCP.
    """
    if sys.platform == "win32":
        try:
            import pywintypes
            import win32file
            import win32pipe
        except ImportError as exc:
            raise RuntimeError(
                "pywin32 is required on Windows for secure named-pipe IPC. "
                "Install it with: python -m pip install pywin32"
            ) from exc

        deadline = time.monotonic() + max(0.05, timeout)
        while time.monotonic() < deadline:
            try:
                handle = win32file.CreateFile(
                    path,
                    win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                    0,
                    None,
                    win32file.OPEN_EXISTING,
                    0,
                    None,
                )
                win32pipe.SetNamedPipeHandleState(
                    handle, win32pipe.PIPE_READMODE_BYTE, None, None
                )
                return _Win32PipeSocket(handle)
            except pywintypes.error as exc:
                err_code = exc.args[0] if exc.args else 0
                # 2 = ERROR_FILE_NOT_FOUND, 231 = ERROR_PIPE_BUSY
                if err_code in (2, 231):
                    time.sleep(0.05)
                    continue
                raise OSError(f"Failed to open Windows named pipe '{path}': {exc}") from exc
        return None

    # POSIX Unix-domain socket
    deadline = time.monotonic() + max(0.05, timeout)
    while time.monotonic() < deadline:
        try:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISSOCK(st.st_mode):
                raise PermissionError(f"IPC endpoint is not a valid socket: {path}")
            if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
                raise PermissionError(f"IPC socket is not owned by current user: {path}")
        except FileNotFoundError:
            time.sleep(0.03)
            continue

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(min(1.0, max(0.1, deadline - time.monotonic())))
            sock.connect(path)
            sock.settimeout(0.1)
            return sock
        except (FileNotFoundError, ConnectionRefusedError):
            sock.close()
            time.sleep(0.03)
        except OSError as exc:
            sock.close()
            log.debug("Unix socket connect error: %s", exc)
            time.sleep(0.03)
    return None


# ─────────────────────────────────────────────────────────────────────────────
# InputClient
# ─────────────────────────────────────────────────────────────────────────────

class InputClient:
    """
    Bidirectional versioned IPC client for the C++ native input engine.

    Guarantees:
      - Dedicated response reader thread correlating server responses with commands.
      - Serialized bounded writer queue with pointer.move coalescing and zero
        dropping of critical commands (release_all, button up, pause, shutdown).
      - No automatic button/key state replay on reconnect.
      - Fresh session_id on every connect/reconnect.
      - Starts in SESSION_READY_PAUSED and requires explicit resume().
    """

    RECONNECT_DELAY_S       = 0.5
    HEARTBEAT_INTERVAL      = 0.5
    DEFAULT_CMD_TIMEOUT_S   = 2.0
    DEFAULT_MAX_QUEUE_SIZE  = 64

    def __init__(
        self,
        endpoint: Optional[str] = None,
        *,
        max_queue_size: int = DEFAULT_MAX_QUEUE_SIZE,
        command_timeout: float = DEFAULT_CMD_TIMEOUT_S,
        auto_reconnect: bool = False,
        heartbeat_interval: float = HEARTBEAT_INTERVAL,
        on_disconnect: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._pipe_path = endpoint or _get_default_ipc_endpoint()
        self._max_queue_size = max(4, int(max_queue_size))
        self._command_timeout = float(command_timeout)
        self._auto_reconnect = bool(auto_reconnect)
        self.HEARTBEAT_INTERVAL = float(heartbeat_interval)
        self._on_disconnect_cb = on_disconnect

        self._sock: Optional[object] = None
        self._lock = threading.RLock()
        self._connected = False
        self._stopped = False
        self._reconnecting = False

        # Session & safety state tracked from truthful server responses
        self._session_id: str = ""
        self._sequence: int = 0
        self._session_state: str = "STOPPED"
        self._paused: bool = True
        self._backend_name: str = "Unknown"
        self._backend_ready: bool = False
        self._backend_error: str = ""
        self._capabilities: Dict[str, bool] = {}
        self._permissions: Dict[str, str] = {}

        # Display geometry & cursor telemetry
        self._displays: List[DisplayGeometry] = []
        self._display_event = threading.Event()
        self._last_cursor: Optional[CursorInfo] = None

        # Local held-input tracking (cleared on disconnect, never replayed)
        self._buttons_down: set[str] = set()
        self._keys_down: set[str] = set()
        self._lock_buttons = threading.Lock()

        # Bounded serialized writer queue & pending response correlation map
        self._queue_cond = threading.Condition(self._lock)
        self._send_queue: Deque[CommandRecord] = deque()
        self._pending: Dict[int, CommandRecord] = {}
        self._handshake_event = threading.Event()
        self._handshake_ok = False
        self._handshake_error = ""
        self._coalesced_moves_count = 0

        # Background threads
        self._reader_thread: Optional[threading.Thread] = None
        self._writer_thread: Optional[threading.Thread] = None
        self._hb_thread: Optional[threading.Thread] = None

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def endpoint(self) -> str:
        return self._pipe_path

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connected

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    @property
    def session_state(self) -> str:
        with self._lock:
            return self._session_state

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused or self._session_state != "SESSION_ACTIVE"

    @property
    def backend_ready(self) -> bool:
        with self._lock:
            return self._backend_ready

    @property
    def backend_name(self) -> str:
        with self._lock:
            return self._backend_name

    @property
    def backend_error(self) -> str:
        with self._lock:
            return self._backend_error

    @property
    def capabilities(self) -> Dict[str, bool]:
        with self._lock:
            return dict(self._capabilities)

    @property
    def displays(self) -> List[DisplayGeometry]:
        with self._lock:
            return list(self._displays)

    @property
    def primary_display(self) -> Optional[DisplayGeometry]:
        with self._lock:
            for d in self._displays:
                if d.primary or d.id == "primary":
                    return d
            return self._displays[0] if self._displays else None

    @property
    def has_valid_display_geometry(self) -> bool:
        with self._lock:
            return any(d.width > 0 and d.height > 0 for d in self._displays)

    @property
    def coalesced_moves_count(self) -> int:
        with self._lock:
            return self._coalesced_moves_count

    # ── Connection Lifecycle ──────────────────────────────────────────────────

    def connect(self, timeout: float = 10.0) -> bool:
        """
        Establish transport connection, start reader/writer threads, complete
        session.hello -> session.ready handshake, and remain safely paused.
        """
        self._cleanup_connection(mark_stopped=False)

        sock = _connect_pipe_or_socket(self._pipe_path, timeout)
        if sock is None:
            log.error("Could not connect to native engine at %s within %.1fs", self._pipe_path, timeout)
            return False

        with self._lock:
            self._stopped = False
            self._sock = sock
            self._connected = True
            self._session_id = str(uuid.uuid4())
            self._sequence = 0
            self._session_state = "WAITING_FOR_SESSION"
            self._paused = True
            self._backend_ready = False
            self._backend_error = ""
            self._displays.clear()
            self._display_event.clear()
            self._handshake_event.clear()
            self._handshake_ok = False
            self._handshake_error = ""
            self._send_queue.clear()
            self._pending.clear()
            with self._lock_buttons:
                self._buttons_down.clear()
                self._keys_down.clear()

        # Start dedicated reader and writer threads before sending session.hello
        self._reader_thread = threading.Thread(
            target=self._reader_loop, name="glide-ipc-reader", daemon=True
        )
        self._writer_thread = threading.Thread(
            target=self._writer_loop, name="glide-ipc-writer", daemon=True
        )
        self._reader_thread.start()
        self._writer_thread.start()

        # Perform session.hello handshake and wait for session.ready / session.reject
        rec = self._enqueue_command(
            "session.hello",
            {
                "client": "python-interaction-layer",
                "protocol_version": PROTOCOL_VERSION,
            },
            critical=True,
        )
        if rec is None:
            self._cleanup_connection(mark_stopped=False)
            return False

        wait_s = min(max(1.0, timeout), max(2.0, self._command_timeout))
        if not self._handshake_event.wait(timeout=wait_s) or not self._handshake_ok:
            log.error(
                "IPC session handshake failed or timed out (error=%s)",
                self._handshake_error or rec.error_message or "timeout",
            )
            self._cleanup_connection(mark_stopped=False)
            return False

        # Wait briefly for initial display.info pushed by the server right after session.ready
        self._display_event.wait(timeout=0.5)

        # Start heartbeat thread
        self._start_heartbeat()
        log.info(
            "Connected to native engine (session=%s, backend=%s, ready=%s, state=%s)",
            self._session_id,
            self._backend_name,
            self._backend_ready,
            self._session_state,
        )
        return True

    def disconnect(self) -> None:
        """Gracefully disconnect, releasing all held inputs first."""
        if self.connected:
            try:
                self.release_all(wait=True, timeout=0.5)
            except Exception:
                pass
        self._cleanup_connection(mark_stopped=True)
        log.info("Input client disconnected.")

    def _cleanup_connection(self, mark_stopped: bool) -> None:
        with self._lock:
            if mark_stopped:
                self._stopped = True
            was_connected = self._connected
            self._connected = False
            self._paused = True
            self._session_state = "STOPPED" if mark_stopped else "DISCONNECTED"
            sock = self._sock
            self._sock = None

            # Clear local held input state — never replay across sessions
            with self._lock_buttons:
                self._buttons_down.clear()
                self._keys_down.clear()

            # Fail any queued or pending commands so callers never hang
            while self._send_queue:
                cmd = self._send_queue.popleft()
                cmd.state = DeliveryState.FAILED
                cmd.status_code = "DISCONNECTED"
                cmd.error_message = "Connection closed before transmission"
                cmd.done_event.set()

            for seq, cmd in list(self._pending.items()):
                if not cmd.done_event.is_set():
                    cmd.state = DeliveryState.FAILED
                    cmd.status_code = "DISCONNECTED"
                    cmd.error_message = "Connection closed while awaiting response"
                    cmd.done_event.set()
            self._pending.clear()
            self._handshake_event.set()
            self._queue_cond.notify_all()

        if sock is not None:
            try:
                if hasattr(sock, "shutdown"):
                    sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

        # Join worker threads if called from outside them
        cur = threading.current_thread()
        for th in (self._writer_thread, self._reader_thread):
            if th is not None and th is not cur and th.is_alive():
                th.join(timeout=1.0)

        if was_connected and not mark_stopped and self._on_disconnect_cb is not None:
            try:
                self._on_disconnect_cb(self._session_id)
            except Exception:
                pass

    def _handle_unexpected_disconnect(self, reason: str) -> None:
        with self._lock:
            if not self._connected:
                return
            log.warning("Unexpected IPC transport disconnect: %s", reason)
        self._cleanup_connection(mark_stopped=False)
        if self._auto_reconnect and not self._stopped:
            self._schedule_reconnect()

    def _schedule_reconnect(self) -> None:
        with self._lock:
            if self._reconnecting or self._stopped:
                return
            self._reconnecting = True
        threading.Thread(target=self._reconnect, name="glide-ipc-reconnect", daemon=True).start()

    def _reconnect(self) -> bool:
        """
        Controlled recovery policy (§4, §7):
          1. Old session is invalidated and local held state is already cleared.
          2. Establishes a fresh session_id.
          3. Completes handshake.
          4. Remains in SESSION_READY_PAUSED (never auto-resumes or replays held buttons/keys).
        """
        try:
            if self._stopped:
                return False
            time.sleep(self.RECONNECT_DELAY_S)
            if self._stopped:
                return False
            ok = self.connect(timeout=5.0)
            return ok
        finally:
            with self._lock:
                self._reconnecting = False

    def reconnect(self, timeout: float = 5.0) -> bool:
        """Explicit synchronous reconnect helper establishing a brand-new paused session."""
        return self.connect(timeout=timeout)

    # ── Dedicated Writer & Reader Loops (§4) ──────────────────────────────────

    def _enqueue_command(
        self,
        msg_type: str,
        payload: dict,
        *,
        critical: bool = True,
        coalesce_key: Optional[str] = None,
    ) -> Optional[CommandRecord]:
        with self._queue_cond:
            if not self._connected or self._stopped:
                return None

            # Coalesce low-priority commands (such as pointer.move) if one is already queued
            if not critical and coalesce_key is not None:
                for existing in self._send_queue:
                    if existing.coalesce_key == coalesce_key and existing.state == DeliveryState.QUEUED:
                        existing.payload = payload
                        self._coalesced_moves_count += 1
                        self._queue_cond.notify()
                        return existing

            # Backpressure management when queue is full
            if len(self._send_queue) >= self._max_queue_size:
                # Try evicting the oldest non-critical queued item first
                evicted = False
                for idx, item in enumerate(self._send_queue):
                    if not item.critical:
                        del self._send_queue[idx]
                        item.state = DeliveryState.COMPLETED
                        item.status_code = "COALESCED"
                        item.done_event.set()
                        self._coalesced_moves_count += 1
                        evicted = True
                        break

                if not evicted:
                    if not critical:
                        # Drop incoming non-critical move rather than overflowing queue
                        rec = CommandRecord(
                            msg_type=msg_type,
                            payload=payload,
                            critical=False,
                            coalesce_key=coalesce_key,
                            state=DeliveryState.REJECTED,
                            status_code="QUEUE_FULL",
                            error_message="Send queue saturated; low-priority command dropped",
                        )
                        rec.done_event.set()
                        return rec
                    # For critical commands (release_all, button-up, pause, shutdown),
                    # wait briefly for writer thread to drain a slot
                    self._queue_cond.wait(timeout=0.2)
                    if not self._connected or self._stopped:
                        return None

            rec = CommandRecord(
                msg_type=msg_type,
                payload=payload,
                critical=critical,
                coalesce_key=coalesce_key,
                session_id=self._session_id,
                state=DeliveryState.QUEUED,
            )
            self._send_queue.append(rec)
            self._queue_cond.notify()
            return rec

    def _writer_loop(self) -> None:
        while True:
            with self._queue_cond:
                while self._connected and not self._stopped and not self._send_queue:
                    self._queue_cond.wait(timeout=0.1)
                if not self._connected or self._stopped:
                    return
                cmd = self._send_queue.popleft()
                # Allocate monotonic sequence strictly in transmission order!
                self._sequence += 1
                seq = self._sequence
                cmd.sequence = seq
                cmd.session_id = self._session_id
                self._pending[seq] = cmd
                sock = self._sock
                self._queue_cond.notify_all()

            envelope = {
                "protocol_version": PROTOCOL_VERSION,
                "session_id": cmd.session_id,
                "sequence": seq,
                "type": cmd.msg_type,
                "payload": cmd.payload,
            }

            try:
                data = (json.dumps(envelope, separators=(",", ":")) + "\n").encode("utf-8")
            except (TypeError, ValueError) as exc:
                with self._lock:
                    self._pending.pop(seq, None)
                cmd.state = DeliveryState.FAILED
                cmd.status_code = "INVALID_REQUEST"
                cmd.error_message = f"Failed to serialize message: {exc}"
                cmd.done_event.set()
                continue

            if len(data) > MAX_MESSAGE_BYTES:
                with self._lock:
                    self._pending.pop(seq, None)
                cmd.state = DeliveryState.REJECTED
                cmd.status_code = "INVALID_REQUEST"
                cmd.error_message = f"Serialized message exceeds {MAX_MESSAGE_BYTES} bytes"
                cmd.done_event.set()
                continue

            try:
                if sock is None:
                    raise BrokenPipeError("Socket is None")
                sock.sendall(data)
                with self._lock:
                    if cmd.state == DeliveryState.QUEUED:
                        cmd.state = DeliveryState.SENT
            except (BrokenPipeError, OSError, AttributeError) as exc:
                cmd.state = DeliveryState.FAILED
                cmd.status_code = "TRANSPORT_ERROR"
                cmd.error_message = str(exc)
                cmd.done_event.set()
                self._handle_unexpected_disconnect(f"Writer send failed: {exc}")
                return

    def _reader_loop(self) -> None:
        buf = b""
        while True:
            with self._lock:
                if not self._connected or self._stopped or self._sock is None:
                    return
                sock = self._sock

            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            except (BlockingIOError, InterruptedError):
                continue
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                self._handle_unexpected_disconnect(f"Reader recv error: {exc}")
                return

            if not chunk:
                self._handle_unexpected_disconnect("Server closed connection (EOF)")
                return

            buf += chunk
            if len(buf) > MAX_MESSAGE_BYTES * 4:
                self._handle_unexpected_disconnect("Server response exceeded buffer limit")
                return

            while b"\n" in buf:
                raw_line, buf = buf.split(b"\n", 1)
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                self._process_server_message(line)

    def _process_server_message(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except ValueError as exc:
            log.warning("Invalid JSON from server: %s", exc)
            return

        if not isinstance(msg, dict):
            return

        msg_type = str(msg.get("type", ""))
        seq = msg.get("sequence")
        payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
        status_str = str(payload.get("status", "SUCCESS" if payload.get("ok", True) else "BACKEND_FAILURE"))
        ok_flag = bool(payload.get("ok", status_str == "SUCCESS"))
        err_msg = str(payload.get("error") or payload.get("message") or "")

        with self._lock:
            if "session_state" in payload and isinstance(payload["session_state"], str):
                self._session_state = payload["session_state"]
                self._paused = (self._session_state != "SESSION_ACTIVE")

            if msg_type == "session.ready":
                self._backend_name = str(payload.get("backend", "Unknown"))
                self._backend_ready = bool(payload.get("backend_ready", False))
                self._backend_error = str(payload.get("error", ""))
                self._session_state = str(payload.get("session_state", "SESSION_READY_PAUSED"))
                self._paused = bool(payload.get("paused", True))
                if isinstance(payload.get("capabilities"), dict):
                    self._capabilities = {str(k): bool(v) for k, v in payload["capabilities"].items()}
                if isinstance(payload.get("permissions"), dict):
                    self._permissions = {str(k): str(v) for k, v in payload["permissions"].items()}
                self._handshake_ok = True
                self._handshake_event.set()

            elif msg_type == "session.reject":
                self._handshake_ok = False
                self._handshake_error = err_msg or "Session rejected by server"
                self._session_state = "DISCONNECTED"
                self._paused = True
                self._handshake_event.set()

            elif msg_type == "display.info":
                raw_displays = payload.get("displays")
                if isinstance(raw_displays, list) and ok_flag:
                    parsed_displays: List[DisplayGeometry] = []
                    for d in raw_displays:
                        if not isinstance(d, dict):
                            continue
                        w = float(d.get("width", 0.0))
                        h = float(d.get("height", 0.0))
                        if w > 0.0 and h > 0.0:
                            parsed_displays.append(
                                DisplayGeometry(
                                    id=str(d.get("id", "primary")),
                                    origin_x=float(d.get("origin_x", 0.0)),
                                    origin_y=float(d.get("origin_y", 0.0)),
                                    width=w,
                                    height=h,
                                    scale_factor=float(d.get("scale_factor", 1.0)),
                                    primary=bool(d.get("primary", False)),
                                )
                            )
                    if parsed_displays:
                        self._displays = parsed_displays
                        self._display_event.set()

            elif msg_type == "cursor.info":
                self._last_cursor = CursorInfo(
                    display_id=str(payload.get("display_id", "primary")),
                    x=float(payload.get("x", 0.5)),
                    y=float(payload.get("y", 0.5)),
                    pixel_x=float(payload.get("pixel_x", 0.0)),
                    pixel_y=float(payload.get("pixel_y", 0.0)),
                    timestamp_ms=int(payload.get("timestamp_ms", 0)),
                    coordinate_space=str(payload.get("coordinate_space", "normalized")),
                    ok=ok_flag,
                    status=status_str,
                    error=err_msg,
                    fresh=bool(payload.get("fresh", ok_flag)),
                    age_ms=int(payload.get("age_ms", 0)),
                    received_monotonic=time.monotonic(),
                )

            elif msg_type == "health.status":
                self._backend_name = str(payload.get("backend", self._backend_name))
                self._backend_ready = bool(payload.get("backend_ready", self._backend_ready))
                if "session_state" in payload:
                    self._session_state = str(payload["session_state"])
                    self._paused = (self._session_state != "SESSION_ACTIVE")

            # Correlate with pending command by sequence
            if isinstance(seq, int) and seq in self._pending:
                # Note: display.info is also pushed asynchronously right after session.ready
                # using the session.hello sequence; only pop if the command matches or is non-hello.
                cmd = self._pending.get(seq)
                if cmd is not None:
                    if msg_type == "display.info" and cmd.msg_type == "session.hello":
                        return
                    self._pending.pop(seq, None)
                    cmd.response_payload = payload
                    cmd.status_code = status_str
                    cmd.error_message = err_msg
                    if ok_flag and status_str == "SUCCESS":
                        cmd.state = DeliveryState.COMPLETED
                    elif status_str in (
                        "INVALID_REQUEST",
                        "INVALID_SESSION",
                        "PAUSED",
                        "UNSUPPORTED_CAPABILITY",
                        "PERMISSION_DENIED",
                        "RATE_LIMITED",
                        "EMERGENCY_STOPPED",
                    ):
                        cmd.state = DeliveryState.REJECTED
                    elif status_str == "TIMEOUT":
                        cmd.state = DeliveryState.TIMED_OUT
                    else:
                        cmd.state = DeliveryState.FAILED
                    cmd.done_event.set()

    def _start_heartbeat(self) -> None:
        if self._hb_thread and self._hb_thread.is_alive():
            return
        self._hb_thread = threading.Thread(
            target=self._heartbeat_loop, name="glide-ipc-heartbeat", daemon=True
        )
        self._hb_thread.start()

    def _heartbeat_loop(self) -> None:
        while not self._stopped and self.connected:
            time.sleep(self.HEARTBEAT_INTERVAL)
            if self.connected and not self._stopped:
                self._enqueue_command("health.heartbeat", {}, critical=True)

    # ── Command Execution & Verification Helpers ──────────────────────────────

    def send_command(
        self,
        msg_type: str,
        payload: dict,
        *,
        critical: bool = True,
        coalesce_key: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> CommandRecord:
        rec = self._enqueue_command(
            msg_type, payload, critical=critical, coalesce_key=coalesce_key
        )
        if rec is None:
            failed = CommandRecord(
                msg_type=msg_type,
                payload=payload,
                critical=critical,
                state=DeliveryState.FAILED,
                status_code="DISCONNECTED",
                error_message="Client is not connected",
            )
            failed.done_event.set()
            return failed

        if not wait:
            return rec

        wait_s = self._command_timeout if timeout is None else float(timeout)
        if not rec.done_event.wait(timeout=wait_s):
            with self._lock:
                self._pending.pop(rec.sequence, None)
                if rec.state in (DeliveryState.QUEUED, DeliveryState.SENT, DeliveryState.ACCEPTED):
                    rec.state = DeliveryState.TIMED_OUT
                    rec.status_code = "TIMEOUT"
                    rec.error_message = f"Timed out waiting {wait_s:.2f}s for server acknowledgement"
        return rec

    # ── Public Input & Control API ────────────────────────────────────────────

    def move(
        self,
        nx: float,
        ny: float,
        display_id: str = "primary",
        source: str = "hand",
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> bool:
        """
        Send a pointer.move intent. nx, ny are normalized [0.0, 1.0].
        Returns True only when accepted/completed by the server (when wait=True)
        or queued/coalesced cleanly (when wait=False).
        """
        if not (math.isfinite(nx) and math.isfinite(ny) and 0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
            log.debug("move: coordinates out of range (%s, %s)", nx, ny)
            return False

        rec = self.send_command(
            "pointer.move",
            {
                "display_id": display_id,
                "x": float(nx),
                "y": float(ny),
                "source": source,
            },
            critical=False,
            coalesce_key=f"move:{display_id}",
            wait=wait,
            timeout=timeout,
        )
        if not wait:
            return rec.state in (DeliveryState.QUEUED, DeliveryState.SENT, DeliveryState.COMPLETED)
        return rec.state == DeliveryState.COMPLETED

    def set_button(
        self,
        button: MouseButton,
        down: bool,
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> bool:
        """Press or release a mouse button. Never dropped by pointer coalescing."""
        return self._send_button(button.value, bool(down), wait=wait, timeout=timeout)

    def click(self, button: MouseButton = MouseButton.LEFT) -> bool:
        """Atomic click: press then release."""
        ok_down = self.set_button(button, True, wait=True)
        ok_up = self.set_button(button, False, wait=True)
        return ok_down and ok_up

    def scroll(
        self,
        horizontal: float = 0.0,
        vertical: float = 0.0,
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> bool:
        """Send a bounded scroll event."""
        if not (math.isfinite(horizontal) and math.isfinite(vertical)):
            return False
        h = max(-10.0, min(10.0, float(horizontal)))
        v = max(-10.0, min(10.0, float(vertical)))
        rec = self.send_command(
            "scroll",
            {"horizontal": h, "vertical": v},
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        return rec.state == DeliveryState.COMPLETED if wait else (rec.state != DeliveryState.FAILED)

    def key_chord(
        self,
        key: str,
        modifiers: list[str] | None = None,
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> bool:
        """Send an atomic semantic key chord (presses modifiers, presses+releases key, releases modifiers)."""
        if not key or not isinstance(key, str):
            return False
        rec = self.send_command(
            "key.chord",
            {
                "key": key,
                "modifiers": list(modifiers) if modifiers else [],
            },
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        return rec.state == DeliveryState.COMPLETED if wait else (rec.state != DeliveryState.FAILED)

    def key_set(
        self,
        key: str,
        down: bool,
        modifiers: list[str] | None = None,
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> bool:
        """Press or release a tracked key explicitly."""
        if not key or not isinstance(key, str):
            return False
        with self._lock_buttons:
            if down:
                self._keys_down.add(key)
            else:
                self._keys_down.discard(key)
        rec = self.send_command(
            "key.set",
            {
                "key": key,
                "down": bool(down),
                "modifiers": list(modifiers) if modifiers else [],
            },
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        if wait and rec.state != DeliveryState.COMPLETED and down:
            with self._lock_buttons:
                self._keys_down.discard(key)
        return rec.state == DeliveryState.COMPLETED if wait else (rec.state != DeliveryState.FAILED)

    def release_all(self, *, wait: bool = True, timeout: Optional[float] = None) -> bool:
        """Release all held inputs. Critical command — never dropped."""
        with self._lock_buttons:
            self._buttons_down.clear()
            self._keys_down.clear()
        rec = self.send_command(
            "input.release_all",
            {},
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        return rec.state == DeliveryState.COMPLETED if wait else (rec.state != DeliveryState.FAILED)

    def pause(self, *, wait: bool = True, timeout: Optional[float] = None) -> bool:
        """Ask the native engine to pause automated input and release held state."""
        with self._lock_buttons:
            self._buttons_down.clear()
            self._keys_down.clear()
        rec = self.send_command(
            "control.pause",
            {},
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        return rec.state == DeliveryState.COMPLETED if wait else (rec.state != DeliveryState.FAILED)

    def resume(self, *, wait: bool = True, timeout: Optional[float] = None) -> bool:
        """Explicitly ask the native engine to activate input for the current session."""
        rec = self.send_command(
            "control.resume",
            {},
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        return rec.state == DeliveryState.COMPLETED if wait else (rec.state != DeliveryState.FAILED)

    def query_displays(self, *, timeout: Optional[float] = None) -> List[DisplayGeometry]:
        """Request current display geometry list from the native engine."""
        rec = self.send_command("display.query", {}, critical=True, wait=True, timeout=timeout)
        if rec.state == DeliveryState.COMPLETED:
            return self.displays
        return []

    def query_cursor(
        self,
        *,
        max_age_s: float = 0.0,
        timeout: Optional[float] = None,
    ) -> Optional[CursorInfo]:
        """
        Query current OS cursor position via the native engine.
        If max_age_s > 0 and a cached sample is newer than max_age_s, returns cached sample.
        """
        with self._lock:
            if (
                max_age_s > 0.0
                and self._last_cursor is not None
                and self._last_cursor.ok
                and (time.monotonic() - self._last_cursor.received_monotonic) <= max_age_s
            ):
                return self._last_cursor

        rec = self.send_command("cursor.query", {}, critical=True, wait=True, timeout=timeout)
        if rec.state != DeliveryState.COMPLETED:
            return None
        with self._lock:
            return self._last_cursor

    def query_health(self, *, timeout: Optional[float] = None) -> Optional[dict]:
        """Query engine health and safety state."""
        rec = self.send_command("health.status", {}, critical=True, wait=True, timeout=timeout)
        if rec.state == DeliveryState.COMPLETED:
            return rec.response_payload
        return None

    def request_engine_shutdown(self, *, timeout: float = 1.0) -> bool:
        """Ask the native engine to close the session and shut down."""
        rec = self.send_command("session.shutdown", {}, critical=True, wait=True, timeout=timeout)
        return rec.state == DeliveryState.COMPLETED

    # ── Internal Helpers ──────────────────────────────────────────────────────

    def _send_button(
        self,
        button_str: str,
        down: bool,
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> bool:
        with self._lock_buttons:
            if down:
                self._buttons_down.add(button_str)
            else:
                self._buttons_down.discard(button_str)

        rec = self.send_command(
            "button.set",
            {"button": button_str, "down": bool(down)},
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        ok = (rec.state == DeliveryState.COMPLETED) if wait else (rec.state != DeliveryState.FAILED)
        if not ok and down:
            with self._lock_buttons:
                self._buttons_down.discard(button_str)
        return ok
