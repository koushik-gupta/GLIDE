"""Local, whole-utterance command matching shared with the recognizer."""
from dataclasses import dataclass
import re

COMMANDS = ("click", "double click", "right click", "hold", "release",
            "scroll up", "scroll down", "stop scrolling", "center", "calibrate",
            "head mode", "hand mode",
            "pause video", "play video")
MEDIA = {"pause video", "play video"}
PREFIXES = ("please", "can you", "could you", "would you", "will you",
            "i want you to", "i need you to", "go ahead and", "just")
SUFFIXES = ("please", "for me", "right now", "now", "a little", "a bit")
PHRASES = {
    "click": ("left click", "single click", "click here", "click there", "click this",
              "click that", "click on this", "click on that", "click on it", "click it"),
    "double click": ("click twice", "double click here", "double click on this", "double click it"),
    "right click": ("right click here", "right click on this", "right click it", "right click there"),
    "hold": ("click and hold", "hold it", "hold down the mouse button", "start dragging"),
    "release": ("let go", "release it", "drop it", "stop dragging", "release the mouse"),
    "stop scrolling": ("stop scroll", "stop the scroll", "stop scrolling the page"),
    "calibrate": ("recalibrate", "re calibrate", "calibrate the cursor", "calibrate tracking",
                  "calibrate the pointer", "calibrate glide"),
    "center": ("centre", "centre the cursor", "center cursor", "centre cursor", "recentre",
               "center the pointer", "centre the pointer", "recenter", "re centre", "re center", "center the cursor",
               "move the cursor to the center", "bring the cursor back to the center"),
}
for direction in ("up", "down"):
    PHRASES["scroll " + direction] = (
        f"scroll {direction} the page", f"scroll the page {direction}",
        f"move the page {direction}", f"page {direction}", f"scroll a bit {direction}")
for mode in ("hand", "head"):
    PHRASES[mode + " mode"] = tuple(
        f"{verb} {mode} {noun}" for verb in ("switch to", "use", "change to", "enable")
        for noun in ("mode", "tracking"))
for verb in ("play", "resume", "pause"):
    target = "pause video" if verb == "pause" else "play video"
    PHRASES[target] = PHRASES.get(target, ()) + (verb,) + tuple(
        f"{verb} {obj}" for obj in ("it", "this", "that", "the video", "this video", "that video",
                                    "video", "the music", "music", "playback", "the playback",
                                    "youtube", "you tube", "the youtube video", "the you tube video"))

VOCABULARY = {cmd: cmd for cmd in COMMANDS}
VOCABULARY.update({phrase: cmd for cmd, phrases in PHRASES.items() for phrase in phrases})
# Include connective words in Vosk's language model without making them actions.
GRAMMAR = sorted({*VOCABULARY, *PREFIXES, *SUFFIXES, "pause tracking", "resume tracking",
                  "pause the cursor", "stop tracking", "resume control", "pause glide",
                  "please scroll down", "can you pause",
                  "could you please", "do not", "don't", "never", "no", "not", "and", "or"})


def interpret(text):
    phrase = " ".join(re.sub(r"[,?!.-]+", " ", text.lower()).split())
    for _ in range(3):
        prefix = next((s for s in PREFIXES if phrase.startswith(s + " ")), None)
        if prefix:
            phrase = phrase[len(prefix)+1:]
        suffix = next((s for s in SUFFIXES if phrase.endswith(" " + s)), None)
        if suffix:
            phrase = phrase[:-len(suffix)-1]
        if not prefix and not suffix:
            break
    return VOCABULARY.get(phrase, "")


@dataclass(frozen=True)
class Decision:
    command: str
    reason: str
    latency_ms: int
    inference_ms: float
    evidence: str = ""
    candidate: str = ""
    speech_ms: int = 0


class CommandFilter:
    def __init__(self, engine):
        if engine not in ("vosk", "whisper"):
            raise ValueError("Unsupported recognizer")
        self.engine = engine
        self.last_end = -1
        self.previous = None

    def check(self, result, start, end):
        m = result.metrics
        latency = result.t_stt_complete_monotonic_ms - end
        command = interpret(result.transcript_raw)
        reason = ""
        if start < 0 or end <= start or end <= self.last_end or not 0 <= latency <= 1500:
            reason = "stale"
        elif end - start > 4000:
            reason = "too long"
        elif not command:
            reason = "unknown"
        elif self.engine == "vosk" and not .75 <= m.min_token_prob <= 1:
            reason = "weak word confidence"
        elif self.engine == "whisper" and not (
                -.8 <= m.avg_logprob <= 0 and 0 <= m.no_speech_prob < .55):
            reason = "weak speech evidence"
        elif self.previous and self.previous[0] == command and start - self.previous[1] < 500:
            reason = "duplicate"
        if not reason:
            self.previous = command, end
        self.last_end = max(self.last_end, end)
        evidence = (f"min word {m.min_token_prob:.2f}" if self.engine == "vosk" else
                    f"logP {m.avg_logprob:.2f}   silence {m.no_speech_prob:.2f}")
        return Decision("" if reason else command, reason, latency, round(m.inference_latency_ms, 2),
                        evidence, command or "", end - start)
