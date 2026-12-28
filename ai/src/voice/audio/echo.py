"""Optional Windows output-reference echo reduction. No samples leave this process."""
from collections import deque
from dataclasses import replace
from threading import Lock
from time import monotonic

import numpy as np

from .capture import AudioFrame
from .native import NativeMic


def cancel_echo(samples, reference, path=None):
    """Fit a sparse, delayed room response to this frame. Leave weak matches alone."""
    n = len(samples)
    if len(reference) < n or not np.any(samples):
        return samples
    energy = np.cumsum(np.r_[0., reference.astype(np.float64)**2])
    energy = energy[n:] - energy[:-n]
    if energy.max() < 1e-7:
        return samples
    residual = samples.copy()
    taps = []
    input_power = float(samples @ samples)
    # Reuse the measured path during double talk. A louder near-end speaker
    # should not train the filter. Allow for a packet of loopback jitter.
    if path:
        best_power = input_power
        for shift in (0, n, -n):
            candidate = samples.copy()
            for delay, gain in path:
                start = len(reference)-n-delay+shift
                if start < 0 or start+n > len(reference):
                    break
                candidate -= gain * reference[start:start+n]
            else:
                power = float(candidate @ candidate)
                if power < best_power:
                    best_power, residual = power, candidate
        if best_power < input_power * .96:
            return residual
        residual = samples.copy()
    # Matching pursuit tracks changing output delay without assuming synchronized
    # microphone and WASAPI clocks. Restrict reflections to the direct path vicinity.
    for iteration in range(4):
        power = float(residual @ residual)
        if power < 1e-8:
            break
        dots = np.correlate(reference, residual, mode="valid")
        score = dots**2 / (np.maximum(energy, 1e-7) * power)
        if not iteration:
            direct = int(score.argmax())
        else:
            score[:max(0, direct-768)] = 0
            score[direct+128:] = 0
        peak = int(score.argmax())
        if score[peak] < (.16 if not iteration else .085):
            break
        gain = np.clip(dots[peak] / max(energy[peak], 1e-7), -8., 8.)
        residual -= gain * reference[peak:peak+n]
        taps.append((len(reference)-n-peak, float(gain)))
    if path is not None and taps and float(residual @ residual) < input_power * .002:
        path[:] = taps
    # A weak match after learning is often the near-end speaker. Do not
    # remove an unrelated syllable just because the voices sound similar.
    if path and float(residual @ residual) > input_power * .20:
        return samples
    return residual


class Loopback:
    """Keep less than half a second of the default output mix. Never transcribe it."""
    def __init__(self):
        self.path = []
        self.frames = deque(maxlen=14)
        self.lock = Lock()
        self.enabled = False
        self.index = 0
        self.last = 0
        self.stream = self.audio = None

    def __enter__(self):
        import pyaudiowpatch as pa
        self.audio = pa.PyAudio()
        try:
            device = self.audio.get_default_wasapi_loopback()
            rate = int(device["defaultSampleRate"])
            self.channels = int(device["maxInputChannels"])
            self.converter = NativeMic(rate)
            self.keep = (None, pa.paContinue)
            self.stream = self.audio.open(format=pa.paFloat32, channels=self.channels,
                rate=rate, input=True, input_device_index=device["index"],
                frames_per_buffer=self.converter.packet, stream_callback=self.receive)
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        self.enable(False)
        try:
            if self.stream:
                self.stream.close()
        finally:
            self.audio.terminate()

    def enable(self, active):
        with self.lock:
            if self.enabled != active:
                self.enabled = active
                self.frames.clear()
                self.path.clear()
                self.converter.reset()
                self.converter.last = None
                self.last = 0

    def receive(self, data, count, timing, status):
        with self.lock:
            if self.enabled:
                now = monotonic()
                if status or now-self.last > .2:
                    self.frames.clear()
                    self.converter.reset()
                self.last = now
                self.index += 1
                wave = np.frombuffer(data, np.float32).reshape(-1, self.channels)
                frame = self.converter.push(AudioFrame(wave, self.converter.rate, int(now*1000), self.index))
                if frame:
                    self.frames.append(frame.samples)
        return self.keep

    def clean(self, frame):
        with self.lock:
            if not self.frames or monotonic() - self.last > .20:
                return frame
            reference = np.concatenate(self.frames)
        return replace(frame, samples=cancel_echo(frame.samples, reference, self.path))
