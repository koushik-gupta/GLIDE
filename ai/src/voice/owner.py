"""Local, opt-in voice matching. A similarity check is never authorization."""
import hashlib
import os
from pathlib import Path
from urllib.request import urlopen

import numpy as np

ROOT = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "GLIDE" / "Voice"
MODEL = ROOT / "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + MODEL.name
DIGEST = "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5"
PROFILE = ROOT / "owner.dpapi"


def unit(values):
    v = np.asarray(values, dtype=np.float32)
    length = np.linalg.norm(v)
    if v.ndim != 1 or not np.isfinite(length) or length < 1e-6:
        raise ValueError("Invalid voice sample")
    return v / length


class Owner:
    def __init__(self, enroll=False):
        import sherpa_onnx as sherpa
        if enroll and not MODEL.exists():
            ROOT.mkdir(parents=True, exist_ok=True)
            print("Downloading the local speaker model (30 MB)...")
            with urlopen(URL, timeout=45) as response:
                data = response.read(30000000)
            if hashlib.sha256(data).hexdigest() != DIGEST:
                raise ValueError("Unexpected model file")
            MODEL.write_bytes(data)
        if hashlib.sha256(MODEL.read_bytes()).hexdigest() != DIGEST:
            raise ValueError("Invalid speaker model")
        config = sherpa.SpeakerEmbeddingExtractorConfig(model=str(MODEL), num_threads=1)
        self.model = sherpa.SpeakerEmbeddingExtractor(config)
        if not enroll:
            import win32crypt
            _, raw = win32crypt.CryptUnprotectData(PROFILE.read_bytes(), None, None, None, 1)
            self.profile = unit(np.frombuffer(raw, np.float32))
            if len(self.profile) != self.model.dim:
                raise ValueError("Invalid speaker profile")

    def vector(self, audio):
        x = np.asarray(audio, np.float32).ravel()
        rms = np.sqrt(np.mean(x[:len(x)//320*320].reshape(-1, 320)**2, axis=1))
        voiced = np.flatnonzero(rms > max(.001, rms.max(initial=0)*.07))
        if len(voiced) < 22:
            raise ValueError("Too little clear speech")
        x = x[max(0, voiced[0]-3)*320:(voiced[-1]+4)*320]
        stream = self.model.create_stream()
        stream.accept_waveform(16000, x)
        stream.input_finished()
        if not self.model.is_ready(stream):
            raise ValueError("Please speak for longer")
        return unit(self.model.compute(stream))

    def matches(self, audio):
        try:
            return float(self.vector(audio) @ self.profile) >= .45
        except ValueError:
            return False

    def enroll(self, device):
        import win32crypt
        import sounddevice as sd
        samples = []
        rate = int(sd.query_devices(device, "input")["default_samplerate"])
        for text in ("Glide, please explain how a computer works.",
                     "Open the calculator and check the system status.",
                     "I would like another example in simple language."):
            input("Press Enter and say aloud within 5 seconds — " + text + " ")
            wave = sd.rec(rate*5, samplerate=rate, device=device, channels=1,
                          dtype="float32", blocking=True).ravel()
            if rate != 16000:
                import av
                frame = av.AudioFrame.from_ndarray(wave[None, :], format="flt", layout="mono")
                frame.sample_rate = rate
                converter = av.AudioResampler(format="flt", layout="mono", rate=16000)
                wave = np.concatenate([f.to_ndarray().ravel() for f in converter.resample(frame) + converter.resample(None)])
            vector = self.vector(wave)
            if any(float(vector @ previous) < .45 for previous in samples):
                raise ValueError("Inconsistent samples. Try enrollment again in a quiet room.")
            samples.append(vector)
        profile = unit(np.mean(samples, axis=0))
        data = win32crypt.CryptProtectData(profile.tobytes(), "GLIDE voice", None, None, None, 1)
        temp = PROFILE.with_suffix(".tmp")
        temp.write_bytes(data)
        temp.replace(PROFILE)
        print("Saved one encrypted speaker profile for this Windows user. Run with --owner-only.")
