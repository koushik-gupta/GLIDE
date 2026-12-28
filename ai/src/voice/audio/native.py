"""Convert native 30 ms microphone packets into continuous 512-sample Silero frames."""
import numpy as np

from .capture import AudioFrame


class NativeMic:
    def __init__(self, rate, size=512):
        if rate not in (44100, 48000):
            raise ValueError("Expected a 44.1 or 48 kHz device")
        self.rate, self.size = rate, size
        self.packet = rate * 3 // 100
        # A 30 ms packet produces exactly 480 samples at both rates. Precompute
        # the fractional-delay low-pass filters once. Never filter on PortAudio.
        position = np.arange(480) * rate / 16000
        self.index = np.floor(position).astype(int)
        taps = np.arange(-48, 49)
        cutoff = 14400 / rate
        kernel = cutoff * np.sinc(cutoff * (taps - (position % 1)[:, None])) * np.hanning(len(taps))
        self.filters = (kernel / kernel.sum(axis=1, keepdims=True)).astype(np.float32)
        self.index_out = 0
        self.last = None
        self.reset()

    def reset(self):
        self.tail = np.zeros(96, np.float32)
        self.buffer = np.empty(0, np.float32)

    def push(self, frame):
        if self.last and (frame.frame_index != self.last.frame_index + 1 or
                          frame.captured_monotonic_ms - self.last.captured_monotonic_ms > 200):
            self.reset()
            self.index_out += 1  # Propagate the gap to the VAD and decoder.
        self.last = frame
        samples = frame.samples
        if samples.ndim == 2:
            samples = samples.mean(axis=1)
        if samples.size != self.packet:
            self.reset()
            self.index_out += 1
            return None
        wave = np.concatenate((self.tail, samples))
        self.tail = wave[-96:].copy()
        windows = np.lib.stride_tricks.sliding_window_view(wave, 97)[self.index]
        output = np.einsum("ij,ij->i", windows, self.filters)
        self.buffer = np.concatenate((self.buffer, output))
        if len(self.buffer) < self.size:
            return None
        data, self.buffer = self.buffer[:self.size], self.buffer[self.size:]
        self.index_out += 1
        stamp = frame.captured_monotonic_ms - round(len(self.buffer)/16)
        return AudioFrame(data, 16000, stamp, self.index_out)
