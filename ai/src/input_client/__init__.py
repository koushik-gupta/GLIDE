"""
ai/src/input_client/__init__.py
Versioned native-engine IPC client (architecture §7, Phase 2).

This module is the sole OS-input boundary for the Python interaction layer.
It sends semantic input intents to the C++ native engine via:
  - Windows : named pipe (\\\\.\pipe\gestureflow-input-<username>)
  - macOS/Linux : Unix-domain socket (/tmp/gestureflow-input-<uid>.sock)

The protocol uses versioned newline-delimited JSON envelopes (protocol_version=1).
The client also supports the legacy TCP transport for backwards compatibility.

NO ctypes, SendInput, X11, or other OS-specific mouse/keyboard API
may be used anywhere in this module or any caller.
"""
from .client import InputClient, MouseButton

__all__ = ["InputClient", "MouseButton"]
