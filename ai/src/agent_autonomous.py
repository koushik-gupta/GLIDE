"""Voice-to-native IPC. One goal and one steering channel per worker."""
import json
import os
from subprocess import TimeoutExpired
from threading import Event, Lock, Timer
from time import monotonic
from uuid import uuid4

import glide_assistant
import glide_native
from voice.questions import ordinary_question, small_talk


class DesktopSession:
    def __init__(self, goal, limit, seconds, authorized, release, previous=None, *, allow_mouse=False, log=None, turn_id=None):
        self.allow_mouse = allow_mouse
        self.log = log if getattr(log, "full", False) is True else None
        self.turn_id = turn_id or uuid4().hex
        self.previous = previous
        self.reuse_until = 0
        self.success = False
        self.goal, self.limit, self.seconds = goal, limit, seconds
        self.authorized, self.release = authorized, release
        self.stop, self.lock = Event(), Lock()
        self.paused = False
        self.pipe = self.proc = None
        self.pending = []
        self.confirmation = None
        self.progress = "Starting native agent"

    def _record(self, event, **fields):
        if self.log:
            self.log.emit(event, turn_id=self.turn_id, **fields)

    @staticmethod
    def _send(pipe, packet):
        line = json.dumps(packet, ensure_ascii=False).encode("utf8") + b"\n"
        if len(line) > 8192:
            raise ValueError("Voice request too long")
        pipe.write(line)
        pipe.flush()

    def steer(self, *, edit="", paused=None, confirm=None):
        with self.lock:
            if self.stop.is_set():
                return
            if paused is not None:
                self.paused = paused
            packet = dict(op="correct", text=edit) if edit else dict(op="pause" if paused else "resume")
            if confirm is not None:
                if confirm != self.confirmation or self.paused or not self.authorized():
                    return
                packet = dict(op="confirm", id=confirm)
            self.confirmation = None
            self._record("native_control", **packet)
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
        self._record("native_cancel")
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

    def available(self):
        return self.reuse_until > monotonic() and self.proc.poll() is None

    def close_idle(self):
        # Closing the pipe shuts down the idle Rust session without starting a new turn.
        if self.reuse_until and self.proc:
            self.reuse_until = 0
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc.stdout.close()
            if self.proc.poll() is None:
                fallback = Timer(2, self.proc.kill)
                fallback.daemon = True
                fallback.start()

    def run(self):
        proc = None
        watchdog = None
        started = monotonic()
        status = None
        try:
            try:
                key, cfg = glide_assistant._credentials(glide_assistant.ROOT / ".env")
            except glide_assistant.AssistantError:
                # The native catalog and local actions can run without provider access.
                key, cfg = "", glide_assistant.routing()
            if self.stop.is_set() or not self.authorized():
                return "Task stopped."
            exclude = os.getenv("GLIDE_PRIVATE", "")
            self.scope = (cfg, hash(key), exclude, self.seconds, self.limit, bool(self.log), self.allow_mouse)
            prev, self.previous = self.previous, None
            reuse = prev is not None and prev.available() and self.scope == prev.scope
            if prev and not reuse:
                prev.close_idle()
            self._record("native_start", goal=self.goal, provider=cfg.provider, model=cfg.reasoning,
                         reused=reuse, seconds=self.seconds, limit=self.limit)
            proc = self.proc = prev.proc if reuse else glide_native.spawn("autonomous")
            # Last resort if startup or native teardown hangs. Normal stop is cooperative.
            watchdog = Timer(self.seconds + 2, proc.kill)
            watchdog.daemon = True
            watchdog.start()
            if not reuse and json.loads(proc.stdout.readline(512)) != {"ready": 2}:
                return "Rebuild the native runtime."
            with self.lock:
                if self.stop.is_set() or not self.authorized():
                    return "Task stopped."
                # This flag can only restrict the Rust executor, never authorize a tool.
                reply = {"reply_only": True} if small_talk(self.goal) or ordinary_question(self.goal) else {}
                if reuse:
                    self._send(proc.stdin, dict(op="goal", goal=self.goal, **reply))
                else:
                    self._send(proc.stdin, dict(op="run", goal=self.goal, **reply, limit=self.limit, seconds=self.seconds,
                                                provider=cfg.provider, key=key, model=cfg.reasoning, exclude=exclude,
                                                **({"fast_model": cfg.fast} if cfg.provider == "groq"
                                                   and cfg.fast != cfg.reasoning else {}),
                                                **({"allow_mouse": True} if self.allow_mouse else {}),
                                                **({"debug": True} if self.log else {})))
                self.pipe = proc.stdin
                for packet in self.pending:
                    self._send(self.pipe, packet)
                self.pending.clear()
            while not self.stop.is_set():
                packet = json.loads(proc.stdout.readline(4 * 1024 * 1024 if self.log else 16384))
                if not self.authorized():
                    self.cancel()
                    break
                if self.log and packet["op"] == "trace":
                    self._record("native_trace", run_id=packet.get("run_id"), trace=packet["trace"])
                    continue
                if packet["op"] == "end":
                    self.success = packet.get("success") is True
                    self._record("native_result", success=packet.get("success"), steps=packet.get("steps"),
                                 elapsed_ms=packet.get("ms"), summary=packet.get("full_summary", packet.get("summary")),
                                 oversize=packet.get("oversize", False),
                                 run_id=packet.get("run_id"))
                    if packet.get("session") is True and packet.get("success") is True:
                        self.reuse_until = monotonic() + 110
                    return packet.get("summary") or ("Done." if packet.get("success") else "Task stopped.")
                if packet["op"] == "confirm":
                    with self.lock:
                        if not self.paused and not self.stop.is_set():
                            self.progress = "Say confirm or cancel · " + packet["prompt"]
                            self.confirmation = packet["id"]
                    continue
                if packet["op"] != "status":
                    raise ValueError("Bad native event")
                if status != packet:
                    self._record("native_status", activity=packet["activity"], step=packet["step"],
                                 paused=packet.get("paused"))
                    status = packet
                if not self.confirmation:
                    self.progress = f"{packet['activity']} · step {packet['step']}"
            return "Task stopped."
        except Exception as exc:
            self._record("native_error", error=type(exc).__name__)
            return "Native task stopped. Check the runtime and provider."
        finally:
            with self.lock:
                self.pipe = None
            try:
                if self.previous:
                    self.previous.close_idle()
                if proc and (not self.reuse_until or self.stop.is_set()):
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
                self._record("native_end", stopped=self.stop.is_set(), elapsed_ms=round((monotonic()-started)*1000))
