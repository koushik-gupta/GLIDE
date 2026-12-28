"""A separate, narrow grammar for audio captured while the assistant is busy."""
from dataclasses import dataclass
import re

from .questions import FOLLOW, ordinary_question

STOP = re.compile(r"(?:(?:hey )?glide )?(?:(?:actually|please) )?(?:stop(?: talking| speaking| that)?|cancel(?: that| this| the task)?|wait|never mind|nevermind)")
PREFIX = re.compile(r"^(?:(?:hey )?glide|wait|actually|hold on) +")
ACTION = re.compile(r"\b(?:open|play|start|stop|click|run|confirm|approve|cancel|search|launch|close|press|type|scroll|save|switch|yes|ignore|instead of)\b")


@dataclass(frozen=True)
class Interruption:
    target: tuple
    start: int
    end: int
    question: str = ""


def recognize(result, start, end, target, spoken):
    """Only a stop or an answer-only clarification. Never return a desktop command."""
    metrics = result.metrics
    if not (128 <= end-start <= 5500 and 0 <= result.t_stt_complete_monotonic_ms-end <= 2000
            and -.5 <= metrics.avg_logprob <= 0 and 0 <= metrics.no_speech_prob < .2):
        return None
    text = " ".join(result.transcript_raw.lower().replace(",", " ").split()).rstrip(".!?")
    if not text or len(text) > 180 or re.search(r'[.!?;"“”]', text):
        return None
    # SAPI provides no PCM reference. Reject substrings of the current reply.
    def words(s):
        return " " + " ".join(re.findall(r"\w+", s.casefold())) + " "

    if spoken and words(text) in words(spoken):
        return None
    if STOP.fullmatch(text):
        return Interruption(target, start, end)
    if target[0] != "speech" or not PREFIX.match(text):
        return None
    question = PREFIX.sub("", text, count=1).removesuffix(" instead")
    if (not ordinary_question(question) or ACTION.search(question)
            or not (FOLLOW.fullmatch(question) or question.startswith(
                ("explain ", "why ", "what ", "how ", "give me ", "tell me ", "describe ")))
            or (spoken and words(question) in words(spoken))):
        return None
    return Interruption(target, start, end, question)
