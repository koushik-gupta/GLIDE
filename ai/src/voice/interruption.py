"""A separate, narrow grammar for audio captured while the assistant is busy."""
from dataclasses import dataclass
import re

from .languages import NAME, canonical
from .vocabulary import correct
from .questions import FOLLOW, ordinary_question

RESUME = {"resume", "continue", "resume task", "continue task", "go back to what you were doing"}
CLEAR = {"cancel all", "stop everything"}
REDIRECT = re.compile(r"(?:(?:hey )?glide )?(?:please )?(?:open|launch) "
                      r"(calculator|notepad|chrome|edge|firefox|file explorer|vs code)")
STOP = re.compile(r"(?:(?:hey )?glide )?(?:(?:actually|please) )?(?:stop(?: talking| speaking| that| now| it| this| stop(?: stop)?)?|cancel(?: that| this| it| the task)?|abort|wait|never mind|nevermind)")


def emergency_stop(raw):
    raw = NAME.sub("", raw.strip())
    text = " ".join(raw.casefold().replace(",", " ").split()).rstrip(".!?")
    return bool(re.fullmatch(r"(?:(?:ok|okay|hey) )?(?:glide )?(?:please )?(?:stop|cancel)", text))


PREFIX = re.compile(r"^(?:(?:hey )?glide|wait|actually|hold on) +")
ACTION = re.compile(r"\b(?:open|play|start|stop|click|run|confirm|approve|cancel|search|launch|close|press|type|scroll|save|switch|yes|ignore|instead of)\b")


@dataclass(frozen=True)
class Interruption:
    target: tuple
    start: int
    end: int
    question: str = ""
    local: str = ""
    pause: bool = False
    pointer: str = ""
    status: bool = False
    correction: str = ""
    side: str = ""
    clear: bool = False
    proceed: bool = False
    clarification: bool = False
    confirm: int = 0


def correction(raw):
    """Only explicit edits. Preserve the comma separating old and new values."""
    body = re.sub(r"^(?:(?:hey )?glide[, ]+)?(?:please )?", "", raw.strip(), flags=re.I)
    if not body.isprintable():
        return ""
    prefix = re.match(r"^(actually|instead|no|wait)[, ]+", body, re.I)
    rest = body[prefix.end():] if prefix else body
    rest, suffix = re.subn(r"[, ]+instead$", "", rest, flags=re.I)
    if re.fullmatch(r"not +(?!really *,)[^,]+, *[^,]+", rest, re.I):
        return rest
    if re.fullmatch(r"(?:make it|change that to) +.+", rest, re.I):
        return rest
    if suffix or (prefix and prefix[1].lower() in ("actually", "instead")):
        from .handsfree import direct_request
        if direct_request(rest) or re.match(r"^(?:fill|choose|select|go|type|delete|send) +", rest, re.I):
            return rest
    return ""


def clarification_reply(body, goal):
    """Accept a restated instruction or an explicitly identified search value."""
    from .handsfree import addressed, direct_request
    meant = re.fullmatch(r"i meant +(.+)", body, re.I)
    reply = meant[1] if meant else body
    if re.match(r"to\b", reply, re.I) or not reply.strip():
        return ""
    search = r"(?:search|find|look up)"
    if direct_request(reply):
        verb = search if re.match(search + r"\b", reply, re.I) else re.escape(reply.split()[0])
        if addressed(reply) and re.search(r"\b" + verb + r"\b", goal, re.I):
            return reply
    elif meant and re.search(r"\b" + search + r"\b", goal, re.I):
        return "make it " + reply
    return ""


def echo(heard, spoken):
    if not spoken:
        return False
    def words(s):
        return " " + " ".join(re.findall(r"\w+", s.casefold())) + " "
    return words(heard) in words(spoken)


def recognize(result, start, end, target, spoken, *, live=False, head=False):
    """Allow only a narrow, explicitly addressed subset of requests while busy."""
    metrics = result.metrics
    if not (128 <= end-start <= 5500 and 0 <= result.t_stt_complete_monotonic_ms-end <= (3000 if live else 2000)
            and (getattr(result, "native", False) or
                 (-.5 <= metrics.avg_logprob <= 0 and 0 <= metrics.no_speech_prob < .2))):
        return None
    raw = canonical(result.transcript_raw) if live else result.transcript_raw
    text = " ".join(raw.lower().replace(",", " ").split()).rstrip(".!?")
    if live and emergency_stop(result.transcript_raw) and (target[0] == "autonomous"
            or not echo(result.transcript_raw, spoken)):
        return Interruption(target, start, end)
    if live and target[0] == "autonomous":
        # Preserve correction cues for the native agenda. Do not run the Python planner's
        # command vocabulary, negation filters or goal rewriting over an active task.
        phrase = result.transcript_raw.strip()
        named = NAME.match(phrase)
        body = phrase[named.end():] if named else phrase
        command = " ".join(body.casefold().replace(",", " ").split()).rstrip(".!?")
        if not command or not body.isprintable() or echo(command, spoken):
            return None
        if command in CLEAR or STOP.fullmatch(command) and command != "wait":
            return Interruption(target, start, end)
        if command == "confirm":
            if len(target) > 3 and target[3]:
                return Interruption(target, start, end, confirm=target[3])
            return None
        if command in RESUME:
            return Interruption(target, start, end, proceed=True)
        if command in {"pause", "pause task", "pause the task", "hold on", "wait"}:
            return Interruption(target, start, end, pause=True)
        if named or PREFIX.match(command) or correction(body):
            return Interruption(target, start, end, correction=body)
        return None
    if not text or len(text) > 180 or re.search(r'[.!?;"“”]', text):
        return None
    if echo(text, spoken) or echo(result.transcript_raw, spoken):
        return None
    if live:
        body = re.sub(r"^(?:(?:hey )?glide[, ]+)?(?:please )?", "", raw.strip(), flags=re.I)
        if body.casefold() in CLEAR:
            return Interruption(target, start, end, clear=True)
        if target[0] in ("tool", "agent") or (target[0] == "request" and hasattr(target[1], "pausing")):
            if body.casefold() in RESUME and target[0] == "agent" and getattr(target[1], "clarifying", False):
                return Interruption(target, start, end, proceed=True)
            if body.casefold() in {"pause", "pause task", "pause the task", "hold on", "wait"}:
                return Interruption(target, start, end, pause=True)
            side = re.fullmatch(r"(?:hold on[, ]+|pause[, ]+and +)(.+)", body, re.I)
            if side and result.transcript_raw.isprintable():
                edit = correction(side[1])
                if edit:
                    return Interruption(target, start, end, correction=edit)
                if side[1].casefold() in CLEAR:
                    return Interruption(target, start, end, clear=True)
                if STOP.fullmatch(side[1].casefold()):
                    return Interruption(target, start, end)
                from .handsfree import addressed
                if addressed(side[1]):
                    return Interruption(target, start, end, pause=True, side=side[1])
                return None
    if STOP.fullmatch(text):
        return Interruption(target, start, end)
    if live and target[0] in ("tool", "request", "agent") and result.transcript_raw.isprintable():
        edit = correction(raw)
        if edit:
            return Interruption(target, start, end, correction=edit)
        if target[0] == "agent" and getattr(target[1], "clarifying", False) is True:
            edit = clarification_reply(body, target[1].goal)
            if edit:
                return Interruption(target, start, end, correction=edit, clarification=True)
    if live and target[0] == "tool" and getattr(result, "task_status", False):
        return Interruption(target, start, end, status=True)
    if live and head and target[0] in ("speech", "request", "stream"):
        from .commands import interpret
        command = interpret(re.sub(r"^(?:hey )?glide ", "", text))
        if command in ("click", "double click", "right click", "hold", "release", "scroll up", "scroll down", "stop scrolling") and not echo(command, spoken):
            return Interruption(target, start, end, pointer=command)
    if live and target[0] in ("speech", "request", "stream"):
        redirect = re.sub(r"^(?:glide )?wait (?:first )?(?=open |launch )", "glide ", text)
        match = REDIRECT.fullmatch(correct(redirect).casefold())
        if (match and result.t_stt_complete_monotonic_ms-end <= 2000 and not echo("open " + match[1], spoken)
                and ((target[0] == "request" and not spoken) or re.match(r"^(?:hey )?glide ", redirect))):
            return Interruption(target, start, end, local=match[1])
    if target[0] not in ("speech", "stream") and not (live and target[0] == "request" and PREFIX.match(text)):
        return None
    if not PREFIX.match(text) and not (live and FOLLOW.fullmatch(text)):
        return None
    question = PREFIX.sub("", text, count=1).removesuffix(" instead")
    if (not ordinary_question(question) or ACTION.search(question)
            or not (FOLLOW.fullmatch(question) or question.startswith(
                ("explain ", "why ", "what ", "how ", "give me ", "tell me ", "describe ")))
            or echo(question, spoken)):
        return None
    return Interruption(target, start, end, question)
