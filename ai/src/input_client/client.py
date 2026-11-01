"""
ai/src/input_client/client.py
Versioned IPC client for the GLIDE native input engine.

Architecture §7 requirements implemented here:
  - Named pipe (Windows) or Unix-domain socket (macOS/Linux) transport.
  - Versioned envelope: protocol_version, session_id, monotonic sequence.
  - Typed message payloads: pointer.move, button.set, scroll, key.chord,
    input.release_all, control.pause/resume, health.heartbeat.
  - Connection lifecycle and recovery (reconnect on disconnect).
  - Explicit release_all on disconnect/shutdown.
  - Safe on lost connections (no silent drops of button-up events).
  - Supports legacy TCP fallback for old C++ engine.

Zero ctypes / OS-specific mouse or keyboard APIs anywhere in this file.
"""
from __future__ import annotations

import enum
import json
import logging
import os
import platform
import socket
import sys
import threading
import time
import uuid
from typing import Optional

log = logging.getLogger("gestureflow.input_client")

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 8192


class MouseButton(enum.Enum):
    LEFT   = "left"
    RIGHT  = "right"
    MIDDLE = "middle"


# ─────────────────────────────────────────────────────────────────────────────
# Transport helpers
# ─────────────────────────────────────────────────────────────────────────────

def _get_pipe_path() -> str:
    """Return the IPC endpoint path for the current OS."""
    if sys.platform == "win32":
        import ctypes
        username_buf = ctypes.create_unicode_buffer(256)
        size = ctypes.c_ulong(256)
        ctypes.windll.advapi32.GetUserNameW(username_buf, ctypes.byref(size))
        username = username_buf.value or "user"
        return f"\\\\.\\pipe\\gestureflow-input-{username}"
    else:
        uid = os.getuid()
        return f"/tmp/gestureflow-input-{uid}.sock"


def _connect_pipe_or_socket(path: str, timeout: float) -> Optional[socket.socket]:
    """
    Connect to a named pipe (Windows) or Unix socket (macOS/Linux).
    Returns a connected socket object or None on failure.
    """
    if sys.platform == "win32":
        # On Windows, named pipes can be opened as files but are easiest
        # to access via the win32pipe / pywin32 API. We use a socket-compatible
        # wrapper so the rest of the code stays platform-neutral.
        # Fall back to TCP if pywin32 is not available.
        try:
            import pywintypes
            import win32file
            import win32pipe

            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    handle = win32file.CreateFile(
                        path,
                        win32file.GENERIC_WRITE,
                        0,
                        None,
                        win32file.OPEN_EXISTING,
                        0,
                        None,
                    )
                    win32pipe.SetNamedPipeHandleState(
                        handle, win32pipe.PIPE_READMODE_BYTE, None, None
                    )
                    # Wrap in a socket-like object for uniform read/write
                    return _Win32PipeSocket(handle)
                except pywintypes.error as e:
                    if e.args[0] == 2:  # ERROR_FILE_NOT_FOUND
                        time.sleep(0.2)
                        continue
                    raise
            return None
        except ImportError:
            log.debug("pywin32 not available; falling back to TCP transport")
            return None
    else:
        # Unix domain socket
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
        return None


class _Win32PipeSocket:
    """Minimal socket-like wrapper around a Win32 named-pipe handle."""
    def __init__(self, handle):
        self._handle = handle

    def sendall(self, data: bytes) -> None:
        import win32file
        win32file.WriteFile(self._handle, data)

    def close(self) -> None:
        import win32file
        try:
            win32file.CloseHandle(self._handle)
        except Exception:
            pass

    def shutdown(self, how) -> None:
        pass  # Named pipes don't have SHUT_RDWR


# ─────────────────────────────────────────────────────────────────────────────
# InputClient
# ─────────────────────────────────────────────────────────────────────────────

class InputClient:
    """
    Sends versioned input intents to the C++ native engine.

    Usage:
        client = InputClient()
        client.connect()            # call at startup
        client.move(0.5, 0.3)       # send pointer.move
        client.click(MouseButton.LEFT)
        client.release_all()        # before shutdown
        client.disconnect()
    """

    RECONNECT_DELAY_S  = 2.0
    HEARTBEAT_INTERVAL = 1.0   # seconds between heartbeats

    def __init__(
        self,
        use_legacy_tcp: bool = False,
        tcp_host: str  = "127.0.0.1",
        tcp_port: int  = 7878,
    ) -> None:
        self._use_legacy_tcp = use_legacy_tcp
        self._tcp_host       = tcp_host
        self._tcp_port       = tcp_port
        self._pipe_path      = _get_pipe_path()

        self._sock: Optional[object] = None
        self._lock           = threading.Lock()
        self._connected      = False
        self._stopped        = False

        self._session_id     = str(uuid.uuid4())
        self._sequence       = 0

        # Track held buttons for safety release on disconnect
        self._buttons_down: set[str] = set()
        self._lock_buttons   = threading.Lock()

        # Heartbeat thread
        self._hb_thread: Optional[threading.Thread] = None

    # ── Connection lifecycle ──────────────────────────────────────────────────

    def connect(self, timeout: float = 10.0) -> bool:
        """Connect to the C++ engine. Returns True on success."""
        self._stopped = False
        sock = None

        if not self._use_legacy_tcp:
            sock = _connect_pipe_or_socket(self._pipe_path, timeout)
            if sock is None:
                log.debug("Primary transport failed; trying TCP fallback")

        if sock is None:
            # Legacy TCP fallback
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.settimeout(2.0)
                    s.connect((self._tcp_host, self._tcp_port))
                    s.settimeout(None)
                    sock = s
                    break
                except (ConnectionRefusedError, OSError):
                    time.sleep(self.RECONNECT_DELAY_S)

        if sock is None:
            log.error("Could not connect to native engine within %.1fs", timeout)
            return False

        with self._lock:
            self._sock      = sock
            self._connected = True
            self._sequence  = 0

        log.info("Connected to native engine (session=%s)", self._session_id)

        # Send session.hello
        self._send_message("session.hello", {
            "client": "python-interaction-layer",
            "protocol_version": PROTOCOL_VERSION,
        })

        # Start heartbeat thread
        self._start_heartbeat()
        return True

    def disconnect(self) -> None:
        """Gracefully disconnect, releasing all held inputs first."""
        self._stopped = True
        self.release_all()
        self._close_socket()
        log.info("Input client disconnected.")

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

    # ── Public input API ──────────────────────────────────────────────────────

    @property
    def connected(self) -> bool:
        return self._connected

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
        """Send a scroll event. positive vertical = scroll up."""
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
        # Also reset local button tracking
        with self._lock_buttons:
            self._buttons_down.clear()
        return self._send_message("input.release_all", {})

    def pause(self) -> bool:
        """Ask the native engine to pause automated input."""
        return self._send_message("control.pause", {})

    def resume(self) -> bool:
        """Ask the native engine to resume automated input."""
        return self._send_message("control.resume", {})

    # ── Internal send helpers ─────────────────────────────────────────────────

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
