"""Bounded voice event/control transport and parent supervisor watchdog."""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from typing import Callable, IO, Optional

from .schemas import (
    MAX_EVENT_BYTES, SchemaValidationError, VoiceControlEnvelope,
    VoiceEventEnvelope, decode_voice_control_line, decode_voice_event_line,
    encode_voice_control_line, encode_voice_event_line,
)

log = logging.getLogger("glide.voice.transport")


def read_bounded_line(stream: IO[str], max_bytes: int = MAX_EVENT_BYTES) -> tuple[str, bool, bool]:
    """Return (line, is_eof, is_oversized); drain oversized frames to newline."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    line = stream.readline(max_bytes + 1)
    if line == "":
        return "", True, False
    oversized = len(line.encode("utf-8", errors="replace")) > max_bytes
    if oversized or (len(line) > max_bytes and not line.endswith("\n")):
        while line and not line.endswith("\n"):
            chunk = stream.readline(4096)
            if not chunk:
                break
            line = chunk
        return "", False, True
    return line, False, False


class VoiceEventStreamWriter:
    """Thread-safe event writer assigning strictly increasing sequence numbers."""
    def __init__(self, out_stream: Optional[IO[str]] = None) -> None:
        self._stream = out_stream if out_stream is not None else sys.stdout
        self._lock = threading.Lock()
        self._sequence = 0
        self._closed = False

    def next_sequence(self) -> int:
        with self._lock:
            self._sequence += 1
            return self._sequence

    def emit(self, event: VoiceEventEnvelope) -> bool:
        with self._lock:
            if self._closed or self._stream is None:
                return False
            try:
                self._stream.write(encode_voice_event_line(event) + "\n")
                self._stream.flush()
                return True
            except (SchemaValidationError, OSError, ValueError) as exc:
                log.warning("Failed to emit voice event %s: %s", event.event_type, exc)
                return False

    def close(self) -> None:
        with self._lock:
            self._closed = True


class VoiceControlStreamWriter:
    """Thread-safe writer for validated coordinator-to-worker control frames."""
    def __init__(self, out_stream: Optional[IO[str]]) -> None:
        self._stream = out_stream
        self._lock = threading.Lock()
        self._closed = False

    def send(self, ctrl: VoiceControlEnvelope) -> bool:
        with self._lock:
            if self._closed or self._stream is None:
                return False
            try:
                self._stream.write(encode_voice_control_line(ctrl) + "\n")
                self._stream.flush()
                return True
            except (SchemaValidationError, OSError, ValueError) as exc:
                log.warning("Failed to send voice control %s: %s", ctrl.command_type, exc)
                return False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stream = None


def is_process_alive(pid: int) -> bool:
    """Cross-platform process liveness probe; permission denial means alive."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if sys.platform == "win32":
        synchronize = 0x00100000
        query_limited = 0x1000
        wait_object_0 = 0x00000000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(synchronize | query_limited, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) != wait_object_0
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


class ParentProcessWatchdog:
    """Stops the voice worker when its supervisor dies or its control pipe reaches EOF."""
    def __init__(
        self, supervisor_pid: Optional[int], on_supervisor_lost: Callable[[str], None],
        poll_interval_s: float = 0.10,
    ) -> None:
        if supervisor_pid is not None and (
            not isinstance(supervisor_pid, int) or isinstance(supervisor_pid, bool) or supervisor_pid <= 0
        ):
            raise ValueError("supervisor_pid must be a positive integer or None")
        self._supervisor_pid = supervisor_pid
        self._initial_ppid = os.getppid() if hasattr(os, "getppid") else None
        self._on_lost = on_supervisor_lost
        self._poll_interval_s = max(0.02, float(poll_interval_s))
        self._stop_event = threading.Event()
        self._triggered = False
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._supervisor_pid is None and self._initial_ppid is None:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="glide-voice-parent-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=0.5)

    def notify_eof(self, reason: str = "control_stdin_eof") -> None:
        self._fire(reason)

    def _fire(self, reason: str) -> None:
        with self._lock:
            if self._triggered or self._stop_event.is_set():
                return
            self._triggered = True
        try:
            self._on_lost(reason)
        except Exception:
            log.exception("ParentProcessWatchdog callback failed")

    def _loop(self) -> None:
        while not self._stop_event.wait(self._poll_interval_s):
            if self._supervisor_pid is not None:
                if not is_process_alive(self._supervisor_pid):
                    self._fire(f"supervisor_pid_dead:{self._supervisor_pid}")
                    return
            elif sys.platform != "win32" and self._initial_ppid is not None:
                current = os.getppid()
                if current != self._initial_ppid or current == 1:
                    self._fire(f"ppid_changed:{self._initial_ppid}->{current}")
                    return


__all__ = [
    "read_bounded_line", "VoiceEventStreamWriter", "VoiceControlStreamWriter",
    "is_process_alive", "ParentProcessWatchdog", "decode_voice_event_line",
    "decode_voice_control_line",
]
