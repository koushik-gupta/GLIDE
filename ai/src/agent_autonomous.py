"""Voice-to-native IPC. One goal and one steering channel per worker."""
import json
import os
from subprocess import TimeoutExpired
from threading import Event, Lock, Timer

import glide_assistant
import glide_native


class DesktopSession:
    def __init__(self, goal, limit, seconds, authorized, release):
        self.goal, self.limit, self.seconds = goal, limit, seconds
        self.authorized, self.release = authorized, release
        self.stop, self.lock = Event(), Lock()
        self.paused = False
        self.pipe = self.proc = None
        self.pending = []
        self.progress = "Starting native agent"

    @staticmethod
    def _send(pipe, packet):
        line = json.dumps(packet, ensure_ascii=False).encode("utf8") + b"\n"
        if len(line) > 8192:
            raise ValueError("Voice request too long")
        pipe.write(line)
        pipe.flush()

    def steer(self, *, edit="", paused=None):
        with self.lock:
            if self.stop.is_set():
                return
            if paused is not None:
                self.paused = paused
            packet = dict(op="correct", text=edit) if edit else dict(op="pause" if paused else "resume")
            if self.pipe is None:
                self.pending.append(packet)
                return
            try:
                self._send(self.pipe, packet)
                return
            except (OSError, ValueError):
                pass
        self.cancel()

    def cancel(self):
        self.stop.set()
        with self.lock:
            self.pending.clear()
            if self.pipe:
                try:
                    self._send(self.pipe, dict(op="stop"))
                except (OSError, ValueError):
                    pass
                self.pipe = None
            if self.proc and self.proc.poll() is None:
                # Give Rust time to drain its held inputs before forced teardown.
                fallback = Timer(2, self.proc.kill)
                fallback.daemon = True
                fallback.start()
        self.release()

    def run(self):
        proc = None
        watchdog = None
        try:
            try:
                key, cfg = glide_assistant._credentials(glide_assistant.ROOT / ".env")
            except glide_assistant.AssistantError:
                # The native catalog and local actions can run without provider access.
                key, cfg = "", glide_assistant.routing()
            if self.stop.is_set() or not self.authorized():
                return "Task stopped."
            proc = self.proc = glide_native.spawn("autonomous")
            # Last resort if startup or native teardown hangs. Normal stop is cooperative.
            watchdog = Timer(self.seconds + 2, proc.kill)
            watchdog.daemon = True
            watchdog.start()
            if json.loads(proc.stdout.readline(512)) != {"ready": 2}:
                return "Rebuild the native runtime."
            with self.lock:
                if self.stop.is_set() or not self.authorized():
                    return "Task stopped."
                self._send(proc.stdin, dict(op="run", goal=self.goal, limit=self.limit, seconds=self.seconds,
                                            provider=cfg.provider, key=key, model=cfg.reasoning,
                                            exclude=os.getenv("GLIDE_PRIVATE", "")))
                self.pipe = proc.stdin
                for packet in self.pending:
                    self._send(self.pipe, packet)
                self.pending.clear()
            while not self.stop.is_set():
                packet = json.loads(proc.stdout.readline(16384))
                if not self.authorized():
                    self.cancel()
                    break
                if packet["op"] == "end":
                    return packet.get("summary") or ("Done." if packet.get("success") else "Task stopped.")
                if packet["op"] != "status":
                    raise ValueError("Bad native event")
                self.progress = f"{packet['activity']} · step {packet['step']}"
            return "Task stopped."
        except Exception:
            return "Native task stopped. Check the runtime and provider."
        finally:
            with self.lock:
                self.pipe = None
            try:
                if proc:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=1)
                    except TimeoutExpired:
                        proc.kill()
                        proc.wait()
                    proc.stdout.close()
            finally:
                if watchdog:
                    watchdog.cancel()
                self.release()
