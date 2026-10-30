"""
IpcClient
=========
Sends GestureEvent JSON to the C++ engine over a TCP socket.
Handles reconnection on disconnect, buffering, and graceful shutdown.
"""

import socket
import json
import time
import logging
import threading
from typing import Optional
from classifier import GestureEvent

log = logging.getLogger("gestureflow.ipc")


class IpcClient:
    """
    Maintains a persistent TCP connection to the C++ engine.
    Sends GestureEvent objects serialized as newline-delimited JSON.
    """

    RECONNECT_DELAY = 2.0  # seconds between reconnection attempts

    def __init__(self, host: str = "127.0.0.1", port: int = 7878):
        self._host   = host
        self._port   = port
        self._sock: Optional[socket.socket] = None
        self._lock   = threading.Lock()
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def connect(self, timeout: float = 10.0) -> bool:
        """Connect to the C++ engine. Blocks until connected or timeout."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(2.0)
                sock.connect((self._host, self._port))
                sock.settimeout(None)  # Back to blocking for sends
                with self._lock:
                    self._sock      = sock
                    self._connected = True
                log.info(f"Connected to C++ engine at {self._host}:{self._port}")
                return True
            except (ConnectionRefusedError, OSError):
                log.debug(f"C++ engine not ready, retrying in {self.RECONNECT_DELAY}s...")
                time.sleep(self.RECONNECT_DELAY)

        log.error(f"Could not connect to C++ engine within {timeout}s.")
        return False

    def send_event(self, event: GestureEvent) -> bool:
        """Serialize and send a GestureEvent. Returns True on success."""
        if not self._connected:
            return False
        try:
            payload = (event.to_json() + "\n").encode("utf-8")
            with self._lock:
                if self._sock:
                    self._sock.sendall(payload)
            return True
        except (BrokenPipeError, OSError, AttributeError) as e:
            log.warning(f"Send failed: {e}. Will attempt reconnect.")
            self._connected = False
            threading.Thread(target=self._reconnect, daemon=True).start()
            return False

    def _reconnect(self):
        """Background thread to restore connection after a drop."""
        log.info("Attempting reconnect to C++ engine...")
        self.connect(timeout=60.0)

    def disconnect(self):
        """Close the connection gracefully."""
        with self._lock:
            if self._sock:
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None
        self._connected = False
        log.info("IPC connection closed.")
