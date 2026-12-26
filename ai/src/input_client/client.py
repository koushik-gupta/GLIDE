"""
ai/src/input_client/client.py
Bidirectional versioned IPC client for the GLIDE native C++ input engine.

Implements Phase 2.1 & Phase 2.2 (§2, §3, §4, §9):
  - Dedicated continuously running response reader thread consuming:
    session.ready, session.reject, ack, error, health.status,
    display.info, cursor.info, and disconnect notifications.
  - Dedicated serialized writer thread with a strictly bounded queue, reserved
    emergency-release slots, consistent sequence allocation/transmission ordering,
    and pointer.move coalescing that never drops critical release, button-up,
    pause, or shutdown commands.
  - Complete command lifecycle state machine:
    QUEUED, TRANSMITTING, SENT, ACCEPTED, COMPLETED, REJECTED, FAILED,
    TIMED_OUT, DELIVERY_UNKNOWN, CANCELLED.
  - Atomic cancellation of commands that time out while still QUEUED (never
    transmitted by the writer thread).
  - Fail-closed session quarantine on uncertain delivery (DELIVERY_UNKNOWN) of
    state-changing commands or saturation of emergency safety commands:
    terminates the uncertain session so the native C++ engine executes its
    disconnect-release policy (release_all()), clears local held state, and
    establishes a fresh PAUSED session with a new session_id without replaying
    any held buttons or keys.
  - Daemon-to-worker control bridge (GLIDE_CTRL_REQ / GLIDE_CTRL_RESP) so the
    Rust supervisor can pause/resume the single authoritative C++ session
    owned by the Python worker without opening a conflicting second IPC socket.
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
from typing import Callable, Deque, Dict, List, Optional, Set, Tuple
import uuid

log = logging.getLogger("gestureflow.input_client")

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 8192

CONTROL_REQ_PREFIX = "GLIDE_CTRL_REQ "
CONTROL_RESP_PREFIX = "GLIDE_CTRL_RESP "


class MouseButton(enum.Enum):
    LEFT   = "left"
    RIGHT  = "right"
    MIDDLE = "middle"


class DeliveryState(enum.Enum):
    QUEUED           = "QUEUED"
    TRANSMITTING     = "TRANSMITTING"
    SENT             = "SENT"
    ACCEPTED         = "ACCEPTED"
    COMPLETED        = "COMPLETED"
    REJECTED         = "REJECTED"
    FAILED           = "FAILED"
    TIMED_OUT        = "TIMED_OUT"
    DELIVERY_UNKNOWN = "DELIVERY_UNKNOWN"
    CANCELLED        = "CANCELLED"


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
    physical_button_down: bool = False
    physical_scroll: bool = False
    physical_key_down: bool = False


@dataclass
class CommandRecord:
    msg_type: str
    payload: dict
    critical: bool = True
    emergency_release: bool = False
    coalesce_key: Optional[str] = None
    sequence: int = -1
    session_id: str = ""
    pause_epoch: int = 0
    invalidated_by_pause: bool = False
    state: DeliveryState = DeliveryState.QUEUED
    status_code: str = ""
    error_message: str = ""
    response_payload: dict = field(default_factory=dict)
    done_event: threading.Event = field(default_factory=threading.Event)
    on_complete: Optional[Callable[["CommandRecord"], None]] = None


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


class _DefaultWin32PipeApi:
    """Production Win32 API bindings for overlapped named-pipe I/O.

    Wraps pywin32 and ctypes calls behind a stable, injectable interface so
    that unit tests can substitute a deterministic simulator without touching
    real Win32 handles (Phase 2 Final Hardening §7).
    """

    ERROR_IO_PENDING         = 997
    ERROR_OPERATION_ABORTED  = 995
    ERROR_BROKEN_PIPE        = 109
    ERROR_PIPE_NOT_CONNECTED = 233
    ERROR_INVALID_HANDLE     = 6
    ERROR_MORE_DATA          = 234
    WAIT_OBJECT_0            = 0
    WAIT_TIMEOUT             = 258

    def __init__(self) -> None:
        try:
            import pywintypes
            import win32event
            import win32file
            self.pywintypes = pywintypes
            self.win32event  = win32event
            self.win32file   = win32file
            self.error_cls   = pywintypes.error
        except ImportError:
            self.pywintypes  = None  # type: ignore[assignment]
            self.win32event  = None  # type: ignore[assignment]
            self.win32file   = None  # type: ignore[assignment]
            self.error_cls   = OSError  # type: ignore[assignment]
        try:
            import ctypes
            self._kernel32 = getattr(ctypes, "windll", None)
        except Exception:
            self._kernel32 = None

    def create_overlapped(self):
        ov = self.pywintypes.OVERLAPPED()
        ov.hEvent = self.win32event.CreateEvent(None, True, False, None)
        return ov

    def close_event(self, h_event) -> None:
        if h_event is not None:
            try:
                self.win32file.CloseHandle(h_event)
            except Exception:
                pass

    def allocate_read_buffer(self, size: int):
        return self.win32file.AllocateReadBuffer(size)

    def read_file(self, handle, buf, ov) -> Tuple[int, object]:
        hr, data = self.win32file.ReadFile(handle, buf, ov)
        return int(hr), data

    def write_file(self, handle, data: bytes, ov) -> Tuple[int, int]:
        hr, written = self.win32file.WriteFile(handle, data, ov)
        return int(hr), int(written)

    def wait_for_single_object(self, h_event, timeout_ms: int) -> int:
        return int(self.win32event.WaitForSingleObject(h_event, max(0, int(timeout_ms))))

    def cancel_io_ex(self, handle, ov=None) -> None:
        """Use CancelIoEx; never substitute cross-thread CancelIo.

        If pywin32 does not expose CancelIoEx, targeted cancellation is reported
        as unavailable so the issuing thread can use cancel_io_current_thread().
        A handle-wide cancellation (ov=None) uses kernel32 CancelIoEx.
        """
        cancel = getattr(self.win32file, "CancelIoEx", None) if self.win32file is not None else None
        if cancel is not None:
            try:
                cancel(handle, ov)
                return
            except Exception as exc:
                error_code = getattr(exc, "args", [None])[0] if getattr(exc, "args", None) else None
                if error_code == 1168:  # ERROR_NOT_FOUND: no matching pending I/O remains.
                    return
                if ov is not None:
                    raise

        if ov is not None:
            raise NotImplementedError(
                "pywin32 does not expose targeted CancelIoEx; use same-thread CancelIo fallback"
            )

        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            cancel_io_ex = kernel32.CancelIoEx
            cancel_io_ex.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
            cancel_io_ex.restype = wintypes.BOOL
            succeeded = cancel_io_ex(wintypes.HANDLE(int(handle)), None)
            if not succeeded:
                error_code = ctypes.get_last_error()
                if error_code != 1168:  # ERROR_NOT_FOUND means no matching operation remains.
                    raise OSError(error_code, "CancelIoEx failed")
        except AttributeError as exc:
            raise OSError("CancelIoEx is unavailable on this Windows installation") from exc

    def cancel_io_current_thread(self, handle) -> None:
        """Same-thread timeout fallback. This must never be used by close()."""
        if self.win32file is None:
            raise RuntimeError("pywin32 is unavailable")
        self.win32file.CancelIo(handle)

    def get_overlapped_result(self, handle, ov, wait: bool) -> int:
        return int(self.win32file.GetOverlappedResult(handle, ov, bool(wait)))

    def close_handle(self, handle) -> None:
        self.win32file.CloseHandle(handle)


class _Win32PipeSocket:
    """
    Duplex socket-compatible wrapper around an overlapped Win32 named-pipe handle.

    Each operation owns a distinct OVERLAPPED event and an absolute deadline.
    Timed-out operations are cancelled and drained before their OVERLAPPED storage
    is released. Handle closure is deferred until all active operations have
    completed, preventing a concurrent disconnect from closing a handle beneath
    the reader or writer thread.

    The Win32 API surface is injectable via `_api` for deterministic testing
    (Phase 2 Final Hardening §7).
    """

    ERROR_IO_PENDING = 997

    def __init__(
        self,
        handle,
        *,
        read_timeout: Optional[float] = 2.0,
        write_timeout: Optional[float] = None,
        _api: Optional[object] = None,
    ) -> None:
        self._handle = handle
        self._closed = False
        self._close_requested = False
        self._active_io = 0
        self._state_lock = threading.RLock()
        self._timeout: Optional[float] = read_timeout
        self._write_timeout: Optional[float] = write_timeout  # None => use self._timeout
        self._write_lock = threading.Lock()
        self._api = _api  # injectable for testing; lazy-initialised on first use

    def settimeout(self, timeout: Optional[float]) -> None:
        self._timeout = timeout

    def set_write_timeout(self, timeout: Optional[float]) -> None:
        self._write_timeout = timeout

    def _get_api(self) -> _DefaultWin32PipeApi:
        if self._api is None:
            self._api = _DefaultWin32PipeApi()
        return self._api  # type: ignore[return-value]

    def _begin_io(self):
        with self._state_lock:
            if self._closed or self._handle is None:
                raise BrokenPipeError("Named pipe is closed")
            self._active_io += 1
            return self._handle

    def _is_closed(self) -> bool:
        with self._state_lock:
            return self._closed

    def _close_handle(self, handle) -> None:
        if handle is None:
            return
        try:
            self._get_api().close_handle(handle)
        except Exception:
            pass

    def _end_io(self) -> None:
        handle_to_close = None
        with self._state_lock:
            self._active_io = max(0, self._active_io - 1)
            if self._active_io == 0 and self._close_requested and self._handle is not None:
                handle_to_close = self._handle
                self._handle = None
        if handle_to_close is not None:
            self._close_handle(handle_to_close)

    @staticmethod
    def _cancel_all_io(handle, api=None) -> None:
        # CancelIoEx cancels operations issued by other threads.
        try:
            if api is not None:
                api.cancel_io_ex(handle, None)
                return
        except Exception:
            pass
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            cancel_io_ex = kernel32.CancelIoEx
            cancel_io_ex.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
            cancel_io_ex.restype  = wintypes.BOOL
            cancel_io_ex(wintypes.HANDLE(int(handle)), None)
        except Exception:
            pass

    def _new_overlapped(self):
        return self._get_api().create_overlapped()

    def _close_overlapped_event(self, overlapped) -> None:
        self._get_api().close_event(getattr(overlapped, "hEvent", None))

    def _finish_overlapped(self, handle, overlapped, deadline: float, operation: str) -> int:
        api = self._get_api()

        remaining = deadline - time.monotonic()
        if deadline == float("inf"):
            timeout_ms = 0x7FFFFFFF  # INFINITE equivalent
        else:
            timeout_ms = max(1, int(remaining * 1000.0)) if remaining > 0 else 0
        wait_result = api.wait_for_single_object(getattr(overlapped, "hEvent", None), timeout_ms)
        def cancel_and_drain() -> None:
            # Prefer targeted CancelIoEx. If unavailable, this code is still
            # executing on the operation's issuing thread, so CancelIo is valid.
            # GetOverlappedResult(wait=True) is the completion/lifetime barrier.
            try:
                api.cancel_io_ex(handle, overlapped)
            except Exception:
                cancel_current = getattr(api, "cancel_io_current_thread", None)
                if callable(cancel_current):
                    try:
                        cancel_current(handle)
                    except Exception:
                        pass
            try:
                api.get_overlapped_result(handle, overlapped, True)
            except Exception:
                # ERROR_OPERATION_ABORTED is expected after cancellation; the
                # wait=True call has still waited until the request completed.
                pass

        if wait_result == api.WAIT_TIMEOUT:
            cancel_and_drain()
            raise socket.timeout(f"Win32 named-pipe {operation} timed out")

        if wait_result != api.WAIT_OBJECT_0:
            cancel_and_drain()
            raise OSError(f"Win32 named-pipe {operation} wait failed (result={wait_result})")

        try:
            return int(api.get_overlapped_result(handle, overlapped, False))
        except Exception as exc:
            err_code = getattr(exc, "args", [0])[0] if getattr(exc, "args", None) else 0
            if err_code in (995, 109, 233, 6):
                raise BrokenPipeError(f"Win32 named pipe operation was cancelled or disconnected during {operation}") from exc
            raise OSError(f"Win32 named-pipe {operation} completion failed: {exc}") from exc

    def sendall(self, data: bytes) -> None:
        view = memoryview(data)
        total = len(view)
        sent = 0
        timeout = self._write_timeout if self._write_timeout is not None else self._timeout
        deadline = float("inf") if timeout is None else time.monotonic() + max(0.0, timeout)
        api = self._get_api()

        with self._write_lock:
            while sent < total:
                if time.monotonic() >= deadline:
                    raise socket.timeout("Win32 named-pipe write timed out before next chunk")
                handle = self._begin_io()
                overlapped = None
                try:
                    chunk = bytes(view[sent : min(total, sent + 65536)])
                    overlapped = self._new_overlapped()
                    try:
                        try:
                            error_code, written = api.write_file(handle, chunk, overlapped)
                        except api.error_cls as exc:
                            raise BrokenPipeError(f"Win32 pipe WriteFile failed: {exc}") from exc

                        if error_code == self.ERROR_IO_PENDING:
                            if self._is_closed():
                                try:
                                    api.cancel_io_ex(handle, overlapped)
                                except Exception:
                                    pass
                            written = self._finish_overlapped(handle, overlapped, deadline, "write")
                        elif error_code != 0:
                            raise OSError(f"Win32 pipe WriteFile returned error {error_code}")

                        if written <= 0:
                            raise BrokenPipeError("Win32 pipe WriteFile wrote 0 bytes")
                        sent += int(written)
                    finally:
                        self._close_overlapped_event(overlapped)
                finally:
                    self._end_io()

    def recv(self, bufsize: int) -> bytes:
        try:
            handle = self._begin_io()
        except BrokenPipeError:
            return b""

        overlapped = None
        api = self._get_api()
        try:
            timeout = self._timeout
            deadline = float("inf") if timeout is None else time.monotonic() + max(0.0, timeout)
            overlapped = self._new_overlapped()
            buffer = api.allocate_read_buffer(max(1, int(bufsize)))
            try:
                error_code, data = api.read_file(handle, buffer, overlapped)
            except api.error_cls as exc:
                err = getattr(exc, "args", [0])[0] if getattr(exc, "args", None) else 0
                if err in (109, 233, 6):
                    return b""
                raise OSError(f"Win32 pipe ReadFile failed: {exc}") from exc

            if error_code == self.ERROR_IO_PENDING:
                # Close may race between _begin_io() and ReadFile(); cancel
                # again after ReadFile confirms that this thread has a pending op.
                if self._is_closed():
                    try:
                        api.cancel_io_ex(handle, overlapped)
                    except Exception:
                        pass
                count = self._finish_overlapped(handle, overlapped, deadline, "read")
            elif error_code == 0:
                count = int(api.get_overlapped_result(handle, overlapped, False))
            else:
                raise OSError(f"Win32 pipe ReadFile returned error {error_code}")

            if count <= 0:
                return b""
            return bytes(buffer[:count])
        finally:
            if overlapped is not None:
                self._close_overlapped_event(overlapped)
            self._end_io()

    def shutdown(self, _how: int) -> None:
        with self._state_lock:
            self._closed = True
            handle = self._handle
        if handle is not None:
            self._cancel_all_io(handle, self._api)

    def close(self) -> None:
        with self._state_lock:
            self._closed = True
            self._close_requested = True
            handle_to_close = None
            if self._active_io == 0 and self._handle is not None:
                handle_to_close = self._handle
                self._handle = None
            handle_to_cancel = self._handle

        if handle_to_cancel is not None:
            self._cancel_all_io(handle_to_cancel, self._api)
        if handle_to_close is not None:
            self._close_handle(handle_to_close)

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
                    win32file.FILE_FLAG_OVERLAPPED,
                    None,
                )
                win32pipe.SetNamedPipeHandleState(
                    handle, win32pipe.PIPE_READMODE_BYTE, None, None
                )
                return _Win32PipeSocket(handle, read_timeout=0.1, write_timeout=max(1.0, timeout))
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

    Guarantees (Phase 2.2):
      - Dedicated response reader thread correlating server responses with commands.
      - Strictly bounded writer queue (`_max_queue_size`) with reserved emergency
        release capacity (`_reserved_release_slots`) and pointer.move coalescing.
      - Atomic cancellation of commands that time out while still `QUEUED` so they
        are never transmitted after timeout.
      - Fail-closed session quarantine on `DELIVERY_UNKNOWN` of state-changing
        commands or saturation of critical release commands: tears down the
        uncertain session so the C++ server executes `on_disconnect()` -> `release_all()`,
        clears local held state, and establishes a fresh PAUSED session.
      - No automatic button/key state replay on reconnect.
      - Truthful state tracking: `_buttons_down`, `_keys_down`, `pause()`, and
        `release_all()` only report success or mutate local tracking on confirmed
        server acknowledgement.
    """

    RECONNECT_DELAY_S       = 0.5
    HEARTBEAT_INTERVAL      = 0.5
    DEFAULT_CMD_TIMEOUT_S   = 2.0
    DEFAULT_MAX_QUEUE_SIZE  = 64
    MAX_STALE_SEQUENCES     = 256

    _EMERGENCY_RELEASE_TYPES = frozenset({
        "input.release_all",
        "control.pause",
        "control.emergency_stop",
        "session.shutdown",
    })

    _STATE_CHANGING_TYPES = frozenset({
        "button.set",
        "key.set",
        "key.chord",
        "control.pause",
        "control.resume",
        "control.emergency_stop",
        "input.release_all",
    })

    def __init__(
        self,
        endpoint: Optional[str] = None,
        *,
        max_queue_size: int = DEFAULT_MAX_QUEUE_SIZE,
        reserved_release_slots: Optional[int] = None,
        max_pending_size: Optional[int] = None,
        command_timeout: float = DEFAULT_CMD_TIMEOUT_S,
        auto_reconnect: bool = False,
        auto_recover_quarantine: bool = True,
        heartbeat_interval: float = HEARTBEAT_INTERVAL,
        on_disconnect: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._pipe_path = endpoint or _get_default_ipc_endpoint()
        self._max_queue_size = max(4, int(max_queue_size))
        if reserved_release_slots is None:
            self._reserved_release_slots = max(1, min(4, self._max_queue_size // 4))
        else:
            self._reserved_release_slots = max(1, min(self._max_queue_size - 1, int(reserved_release_slots)))
        self._max_pending_size = (
            max(16, self._max_queue_size * 2)
            if max_pending_size is None
            else max(4, int(max_pending_size))
        )
        self._command_timeout = float(command_timeout)
        self._auto_reconnect = bool(auto_reconnect)
        self._auto_recover_quarantine = bool(auto_recover_quarantine)
        self.HEARTBEAT_INTERVAL = float(heartbeat_interval)
        self._on_disconnect_cb = on_disconnect

        self._sock: Optional[object] = None
        self._lock = threading.RLock()
        self._connected = False
        self._stopped = False
        # Monotonically increasing connection generation. Background tasks are
        # bound to one generation so an old heartbeat cannot write into a new session.
        self._connection_generation = 0
        self._reconnecting = False
        self._quarantining = False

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

        # Fail-closed quarantine telemetry
        self._quarantine_count: int = 0
        self._last_quarantine_reason: str = ""
        self._late_acks_ignored_count: int = 0
        self._stale_sequences: Deque[Tuple[str, int]] = deque(maxlen=self.MAX_STALE_SEQUENCES)

        # Display geometry & cursor telemetry
        self._displays: List[DisplayGeometry] = []
        self._display_event = threading.Event()
        self._last_cursor: Optional[CursorInfo] = None

        # Local held-input tracking (updated only on confirmed ack, cleared on disconnect)
        self._buttons_down: Set[str] = set()
        self._keys_down: Set[str] = set()
        self._lock_buttons = threading.Lock()

        # Bounded serialized writer queue & pending response correlation map
        self._queue_cond = threading.Condition(self._lock)
        self._send_queue: Deque[CommandRecord] = deque()
        self._pending: Dict[int, CommandRecord] = {}
        self._handshake_event = threading.Event()
        self._handshake_ok = False
        self._handshake_error = ""
        self._coalesced_moves_count = 0

        # Vision-loop liveness guard (D1)
        self._vision_liveness_timeout_s: Optional[float] = None
        self._last_vision_frame_monotonic: float = time.monotonic()
        self._vision_stalled: bool = False
        self._vision_stall_pause_sent: bool = False
        self._vision_stall_count: int = 0

        # Supervisor-loss fail-closed latch (D2)
        self._supervisor_lost: bool = False
        self._supervisor_loss_reason: str = ""
        self._normal_shutdown_requested: bool = False

        # Authoritative pause-epoch & state listeners for pause reconciliation (D5)
        self._pause_epoch: int = 0
        self._cancelled_by_pause_count: int = 0
        self._state_listeners: List[Callable[[str, bool], None]] = []

        # Background threads
        self._reader_thread: Optional[threading.Thread] = None
        self._writer_thread: Optional[threading.Thread] = None
        self._hb_thread: Optional[threading.Thread] = None

    # ── Classification Helpers ────────────────────────────────────────────────

    @classmethod
    def _is_emergency_release_command(cls, msg_type: str, payload: dict) -> bool:
        if msg_type in cls._EMERGENCY_RELEASE_TYPES:
            return True
        if msg_type in ("button.set", "key.set") and payload.get("down") is False:
            return True
        return False

    @classmethod
    def _is_state_changing_command(cls, msg_type: str, payload: dict) -> bool:
        return msg_type in cls._STATE_CHANGING_TYPES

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

    @property
    def quarantine_count(self) -> int:
        with self._lock:
            return self._quarantine_count

    @property
    def last_quarantine_reason(self) -> str:
        with self._lock:
            return self._last_quarantine_reason

    @property
    def late_acks_ignored_count(self) -> int:
        with self._lock:
            return self._late_acks_ignored_count

    @property
    def pause_epoch(self) -> int:
        with self._lock:
            return self._pause_epoch

    @property
    def cancelled_by_pause_count(self) -> int:
        with self._lock:
            return self._cancelled_by_pause_count

    def register_state_listener(self, listener: Callable[[str, bool], None]) -> None:
        """Register a callback invoked whenever authoritative (session_state, paused) changes (D5)."""
        with self._lock:
            if listener not in self._state_listeners:
                self._state_listeners.append(listener)

    def _notify_state_listeners(self, session_state: str, paused: bool) -> None:
        with self._lock:
            listeners = list(self._state_listeners)
        for fn in listeners:
            try:
                fn(session_state, paused)
            except Exception:
                pass

    def _purge_queued_inputs_on_pause_locked(self, reason: str) -> List[CommandRecord]:
        """
        Atomically purge queued input actions and invalidate pre-pause in-flight input
        initiations when transitioning to a paused/stopped/disconnected state (D5).
        Guarantees:
          - No queued pointer/button-down/scroll/key action executes after pause.
          - Old queued commands cannot execute after a subsequent resume.
          - Late acknowledgements from pre-pause commands cannot re-latch held state.
        """
        self._pause_epoch += 1
        with self._lock_buttons:
            self._buttons_down.clear()
            self._keys_down.clear()

        kept: Deque[CommandRecord] = deque()
        cancelled_list: List[CommandRecord] = []
        while self._send_queue:
            cmd = self._send_queue.popleft()
            if cmd.msg_type in (
                "session.hello",
                "control.pause",
                "input.release_all",
                "session.shutdown",
                "health.heartbeat",
                "health.status",
                "display.query",
                "cursor.query",
            ):
                kept.append(cmd)
            else:
                cmd.state = DeliveryState.CANCELLED
                cmd.status_code = "CANCELLED_BY_PAUSE"
                cmd.error_message = reason
                cmd.invalidated_by_pause = True
                cmd.done_event.set()
                self._cancelled_by_pause_count += 1
                cancelled_list.append(cmd)
        self._send_queue = kept

        for p_cmd in self._pending.values():
            if p_cmd.msg_type in ("button.set", "key.set", "key.chord", "pointer.move", "scroll"):
                p_cmd.invalidated_by_pause = True

        self._queue_cond.notify_all()
        return cancelled_list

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
            self._connection_generation += 1
            connection_generation = self._connection_generation
            self._session_id = str(uuid.uuid4())
            connection_session_id = self._session_id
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
            emergency_release=True,
            expected_generation=connection_generation,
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
        self._start_heartbeat(connection_generation, connection_session_id)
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
            # Invalidate all background work tied to the old transport before
            # releasing the lock or allowing a subsequent connection to start.
            self._connection_generation += 1
            was_connected = self._connected
            old_session_id = self._session_id
            self._connected = False
            self._paused = True
            self._session_state = "STOPPED" if mark_stopped else "DISCONNECTED"
            sock = self._sock
            self._sock = None

            # Clear local held input state — never replay across sessions
            with self._lock_buttons:
                self._buttons_down.clear()
                self._keys_down.clear()

            # Cancel any still-queued commands before transmission so writer never sends them
            while self._send_queue:
                cmd = self._send_queue.popleft()
                if not cmd.done_event.is_set():
                    cmd.state = DeliveryState.FAILED
                    cmd.status_code = "DISCONNECTED"
                    cmd.error_message = "Connection closed before transmission"
                    cmd.done_event.set()
                    if cmd.on_complete is not None:
                        try:
                            cmd.on_complete(cmd)
                        except Exception:
                            pass

            for seq, cmd in list(self._pending.items()):
                self._stale_sequences.append((cmd.session_id, seq))
                if not cmd.done_event.is_set():
                    cmd.state = DeliveryState.FAILED
                    cmd.status_code = "DISCONNECTED"
                    cmd.error_message = "Connection closed while awaiting response"
                    cmd.done_event.set()
                    if cmd.on_complete is not None:
                        try:
                            cmd.on_complete(cmd)
                        except Exception:
                            pass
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
                self._on_disconnect_cb(old_session_id)
            except Exception:
                pass

    def _quarantine_and_recover_session(self, reason: str) -> bool:
        """
        Fail-closed session quarantine (Phase 2.2 §2 Problem B & §3):
          1. Immediately tears down the current transport connection so the C++
             native server executes `on_disconnect(session_id)` and releases all
             held buttons and keys via `release_all()`.
          2. Clears all local held-button and held-key state (never replayed).
          3. If `_auto_recover_quarantine` is enabled and client is not stopped,
             establishes a brand-new session with a fresh `session_id` that
             starts in `SESSION_READY_PAUSED`.
        """
        with self._lock:
            if self._quarantining:
                return False
            self._quarantining = True
            self._quarantine_count += 1
            self._last_quarantine_reason = reason
            should_recover = self._auto_recover_quarantine and not self._stopped

        log.warning("Fail-closed session quarantine triggered: %s", reason)
        try:
            self._cleanup_connection(mark_stopped=False)
            if should_recover:
                # Brief pause so the native server processes EOF and executes on_disconnect()
                time.sleep(0.04)
                if not self._stopped:
                    recover_timeout = min(2.0, max(0.4, self._command_timeout * 2.0))
                    return self.connect(timeout=recover_timeout)
            return False
        finally:
            with self._lock:
                self._quarantining = False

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

    # ── Dedicated Writer & Reader Loops (§2, §3) ──────────────────────────────

    def _try_evict_oldest_non_critical_locked(self) -> bool:
        """Evict the oldest non-critical QUEUED command to make room under backpressure."""
        for idx, item in enumerate(self._send_queue):
            if not item.critical and item.state == DeliveryState.QUEUED:
                del self._send_queue[idx]
                item.state = DeliveryState.COMPLETED
                item.status_code = "COALESCED"
                item.done_event.set()
                self._coalesced_moves_count += 1
                return True
        return False

    def _enqueue_command(
        self,
        msg_type: str,
        payload: dict,
        *,
        critical: bool = True,
        emergency_release: Optional[bool] = None,
        coalesce_key: Optional[str] = None,
        enqueue_timeout: Optional[float] = None,
        on_complete: Optional[Callable[[CommandRecord], None]] = None,
        expected_generation: Optional[int] = None,
    ) -> Optional[CommandRecord]:
        is_emergency = (
            self._is_emergency_release_command(msg_type, payload)
            if emergency_release is None
            else bool(emergency_release)
        )
        normal_limit = max(1, self._max_queue_size - self._reserved_release_slots)
        effective_limit = self._max_queue_size if is_emergency else normal_limit
        # Reserve pending-response capacity as well as queue slots. Otherwise a
        # burst of ordinary in-flight commands can consume every pending slot
        # and prevent release_all/button-up from entering the writer queue even
        # though emergency queue capacity remains available.
        normal_pending_limit = max(1, self._max_pending_size - self._reserved_release_slots)
        effective_pending_limit = self._max_pending_size if is_emergency else normal_pending_limit
        wait_budget = (
            min(0.20, max(0.04, self._command_timeout * 0.5))
            if enqueue_timeout is None
            else max(0.0, float(enqueue_timeout))
        )

        fail_closed_reason: Optional[str] = None

        with self._queue_cond:
            if expected_generation is not None and expected_generation != self._connection_generation:
                return None
            if not self._connected or self._stopped:
                return None
            # D2: after supervisor loss, reject all non-emergency commands.
            if self._supervisor_lost and not is_emergency:
                return None

            # 1. Coalesce low-priority commands (such as pointer.move) if one is already queued
            if not critical and coalesce_key is not None:
                for existing in self._send_queue:
                    if existing.coalesce_key == coalesce_key and existing.state == DeliveryState.QUEUED:
                        existing.payload = payload
                        self._coalesced_moves_count += 1
                        self._queue_cond.notify()
                        return existing

            # 2. Enforce strict queue and pending capacity in a loop (never append past limit)
            deadline = time.monotonic() + wait_budget
            while (
                len(self._send_queue) >= effective_limit
                or len(self._pending) >= effective_pending_limit
            ):
                if len(self._send_queue) >= effective_limit and self._try_evict_oldest_non_critical_locked():
                    continue

                if not critical:
                    rec = CommandRecord(
                        msg_type=msg_type,
                        payload=payload,
                        critical=False,
                        emergency_release=False,
                        coalesce_key=coalesce_key,
                        session_id=self._session_id,
                        state=DeliveryState.REJECTED,
                        status_code="QUEUE_FULL",
                        error_message="Send queue saturated; low-priority command dropped",
                        on_complete=on_complete,
                    )
                    rec.done_event.set()
                    return rec

                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    break
                self._queue_cond.wait(timeout=min(0.04, remaining))
                if expected_generation is not None and expected_generation != self._connection_generation:
                    return None
                if not self._connected or self._stopped:
                    return None

            # 3. Re-verify capacity after loop — strictly forbid appending beyond capacity
            if (
                len(self._send_queue) >= effective_limit
                or len(self._pending) >= effective_pending_limit
            ):
                if is_emergency or self._is_state_changing_command(msg_type, payload):
                    fail_closed_reason = (
                        f"Critical safety/state command '{msg_type}' could not be queued "
                        f"(queue={len(self._send_queue)}/{effective_limit}, "
                        f"pending={len(self._pending)}/{effective_pending_limit})"
                    )
                else:
                    rec = CommandRecord(
                        msg_type=msg_type,
                        payload=payload,
                        critical=critical,
                        emergency_release=is_emergency,
                        coalesce_key=coalesce_key,
                        session_id=self._session_id,
                        state=DeliveryState.REJECTED,
                        status_code="QUEUE_FULL",
                        error_message=f"Queue saturated ({len(self._send_queue)}/{effective_limit})",
                        on_complete=on_complete,
                    )
                    rec.done_event.set()
                    return rec

            if fail_closed_reason is None:
                # Ifcontrol.pause or input.release_all is enqueued, purge any queued input actions ahead of it (D5)
                cancelled_by_pause: List[CommandRecord] = []
                if msg_type in ("control.pause", "control.emergency_stop"):
                    cancelled_by_pause = self._purge_queued_inputs_on_pause_locked(
                        f"Cancelled by explicit {msg_type}"
                    )

                rec = CommandRecord(
                    msg_type=msg_type,
                    payload=payload,
                    critical=critical,
                    emergency_release=is_emergency,
                    coalesce_key=coalesce_key,
                    session_id=self._session_id,
                    pause_epoch=self._pause_epoch,
                    state=DeliveryState.QUEUED,
                    on_complete=on_complete,
                )
                self._send_queue.append(rec)
                assert len(self._send_queue) <= self._max_queue_size
                self._queue_cond.notify_all()
                for c_cmd in cancelled_by_pause:
                    if c_cmd.on_complete is not None:
                        try:
                            c_cmd.on_complete(c_cmd)
                        except Exception:
                            pass
                return rec

        # Fail closed outside the queue lock if an emergency/state-changing command was blocked
        self._quarantine_and_recover_session(fail_closed_reason)
        failed_rec = CommandRecord(
            msg_type=msg_type,
            payload=payload,
            critical=critical,
            emergency_release=is_emergency,
            coalesce_key=coalesce_key,
            state=DeliveryState.FAILED,
            status_code="QUEUE_SATURATED_FAIL_CLOSED",
            error_message=fail_closed_reason,
            on_complete=on_complete,
        )
        failed_rec.done_event.set()
        if on_complete is not None:
            try:
                on_complete(failed_rec)
            except Exception:
                pass
        return failed_rec

    def _writer_loop(self) -> None:
        while True:
            with self._queue_cond:
                while self._connected and not self._stopped and not self._send_queue:
                    self._queue_cond.wait(timeout=0.1)
                if not self._connected or self._stopped:
                    return
                cmd = self._send_queue.popleft()
                # Requirement §2 Problem A: check command state before transmission.
                # A command that timed out and was CANCELLED while QUEUED must never be transmitted.
                if cmd.state != DeliveryState.QUEUED or cmd.done_event.is_set():
                    self._queue_cond.notify_all()
                    continue

                # Allocate monotonic sequence strictly in transmission order
                self._sequence += 1
                seq = self._sequence
                cmd.sequence = seq
                cmd.session_id = self._session_id
                cmd.state = DeliveryState.TRANSMITTING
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
                with self._queue_cond:
                    self._pending.pop(seq, None)
                    cmd.state = DeliveryState.FAILED
                    cmd.status_code = "INVALID_REQUEST"
                    cmd.error_message = f"Failed to serialize message: {exc}"
                    cmd.done_event.set()
                    self._queue_cond.notify_all()
                if cmd.on_complete is not None:
                    try:
                        cmd.on_complete(cmd)
                    except Exception:
                        pass
                continue

            if len(data) > MAX_MESSAGE_BYTES:
                with self._queue_cond:
                    self._pending.pop(seq, None)
                    cmd.state = DeliveryState.REJECTED
                    cmd.status_code = "INVALID_REQUEST"
                    cmd.error_message = f"Serialized message exceeds {MAX_MESSAGE_BYTES} bytes"
                    cmd.done_event.set()
                    self._queue_cond.notify_all()
                if cmd.on_complete is not None:
                    try:
                        cmd.on_complete(cmd)
                    except Exception:
                        pass
                continue

            try:
                if sock is None:
                    raise BrokenPipeError("Socket is None")
                sock.sendall(data)
                with self._lock:
                    if cmd.state == DeliveryState.TRANSMITTING:
                        cmd.state = DeliveryState.SENT
            except (BrokenPipeError, OSError, AttributeError) as exc:
                with self._queue_cond:
                    self._pending.pop(seq, None)
                    cmd.state = DeliveryState.FAILED
                    cmd.status_code = "TRANSPORT_ERROR"
                    cmd.error_message = str(exc)
                    cmd.done_event.set()
                    self._queue_cond.notify_all()
                if cmd.on_complete is not None:
                    try:
                        cmd.on_complete(cmd)
                    except Exception:
                        pass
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
        msg_sid = str(msg.get("session_id", ""))
        seq = msg.get("sequence")
        payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
        status_str = str(payload.get("status", "SUCCESS" if payload.get("ok", True) else "BACKEND_FAILURE"))
        ok_flag = bool(payload.get("ok", status_str == "SUCCESS"))
        err_msg = str(payload.get("error") or payload.get("message") or "")

        completed_cmd: Optional[CommandRecord] = None

        with self._queue_cond:
            # Reject responses belonging to a stale session_id (except session.reject before session_id is bound)
            if msg_sid and self._session_id and msg_sid != self._session_id and msg_type != "session.reject":
                self._late_acks_ignored_count += 1
                log.debug("Ignoring response for stale session_id=%s (active=%s)", msg_sid, self._session_id)
                return

            # Ignore late acknowledgements for commands that already timed out
            if isinstance(seq, int) and (self._session_id, seq) in self._stale_sequences:
                self._late_acks_ignored_count += 1
                log.debug("Ignoring late response for timed-out sequence=%d", seq)
                return

            prev_state = self._session_state
            prev_paused = self._paused
            cancelled_on_transition: List[CommandRecord] = []

            if "session_state" in payload and isinstance(payload["session_state"], str):
                self._session_state = payload["session_state"]
                self._paused = (self._session_state != "SESSION_ACTIVE")
            elif status_str == "PAUSED":
                if self._session_state == "SESSION_ACTIVE":
                    self._session_state = "SESSION_READY_PAUSED"
                self._paused = True
            elif status_str == "EMERGENCY_STOPPED":
                self._session_state = "STOPPED"
                self._paused = True

            if (not prev_paused and self._paused) or (
                status_str in ("PAUSED", "EMERGENCY_STOPPED")
                and (self._send_queue or self._buttons_down or self._keys_down)
            ):
                cancelled_on_transition = self._purge_queued_inputs_on_pause_locked(
                    f"Session transitioned to paused/stopped ({self._session_state})"
                )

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
                    physical_button_down=bool(payload.get("physical_button_down", False)),
                    physical_scroll=bool(payload.get("physical_scroll", False)),
                    physical_key_down=bool(payload.get("physical_key_down", False)),
                )

            elif msg_type == "health.status":
                self._backend_name = str(payload.get("backend", self._backend_name))
                self._backend_ready = bool(payload.get("backend_ready", self._backend_ready))
                if "session_state" in payload:
                    self._session_state = str(payload["session_state"])
                    self._paused = (self._session_state != "SESSION_ACTIVE")

            # Correlate with pending command by sequence
            if isinstance(seq, int) and seq in self._pending:
                cmd = self._pending.get(seq)
                if cmd is not None:
                    # display.info is also pushed asynchronously right after session.ready
                    # using the session.hello sequence; only pop if command matches or is non-hello.
                    if msg_type == "display.info" and cmd.msg_type == "session.hello":
                        return
                    if cmd.session_id and msg_sid and cmd.session_id != msg_sid:
                        self._late_acks_ignored_count += 1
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
                    completed_cmd = cmd
                    self._queue_cond.notify_all()

        for c_cmd in cancelled_on_transition:
            if c_cmd.on_complete is not None:
                try:
                    c_cmd.on_complete(c_cmd)
                except Exception:
                    pass

        if completed_cmd is not None and completed_cmd.on_complete is not None:
            try:
                completed_cmd.on_complete(completed_cmd)
            except Exception:
                pass

        if prev_state != self._session_state or prev_paused != self._paused:
            self._notify_state_listeners(self._session_state, self._paused)

    # ── Vision Liveness Guard (D1) ────────────────────────────────────────────

    def set_vision_liveness_timeout(self, timeout_s: Optional[float]) -> None:
        """Enable fail-closed input release when successful vision frames stop."""
        with self._lock:
            if timeout_s is None or float(timeout_s) <= 0.0:
                self._vision_liveness_timeout_s = None
                self._vision_stalled = False
                self._vision_stall_pause_sent = False
            else:
                self._vision_liveness_timeout_s = float(timeout_s)
                self._last_vision_frame_monotonic = time.monotonic()
                self._vision_stalled = False
                self._vision_stall_pause_sent = False

    def notify_vision_frame_processed(self) -> None:
        """Record completion of a usable vision frame."""
        with self._lock:
            self._last_vision_frame_monotonic = time.monotonic()
            self._vision_stalled = False
            self._vision_stall_pause_sent = False

    @property
    def vision_stalled(self) -> bool:
        with self._lock:
            if self._vision_liveness_timeout_s is not None:
                self._vision_stalled = (
                    time.monotonic() - self._last_vision_frame_monotonic
                ) > self._vision_liveness_timeout_s
            return self._vision_stalled

    @property
    def vision_stall_count(self) -> int:
        with self._lock:
            return self._vision_stall_count

    def _start_heartbeat(self, generation: int, session_id: str) -> None:
        # Always start a thread for the new connection generation. A previous
        # generation's heartbeat thread may still be sleeping; it will observe
        # the generation mismatch and exit without writing to this session.
        with self._lock:
            if (
                self._stopped
                or not self._connected
                or self._connection_generation != generation
                or self._session_id != session_id
                or not self._handshake_ok
            ):
                return
            thread = threading.Thread(
                target=self._heartbeat_loop,
                args=(generation, session_id),
                name=f"glide-ipc-heartbeat-{generation}",
                daemon=True,
            )
            self._hb_thread = thread
        thread.start()

    def _heartbeat_loop(self, generation: int, session_id: str) -> None:
        last_hb_sent = time.monotonic()
        poll_step = min(0.05, max(0.01, self.HEARTBEAT_INTERVAL * 0.25))
        while True:
            with self._lock:
                if (
                    self._stopped
                    or not self._connected
                    or self._connection_generation != generation
                    or self._session_id != session_id
                    or not self._handshake_ok
                ):
                    return

            time.sleep(poll_step)
            now = time.monotonic()
            trigger_stall_release = False
            withhold_heartbeat = False
            v_timeout = None
            with self._lock:
                if (
                    self._stopped or not self._connected
                    or self._connection_generation != generation
                    or self._session_id != session_id or not self._handshake_ok
                ):
                    return
                v_timeout = self._vision_liveness_timeout_s
                if v_timeout is not None:
                    vision_idle = now - self._last_vision_frame_monotonic
                    if vision_idle > v_timeout:
                        self._vision_stalled = True
                        if not self._vision_stall_pause_sent:
                            self._vision_stall_pause_sent = True
                            self._vision_stall_count += 1
                            trigger_stall_release = True
                        if vision_idle > max(v_timeout * 1.8, v_timeout + 0.15):
                            withhold_heartbeat = True

            if trigger_stall_release:
                log.warning(
                    "Vision liveness timeout exceeded (%.3fs); releasing inputs and pausing session",
                    v_timeout or 0.0,
                )
                with self._lock_buttons:
                    self._buttons_down.clear()
                    self._keys_down.clear()
                self._enqueue_command(
                    "input.release_all", {}, critical=True, emergency_release=True,
                    enqueue_timeout=0.05, expected_generation=generation,
                )
                self._enqueue_command(
                    "control.pause", {}, critical=True, emergency_release=True,
                    enqueue_timeout=0.05, expected_generation=generation,
                )

            if not withhold_heartbeat and (now - last_hb_sent) >= self.HEARTBEAT_INTERVAL:
                last_hb_sent = now
                self._enqueue_command(
                    "health.heartbeat", {}, critical=True, enqueue_timeout=0.05,
                    expected_generation=generation,
                )

    # ── Command Execution & Verification Helpers (§2) ─────────────────────────

    def send_command(
        self,
        msg_type: str,
        payload: dict,
        *,
        critical: bool = True,
        emergency_release: Optional[bool] = None,
        coalesce_key: Optional[str] = None,
        wait: bool = True,
        timeout: Optional[float] = None,
        on_complete: Optional[Callable[[CommandRecord], None]] = None,
    ) -> CommandRecord:
        rec = self._enqueue_command(
            msg_type,
            payload,
            critical=critical,
            emergency_release=emergency_release,
            coalesce_key=coalesce_key,
            on_complete=on_complete,
        )
        if rec is None:
            failed = CommandRecord(
                msg_type=msg_type,
                payload=payload,
                critical=critical,
                state=DeliveryState.FAILED,
                status_code="DISCONNECTED",
                error_message="Client is not connected",
                on_complete=on_complete,
            )
            failed.done_event.set()
            if on_complete is not None:
                try:
                    on_complete(failed)
                except Exception:
                    pass
            return failed

        if not wait or rec.done_event.is_set():
            return rec

        wait_s = self._command_timeout if timeout is None else float(timeout)
        if not rec.done_event.wait(timeout=wait_s):
            needs_quarantine = False
            with self._queue_cond:
                if not rec.done_event.is_set():
                    if rec.state == DeliveryState.QUEUED:
                        # Requirement §2 Problem A: timed out while still QUEUED -> cancel atomically
                        try:
                            self._send_queue.remove(rec)
                        except ValueError:
                            pass
                        rec.state = DeliveryState.CANCELLED
                        rec.status_code = "CANCELLED_BEFORE_SEND"
                        rec.error_message = (
                            f"Timed out after {wait_s:.2f}s while still QUEUED; "
                            "cancelled before transmission"
                        )
                        rec.done_event.set()
                        self._queue_cond.notify_all()
                    elif rec.state in (
                        DeliveryState.TRANSMITTING,
                        DeliveryState.SENT,
                        DeliveryState.ACCEPTED,
                    ):
                        # Requirement §2 Problem A & B: timed out after transmission -> DELIVERY_UNKNOWN
                        if rec.sequence >= 0:
                            self._pending.pop(rec.sequence, None)
                            self._stale_sequences.append((rec.session_id, rec.sequence))
                        rec.state = DeliveryState.DELIVERY_UNKNOWN
                        rec.status_code = "DELIVERY_UNKNOWN"
                        rec.error_message = (
                            f"Timed out waiting {wait_s:.2f}s after transmission; "
                            "execution outcome is uncertain"
                        )
                        rec.done_event.set()
                        self._queue_cond.notify_all()
                        if self._is_state_changing_command(rec.msg_type, rec.payload):
                            needs_quarantine = True

            if rec.on_complete is not None:
                try:
                    rec.on_complete(rec)
                except Exception:
                    pass

            if needs_quarantine:
                self._quarantine_and_recover_session(
                    f"Uncertain delivery outcome (DELIVERY_UNKNOWN) for {rec.msg_type} "
                    f"(seq={rec.sequence})"
                )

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
            time.sleep(0)
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )
        return rec.state == DeliveryState.COMPLETED

    def set_button(
        self,
        button: MouseButton,
        down: bool,
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
        source: Optional[str] = None,
    ) -> bool:
        """Press or release a mouse button. Never dropped by pointer coalescing."""
        return self._send_button(button.value, bool(down), wait=wait, timeout=timeout, source=source)

    def click(self, button: MouseButton = MouseButton.LEFT) -> bool:
        """Atomic click: press then release."""
        ok_down = self.set_button(button, True, wait=True)
        if not ok_down:
            return False
        ok_up = self.set_button(button, False, wait=True)
        return ok_down and ok_up

    def scroll(
        self,
        horizontal: float = 0.0,
        vertical: float = 0.0,
        *,
        source: Optional[str] = None,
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
            {"horizontal": h, "vertical": v, **({"source": source} if source else {})},
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        if not wait:
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )
        return rec.state == DeliveryState.COMPLETED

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
        if not wait:
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )
        return rec.state == DeliveryState.COMPLETED

    def key_set(
        self,
        key: str,
        down: bool,
        modifiers: list[str] | None = None,
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> bool:
        """
        Press or release a tracked key explicitly.
        Requirement §2 Problem C: local `_keys_down` is updated ONLY on confirmed
        server acknowledgement (`DeliveryState.COMPLETED`).
        """
        if not key or not isinstance(key, str):
            return False

        is_down = bool(down)

        def _on_key_complete(cmd: CommandRecord) -> None:
            if cmd.state == DeliveryState.COMPLETED and not cmd.invalidated_by_pause:
                with self._lock_buttons:
                    if is_down and not self._paused:
                        self._keys_down.add(key)
                    else:
                        self._keys_down.discard(key)

        rec = self.send_command(
            "key.set",
            {
                "key": key,
                "down": is_down,
                "modifiers": list(modifiers) if modifiers else [],
            },
            critical=True,
            emergency_release=(not is_down),
            wait=wait,
            timeout=timeout,
            on_complete=_on_key_complete,
        )
        if not wait:
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )

        if rec.state == DeliveryState.COMPLETED:
            return True

        # If a key-release failed while the key was locally tracked as held,
        # fail closed so the key cannot remain stuck on the native backend.
        if not is_down and rec.state not in (DeliveryState.DELIVERY_UNKNOWN, DeliveryState.CANCELLED):
            with self._lock_buttons:
                was_held = key in self._keys_down
            if was_held:
                self._quarantine_and_recover_session(
                    f"Key release failed for held key '{key}' (status={rec.status_code})"
                )
        return False

    def release_all(self, *, wait: bool = True, timeout: Optional[float] = None) -> bool:
        """
        Release all held inputs. Critical emergency command — uses reserved queue capacity.
        Requirement §2 Problem C: clears local held tracking and reports True ONLY when
        confirmed by the server (when wait=True); fails closed on failure/uncertainty.
        """
        def _on_release_complete(cmd: CommandRecord) -> None:
            if cmd.state == DeliveryState.COMPLETED:
                with self._lock_buttons:
                    self._buttons_down.clear()
                    self._keys_down.clear()

        rec = self.send_command(
            "input.release_all",
            {},
            critical=True,
            emergency_release=True,
            wait=wait,
            timeout=timeout,
            on_complete=_on_release_complete,
        )
        if not wait:
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )

        if rec.state == DeliveryState.COMPLETED:
            return True

        if self.connected and rec.state != DeliveryState.DELIVERY_UNKNOWN:
            self._quarantine_and_recover_session(
                f"input.release_all failed or timed out (state={rec.state.value}, status={rec.status_code})"
            )
        return False

    def pause(self, *, wait: bool = True, timeout: Optional[float] = None) -> bool:
        """
        Ask the native engine to pause automated input and release held state.
        Requirement §2 Problem C: updates local held tracking and reports True ONLY
        when confirmed by the server; fails closed if pause cannot be confirmed.
        """
        def _on_pause_complete(cmd: CommandRecord) -> None:
            if cmd.state == DeliveryState.COMPLETED:
                with self._lock_buttons:
                    self._buttons_down.clear()
                    self._keys_down.clear()
                with self._lock:
                    self._paused = True
                    if self._session_state == "SESSION_ACTIVE":
                        self._session_state = "SESSION_READY_PAUSED"

        rec = self.send_command(
            "control.pause",
            {},
            critical=True,
            emergency_release=True,
            wait=wait,
            timeout=timeout,
            on_complete=_on_pause_complete,
        )
        if not wait:
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )

        if rec.state == DeliveryState.COMPLETED:
            return True

        if self.connected and rec.state != DeliveryState.DELIVERY_UNKNOWN:
            self._quarantine_and_recover_session(
                f"control.pause failed or timed out (state={rec.state.value}, status={rec.status_code})"
            )
        return False

    def resume(self, *, wait: bool = True, timeout: Optional[float] = None) -> bool:
        """Explicitly ask the native engine to activate input for the current session."""
        rec = self.send_command(
            "control.resume",
            {},
            critical=True,
            wait=wait,
            timeout=timeout,
        )
        if not wait:
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )
        return rec.state == DeliveryState.COMPLETED

    def query_displays(self, *, timeout: Optional[float] = None) -> List[DisplayGeometry]:
        """Request current display geometry list from the native engine."""
        rec = self.send_command("display.query", {}, critical=True, wait=True, timeout=timeout)
        if rec.state == DeliveryState.COMPLETED:
            return self.displays
        return []

    @property
    def last_cursor(self) -> Optional[CursorInfo]:
        with self._lock:
            return self._last_cursor

    def emergency_stop(
        self,
        reason: str = "Emergency stop triggered",
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> bool:
        """
        Trigger an immediate emergency stop on the native C++ engine (D4):
          1. Purges all queued automated input commands.
          2. Releases all held mouse buttons and keys.
          3. Transitions native SessionState to STOPPED and prevents further input.
        """
        def _on_estop_complete(cmd: CommandRecord) -> None:
            with self._lock_buttons:
                self._buttons_down.clear()
                self._keys_down.clear()
            with self._lock:
                self._paused = True
                self._session_state = "STOPPED"

        rec = self.send_command(
            "control.emergency_stop",
            {"reason": str(reason or "Emergency stop triggered")},
            critical=True,
            emergency_release=True,
            wait=wait,
            timeout=timeout,
            on_complete=_on_estop_complete,
        )
        if not wait:
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )
        return rec.state == DeliveryState.COMPLETED

    def query_cursor(
        self,
        *,
        max_age_s: float = 0.0,
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> Optional[CursorInfo]:
        """
        Query current OS cursor position via the native engine.
        If max_age_s > 0 and a cached sample is newer than max_age_s, returns cached sample.
        When wait=False (D6 non-blocking camera-thread mode), enqueues a coalesced
        background cursor.query refresh if stale and immediately returns the cached sample.
        """
        with self._lock:
            cached = self._last_cursor
            if (
                max_age_s > 0.0
                and cached is not None
                and cached.ok
                and (time.monotonic() - cached.received_monotonic) <= max_age_s
            ):
                return cached

        if not wait:
            self._enqueue_command(
                "cursor.query",
                {},
                critical=False,
                coalesce_key="cursor.query",
                enqueue_timeout=0.0,
            )
            return cached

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
        rec = self.send_command(
            "session.shutdown",
            {},
            critical=True,
            emergency_release=True,
            wait=True,
            timeout=timeout,
        )
        return rec.state == DeliveryState.COMPLETED

    @property
    def supervisor_lost(self) -> bool:
        with self._lock:
            return self._supervisor_lost

    @property
    def supervisor_loss_reason(self) -> str:
        with self._lock:
            return self._supervisor_loss_reason

    @property
    def normal_shutdown_requested(self) -> bool:
        with self._lock:
            return self._normal_shutdown_requested

    def mark_normal_shutdown(self) -> None:
        with self._lock:
            self._normal_shutdown_requested = True

    def trigger_supervisor_loss(self, reason: str = "Supervisor terminated unexpectedly") -> None:
        """
        Fail-closed handler on supervisor loss (D2):
          1. Latches `_supervisor_lost = True` so no thread can enqueue new input commands.
          2. Sends emergency `input.release_all` and `control.pause` if still connected.
          3. Tears down the IPC connection (`mark_stopped=True`) so the native C++ engine
             also executes `on_disconnect()` -> `release_all()` and invalidates the session.
        """
        with self._lock:
            if self._supervisor_lost or self._normal_shutdown_requested:
                return
            self._supervisor_lost = True
            self._supervisor_loss_reason = reason
            was_connected = self._connected

        log.error("Supervisor loss detected (%s); entering fail-closed state and releasing inputs", reason)
        if was_connected:
            try:
                self.send_command(
                    "input.release_all",
                    {},
                    critical=True,
                    emergency_release=True,
                    wait=True,
                    timeout=0.20,
                )
            except Exception:
                pass
            try:
                self.send_command(
                    "control.pause",
                    {},
                    critical=True,
                    emergency_release=True,
                    wait=True,
                    timeout=0.15,
                )
            except Exception:
                pass
        self._cleanup_connection(mark_stopped=True)

    # ── Internal Helpers ──────────────────────────────────────────────────────

    def _send_button(
        self,
        button_str: str,
        down: bool,
        *,
        wait: bool = True,
        timeout: Optional[float] = None,
        source: Optional[str] = None,
    ) -> bool:
        """
        Requirement §2 Problem C:
          - A successful button-down is tracked ONLY after confirmed completion.
          - A confirmed button-up removes the tracked button ONLY after confirmed completion.
          - A failed or uncertain operation enters fail-closed recovery if held state may diverge.
        """
        is_down = bool(down)

        def _on_btn_complete(cmd: CommandRecord) -> None:
            if cmd.state == DeliveryState.COMPLETED and not cmd.invalidated_by_pause:
                with self._lock_buttons:
                    if is_down and not self._paused:
                        self._buttons_down.add(button_str)
                    else:
                        self._buttons_down.discard(button_str)

        payload = {"button": button_str, "down": is_down}
        if source is not None:
            payload["source"] = source
        rec = self.send_command(
            "button.set",
            payload,
            critical=True,
            emergency_release=(not is_down),
            wait=wait,
            timeout=timeout,
            on_complete=_on_btn_complete,
        )
        if not wait:
            return rec.state in (
                DeliveryState.QUEUED,
                DeliveryState.TRANSMITTING,
                DeliveryState.SENT,
                DeliveryState.COMPLETED,
            )

        if rec.state == DeliveryState.COMPLETED:
            return True

        # If a button-up failed while the button was tracked as held, fail closed
        if not is_down and rec.state not in (DeliveryState.DELIVERY_UNKNOWN, DeliveryState.CANCELLED):
            with self._lock_buttons:
                was_held = button_str in self._buttons_down
            if was_held:
                self._quarantine_and_recover_session(
                    f"Button release failed for held button '{button_str}' (status={rec.status_code})"
                )
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Daemon-to-Worker Authenticated Control Bridge (Phase 2.2 §4)
# ─────────────────────────────────────────────────────────────────────────────

def execute_daemon_control_command(
    client: Optional[InputClient],
    request: dict,
    *,
    on_pause_state_changed: Optional[Callable[[bool], None]] = None,
    on_shutdown_requested: Optional[Callable[[], None]] = None,
) -> dict:
    """
    Execute a structured control command (`pause`, `resume`, `release_all`, `status`)
    originating from the Rust daemon on the worker's active InputClient session.
    """
    req_id = str(request.get("request_id", "")).strip() or str(uuid.uuid4())
    action = str(request.get("action", "")).strip().lower()
    timeout_s = float(request.get("timeout_s", 1.5))

    if client is None or not client.connected:
        return {
            "request_id": req_id,
            "action": action,
            "ok": False,
            "status": "DISCONNECTED",
            "session_state": client.session_state if client is not None else "DISCONNECTED",
            "paused": True,
            "session_id": client.session_id if client is not None else "",
            "error": "Python worker is not connected to the native C++ input engine",
        }

    if action == "pause":
        if on_pause_state_changed is not None:
            try:
                on_pause_state_changed(True)
            except Exception:
                pass
        rec = client.send_command(
            "control.pause",
            {},
            critical=True,
            emergency_release=True,
            wait=True,
            timeout=timeout_s,
        )
        ok = rec.state == DeliveryState.COMPLETED
        if ok:
            with client._lock_buttons:
                client._buttons_down.clear()
                client._keys_down.clear()
        elif client.connected and rec.state != DeliveryState.DELIVERY_UNKNOWN:
            # Keep the daemon bridge as safe as InputClient.pause(): a known
            # rejection/failure is also fail-closed because pause must release
            # all potentially held input before the orchestrator remains paused.
            client._quarantine_and_recover_session(
                f"daemon control.pause failed (state={rec.state.value}, status={rec.status_code})"
            )
        return {
            "request_id": req_id,
            "action": action,
            "ok": ok,
            "status": "SUCCESS" if ok else (rec.status_code or rec.state.value),
            "session_state": client.session_state,
            "paused": client.paused,
            "session_id": client.session_id,
            "error": "" if ok else (rec.error_message or f"control.pause failed ({rec.state.value})"),
        }

    if action == "resume":
        rec = client.send_command(
            "control.resume",
            {},
            critical=True,
            wait=True,
            timeout=timeout_s,
        )
        ok = rec.state == DeliveryState.COMPLETED
        if ok and on_pause_state_changed is not None:
            try:
                on_pause_state_changed(False)
            except Exception:
                pass
        return {
            "request_id": req_id,
            "action": action,
            "ok": ok,
            "status": "SUCCESS" if ok else (rec.status_code or rec.state.value),
            "session_state": client.session_state,
            "paused": client.paused,
            "session_id": client.session_id,
            "error": "" if ok else (rec.error_message or f"control.resume failed ({rec.state.value})"),
        }

    if action == "emergency_stop":
        reason = str(request.get("reason", "Daemon emergency_stop requested"))
        if on_pause_state_changed is not None:
            try:
                on_pause_state_changed(True)
            except Exception:
                pass
        ok = client.emergency_stop(reason=reason, wait=True, timeout=timeout_s)
        return {
            "request_id": req_id,
            "action": action,
            "ok": ok,
            "status": "SUCCESS" if ok else "BACKEND_FAILURE",
            "session_state": client.session_state,
            "paused": client.paused,
            "session_id": client.session_id,
            "error": "" if ok else "control.emergency_stop failed",
        }

    if action == "release_all":
        rec = client.send_command(
            "input.release_all",
            {},
            critical=True,
            emergency_release=True,
            wait=True,
            timeout=timeout_s,
        )
        ok = rec.state == DeliveryState.COMPLETED
        if ok:
            with client._lock_buttons:
                client._buttons_down.clear()
                client._keys_down.clear()
        elif client.connected and rec.state != DeliveryState.DELIVERY_UNKNOWN:
            # Match InputClient.release_all(): do not leave the session usable
            # after a known failed release; close it so native disconnect cleanup
            # gets another opportunity to release held OS state.
            client._quarantine_and_recover_session(
                f"daemon input.release_all failed (state={rec.state.value}, status={rec.status_code})"
            )
        return {
            "request_id": req_id,
            "action": action,
            "ok": ok,
            "status": "SUCCESS" if ok else (rec.status_code or rec.state.value),
            "session_state": client.session_state,
            "paused": client.paused,
            "session_id": client.session_id,
            "error": "" if ok else (rec.error_message or f"input.release_all failed ({rec.state.value})"),
        }

    if action in ("shutdown", "quit", "stop"):
        client.mark_normal_shutdown()
        if on_pause_state_changed is not None:
            try:
                on_pause_state_changed(True)
            except Exception:
                pass
        try:
            client.release_all(wait=True, timeout=min(0.3, timeout_s))
        except Exception:
            pass
        if on_shutdown_requested is not None:
            try:
                on_shutdown_requested()
            except Exception:
                pass
        return {
            "request_id": req_id,
            "action": action,
            "ok": True,
            "status": "SUCCESS",
            "session_state": "STOPPED",
            "paused": True,
            "session_id": client.session_id,
            "error": "",
        }

    if action == "status":
        return {
            "request_id": req_id,
            "action": action,
            "ok": True,
            "status": "SUCCESS",
            "session_state": client.session_state,
            "paused": client.paused,
            "session_id": client.session_id,
            "backend": client.backend_name,
            "backend_ready": client.backend_ready,
            "error": client.backend_error,
        }

    return {
        "request_id": req_id,
        "action": action,
        "ok": False,
        "status": "INVALID_REQUEST",
        "session_state": client.session_state,
        "paused": client.paused,
        "session_id": client.session_id,
        "error": f"Unsupported daemon control action: '{action}'",
    }


def handle_daemon_control_line(
    line: str,
    client: Optional[InputClient],
    *,
    on_pause_state_changed: Optional[Callable[[bool], None]] = None,
    on_shutdown_requested: Optional[Callable[[], None]] = None,
) -> Optional[str]:
    """
    Parse a single `GLIDE_CTRL_REQ {...}` line from the Rust supervisor, execute it
    against the worker's active `InputClient`, and return the formatted
    `GLIDE_CTRL_RESP {...}` line. Returns None if the line is not a control request.
    """
    stripped = line.strip()
    if not stripped.startswith(CONTROL_REQ_PREFIX):
        return None
    raw_json = stripped[len(CONTROL_REQ_PREFIX):].strip()
    try:
        req = json.loads(raw_json)
        if not isinstance(req, dict):
            raise ValueError("Control payload must be a JSON object")
    except Exception as exc:
        resp = {
            "request_id": "",
            "action": "",
            "ok": False,
            "status": "INVALID_REQUEST",
            "session_state": client.session_state if client is not None else "UNKNOWN",
            "paused": True,
            "session_id": client.session_id if client is not None else "",
            "error": f"Malformed GLIDE_CTRL_REQ JSON: {exc}",
        }
        return CONTROL_RESP_PREFIX + json.dumps(resp, separators=(",", ":"))

    resp = execute_daemon_control_command(
        client,
        req,
        on_pause_state_changed=on_pause_state_changed,
        on_shutdown_requested=on_shutdown_requested,
    )
    return CONTROL_RESP_PREFIX + json.dumps(resp, separators=(",", ":"))
