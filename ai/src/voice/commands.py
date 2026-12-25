"""Local preview policy. A decision never invokes a desktop action."""
from dataclasses import dataclass

COMMANDS = ("click", "double click", "right click", "hold", "release",
            "scroll up", "scroll down", "stop scrolling", "center",
            "pause", "resume", "head mode", "hand mode")
ALIASES = {"centre": "center", "recenter": "center", "re centre": "center",
           "re center": "center", "stop scroll": "stop scrolling"}
VOCABULARY = {**dict(zip(COMMANDS, COMMANDS)), **ALIASES}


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
        phrase = " ".join(result.transcript_raw.lower().strip().strip(".,!?").replace("-", " ").split())
        command = VOCABULARY.get(phrase)
        reason = ""
        if start < 0 or end <= start or end <= self.last_end or not 0 <= latency <= 1500:
            reason = "stale"
        elif end - start > 2500:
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
