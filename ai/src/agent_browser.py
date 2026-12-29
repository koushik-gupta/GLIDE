"""Browser requests travel only to the pinned relay launched by Edge or Chrome."""
import ctypes
import json
from pathlib import Path
import struct
from threading import Event, Thread, Lock
from time import monotonic, sleep, time
import uuid

from agent_privacy import excluded
from agent_mcp import unique
from agent_policy import Refused
from agent_windows import executable, Outcome

CONNECT = "Start with --browser and click the GLIDE extension in Edge or Chrome."
STALE = "Tab, document or target unavailable. Stopped without retrying the action."


HINTS = {
    "focus": "Bring the paired YouTube tab to the front and retry.",
    "protected": "Check for a dialog or a protected field on the page.",
    "missing": "No matching video yet. Check that YouTube has loaded enough regular videos.",
    "covered": "Scroll the requested video into view and close any overlay.",
    "page": "Open YouTube home or a search results page in the paired browser.",
    "unstable": "The result moved. Wait for YouTube to finish loading.",
}


class Browser:
    def __init__(self, folder):
        import win32pipe
        import winreg
        self.binary = (folder / "glide_browser.exe").resolve(strict=True)
        self.session = uuid.uuid4().hex
        self.pipe = win32pipe.CreateNamedPipe(
            r"\\.\pipe\glide-browser-" + self.session, 3 | 0x80000,
            1 | 8, 1, 16384, 16384, 0, None)  # NOWAIT, REJECT_REMOTE_CLIENTS
        self.background = True
        self.progress = None
        self.log = None
        self.connected = False
        self.data = bytearray()
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\GLIDE") as key:
            winreg.SetValueEx(key, "BrowserSession", 0, winreg.REG_SZ, self.session)

        self.stop = Event()
        self.guard = Lock()
        self.monitor = Thread(target=self.reap, name="GLIDE browser disconnect", daemon=True)
        self.monitor.start()

    def reap(self):
        # Release a disconnected relay even when GLIDE has no pending commands.
        import win32pipe
        while not self.stop.wait(.5):
            if self.guard.acquire(blocking=False):
                try:
                    if self.connected:
                        win32pipe.PeekNamedPipe(self.pipe, 0)
                    else:
                        # Detect a host that exited before the first request.
                        try:
                            self.connect()
                        except Refused:
                            pass
                except Exception:
                    self.reset()
                finally:
                    self.guard.release()

    def close(self):
        self.stop.set()
        self.monitor.join(timeout=1)
        import winreg
        self.pipe.Close()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\GLIDE", 0,
                                winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
                if winreg.QueryValueEx(key, "BrowserSession")[0] == self.session:
                    winreg.DeleteValue(key, "BrowserSession")
        except OSError:
            pass

    def reset(self):
        import win32pipe
        self.connected = False
        self.data.clear()
        try:
            win32pipe.DisconnectNamedPipe(self.pipe)
        except Exception:
            pass

    def connect(self):
        import psutil
        import pywintypes
        import win32pipe
        if self.connected:
            return
        try:
            win32pipe.ConnectNamedPipe(self.pipe, None)
        except pywintypes.error as exc:
            if exc.winerror == 232:
                self.reset()
            if exc.winerror != 535:  # already connected
                raise Refused(CONNECT) from None
        pid = ctypes.c_ulong()
        if not ctypes.windll.kernel32.GetNamedPipeClientProcessId(
                ctypes.c_void_p(int(self.pipe)), ctypes.byref(pid)):
            raise Refused(CONNECT)
        process = psutil.Process(pid.value)
        if Path(process.exe()) != self.binary:
            raise Refused(CONNECT)
        ancestor = process.parent()
        # Some Chromium versions launch the native host through the system command processor.
        import win32api
        if Path(ancestor.exe()) == Path(win32api.GetSystemDirectory()) / "cmd.exe":
            ancestor = ancestor.parent()
        parent = Path(ancestor.exe())
        for browser in ("chrome", "edge"):
            try:
                if parent == executable(browser):
                    self.browser_name = browser
                    self.connected = True
                    return
            except Refused:
                continue
        raise Refused(CONNECT)

    def send(self, request):
        import win32file
        data = json.dumps(request).encode()
        packet = struct.pack("<I", len(data)) + data
        if win32file.WriteFile(self.pipe, packet)[1] != len(packet):
            raise OSError()

    def request(self, ident, op, valid, **fields):
        import win32file
        import win32pipe
        if not valid():
            raise Refused("Cancelled.")
        budget = 3000 if op in ("candidate", "commit") else 1400
        self.send(dict(id=ident, op=op, until=int(time()*1000)+budget, **fields))
        end = monotonic() + budget/1000 + .2
        while monotonic() < end and valid():
            size = win32pipe.PeekNamedPipe(self.pipe, 0)[1]
            if size:
                self.data.extend(win32file.ReadFile(self.pipe, min(8192, size))[1])
            if len(self.data) >= 4:
                length = struct.unpack_from("<I", self.data)[0]
                if not 0 < length <= 8192:
                    raise ValueError()
                if len(self.data) >= 4+length:
                    reply = json.loads(self.data[4:4+length], object_pairs_hook=unique)
                    del self.data[:4+length]
                    if reply.get("id") != ident or reply.get("failed") or not valid():
                        raise Refused(STALE)
                    return reply
            sleep(.02)
        raise TimeoutError()

    def run(self, step, valid):
        with self.guard:
            return self.dispatch(step, valid)

    def dispatch(self, step, valid):
        try:
            self.connect()
            if excluded(self.browser_name, "Microsoft Edge" if self.browser_name == "edge" else "Google Chrome",
                        "msedge.exe" if self.browser_name == "edge" else "chrome.exe"):
                raise Refused("Browser access blocked by local privacy settings.")
            return automate(step, valid, self.request, background=self.background,
                            progress=self.progress, log=self.log)
        except Refused:
            if not self.connected or not valid():
                self.reset()
            raise
        except Exception:
            self.reset()
            raise Refused(CONNECT) from None


def automate(step, valid, request, *, background=False, progress=None, log=None):
    ident = uuid.uuid4().hex

    def ask(op, **args):
        if not valid():
            raise Refused("Cancelled.")
        started = monotonic()
        try:
            response = request(ident, op, valid, **args)
        except (Refused, TimeoutError) as exc:
            if log:
                log.emit("browser_failure", op=op, reason=type(exc).__name__)
            raise
        if log:
            reason = response.get("reason")
            log.emit("browser_roundtrip", op=op, transport_ms=round((monotonic()-started)*1000),
                     status=reason if isinstance(reason, str) and reason in HINTS else
                     "waiting" if response.get("wait") else "reply")
        if not valid():
            raise Refused("Cancelled.")
        return response

    if step.target in ("outline", "heading"):
        summary = ask("outline").get("summary")
        if type(summary) is not str or not summary.isprintable() or len(summary) > 900:
            raise Refused(STALE)
        if excluded(summary):
            raise Refused("Protected content hidden.")
        if step.target == "heading":
            hits = [h for h in summary.split(" · ")[1:] if step.query.casefold() in h.casefold()]
            return Outcome("Matching visible headings · " + " · ".join(hits) if hits
                           else "No match among the visible headings sampled.", bool(hits),
                           observation="matched" if hits else "empty")
        return Outcome("Page headings · " + summary, bool(summary.strip()),
                       observation="observed" if summary.strip() else "empty")
    if step.target == "highlight":
        reply = ask("highlight")
        if not reply.get("video"):
            raise Refused(HINTS.get(reply.get("reason"), STALE))
        return Outcome("Highlighted the first visible YouTube result.", True)
    if step.target == "select":
        step.validate()
        if ask("select", rank=int(step.query)).get("ok") is not True:
            return Outcome("Open the YouTube home or search results page in the paired window first.")
    else:
        if progress:
            progress("Searching YouTube in background" if background else "Searching YouTube")
        op = "background_search" if background else "search"
        fields = {"query": step.query}
        if step.new_tab:
            fields["newTab"] = True
        if step.tool == "search":
            if step.target != "youtube":
                raise Refused(STALE)
            reply = ask(op, **fields)
            if reply.get("ok") is not True:
                raise Refused(STALE)
            return Outcome("Searched in the existing YouTube tab." if reply.get("reused") else
                           "Opened YouTube search in a new tab.", True,
                           observation="tab_reused" if reply.get("reused") else "tab_opened")
        if step.target in ("youtube2", "youtube3"):
            fields["rank"] = int(step.target[-1])
        if step.target not in ("youtube", "youtube2", "youtube3") or ask(op, **fields).get("ok") is not True:
            raise Refused(STALE)
    if progress:
        progress("Checking the selected video")
    for _ in range(24):
        sleep(.24)
        candidate = ask("candidate")
        if candidate.get("ok") is True:
            break
    else:
        return Outcome(HINTS.get(candidate.get("reason"), "No stable YouTube result. Check the tab for a consent prompt."))
    if progress:
        progress("Rechecking video and opening it")
    if ask("commit").get("ok") is not True:
        raise Refused(STALE)
    if progress:
        progress("Verifying playback")
    for _ in range(18):
        sleep(.32)
        if ask("playing").get("playing") is True:
            return Outcome("Verified playback of the selected YouTube video.", True)
    return Outcome("Opened the video. Playback unverified. Check autoplay or ads.")
