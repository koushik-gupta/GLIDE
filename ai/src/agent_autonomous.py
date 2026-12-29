"""One opt-in voice task over a private, bounded, bidirectional native pipe."""
import json
from threading import Event, Lock
from time import monotonic

from agent_desktop import WindowsDesktop, approve_and_execute
from agent_policy import Refused
from agent_privacy import excluded
import glide_native
import glide_assistant


def configuration():
    if glide_assistant.routing().provider != "openai":
        raise Refused("Autonomous mode requires GLIDE_PROVIDER=openai and a vision model.")
    key, model = glide_assistant.settings()
    return key, model


class DesktopSession:
    def __init__(self, goal, limit, seconds, authorized, review=False):
        self.goal, self.limit, self.seconds = goal, limit, seconds
        self.deadline = monotonic() + seconds
        self.authorized, self.review = authorized, review
        self.stop, self.lock = Event(), Lock()
        self.revision, self.paused, self.edits = 0, False, []
        self.disclosed = -1
        self.proc = self.desktop = self.frame = None
        self.progress = "Autonomous mode · awaiting consent"
        self.steps = 0

    def cancel(self):
        self.stop.set()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        self.dismiss()

    def dismiss(self):
        if self.desktop:
            try:
                self.desktop.dismiss()
            except Exception:
                pass

    def steer(self, *, edit="", paused=None):
        with self.lock:
            if edit:
                self.edits.append(edit)
            if paused is not None:
                self.paused = paused
            self.revision += 1
        self.dismiss()

    def valid(self, revision):
        return (not self.stop.is_set() and not self.paused and revision == self.revision
                and monotonic() < self.deadline and self.authorized()
                and not self.stop.is_set() and self.revision == revision and monotonic() < self.deadline)

    def state(self):
        with self.lock:
            return dict(revision=self.revision, paused=self.paused, edits=list(self.edits),
                        stop=self.stop.is_set())

    def answer(self, packet):
        state = self.state()
        rev = state["revision"]
        op = packet.get("op")
        if op == "action" and (state["paused"] or state["stop"]):
            self.frame = None
            return dict(stale=True)
        if op == "poll" or state["paused"] or state["stop"]:
            return state
        if not self.valid(rev):
            raise Refused("Task no longer authorized.")
        if op == "observe":
            self.frame = None
            request = [self.goal, *state["edits"]]
            if excluded(*request):
                raise Refused("Protected request blocked.")
            if self.disclosed != rev or self.review:
                self.progress = "Review screen sharing"
                consent = self.desktop.confirm(
                    "OpenAI will receive your request, foreground window text and images on each step. "
                    "Images may include sensitive information. Close private content first.\n\n"
                    + json.dumps(request, ensure_ascii=True) + "\n\nAllow screen sharing for this task?")
                if not self.valid(rev):
                    return self.state()
                if not consent:
                    raise Refused("Screen sharing declined.")
                self.disclosed = rev
            self.progress = f"Inspecting screen · {self.steps}/{self.limit}"
            frame = self.desktop.capture()
            data = frame.packet()
            if not self.valid(rev):
                return self.state()
            self.frame = frame
            self.progress = f"Planning from screen · {self.steps}/{self.limit}"
            return dict(state, goal=self.goal, **data)
        if op != "action" or self.frame is None or self.steps >= self.limit:
            raise Refused("Action outside the task budget.")
        frame, self.frame = self.frame, None
        if packet.get("revision") != rev or self.disclosed != rev:
            return dict(stale=True)
        self.progress = f"Review input · step {self.steps+1}/{self.limit}"
        receipt = approve_and_execute(self.desktop, frame, packet["tool"], packet["args"],
                                      lambda: self.valid(rev), json.dumps([self.goal, *state["edits"]]))
        if not receipt.get("stale"):
            self.steps += 1
        return receipt

    def run(self):
        started = monotonic()
        try:
            import comtypes
            comtypes.CoInitialize()
            try:
                return self._drive()
            finally:
                self.desktop = self.frame = None
                comtypes.CoUninitialize()
        except Refused as exc:
            return str(exc)
        except Exception:
            return "Autonomous task stopped. Check the provider, screen access and native build."
        finally:
            if self.proc:
                self.cancel()
                self.proc.wait(timeout=2)
                self.proc.stdin.close()
                self.proc.stdout.close()
            print(json.dumps(dict(event="autonomous_timing", steps=self.steps,
                                  elapsed_ms=round((monotonic()-started)*1000))))

    def _drive(self):
        key, model = configuration()
        self.desktop = WindowsDesktop()
        self.proc = glide_native.spawn("autonomous")
        first = True
        while not self.stop.is_set() and monotonic() < self.deadline and self.authorized():
            raw = self.proc.stdout.readline(65537)
            if not raw.endswith(b"\n") or len(raw) > 65536:
                raise Refused("Native task stopped. Check the provider and build.")
            packet = json.loads(raw)
            if first:
                if packet != {"ready": 1}:
                    raise Refused("Unexpected desktop protocol.")
                # Explicit setting enables the worker. No goal or screen is sent until consent.
                reply = dict(key=key, model=model, seconds=self.seconds, limit=self.limit, consent=True)
                first = False
            elif packet.get("op") == "end":
                if packet.get("success") is True and self.steps == packet.get("steps") and self.steps:
                    return f"Screen verified after {self.steps} actions."
                return "Stopped without verified completion."
            else:
                reply = self.answer(packet)
            payload = json.dumps(reply, ensure_ascii=True, allow_nan=False).encode() + b"\n"
            if len(payload) > 4194304:
                raise Refused("Observation too large.")
            if self.stop.is_set() or monotonic() >= self.deadline or not self.authorized():
                break
            if "image" in reply and reply["revision"] != self.revision:
                # Steering overtook image encoding. Drop the obsolete screen before transfer.
                self.frame = None
                payload = json.dumps(self.state()).encode() + b"\n"
            self.proc.stdin.write(payload)
            self.proc.stdin.flush()
        return "Autonomous task stopped."
