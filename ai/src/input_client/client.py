"""
ai/src/input_client/client.py
Versioned IPC client for the GLIDE native input engine.

Architecture A-7 requirements implemented here:
  - Named pipe (Windows) or Unix-domain socket (macOS/Linux) transport.
  - Versioned envelope: protocol_version, session_id, monotonic sequence.
  - Typed message payloads: pointer.move, button.set, scroll, key.chord,
    input.release_all, control.pause/resume, health.heartbeat.
  - Session handshake: session.hello -> wait for session.ready (10 s timeout).
  - Connection lifecycle and recovery (reconnect on disconnect).
  - Explicit release_all on disconnect/shutdown.
  - Safe on lost connections (no silent drops of button-up events).

NO TCP fallback in the production path.
  pywin32 is REQUIRED on Windows. If unavailable the connection fails with
  a clear error rather than silently continuing via TCP.

Zero ctypes / OS-specific mouse or keyboard APIs anywhere in this file.
"""
from __future__ import annotations

import enum
import json
import logging
import os
import socket
import sys
import threading
import time
import uuid
from typing import Optional, Tuple

log = logging.getLogger("gestureflow.input_client")

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 8192


class MouseButton(enum.Enum):
    LEFT   = "left"
    RIGHT  = "right"
    MIDDLE = "middle"


# ---------------------------------------------------------------------------
# Transport helpers
# ---------------------------------------------------------------------------

def _get_pipe_path() -> str:
    """Return the IPC endpoint path for the current OS.

    Windows  : ``\\\\.\\pipe\\gestureflow-input-<username>``
    Linux    : ``$XDG_RUNTIME_DIR/gestureflow-input.sock``
              (fallback ``/tmp/gestureflow-input-<uid>.sock``)
    macOS    : ``/tmp/gestureflow-input-<uid>.sock``
    """
    if sys.platform == "win32":
        import ctypes
        username_buf = ctypes.create_unicode_buffer(256)
        size = ctypes.c_ulong(256)
        ctypes.windll.advapi32.GetUserNameW(username_buf, ctypes.byref(size))
        username = username_buf.value or "user"
        return f"\\\\.\\pipe\\gestureflow-input-{username}"
    elif sys.platform.startswith("linux"):
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "")
        if runtime_dir:
            return f"{runtime_dir}/gestureflow-input.sock"
        uid = os.getuid()
        return f"/tmp/gestureflow-input-{uid}.sock"
    else:
        # macOS and other POSIX
        uid = os.getuid()
        return f"/tmp/gestureflow-input-{uid}.sock"


def _connect_pipe_or_socket(path: str, timeout: float) -> Optional[object]:
    """
    Connect to a named pipe (Windows) or Unix socket (macOS/Linux).
    Returns a connected socket-like object or None on failure.

    On Windows, pywin32 is REQUIRED. If not installed, returns None immediately
    with a logged error — no TCP fallback.
    """
    if sys.platform == "win32":
        try:
            import pywintypes  # noqa: F401 (import-error check)
            import win32file
            import win32pipe

            deadline = time.time() + timeout
            while time.time() < deadline:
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
                except pywintypes.error as e:
                    if e.args[0] == 2:  # ERROR_FILE_NOT_FOUND — engine not yet ready
                        time.sleep(0.2)
                        continue
                    if e.args[0] == 231:  # ERROR_PIPE_BUSY — all instances in use
                        time.sleep(0.1)
                        continue
                    log.error(
                        "Named pipe open failed (Win32 error %d): %s",
                        e.args[0], e.args[2],
                    )
                    return None
            log.error(
                "Timed out waiting for named pipe '%s' after %.1f s. "
                "Is the C++ engine running?",
                path, timeout,
            )
            return None
        except ImportError:
            log.error(
                "pywin32 is not installed. pywin32 is required for the GLIDE "
                "native input engine on Windows. Install it with: "
                "pip install pywin32. There is no TCP fallback in production."
            )
            return None
    else:
        # Unix domain socket (Linux / macOS)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(2.0)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                sock.connect(path)
                sock.settimeout(None)
                return sock
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.2)
            except OSError as e:
                log.debug("Unix socket connect error: %s", e)
                time.sleep(0.2)
        sock.close()
        log.error(
            "Timed out waiting for Unix socket '%s' after %.1f s. "
            "Is the C++ engine running?",
            path, timeout,
        )
        return None


class _Win32PipeSocket:
    """Minimal socket-like wrapper around a Win32 named-pipe handle (duplex)."""

    def __init__(self, handle) -> None:
        self._handle = handle

    def sendall(self, data: bytes) -> None:
        import win32file
        win32file.WriteFile(self._handle, data)

    def recv(self, size: int) -> bytes:
        """Read up to *size* bytes from the pipe."""
        import win32file
        try:
            _, data = win32file.ReadFile(self._handle, size)
            return bytes(data)
        except Exception:
            return b""

    def close(self) -> None:
        import win32file
        try:
            win32file.CloseHandle(self._handle)
        except Exception:
            pass

    def shutdown(self, how) -> None:
        pass  # Named pipes don't support SHUT_RDWR


# ---------------------------------------------------------------------------
# InputClient
# ---------------------------------------------------------------------------

class InputClient:
    """
    Sends versioned input intents to the C++ native engine.

    Usage::

        client = InputClient()
        if not client.connect():                 # call at startup, blocks up to 10 s
            raise RuntimeError("Engine not ready")
        client.move(0.5, 0.3)                    # pointer.move
        client.click(MouseButton.LEFT)
        client.release_all()                     # before shutdown
        client.disconnect()

    Display geometry
    ----------------
    After a successful handshake, the server sends a ``display.info`` message.
    Call :meth:`display_size` to retrieve it (width, height in pixels).
    """

    RECONNECT_DELAY_S  = 2.0
    HEARTBEAT_INTERVAL = 1.0   # seconds between heartbeats
    SESSION_READY_TIMEOUT = 10.0  # seconds to wait for session.ready

    def __init__(self) -> None:
        self._pipe_path      = _get_pipe_path()

        self._sock: Optional[object] = None
        self._lock           = threading.Lock()
        self._connected      = False
        self._stopped        = False

        self._session_id     = str(uuid.uuid4())
        self._sequence       = 0

        # Cached display geometry received from the server
        self._display_w: int = 1920
        self._display_h: int = 1080
        self._display_ready  = False

        # Track held buttons for safety release on disconnect
        self._buttons_down: set[str] = set()
        self._lock_buttons   = threading.Lock()

        # Heartbeat thread
        self._hb_thread: Optional[threading.Thread] = None

        # Read buffer for incoming server messages
        self._read_buf = b""

    # -----------------------------------------------------------------------
    # Connection lifecycle
    # -----------------------------------------------------------------------

    def connect(self, timeout: float = 10.0) -> bool:
        """Connect to the C++ engine and complete the session handshake.

        Returns True only after the server sends ``session.ready``.
        Returns False (with a logged error) if the transport is unavailable or
        the handshake times out.

        This method MUST be called before any input methods.
        """
        self._stopped = False
        sock = _connect_pipe_or_socket(self._pipe_path, timeout)

        if sock is None:
            log.error(
                "Native input engine is unavailable at '%s'. "
                "Start the C++ engine before the Python worker.",
                self._pipe_path,
            )
            return False

        with self._lock:
            self._sock      = sock
            self._connected = True
            self._sequence  = 0
            self._read_buf  = b""

        log.info("Transport connected to native engine (session=%s)", self._session_id)

        # Send session.hello
        ok = self._send_message("session.hello", {
            "client": "python-interaction-layer",
            "protocol_version": PROTOCOL_VERSION,
        })
        if not ok:
            log.error("Failed to send session.hello.")
            self._close_socket()
            return False

        # Wait for session.ready (or session.reject)
        if not self._wait_for_session_ready(timeout=self.SESSION_READY_TIMEOUT):
            log.error(
                "session.ready not received within %.1f s. "
                "Check that the C++ engine is running and accepting connections.",
                self.SESSION_READY_TIMEOUT,
            )
            self._close_socket()
            return False

        log.info("Session handshake complete — engine is ready.")
        self._start_heartbeat()
        return True

    def disconnect(self) -> None:
        """Gracefully disconnect, releasing all held inputs first."""
        self._stopped = True
        self.release_all()
        # Give the OS a moment to flush the release_all message through the
        # transport before we close the socket.
        time.sleep(0.05)
        self._close_socket()
        log.info("Input client disconnected.")

    @property
    def connected(self) -> bool:
        return self._connected

    def display_size(self) -> Tuple[int, int]:
        """Return (width, height) in pixels from the last display.info message.

        Defaults to 1920×1080 until the server sends display geometry.
        """
        return (self._display_w, self._display_h)

    # -----------------------------------------------------------------------
    # Internal: session handshake
    # -----------------------------------------------------------------------

    def _recv_line(self, timeout: float) -> Optional[str]:
        """Read one newline-delimited JSON line from the server.

        Returns None on timeout or error.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if b"\n" in self._read_buf:
                idx = self._read_buf.index(b"\n")
                line = self._read_buf[:idx]
                self._read_buf = self._read_buf[idx + 1:]
                try:
                    return line.decode("utf-8")
                except UnicodeDecodeError:
                    log.debug("Non-UTF-8 data from server; skipping line.")
                    continue

            # Read more data
            try:
                with self._lock:
                    sock = self._sock
                if sock is None:
                    return None

                if hasattr(sock, "recv"):
                    chunk = sock.recv(4096)
                else:
                    return None  # socket not readable

                if not chunk:
                    return None  # connection closed
                self._read_buf += chunk
            except (OSError, AttributeError) as e:
                log.debug("recv error: %s", e)
                return None

        return None  # timeout

    def _wait_for_session_ready(self, timeout: float) -> bool:
        """Block until ``session.ready`` or ``session.reject`` received."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            remaining = deadline - time.time()
            line = self._recv_line(timeout=min(1.0, remaining))
            if line is None:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                log.debug("Ignoring non-JSON server message: %r", line[:80])
                continue

            msg_type = msg.get("type", "")
            if msg_type == "session.ready":
                log.info("session.ready received from engine.")
                return True
            elif msg_type == "session.reject":
                reason = msg.get("payload", {}).get("reason", "unknown")
                log.error("session.reject from engine: %s", reason)
                return False
            elif msg_type == "display.info":
                self._handle_display_info(msg)
            else:
                log.debug("Ignoring server message during handshake: %s", msg_type)

        return False

    def _handle_display_info(self, msg: dict) -> None:
        """Update cached display geometry from a display.info server message."""
        try:
            displays = msg.get("payload", {}).get("displays") or msg.get("displays", [])
            if displays:
                primary = displays[0]
                self._display_w = int(primary.get("width", self._display_w))
                self._display_h = int(primary.get("height", self._display_h))
                self._display_ready = True
                log.info(
                    "Display geometry from engine: %dx%d",
                    self._display_w, self._display_h,
                )
        except (TypeError, ValueError, KeyError) as e:
            log.debug("Failed to parse display.info: %s", e)

    # -----------------------------------------------------------------------
    # Connection internals
    # -----------------------------------------------------------------------

    def _close_socket(self) -> None:
        with self._lock:
            sock = self._sock
            self._sock      = None
            self._connected = False
        if sock is not None:
            try:
                if hasattr(sock, "shutdown"):
                    sock.shutdown(socket.SHUT_RDWR)
                sock.close()
            except OSError:
                pass

    def _reconnect(self) -> None:
        """Background reconnect — called when a send fails."""
        log.info("Attempting reconnect to native engine...")
        if self.connect(timeout=60.0):
            # Re-send button states if any were held
            with self._lock_buttons:
                for btn in list(self._buttons_down):
                    self._send_button(btn, True, _skip_track=True)
        else:
            log.error("Reconnect failed. Held inputs may not be released by the engine.")

    def _start_heartbeat(self) -> None:
        if self._hb_thread and self._hb_thread.is_alive():
            return
        self._hb_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._hb_thread.start()

    def _heartbeat_loop(self) -> None:
        while not self._stopped and self._connected:
            time.sleep(self.HEARTBEAT_INTERVAL)
            if self._connected:
                self._send_message("health.heartbeat", {})

    # -----------------------------------------------------------------------
    # Public input API
    # -----------------------------------------------------------------------

    def move(self, nx: float, ny: float, display_id: str = "primary",
             source: str = "hand") -> bool:
        """
        Send a pointer.move intent. nx, ny are normalized [0.0, 1.0].
        Returns True if sent successfully.
        """
        if not (0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
            log.debug("move: coordinates out of range (%.4f, %.4f)", nx, ny)
            return False
        return self._send_message("pointer.move", {
            "display_id": display_id,
            "x": float(nx),
            "y": float(ny),
            "source": source,
        })

    def set_button(self, button: MouseButton, down: bool) -> bool:
        """Press or release a mouse button."""
        return self._send_button(button.value, down)

    def click(self, button: MouseButton = MouseButton.LEFT) -> bool:
        """Atomic click: press then release."""
        ok = self.set_button(button, True)
        ok = self.set_button(button, False) and ok
        return ok

    def scroll(self, horizontal: float = 0.0, vertical: float = 0.0) -> bool:
        """Send a scroll event. Positive vertical = scroll up."""
        h = max(-10.0, min(10.0, float(horizontal)))
        v = max(-10.0, min(10.0, float(vertical)))
        return self._send_message("scroll", {"horizontal": h, "vertical": v})

    def key_chord(self, key: str, modifiers: list[str] | None = None) -> bool:
        """Send a semantic key action (allow-listed keys only)."""
        return self._send_message("key.chord", {
            "key": key,
            "modifiers": modifiers or [],
        })

    def release_all(self) -> bool:
        """Release all held inputs. Call before disconnect or on any error path."""
        with self._lock_buttons:
            self._buttons_down.clear()
        return self._send_message("input.release_all", {})

    def pause(self) -> bool:
        """Ask the native engine to pause automated input."""
        return self._send_message("control.pause", {})

    def resume(self) -> bool:
        """Ask the native engine to resume automated input."""
        return self._send_message("control.resume", {})

    # -----------------------------------------------------------------------
    # Internal send helpers
    # -----------------------------------------------------------------------

    def _send_button(self, button_str: str, down: bool, _skip_track: bool = False) -> bool:
        if not _skip_track:
            with self._lock_buttons:
                if down:
                    self._buttons_down.add(button_str)
                else:
                    self._buttons_down.discard(button_str)
        return self._send_message("button.set", {"button": button_str, "down": down})

    def _send_message(self, msg_type: str, payload: dict) -> bool:
        if not self._connected:
            return False

        with self._lock:
            self._sequence += 1
            seq = self._sequence

        envelope = {
            "protocol_version": PROTOCOL_VERSION,
            "session_id":       self._session_id,
            "sequence":         seq,
            "type":             msg_type,
            "payload":          payload,
        }

        try:
            data = (json.dumps(envelope) + "\n").encode("utf-8")
        except (TypeError, ValueError) as e:
            log.error("Failed to serialize message: %s", e)
            return False

        if len(data) > MAX_MESSAGE_BYTES:
            log.error("Message too large (%d bytes): %s", len(data), msg_type)
            return False

        try:
            with self._lock:
                sock = self._sock
            if sock is None:
                return False
            sock.sendall(data)
            return True
        except (BrokenPipeError, OSError, AttributeError) as e:
            log.warning("Send failed: %s. Scheduling reconnect.", e)
            self._connected = False
            # Do not drop button-up events silently — the reconnect will
            # re-send held button states and the engine will release on disconnect.
            if not self._stopped:
                threading.Thread(target=self._reconnect, daemon=True).start()
            return False
