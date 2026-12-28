"""Private inherited pipes only. One worker per subsystem, one outstanding request."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import json
import os
from pathlib import Path
import subprocess
from time import monotonic

from agent_policy import Refused
from agent_privacy import excluded

EXE = Path(__file__).resolve().parents[2] / "native/buadive/target/release/glide-buadive.exe"


def voice_installed(model):
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        return False
    filename = {"cohere": "cohere-transcribe-2.0-nano-Q4_K_M.gguf",
                "moonshine": "moonshine-streaming-medium-Q8_0.gguf"}[model]
    for app in ("GLIDE", "BUADive-Computer"):
        folder = Path(root) / app / "voice-0.6"
        if (folder / filename).is_file():
            return all((folder / f).is_file() for f in
                       ("transcribe.dll", "ggml.dll", "ggml-cpu-x64.dll"))
    return False


class Worker:
    def __init__(self, *args):
        self.proc = subprocess.Popen([str(EXE), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={k: v for k, v in os.environ.items() if k.upper() in {
                "SYSTEMROOT", "WINDIR", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "PATH", "APPDATA"}})
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="BUADive pipe")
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
    import win32gui
    import win32process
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
                raise Refused("Protected window or control.")
            observed = foreground()
            if (observed[0] != window[0] or (isinstance(binding, tuple) and binding != observed)
                    or (isinstance(binding, str) and window[1].casefold().removesuffix(".exe") != binding)):
                raise Refused("Foreground application changed. Repeat the request.")
            result = self.worker.call(dict(op=step.target, name=step.query, window=window,
                run=run_id, step=seq, epoch=epoch), valid=valid, timeout=7)
            if "authorize" in result:
                if (step.automatic or result.get("authorize") != run_id or result.get("step") != seq
                        or not valid() or foreground() != observed):
                    raise Refused("Window changed or authorization expired.")
                result = self.worker.call(dict(approved=run_id, step=seq, epoch=epoch),
                                          valid=valid, timeout=4)
        except Exception:
            self.close()
            raise
        if step.target in {"controls", "tabs", "find"}:
            labels = result.get("labels")
            if not isinstance(labels, list):
                raise Refused("No accessible controls or tabs in the active window.")
            safe = [v for v in labels if isinstance(v, str) and v.isprintable() and
                    0 < len(v) <= 120 and not excluded(v)]
            if step.target == "tabs" and step.query:
                safe = [v for v in safe if step.query.casefold() in v.casefold()]
            return Outcome(" · ".join(dict.fromkeys(safe))[:900] or "No matching public labels.", bool(safe))
        if result.get("verified") is True:
            return Outcome("Verified " + step.label, True)
        return Outcome("Target unavailable, ambiguous or unverified. Check the foreground window.")

    def close(self):
        if self.worker:
            self.worker.close()
            self.worker = None
