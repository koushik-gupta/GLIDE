"""Windows media sessions and local SAPI speech. Neither uses keyboard input."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import re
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


def speak(text, cancel):
    """Run on a worker. Force plain text so SAPI never interprets response markup."""
    try:
        import pythoncom
        from win32com.client import Dispatch
        pythoncom.CoInitialize()
        try:
            voice = Dispatch("SAPI.SpVoice")
            text = re.sub(r"```.*?```", " Code shown on screen. ", text, flags=re.S)
            voice.Speak(text.replace("**", "").replace("`", ""), 1 | 16)
            # Never leave the microphone muted indefinitely on a stalled SAPI voice.
            deadline = monotonic() + min(90, 8 + len(text) / 8)
            while not voice.WaitUntilDone(60):
                if cancel.is_set() or monotonic() >= deadline:
                    voice.Speak("", 2 | 16)
                    break
        finally:
            pythoncom.CoUninitialize()
    except Exception as exc:
        print(f"Spoken reply unavailable ({type(exc).__name__}). Check pywin32 and Windows voices.")


class Speaker:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.cancel = Event()
        self.busy = Event()
        self.quiet_until = 0

    def say(self, text):
        if not self.busy.is_set():
            self.cancel.clear()
            self.busy.set()
            self.pool.submit(self._read, text)

    def _read(self, text):
        try:
            speak(text, self.cancel)
        finally:
            self.quiet_until = monotonic() + .16
            self.busy.clear()

    def muted(self, capture_ms=None):
        t = monotonic() if capture_ms is None else capture_ms / 1000
        return self.busy.is_set() or t < self.quiet_until

    def close(self):
        self.cancel.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
