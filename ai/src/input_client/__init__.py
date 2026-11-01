"""
ai/src/input_client/__init__.py
Versioned native-engine bidirectional IPC client (architecture §7, Phase 2.1 & 2.2).

This module is the sole OS-input boundary for the Python interaction layer.
It sends semantic input intents to the C++ native engine and consumes correlated
acknowledgements, errors, display geometry, and cursor telemetry over:
  - Windows     : synchronous duplex named pipe (\\\\.\\pipe\\gestureflow-input-<username>)
  - macOS/Linux : private Unix-domain socket ($XDG_RUNTIME_DIR/glide/gestureflow-input.sock
                  or /tmp/glide-runtime-<uid>/gestureflow-input.sock)

No silent TCP fallback is permitted in production.
NO ctypes SendInput/mouse_event, X11, or Quartz mouse/keyboard injection APIs
may be used anywhere in this module or any caller.
"""
from .client import (
    CONTROL_REQ_PREFIX,
    CONTROL_RESP_PREFIX,
    CommandRecord,
    CursorInfo,
    DeliveryState,
    DisplayGeometry,
    InputClient,
    MouseButton,
    execute_daemon_control_command,
    handle_daemon_control_line,
)

__all__ = [
    "CONTROL_REQ_PREFIX",
    "CONTROL_RESP_PREFIX",
    "CommandRecord",
    "CursorInfo",
    "DeliveryState",
    "DisplayGeometry",
    "InputClient",
    "MouseButton",
    "execute_daemon_control_command",
    "handle_daemon_control_line",
]
