"""Browser requests travel only to the pinned relay launched by Edge or Chrome."""
import ctypes
import os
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
    "access": "Grant this HTTPS site in the extension options and reconnect GLIDE.",
    "ambiguous": "Several items match or a choice is missing. Specify a label or position.",
    "covered": "The target is covered. Check the page for an overlay.",
    "protected": "Protected page or control. Action blocked.",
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
        self.scope = uuid.uuid4().hex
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
        if len(data) > 8192:
            raise Refused("Browser request too large.")
        packet = struct.pack("<I", len(data)) + data
        if win32file.WriteFile(self.pipe, packet)[1] != len(packet):
            raise OSError()

    def request(self, ident, op, valid, **fields):
        import win32file
        import win32pipe
        if not valid():
            raise Refused("Cancelled.")
        budget = 3000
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
        try:
            self.send(dict(id=ident, op="cancel"))
        finally:
            self.reset()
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
                            progress=self.progress, log=self.log, scope=self.scope)
        except Refused:
            if not self.connected or not valid():
                self.reset()
            raise
        except Exception:
            self.reset()
            raise Refused(CONNECT) from None


def automate(step, valid, request, *, background=False, progress=None, log=None, scope=None):
    from agent_policy import SENSITIVE
    from agent_web import arguments, origin
    step.validate()
    if step.tool != "web":
        raise Refused(STALE)
    args = arguments(step)
    ident = uuid.uuid4().hex
    scope = scope or ident
    terms = [s.strip().casefold() for s in os.getenv("GLIDE_PRIVATE", "").split(";") if s.strip()]

    def ask(op, **fields):
        if not valid():
            raise Refused("Cancelled.")
        start = monotonic()
        result = request(ident, op, valid, scope=scope, terms=terms, **fields)
        if log:
            log.emit("browser_roundtrip", op=op, transport_ms=round((monotonic()-start)*1000))
        if not valid() or type(result) is not dict:
            raise Refused(STALE)
        if "error" in result:
            raise Refused(HINTS.get(result["error"], STALE))
        return result

    def poll(op, **fields):
        for _ in range(36):
            reply = ask(op, **fields)
            if reply.get("wait") is not True:
                return reply
            sleep(.2)
        return {}

    site = args.get("site", "")
    root = origin(site) if site else None
    if excluded(site, root or ""):
        raise Refused(HINTS["protected"])
    if progress:
        progress("Locating browser tab")
    reply = ask("begin", args=dict(action=step.target, **args), origin=root, background=background)
    if step.target != "tabs":
        if reply.get("started") is not True:
            raise Refused(STALE)
        if progress:
            progress("Checking page and target")
        reply = poll("prepare")
    if step.observation_only:
        rows = reply.get("rows")
        if type(rows) is not list or len(rows) > 32:
            raise Refused(STALE)
        labels = []
        for row in rows:
            if type(row) is not dict or any(type(row.get(k)) is not str or not row[k].isprintable()
                                            or len(row[k]) > 160 for k in ("role","label")):
                raise Refused(STALE)
            if not excluded(row["label"],row["role"]):
                labels.append(row["role"] + " · " + row["label"])
        if not labels:
            return Outcome("No public matches.", observation="" if rows else "empty")
        return Outcome("\n".join(labels)[:1800], True, observation="observed")
    if step.target in ("open", "switch") and reply.get("ok") is True:
        created = reply.get("opened") is True
        return Outcome("Opened a new tab." if created else "Using the existing tab.", True,
                       observation="tab_opened" if created else "tab_reused")
    if not reply:
        return Outcome("No stable target found. Check the tab and try a more specific name.")
    ticket = reply.get("ticket")
    fields = [reply.get(k) for k in ("target","host","destination")]
    if (type(ticket) is not str or not 1 <= len(ticket) <= 64 or not fields[0] or not fields[1]
            or any(type(v) is not str or len(v)>255 or not v.isprintable() for v in fields)):
        raise Refused(STALE)
    if excluded(*fields) or SENSITIVE.search(fields[0]):
        raise Refused(HINTS["protected"])
    if progress:
        progress("Applying browser action")
    reply = ask("apply", ticket=ticket)
    if reply.get("applied") is True:
        if progress:
            progress("Verifying page response")
        reply = poll("verify", ticket=ticket)
    if reply.get("ok") is not True:
        return Outcome("Browser action unverified. Stopped without repeating it.")
    return Outcome("Verified " + step.target + " on " + fields[1] + ".", True, observation="matched")
