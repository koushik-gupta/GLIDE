"""Feed GLIDE's bounded audio ring from GLIDE CPAL. Muting closes the device."""
from threading import Thread

import numpy as np

from glide_native import spawn
from .capture import AudioCapture, now_monotonic_ms


class Microphone:
    def __init__(self, callback):
        self.proc = spawn("microphone")
        self.thread = Thread(target=self.read, args=(callback,), name="GLIDE Rust mic", daemon=True)
        self.thread.start()

    def read(self, callback):
        while True:
            packet = self.proc.stdout.read(512 * 4)
            if len(packet) != 512 * 4:
                return
            samples = np.frombuffer(packet, dtype="<f4")
            if not np.isfinite(samples).all():
                return
            callback(samples, 512)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=2)
        self.thread.join(timeout=1)

    def close(self):
        self.proc.stdin.close()
        self.proc.stdout.close()


class RustCapture(AudioCapture):
    def start(self):
        with self._cond:
            if self._stopped or self._software_muted:
                return False
            if self._stream_active:
                return True
            self._ring.clear()
            self._last_frame_monotonic_ms = 0
            self._stream_started_monotonic_ms = now_monotonic_ms()
            self._stream = Microphone(self._on_audio_callback)
            self._stream_active = True
            self._device_name = "Windows default microphone (Rust CPAL)"
            return True

    def check_callback_health(self, now_ms=None):
        with self._lock:
            if self._stream_active and not self._stream.thread.is_alive():
                return False, "Rust microphone disconnected"
        return super().check_callback_health(now_ms)
