"""Local, whole-turn addressee heuristics. Never call a model or dispatch in this module."""
from dataclasses import dataclass, field
import re

import numpy as np

from .audio.vad import VadFrameAssessment
from .commands import interpret
from .languages import NAME, canonical, conversational
from .vocabulary import correct
from .questions import FOLLOW, QUESTION, ordinary_question, small_talk

SILENT = VadFrameAssessment(0., False, False, False, 0, 0.)


class QuietGate:
    """Skip ONNX on quiet blocks. A short tail lets Silero finish speech normally."""
    def __init__(self):
        self.noise = .0006
        self.tail = 0

    def evaluate(self, vad, frame, speaking):
        samples = frame.samples
        rms = float(np.sqrt(np.mean(samples * samples)))
        threshold = min(.004, max(.00035, self.noise * 1.8))
        if not speaking and rms < threshold and not self.tail:
            self.noise += .035 * (rms - self.noise)
            return SILENT
        result = vad.evaluate_frame(frame)
        if result.is_speech_continuing:
            self.tail = 16
        elif self.tail:
            self.tail -= 1
            if not self.tail:
                vad.reset_states()
        elif not speaking:
            self.noise += .025 * (min(.003, rms) - self.noise)
        return result


@dataclass(frozen=True)
class Turn:
    text: str
    start: int
    end: int
    command: str
    final_ms: int = field(default=0, compare=False)


# An imperative must start the utterance. Never extract an action from narration.
DIRECT = re.compile(
    r"^(?:open|get (?:notepad|note pad|calculator|file explorer|explorer) ready|launch|start|focus|switch to|visit|bring up|pull up|fire up|start up|go to|take me to|search|"
    r"help me get|bring|pull|organize|arrange|close|calculate|look up|find|locate|list|show me|refresh|rescan|inspect|read|watch|highlight|point to|"
    r"check|uncheck box|append|undo last draft edit|restore previous draft|create|save|write|set up|system status|prepare|arrange|organize)\b", re.I)
NEGATIVE = re.compile(
    r"\b(?:never|not|don't|dont|do not|no|instead|avoid|unless|if|cancel|actually|"
    r"said|saying that|told|asked|asking|he says|she says|you should|subscribe|"
    r"thanks for watching|forget it|wait|stop talking)\b", re.I)
DANGEROUS = {"click", "double click", "right click", "hold"}


def direct_request(text):
    from agent_web import ACTIONS
    parts = text.casefold().split()
    return (DIRECT.match(text) or len(parts) > 1 and
            (parts[0] in ACTIONS or parts[0] == "go" and parts[1] in ACTIONS))


def addressed(raw, followup=False, *, head=False):
    text = " ".join(correct(canonical(raw)).replace("’", "'").split()).strip().rstrip("!.?")
    if not text or len(text) > 300 or re.search(r"[!?;]|\.\s|[“”\"]", text):
        return ""
    if re.search(r"(?:\b(?:he|she|they|i|we) (?:was|were|am|are) (?:talking|telling|discussing)|"
                 r"\b(?:you guys|everybody|hey guys|in this video|like and subscribe)\b|"
                 r"उसने कहा|मैंने कहा|उसने पूछा|সে বলল|আমি বললাম|उसने बताया|\b(?:usne kaha|maine kaha)\b)", text, re.I):
        return ""
    if NEGATIVE.search(text):
        return ""
    if small_talk(text):
        # Common Whisper silence hallucinations should not start a conversation.
        if not followup and text.lower() in {"thank you", "thanks", "bye", "goodbye"}:
            return ""
        return text
    # Short conversational bridges after a completed turn, never a new
    # authorization for an unqualified click, approval or destructive command.
    if followup:
        text = re.sub(r"^(?:okay|ok|alright|now|next|thanks)[, ]+(?:now )?(?=open |launch |"
                      r"search |what |who |how |why |explain |tell me |can you )", "", text, flags=re.I)
    named = re.match(r"^(?:hey |okay |ok )?glide\b[, ]*", text, re.I)
    if named:
        text = text[named.end():]
    # Normalize only complete, explicitly directed requests before normal validation.
    gerund = re.fullmatch(r"(?:would|do) you mind (opening|launching|finding|searching) (.+)", text, re.I)
    if gerund:
        verb = {"opening": "open", "launching": "launch", "finding": "find", "searching": "search"}
        text = verb[gerund[1].lower()] + " " + gerund[2]
    polite = re.match(r"^(?:(?:please|could you|can you|would you|will you|i need you to|i want you to|i'd like you to|i would like you to)[, ]+){1,3}", text, re.I)
    body = text[polite.end():] if polite else text
    if re.fullmatch(r"(?:(?:ok|okay|now)[, ]+)?(?:continue|resume) (?:explaining|the explanation)(?: please)?", body, re.I):
        return "continue explaining"
    if body.casefold() in {"resume explanation", "resume task", "continue task"}:
        return body
    if conversational(body):
        return body
    if small_talk(body) or (followup and FOLLOW.fullmatch(body)):
        return body
    if not body or body.casefold() in {"yes", "confirm", "approve", "okay", "ok", "thank you"}:
        return ""
    command = interpret(body)
    if command:
        # Require explicit pointing language or an address for potentially destructive input.
        if command in DANGEROUS and not (head or named or polite or re.search(r"\b(?:here|there|this|that|mouse button)\b", body, re.I)):
            return ""
        if body.lower() in {"play", "pause", "resume", "drop it", "let go"} and not (followup or named or polite):
            return ""
        return body
    if re.fullmatch(r"(?:open|start|show me|check|look up|read|watch|write|search|save|find)(?: it| that| this)?", body, re.I):
        return ""
    from agent_policy import product
    if product(body.lower()):
        return body
    if direct_request(body):
        return body
    # Delivery and sensitive-content checks are separate from addressee detection.
    if named or polite:
        return body
    if QUESTION.match(body) and not re.match(r"^(?:and )?(?:what|how) about\b", body, re.I):
        return body
    if followup and re.match(r"^(?:and what about|what about|how about|explain that|tell me more|make it shorter)\b", body, re.I):
        return body
    return ""


def retry_candidate(result, start, end, followup):
    """A second local pass is only for plausible addressed non-action turns."""
    if getattr(result, "native", False):
        return ""
    m = result.metrics
    if not (128 <= end-start <= 7600 and 0 <= result.t_stt_complete_monotonic_ms-end <= 1300
            and .4 <= m.no_speech_prob <= .65 and -.45 <= m.avg_logprob <= 0):
        return ""
    text = addressed(result.transcript_raw, followup)
    if not text or interpret(text) or direct_request(text):
        return ""
    if small_talk(text) or ordinary_question(text) or re.fullmatch(
            r"(?:what is|what's|what changed) on (?:my |the )?(?:main |second )?screen", text, re.I):
        return text
    return ""


class TurnFilter:
    def __init__(self, max_duration=7600):
        self.max_duration = max_duration
        self.previous = None
        self.last_end = -1
        self.reason = ""

    def accept(self, result, start, end, followup=False, *, second=None, head=False, paused=False, autonomous=False):
        self.reason = "duration_or_overlap"
        m = result.metrics
        # A short "hi" may span only three 32 ms blocks. Never lower the
        # duration floor for desktop commands or cloud-bound transcripts.
        if start < self.last_end or not 96 <= end-start <= self.max_duration:
            return None
        self.last_end = end
        if autonomous:
            # Preserve the entire instruction, including negated constraints.
            raw = result.transcript_raw.strip()
            from .interruption import emergency_stop
            prefix = NAME.match(raw)
            # Reuse the existing addressee check only during a live reply window.
            # Its normalized output must never replace the user's actual instructions.
            if second is not None or (not prefix and not emergency_stop(raw) and not (followup and addressed(raw, True))):
                self.reason = "not_addressed"
                return None
            if not 0 <= result.t_stt_complete_monotonic_ms-end <= 2200:
                self.reason = "late"
                return None
            if not getattr(result, "native", False) and not (
                    -.72 <= m.avg_logprob <= 0 and 0 <= m.no_speech_prob < .4):
                self.reason = "confidence"
                return None
            text = raw[prefix.end():].strip() if prefix else raw
        elif getattr(result, "native", False):
            if not 0 <= result.t_stt_complete_monotonic_ms-end <= 2200:
                self.reason = "late"
                return None
            text = ("task status" if getattr(result, "task_status", False) else
                    addressed(result.transcript_raw, followup, head=head))
        elif second is not None:
            original = retry_candidate(result, start, end, followup)
            other = second.metrics
            if not (original and addressed(second.transcript_raw, followup).casefold() == original.casefold()
                    and 0 <= second.t_stt_complete_monotonic_ms-end <= 2200
                    and -.45 <= other.avg_logprob <= 0 and 0 <= other.no_speech_prob <= .65):
                self.reason = "retry_unconfirmed"
                return None
            text = original
        elif not (0 <= result.t_stt_complete_monotonic_ms-end <= 2200
                and -.72 <= m.avg_logprob <= 0 and 0 <= m.no_speech_prob < .4):
            self.reason = "late" if result.t_stt_complete_monotonic_ms-end > 2200 else "confidence"
            return None
        else:
            text = addressed(result.transcript_raw, followup, head=head)
        if paused and second is None and not autonomous:
            from .interruption import CLEAR, RESUME
            phrase = re.sub(r"^(?:hey )?glide[, ]+", "", canonical(result.transcript_raw).casefold())
            if phrase in RESUME | CLEAR | {"stop"}:
                text = phrase
        if not text or (end-start < 128 and not small_talk(text)):
            self.reason = "not_addressed" if not text else "too_short"
            return None
        command = "" if autonomous else interpret(text)
        # Native finals lack probability scores. Pointer input additionally needs an
        # armed head session and an unmoved onset anchor on the camera thread.
        native = getattr(result, "native", False)
        if command in DANGEROUS and ((native and not head)
                                     or (not native and (m.avg_logprob < -.5 or m.no_speech_prob >= .2))):
            self.reason = "pointer_confidence"
            return None
        identity = command or text.casefold()
        if self.previous and self.previous[0] == identity and start-self.previous[1] < 750:
            self.reason = "duplicate"
            return None
        self.reason = "accepted" if second is None else "confirmed_question"
        self.previous = identity, end
        return Turn(text, start, end, command, (second or result).t_stt_complete_monotonic_ms)
