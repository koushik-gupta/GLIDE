"""Private inherited pipes only. One worker per subsystem, one outstanding request."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import json
import os
from pathlib import Path
import subprocess
from time import monotonic

from agent_policy import Refused
from agent_privacy import excluded

EXE = Path(__file__).resolve().parents[2] / "native/runtime/target/release/glide-native.exe"


def voice_installed(model):
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        return False
    filename = {"cohere": "cohere-transcribe-2.0-nano-Q4_K_M.gguf",
                "moonshine": "moonshine-streaming-medium-Q8_0.gguf"}[model]
    folder = Path(root) / "GLIDE" / "voice-0.6"
    if (folder / filename).is_file():
        return all((folder / f).is_file() for f in
                   ("transcribe.dll", "ggml.dll", "ggml-cpu-x64.dll"))
    return False


def spawn(*args):
    return subprocess.Popen([str(EXE), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={k: v for k, v in os.environ.items() if k.upper() in {
                "SYSTEMROOT", "WINDIR", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "PATH", "APPDATA"}})


class Worker:
    def __init__(self, *args):
        self.proc = spawn(*args)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GLIDE pipe")
        try:
            if self.call(None, timeout=45 if args[0] == "voice" else 4).get("ready") != 1:
                raise RuntimeError("Native startup failed")
        except Exception:
            self.close()
            raise

    def _exchange(self, header, payload):
        if header is not None:
            packet = json.dumps(header, allow_nan=False).encode()
            if len(packet) > 8191:
                raise ValueError("Message too long")
            self.proc.stdin.write(packet + b"\n" + payload)
            self.proc.stdin.flush()
        raw = self.proc.stdout.readline(65537)
        if not raw.endswith(b"\n") or len(raw) > 65536:
            raise RuntimeError("Native worker disconnected")
        reply = json.loads(raw)
        if not isinstance(reply, dict):
            raise ValueError("Malformed native reply")
        return reply

    def call(self, header, payload=b"", *, timeout=5, valid=lambda: True):
        if not valid():
            raise Refused("Cancelled.")
        job = self.pool.submit(self._exchange, header, payload)
        deadline = monotonic() + timeout
        try:
            while valid() and monotonic() < deadline:
                try:
                    result = job.result(timeout=.05)
                except TimeoutError:
                    continue
                if valid():
                    return result
                break
            raise Refused("Native request expired or cancelled. Check the window before retrying.")
        except Exception:
            self.close()
            raise

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=2)
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.proc.stdin.close()
        self.proc.stdout.close()


def foreground():
    try:
        import win32gui
        import win32process
    except ImportError:
        raise Refused("Windows UI Automation requires pywin32.") from None
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        raise Refused("No foreground window.")
    return hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]


PROCESSES = {"chrome": "chrome", "edge": "msedge", "firefox": "firefox",
             "notepad": "notepad", "explorer": "explorer", "code": "code",
             "calculator": "calculatorapp"}


class Desktop:
    def __init__(self):
        self.worker = None
        self.sampling = False

    def run(self, step, valid, binding, run_id, seq, epoch):
        from agent_windows import Outcome
        step.validate()
        if not valid() or not binding or (not step.automatic and not isinstance(binding, tuple)):
            raise Refused("Request cancelled or missing foreground binding.")
        if not self.worker:
            self.worker = Worker("desktop")
        try:
            window = self.worker.call({"op":"window"}, valid=valid).get("window")
            if not isinstance(window, list) or len(window) != 3 or not all(
                    isinstance(v, str) for v in window[1:]):
                raise Refused("No usable foreground window.")
            if excluded(*window[1:], step.query):
                if self.sampling:
                    return None
                raise Refused("Protected window or control.")
            observed = foreground()
            if (observed[0] != window[0] or (isinstance(binding, tuple) and binding != observed)
                    or (isinstance(binding, str) and window[1].casefold().removesuffix(".exe") != binding)):
                raise Refused("Foreground application changed. Repeat the request.")
            result = self.worker.call(dict(op=step.target, name=step.query, window=window,
                run=run_id, step=seq, epoch=epoch), valid=valid, timeout=7)
            if "authorize" in result:
                label = result.get("label", "")
                if (type(label) is not str or excluded(label) or
                        (step.target == "switch" and (not label.isprintable() or step.query.casefold() not in label.casefold()))):
                    raise Refused("Tab or control unavailable.")
                if (step.automatic or result.get("authorize") != run_id or result.get("step") != seq
                        or not valid() or foreground() != observed):
                    raise Refused("Window changed or authorization expired.")
                result = self.worker.call(dict(approved=run_id, step=seq, epoch=epoch),
                                          valid=valid, timeout=4)
        except Exception:
            self.close()
            raise
        if step.target == "guide":
            if result.get("guided") is True:
                return Outcome("Highlight requested for " + step.query, True)
            return Outcome("I couldn't find a single visible match. Try list controls.")
        if step.target in {"controls", "tabs", "find"}:
            labels = result.get("labels")
            if not isinstance(labels, list):
                raise Refused("No accessible controls or tabs in the active window.")
            safe = [v.strip() for v in labels if isinstance(v, str) and v.isprintable() and
                    0 < len(v) <= 120 and not excluded(v)]
            if step.target == "tabs" and step.query:
                safe = [v for v in safe if step.query.casefold() in v.casefold()]
            if step.target == "controls" and self.sampling:
                return observed, frozenset(safe), hash(window[2])
            return Outcome(" · ".join(dict.fromkeys(safe))[:900] or "No matching public labels.",
                           bool(safe), observation="observed" if safe else ("empty" if not labels else ""))
        if result.get("verified") is True:
            return Outcome("Verified " + step.label, True)
        return Outcome("Target unavailable, ambiguous or unverified. Check the foreground window.")

    def close(self):
        if self.worker:
            self.worker.close()
            self.worker = None


class ControlWatch:
    """Compare local UIA metadata only. Never expose the sampler to the action path."""
    def __init__(self):
        from agent_screen import WorkspaceWatch
        self.reader = Desktop()
        self.reader.sampling = True
        self.watch = WorkspaceWatch(self.sample, validate=lambda snapshot: snapshot)

    def configure(self, scope, active=False):
        self.watch.configure(scope, active)

    def sample(self):
        from agent_policy import Plan
        scope = self.watch.session
        valid = lambda: scope is not None and self.watch.session == scope and not self.watch.closed
        return self.reader.run(Plan("uia", "controls"), valid, foreground(), "read", 0, 0)

    def compare(self, session, binding, valid):
        from agent_windows import Outcome
        with self.watch.condition:
            before, after = self.watch.previous, self.watch.latest
            if (session != self.watch.session or not valid() or not before or not after
                    or before[0] != binding or after[0] != binding or foreground() != binding
                    or before[2] != after[2] or monotonic() - self.watch.sampled_at > 5):
                return Outcome("No comparable samples for this window yet.")
            import win32gui
            title = win32gui.GetWindowText(binding[0])
            if excluded(title) or hash(title) != after[2]:
                return Outcome("Window changed or protected.")
            changes = []
            for label, names in (("Appeared", after[1]-before[1]), ("Disappeared", before[1]-after[1])):
                public = [n for n in sorted(names) if not excluded(n)]
                if public:
                    changes.append(label + " · " + ", ".join(public[:6]))
            return Outcome("  ".join(changes)[:900] or "No public control changes.", True)

    def close(self):
        self.watch.close()
        # A worker may still be starting. Close it only after the sampler exits.
        if self.watch.worker.is_alive():
            from threading import Thread
            def clean():
                self.watch.worker.join()
                self.reader.close()
            Thread(target=clean, daemon=True).start()
        else:
            self.reader.close()
