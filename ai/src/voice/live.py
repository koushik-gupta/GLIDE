"""Advisory rolling recognition. Only a final transcript can start a desktop task."""
from dataclasses import dataclass
import re
from time import monotonic

from .commands import interpret
from .interruption import recognize, echo, emergency_stop
from .questions import ordinary_question, requires_disclosure_review
from .session_log import protected
from .vocabulary import correct

INCOMPLETE = re.compile(r"(?:^| )(?:please|can you|could you|i need you to|open|launch|switch to|"
                        r"look up|search|and|and then|then|for|in|to|the|actually|instead of|"
                        r"tell me|explain|what is|how do i|go to)$", re.I)
LOCAL = re.compile(r"(?:open|launch) (?:calculator|notepad|chrome|edge|firefox|file explorer|vs code)", re.I)


WARM_APPS = frozenset({"notepad", "calculator", "chrome", "edge", "firefox"})


def launch_phrase(raw):
    words = raw.casefold().strip().rstrip(".!?").replace(",", " ").split()
    if words[:1] == ["hey"]:
        words = words[1:]
    if (len(words) == 3 and words[0] == "glide" and words[1] in ("open", "launch")
            and words[2] in WARM_APPS):
        return " ".join(words[1:])
    return ""


@dataclass(frozen=True)
class Hint:
    start: int
    revision: int
    label: str
    caption: str


class LivePreview:
    """At most one partial on the same single-thread executor as final recognition."""
    def __init__(self, pool, provider, send, log=None, captions=False, headset=False):
        self.pool, self.provider, self.send = pool, provider, send
        self.log, self.captions, self.headset = log, captions, headset
        self.decode = provider.transcribe if provider else None
        self.incremental = False
        self.job = None
        self.cooldown = 0
        self.reset()

    def reset(self, start=None):
        self.start = start
        self.revision = self.words = 0
        self.last = self.candidate = ""
        self.prepared = self.blocked = False
        self.next_ms = 512
        self.cut = self.stopped = False

    def poll(self, segment, cfg, now, target, spoken):
        if self.job and self.job.done():
            job, self.job = self.job, None
            try:
                result = job.result()
            except Exception:
                # A missed preview must not kill the session or invalidate a final.
                self.prepare("", False)
                self.cooldown = monotonic() + 10
                if self.log:
                    self.log.emit("partial_unavailable")
            else:
                cost = round((monotonic() - self.submitted)*1000)
                if cost > 450:
                    self.cooldown = monotonic() + (30 if cost > 800 else 5)
                if (self.key == segment.active_utterance_id and segment.in_speech
                        and result is not None and self.target == target and now-self.sampled <= 800):
                    self.apply(result, cfg, self.sampled, target, spoken)
                else:
                    self.prepare("", False)
        if not segment.in_speech or self.start is None or self.stopped:
            return
        if self.headset and target and target[0] in ("speech", "stream") and segment.speech_ms >= 160:
            self.cut_speech(target)
        if (self.job or monotonic() < self.cooldown or segment.silence_ms > 64
                or segment.speech_ms < 320 or now-self.start < self.next_ms):
            return
        elapsed = now-self.start
        self.next_ms = elapsed + (448 if elapsed < 3000 else 736 if elapsed < 5000 else 1024)
        if not self.last:
            cfg.min_silence_duration_ms = 416 if target else 608
        wave = segment.partial_audio()
        self.key, self.target, self.sampled = segment.active_utterance_id, target, now
        self.submitted = monotonic()
        self.job = self.pool.submit(self.decode, wave, round(wave.size/16), *((self.key,) if self.incremental else ()))

    def cut_speech(self, target):
        if not self.cut:
            self.send("quiet_reply", target, self.start)
            self.cut = True

    def prepare(self, raw, eligible):
        # Examine raw speech before vocabulary repair and duplicate caption filtering.
        words = raw.casefold().replace("’", "'").replace(",", " ").split()
        if any(w.strip(".!?") in ("no", "not", "never", "don't", "dont", "actually",
                                  "instead", "stop", "pause", "cancel", "wait") for w in words):
            self.blocked = True
        phrase = launch_phrase(raw) if eligible and not self.blocked else ""
        if self.prepared and phrase != self.candidate:
            self.send("discard_launch", self.start)
            self.blocked, self.prepared = True, False
        elif phrase and phrase == self.candidate and not self.prepared:
            self.send("prepare_launch", self.start, raw)
            self.prepared = True
        self.candidate = phrase

    def apply(self, result, cfg, end, target, spoken):
        m = result.metrics
        if self.log and getattr(self.log, "full", False) is True:
            self.log.emit("asr_partial", speech_start_ms=self.start, text=result.transcript_raw)
        if not getattr(result, "native", False) and not (-.65 <= m.avg_logprob <= 0 and 0 <= m.no_speech_prob < .32):
            self.prepare(result.transcript_raw, False)
            return
        text = " ".join(correct(result.transcript_raw).split()).rstrip(" .!?,")
        ignored = not text or len(text) > 300 or (echo(text, spoken) and not emergency_stop(text))
        self.prepare(result.transcript_raw, not target and not ignored)
        if ignored or text == self.last:
            return
        if target:
            action = recognize(result, self.start, end, target, spoken, live=True)
            if action and not action.confirm and not action.proceed and not action.correction and not action.pause and not action.question and not action.local and not re.search(r"\bwait$", text, re.I):
                self.send("interrupt", action)
                self.stopped = True
                return
            if target[0] in ("speech", "stream") and (action or re.match(r"^(?:(?:hey )?glide |wait[, ]+)(?:explain|open|tell|give|stop|cancel)\b", text, re.I)):
                self.cut_speech(target)
        count = len(text.split())
        revised = bool(self.last and not text.casefold().startswith(self.last.casefold()+" "))
        self.last = text
        if INCOMPLETE.search(text):
            cfg.min_silence_duration_ms = 864
            label = "Listening…"
        elif LOCAL.fullmatch(text) or interpret(text) in {"pause video", "play video", "stop scrolling"}:
            cfg.min_silence_duration_ms = 288
            label = "Local command"
        else:
            cfg.min_silence_duration_ms = 544 if not target else 384
            if count-self.words < 3 and not revised:
                return
            label = "Listening…"
        self.revision += 1
        self.words = count
        caption = ""
        if (self.captions and not target and (ordinary_question(text) or LOCAL.fullmatch(text))
                and not protected(text) and not requires_disclosure_review(text)):
            caption = text if len(text) <= 48 else "…" + text[-47:]
        self.send("partial", Hint(self.start, self.revision, label, caption))
        if self.log:
            self.log.emit("partial", revision=self.revision, words=count, revised=revised,
                          inference_ms=round(m.inference_latency_ms))
