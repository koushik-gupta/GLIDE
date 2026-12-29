"""Local assistant diagnostics and full conversation debugging."""
import json
import os
import wave
from datetime import datetime, timezone
from pathlib import Path
from queue import Full, Queue, Empty
import re
from threading import Event, Thread
from time import monotonic
import unicodedata
from uuid import uuid4

from .schemas import now_monotonic_ms as clock
from .languages import PRIVATE as LOCAL_PRIVATE
from agent_privacy import excluded
from agent_policy import SENSITIVE


class TurnTiming:
    """Cumulative planning and approvals, with a separate receipt for each tool."""
    def __init__(self, start, final):
        self.clock = clock
        self.turn_id = uuid4().hex
        self.start = start
        self.asr = final - start
        self.plan = self.wait = 0
        self.prompt = None

    def measure(self, fn, *args, **kwargs):
        start = self.clock()
        try:
            return fn(*args, **kwargs)
        finally:
            self.plan += self.clock() - start

    def decision(self, now):
        if self.prompt is not None:
            self.wait += now - self.prompt
            self.prompt = None

    def receipt(self, dispatched):
        now = self.clock()
        return dict(turn_id=self.turn_id, asr_final_ms=self.asr, plan_ms=self.plan,
                    approval_wait_ms=self.wait, tool_exec_ms=now-dispatched,
                    total_ms=now-self.start)


PRIVATE = re.compile(
    r"https?://|www\.|[\\/]|@|\b(?:gsk_|sk-|ghp_|github_pat_|bearer\b)|"
    r"\b[\w-]{28,}\b|\b(?:api[ _-]?key|secret|password|token|authorization|passphrase|"
    r"private|credential|otp|pin|clipboard|read|watch|inspect|draft|note|save|paste|type|tab|field|button|highlight|control|project)\b", re.I)


def protected(text):
    text = unicodedata.normalize("NFKC", text)
    return bool(LOCAL_PRIVATE.search(text) or excluded(text) or SENSITIVE.search(text) or PRIVATE.search(text)
                or re.search(r"\d{5}|(?:\d[ .-]*){6}|\b(?:bank|credit|debit|account|medical|health|"
                             r"passcode|address|phone|salary|aadhaar|passport|confidential|personal)\b", text, re.I))


class ConversationLog:
    """One writer. Producers never wait for disk on the desktop or audio loop."""
    def __init__(self, folder=None, *, full=False):
        self.full = full
        if folder is None:
            folder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GLIDE" / "Conversations"
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        prefix = "glide_debug" if full else "glide"
        self.path = folder / f"{prefix}_{stamp}_{uuid4().hex[:8]}.jsonl"
        self.start = monotonic()
        self.queue = Queue(maxsize=0 if full else 256)
        self.closed = Event()
        self.dropped = 0
        self.last_state = None
        self.next_pulse = 0
        self.stream = os.fdopen(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                                "w", encoding="utf-8", buffering=1)
        self.worker = Thread(target=self._write, daemon=True, name="GLIDE session log")
        self.worker.start()
        self.emit("start", full=full, utc=datetime.now(timezone.utc).isoformat())

    def emit(self, event, **data):
        if self.closed.is_set():
            return
        try:
            self.queue.put_nowait({"ms": round((monotonic()-self.start)*1000), "event": event, **data})
        except Full:
            self.dropped += 1

    def clip(self, utterance, source):
        """Queue the complete VAD segment. The writer owns all WAV I/O."""
        if self.full:
            self.emit("voice_clip", source=source, utterance_id=utterance.utterance_id,
                      speech_start_ms=utterance.t_speech_start_monotonic_ms,
                      duration_ms=utterance.audio_duration_ms, hz=utterance.sample_rate_hz,
                      _samples=utterance.audio_samples)

    def _save_audio(self, item):
        samples = item.pop("_samples")
        folder = self.path.with_suffix("")
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            path = folder / (uuid4().hex + ".wav")
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                with wave.open(f, "wb") as wav:
                    wav.setparams((1, 2, item["hz"], 0, "NONE", ""))
                    wav.writeframes((samples.clip(-1, 1) * 32767).astype("<i2").tobytes())
            item["audio"] = path.relative_to(self.path.parent).as_posix()
        except (OSError, wave.Error) as exc:
            item["audio_error"] = type(exc).__name__

    def conversation(self, role, text, *, source, private=False, **fields):
        if text:
            if not self.full:
                text = "[redacted]" if private or protected(text) else text[:6000]
            self.emit(role, source=source, text=text, **fields)

    def state(self, view, online, ui=None):
        state = (view.phase, view.status, view.ambient, online, ui[1:] if ui else None)
        now = monotonic()
        if state != self.last_state or now >= self.next_pulse:
            self.emit("state", phase=view.phase, status=view.status, listening=view.ambient,
                      online=online, ui_delay_ms=round((now-ui[0])*1000) if ui else None,
                      collapsed=ui[1] if ui else None, ui_phase=ui[2] if ui else None)
            self.last_state = state
            self.next_pulse = now + 5

    def _write(self):
        try:
            with self.stream:
                old = [] if self.full else sorted((p for p in self.path.parent.glob("glide_*.jsonl")
                              if re.fullmatch(r"glide_\d{8}_\d{6}_[0-9a-f]{8}\.jsonl", p.name)
                              and p != self.path), reverse=True)
                for path in old[9:]:
                    try:
                        path.unlink()
                    except OSError:
                        pass
                size = 0
                while True:
                    try:
                        item = self.queue.get(timeout=.5)
                    except Empty:
                        if self.closed.is_set():
                            break
                        continue
                    if item is None:
                        break
                    if "_samples" in item:
                        self._save_audio(item)
                    line = json.dumps(item, ensure_ascii=True) + "\n"
                    size += len(line)
                    if not self.full and size > 8 * 1024 * 1024:
                        self.stream.write('{"event":"size_limit"}\n')
                        print("GLIDE: Conversation log reached its size limit.")
                        break
                    self.stream.write(line)
        except OSError:
            print("GLIDE: Conversation log unavailable. Continuing without logging.")
        finally:
            self.closed.set()

    def close(self):
        if self.closed.is_set():
            return
        self.emit("end", dropped=self.dropped)
        self.closed.set()
        try:
            self.queue.put_nowait(None)
        except Full:
            pass
        self.worker.join(timeout=None if self.full else 1)
