"""Windows media sessions and local SAPI speech. Neither uses keyboard input."""
from queue import Queue, Empty
import asyncio
from concurrent.futures import ThreadPoolExecutor
import re
import os
import sys
import subprocess
from threading import Event
from time import monotonic


async def _playback(manager, command, valid):
    session = manager.get_current_session()
    if session is None:
        return "No media session. Start the video once."
    if not valid():
        return "Media command expired"
    if command == "pause video":
        ok = await session.try_pause_async()
    elif command == "play video":
        ok = await session.try_play_async()
    else:
        return "Unsupported media command"
    return (command + " requested") if ok else "Player declined " + command


def _request(command, valid):
    async def execute():
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
        manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
        return await _playback(manager, command, valid)

    try:
        from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
        init_apartment(ApartmentType.MULTI_THREADED)
        try:
            return asyncio.run(asyncio.wait_for(execute(), timeout=3))
        finally:
            uninit_apartment()
    except ImportError:
        return "Install ai/requirements-desktop-audio.txt"
    except Exception as exc:
        return f"Windows media unavailable ({type(exc).__name__})"


def media_enabled(control):
    return control.armed or getattr(control, "assistant_active", False) is True


class Media:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pending = None
        self.cancel = Event()

    def submit(self, command, control, start, now):
        if not media_enabled(control) or not control.armed_since <= start <= now or now-start > 5000:
            return "Arm GLIDE and repeat the media request"
        if self.pending:
            return "Media request in progress"
        epoch = control.epoch
        deadline = monotonic() + 1.5

        def valid():
            return (not self.cancel.is_set() and media_enabled(control) and control.epoch == epoch
                    and monotonic() < deadline)

        self.pending = self.pool.submit(_request, command, valid)
        return "Contacting Windows media"

    def poll(self):
        if self.pending and self.pending.done():
            result = self.pending.result()
            self.pending = None
            return result

    def close(self):
        self.cancel.set()
        self.pool.shutdown(wait=False, cancel_futures=True)


def _sapi():
    """Isolate COM. A stalled Dispatch, Speak or teardown cannot hold the mic."""
    import pythoncom
    from win32com.client import Dispatch
    text = sys.stdin.buffer.read().decode("utf-8")
    pythoncom.CoInitialize()
    try:
        voice = Dispatch("SAPI.SpVoice")
        language = "445" if re.search("[ঀ-৿]", text) else "439" if re.search("[ऀ-ॿ]", text) else ""
        if language:
            for token in voice.GetVoices():
                if language in [code.lower().lstrip("0") for code in token.GetAttribute("Language").split(";")]:
                    voice.Voice = token
                    break
        voice.Speak(text, 16)  # synchronous, plain text only
    finally:
        pythoncom.CoUninitialize()


def speak(text, cancel):
    text = re.sub(r"```.*?```", " Code shown on screen. ", text, flags=re.S)
    text = text.replace("**", "").replace("`", "").strip()
    if cancel.is_set() or not text:
        return "cancelled"
    if len(text) > 540:
        text = text[:500].rsplit(" ", 1)[0] + ". The rest is on screen."
    deadline = monotonic() + min(48, 5 + len(text) / 10)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-E", os.path.abspath(__file__), "--sapi"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if k.upper() != "GROQ_API_KEY"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            payload = text.encode("utf-8")
            while not cancel.is_set() and monotonic() < deadline:
                try:
                    proc.communicate(payload, timeout=.1)
                    return "done" if proc.returncode == 0 else "failed"
                except subprocess.TimeoutExpired:
                    payload = None
            return "cancelled" if cancel.is_set() else "timeout"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=1)
            proc.stdin.close()
    except (OSError, subprocess.SubprocessError):
        return "failed"


class Speaker:
    def __init__(self, log=None, *, feedback="conversation"):
        self.feedback = feedback
        self.log = log
        self.disabled = False
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.cancel = Event()
        self.busy = Event()
        self.quiet_until = 0
        self.sequence = 0
        self.spoken = ""
        self.parts = None
        self.completed = 0
        self.neural = self.neural_path = None
        self.failed_voices = set()

    def _synthesize(self, text):
        # Load only the selected local voice, on the speech worker. No TTS network service.
        lang = "BN" if re.search("[ঀ-৿]", text) else "HI" if re.search("[ऀ-ॿ]", text) else "EN"
        path = os.environ.get("GLIDE_PIPER_" + lang)
        if not path or path in self.failed_voices:
            return speak(text, self.cancel)
        started = False
        try:
            import sounddevice as sd
            from piper import PiperVoice
            if self.neural_path != path:
                self.neural = None
                self.neural_path = None
                self.neural = PiperVoice.load(path)
                self.neural_path = path
            plain = re.sub(r"```.*?```", " Code shown on screen. ", text, flags=re.S)
            for chunk in self.neural.synthesize(plain[:540].replace("**", "").replace("`", "")):
                if self.cancel.is_set():
                    return "cancelled"
                with sd.OutputStream(samplerate=chunk.sample_rate, channels=1, dtype="float32") as output:
                    block = chunk.sample_rate // 50
                    for index in range(0, len(chunk.audio_float_array), block):
                        if self.cancel.is_set():
                            output.abort()
                            return "cancelled"
                        output.write(chunk.audio_float_array[index:index+block])
                        started = True
            return "done" if started else speak(text, self.cancel)
        except Exception:
            self.failed_voices.add(path)
            print("GLIDE: Local neural voice unavailable. Using Windows speech.")
            return "done" if started else speak(text, self.cancel)

    def start_stream(self):
        if self.disabled or self.feedback == "silent" or self.busy.is_set():
            return False
        self.sequence += 1
        self.spoken = ""
        self.completed = 0
        self.cancel.clear()
        self.busy.set()
        self.parts = Queue()
        if self.log:
            self.log.emit("playback_start", streaming=True)
        self.pool.submit(self._read, None)
        return True

    def append_stream(self, text):
        if self.cancel.is_set() or not self.busy.is_set() or self.parts is None:
            return
        if self.feedback == "brief" and self.spoken:
            return
        for sentence in re.split(r"(?<=[.!?।])\s+|\n", text):
            if not sentence.strip() or len(self.spoken) >= 1600:
                continue
            if self.feedback == "brief":
                sentence = sentence[:110]
            self.spoken = (self.spoken + " " + sentence).strip()
            self.parts.put((sentence, len(self.spoken)))
            if self.feedback == "brief":
                return

    def end_stream(self):
        if self.parts is not None:
            self.parts.put(None)

    def _play_parts(self):
        while not self.cancel.is_set():
            try:
                part = self.parts.get(timeout=.1)
            except Empty:
                continue
            if part is None:
                return "done"
            result = self._synthesize(part[0])
            if result != "done":
                return result
            self.completed = part[1]
        return "cancelled"

    def say(self, text):
        if self.feedback == "silent":
            return
        if self.feedback == "brief":
            text = re.sub(r"```.*?```", " Code shown on screen. ", text, flags=re.S)
            text = re.split(r"(?<=[.!?])\s+|\n", text.strip(), maxsplit=1)[0]
            if len(text) > 110:
                text = text[:107].rsplit(" ", 1)[0] + "…"
        if not self.disabled and not self.busy.is_set():
            self.sequence += 1
            self.completed = 0
            self.parts = None
            self.spoken = text
            self.cancel.clear()
            self.busy.set()
            if self.log:
                self.log.emit("playback_start", characters=len(text), **({"text": text} if getattr(self.log, "full", False) is True else {}))
            self.pool.submit(self._read, text)

    def _read(self, text):
        started = monotonic()
        try:
            result = self._play_parts() if text is None else self._synthesize(text) or "done"
            if result in ("failed", "timeout"):
                self.disabled = True
                print("GLIDE: Speech unavailable. Continuing with text replies and voice input.")
            if self.log:
                self.log.emit("playback_end", result=result, elapsed_ms=round((monotonic()-started)*1000))
        finally:
            self.quiet_until = monotonic() + .26
            self.busy.clear()

    def muted(self, capture_ms=None):
        t = monotonic() if capture_ms is None else capture_ms / 1000
        return self.busy.is_set() or t < self.quiet_until

    def close(self):
        self.cancel.set()
        self.pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__" and sys.argv[1:] == ["--sapi"]:
    _sapi()
