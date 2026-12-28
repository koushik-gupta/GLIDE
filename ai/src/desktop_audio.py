"""Windows media sessions and local SAPI speech. Neither uses keyboard input."""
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
            self.spoken = text
            self.cancel.clear()
            self.busy.set()
            if self.log:
                self.log.emit("playback_start", characters=len(text))
            self.pool.submit(self._read, text)

    def _read(self, text):
        started = monotonic()
        try:
            result = speak(text, self.cancel) or "done"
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
