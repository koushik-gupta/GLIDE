"""Bounded volatile microphone capture for V1-G1."""
from __future__ import annotations
import collections, logging, sys, threading, time
from dataclasses import dataclass
from typing import Deque, Optional
import numpy as np
from ..schemas import HardwareMuteStatus, now_monotonic_ms

log = logging.getLogger("glide.voice.capture")

@dataclass(frozen=True)
class AudioFrame:
    samples: np.ndarray
    sample_rate_hz: int
    captured_monotonic_ms: int
    frame_index: int
    @property
    def duration_ms(self) -> float:
        return (int(self.samples.size) * 1000.0) / max(1, self.sample_rate_hz)

@dataclass
class AudioCaptureConfig:
    sample_rate_hz: int = 16000
    block_size_samples: int = 512
    ring_buffer_seconds: float = 15.0
    callback_stall_ms: int = 500
    callback_startup_timeout_ms: int = 5000
    device: Optional[object] = None
    start_muted: bool = False
    prefer_native: bool = False

class AudioCapture:
    """PortAudio-backed capture; callback only copies into a bounded in-memory ring."""
    def __init__(self, config: Optional[AudioCaptureConfig] = None, *, start_stream: bool = True):
        self._cfg = config or AudioCaptureConfig()
        if self._cfg.sample_rate_hz != 16000:
            raise ValueError("V1-G1 capture requires 16 kHz audio")
        if self._cfg.block_size_samples <= 0 or self._cfg.ring_buffer_seconds <= 0:
            raise ValueError("block size and ring duration must be positive")
        if self._cfg.callback_stall_ms <= 0 or self._cfg.callback_startup_timeout_ms <= 0:
            raise ValueError("callback health timeouts must be positive")
        max_frames = max(1, int(self._cfg.ring_buffer_seconds * self._cfg.sample_rate_hz /
                                self._cfg.block_size_samples))
        self._ring: Deque[AudioFrame] = collections.deque(maxlen=max_frames)
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._software_muted = bool(self._cfg.start_muted)
        self._stream = None
        self._native = None
        self._stream_active = False
        self._device_name = ""
        self._frame_counter = 0
        self._last_frame_monotonic_ms = 0
        self._stream_started_monotonic_ms = 0
        self._last_error_code = ""
        self._last_error_message = ""
        self._stopped = False
        self._start_stream_enabled = bool(start_stream)
        if start_stream and not self._software_muted:
            self.start()

    @property
    def software_muted(self):
        with self._lock: return self._software_muted
    @property
    def stream_active(self):
        with self._lock: return self._stream_active
    @property
    def device_name(self):
        with self._lock: return self._device_name
    @property
    def last_error(self):
        with self._lock: return self._last_error_code, self._last_error_message

    def start(self) -> bool:
        with self._lock:
            if self._stopped or self._software_muted: return False
            if self._stream_active: return True
        try:
            import sounddevice as sd
            # Use PortAudio's shared defaults. WASAPI-only settings can
            # prevent opening the default Windows MME device.
            # Resolve the host API's default input to a concrete PortAudio index.
            # Some backends (notably WSLg/PulseAudio) report device=-1 for the
            # implicit default even though query_devices(kind="input") resolves it.
            device = self._cfg.device
            if device is None:
                default_input = sd.query_devices(kind="input")
                device = int(default_input["index"])
            # Query host API metadata before starting the real-time stream and
            # without holding the callback mutex. PortAudio queries can block.
            try:
                device_info = sd.query_devices(device, "input")
                device_name = str(device_info.get("name", "") or "")
            except Exception:
                device_info, device_name = {}, ""
            formats = []
            if self._cfg.prefer_native and self._cfg.block_size_samples == 512:
                rate = int(device_info.get("default_samplerate") or 0)
                if rate in (44100, 48000):
                    from .native import NativeMic
                    native = NativeMic(rate)
                    available = min(2, int(device_info.get("max_input_channels") or 1))
                    for channels in range(available, 0, -1):
                        formats.append((rate, native.packet, channels, native))
            formats.append((self._cfg.sample_rate_hz, self._cfg.block_size_samples, 1, None))
            for rate, size, channels, native in formats:
                stream = None
                try:
                    stream = sd.InputStream(samplerate=rate, blocksize=size, device=device,
                                            channels=channels, dtype="float32", callback=self._sounddevice_callback)
                    with self._lock:
                        cancelled = self._stopped or self._software_muted
                        if not cancelled:
                            self._native = native
                            self._ring.clear()
                            self._last_frame_monotonic_ms = 0
                            self._stream_started_monotonic_ms = now_monotonic_ms()
                    if cancelled:
                        stream.close()
                        return False
                    stream.start()
                except Exception:
                    if stream is not None:
                        stream.close()
                    if native is None:
                        raise
                    continue
                with self._lock:
                    if not self._stopped and not self._software_muted:
                        self._stream = stream
                        self._stream_active = True
                        self._device_name = (device_name or str(device))[:256]
                        return True
                # PortAudio may wait for a callback that needs our mutex.
                stream.stop()
                stream.close()
                return False
        except Exception as exc:
            self._set_error("AUDIO_DEVICE_OPEN_FAILED", exc)
            return False

    def _sounddevice_callback(self, indata, frames, time_info, status):
        if status: log.warning("Audio callback status: %s", status)
        self._on_audio_callback(indata, frames, time_info, status)

    def _on_audio_callback(self, indata, frames, time_info=None, status=None):
        with self._cond:
            if self._software_muted or self._stopped: return
            try:
                samples = np.asarray(indata, dtype=np.float32).copy()
                if self._native is None:
                    samples = samples.reshape(-1)
                if status and getattr(status, "input_overflow", False):
                    self._frame_counter += 1
                if samples.size == 0: return
                self._frame_counter += 1
                stamp = now_monotonic_ms()
                rate = self._native.rate if self._native else self._cfg.sample_rate_hz
                self._ring.append(AudioFrame(samples, rate,
                                             stamp, self._frame_counter))
                self._last_frame_monotonic_ms = stamp
                self._cond.notify()
            except Exception as exc:
                self._last_error_code = "AUDIO_CALLBACK_ERROR"
                self._last_error_message = str(exc)
                self._cond.notify_all()

    def _set_error(self, code, exc):
        with self._cond:
            self._last_error_code, self._last_error_message = code, str(exc)
            self._cond.notify_all()

    def pop_frame(self, timeout_s: float = 0.04):
        with self._cond:
            if not self._ring and not self._stopped and not self._software_muted:
                self._cond.wait(timeout=max(0.0, float(timeout_s)))
            if self._stopped or self._software_muted or not self._ring: return None
            frame, native = self._ring.popleft(), self._native
        return native.push(frame) if native else frame

    def set_software_mute(self, muted: bool) -> bool:
        target = bool(muted)
        stream = None
        with self._cond:
            if self._stopped: return False
            self._software_muted = target
            self._ring.clear()
            if target:
                self._native = None
                stream, self._stream = self._stream, None
                self._stream_active = False
                self._last_frame_monotonic_ms = 0
                self._stream_started_monotonic_ms = 0
            self._cond.notify_all()
        stop_error = None
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:
                stop_error = exc
            try:
                stream.close()
            except Exception as exc:
                stop_error = stop_error or exc
        if stop_error is not None:
            self._set_error("AUDIO_STREAM_STOP_FAILED", stop_error)
            # The software-muted flag and volatile-buffer purge have already
            # happened, so a failed device close must never resume capture.
            if target:
                return False
        if not target:
            return self.start() if self._start_stream_enabled else True
        return True

    def check_callback_health(self, now_ms=None):
        with self._lock:
            if self._software_muted or not self._stream_active: return True, ""
            last_frame = self._last_frame_monotonic_ms
            stream_started = self._stream_started_monotonic_ms
        cur = now_monotonic_ms() if now_ms is None else int(now_ms)
        if last_frame:
            age_ms = cur - last_frame
            if age_ms > self._cfg.callback_stall_ms:
                return False, f"Audio callback stalled for {age_ms} ms"
            return True, ""
        # Some host APIs (including WSLg/PulseAudio) need endpoint negotiation
        # before the first callback. Keep this bounded and fail closed.
        startup_age_ms = cur - stream_started if stream_started else 0
        if startup_age_ms > self._cfg.callback_startup_timeout_ms:
            return False, f"Audio callback did not start within {startup_age_ms} ms"
        return True, ""

    def close_stalled_stream(self):
        """Close a non-responsive PortAudio stream without changing user mute state."""
        with self._cond:
            stream, self._stream = self._stream, None
            self._stream_active = False
            self._last_frame_monotonic_ms = 0
            self._stream_started_monotonic_ms = 0
            self._ring.clear()
            self._cond.notify_all()
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception as exc:
                self._set_error("AUDIO_STREAM_STOP_FAILED", exc)

    def stop(self):
        with self._cond:
            self._stopped = True
            # Keep the user's last software-mute preference observable after
            # shutdown; _stopped independently prevents further capture.
            self._ring.clear()
            stream, self._stream = self._stream, None
            self._stream_active = False
            self._last_frame_monotonic_ms = 0
            self._stream_started_monotonic_ms = 0
            self._cond.notify_all()
        if stream is not None:
            try: stream.stop()
            except Exception: pass
            try: stream.close()
            except Exception: pass

def probe_hardware_mute() -> HardwareMuteStatus:
    """Only report a state when Windows Core Audio reliably exposes it."""
    if sys.platform != "win32": return HardwareMuteStatus.UNKNOWN
    com_initialized = False
    try:
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL, CoInitialize, CoUninitialize
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        # This probe runs on worker threads as well as the main runtime thread.
        # COM apartment initialization is per-thread and must be paired.
        CoInitialize()
        com_initialized = True
        device = AudioUtilities.GetMicrophone()
        if device is None: return HardwareMuteStatus.UNKNOWN
        interface = device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        endpoint = cast(interface, POINTER(IAudioEndpointVolume))
        return HardwareMuteStatus.MUTED if endpoint.GetMute() else HardwareMuteStatus.UNMUTED
    except Exception:
        return HardwareMuteStatus.UNKNOWN
    finally:
        if com_initialized:
            try:
                CoUninitialize()
            except Exception:
                pass
