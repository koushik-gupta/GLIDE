"""Host the native agent on GLIDE's permission, provider and tool boundaries."""
from dataclasses import dataclass
from threading import Event, Lock

import agent_dynamic
import agent_requests
import glide_native
from agent_execution import fingerprint
from agent_policy import Refused
from agent_windows import Outcome
from agent_workflow import Workflow
from glide_assistant import AssistantError
from voice.intent import Reply


@dataclass(frozen=True)
class End:
    success: bool
    message: str


def describe(step):
    # App paths, result text, page instructions and window titles never enter a turn.
    return dict(tool=step.tool, target=step.target, arguments=step.query)


class Agent:
    def __init__(self, goal, runner, limit, retries, local=None):
        self.local = local
        self.goal, self.runner = goal, runner
        self.limit, self.retries = limit, retries
        self.worker = self.run = None
        self.stop = Event()
        self.lock = Lock()
        self.pending = ()
        self.history = []
        self.results = []
        self.verified = self.turn = 0
        self.more = self.unchanged = False
        self.retry = None
        self.message = ""

    def context(self):
        return dict(attempts=self.history, pending=list(map(describe, self.pending)),
                    more=self.more, remaining=self.limit-self.verified)

    def keep(self, menu):
        if self.retry or not self.pending:
            raise ValueError()
        for step in self.pending:
            if not any((step.tool == "mcp" and step.target == name if bound is None else
                        (step.tool, step.target) == bound[:2] and
                        (not step.app or step.app in bound[2])) for name, _, bound in menu):
                raise ValueError()
        return Workflow(self.pending, reviewed=True, goal=self.goal)

    def close(self):
        self.stop.set()
        # A running request releases its own pipe in finally.
        if self.lock.acquire(False):
            try:
                self._dispose()
            finally:
                self.lock.release()

    def _dispose(self):
        if self.worker:
            worker, self.worker = self.worker, None
            worker.close()

    def valid(self):
        token = agent_requests.current.get()
        return not (self.stop.is_set() or self.runner.closed or (token and token.cancelled))

    def exchange(self, **packet):
        if not self.valid():
            raise Refused("Agent cancelled.")
        reply = self.worker.call(packet, valid=self.valid, timeout=8)
        if self.run is None:
            self.run = reply.get("run")
        if not self.run or type(self.run) is not str or reply.get("run") != self.run:
            raise ValueError()
        if type(reply.get("verified")) is not int or reply["verified"] != self.verified:
            raise ValueError()
        return reply

    def receipt(self, result):
        step = self.pending[0]
        self.message = result.message if type(result) is Outcome else str(result)
        self.retry = None
        status = "uncertain"
        if type(result) is Outcome:
            if result.verified is True:
                status = "verified"
                self.verified += 1
                self.pending = self.pending[1:]
                self.results.append(result.message[:900])
            elif self.retries and ((step.observation_only and result.observation in ("empty", "unavailable"))
                                   or (step.tool == "focus" and result.missing_window is True)):
                self.retry = step
                self.retries -= 1
                status = "replaceable"
        code = status
        if self.retry:
            code = "missing_window" if result.missing_window else result.observation
        entry = dict(**describe(step), status=code)
        if status == "verified" and result.observation in ("observed", "matched", "tab_reused", "tab_opened"):
            entry["evidence"] = result.observation
        self.history.append(entry)
        return self.exchange(op="result", run=self.run, turn=self.turn,
                             key=fingerprint(step), tool=step.tool, status=status)

    def advance(self, result=None):
        with self.lock:
            try:
                if not self.valid():
                    raise Refused("Agent cancelled.")
                if self.worker is None:
                    self.worker = glide_native.Worker("agent")
                    event = self.exchange(goal=self.goal, limit=self.limit, local=self.local is not None)
                else:
                    event = self.receipt(result)
                if event.get("op") == "end":
                    return self.finish(event)
                self.turn += 1
                budget = self.limit-self.verified
                if event != dict(op="plan", run=self.run, turn=self.turn, budget=budget,
                                 verified=self.verified, retry=bool(self.retry)) or budget <= 0:
                    raise ValueError()
                previous_more = self.more
                if self.local is None:
                    proposal = agent_dynamic.plan(self.goal, budget, self.runner, turn=self)
                elif not self.history:
                    proposal = self.local
                elif self.retry:
                    proposal = Workflow(self.pending).recover_focus(0, budget)
                else:
                    proposal = Workflow(self.pending, reviewed=self.local.reviewed)

                if proposal is None or type(proposal) is Reply:
                    answer = type(proposal) is Reply
                    end = self.exchange(op="answer" if answer else "stop", run=self.run, turn=self.turn)
                    if end.get("op") != "end" or end.get("success") is not answer:
                        raise ValueError()
                    self.stop.set()
                    return proposal if answer else self.finish(end)
                steps = proposal.check(budget).steps
                if self.retry:
                    # A recovery is allowed to substitute only the failed operation.
                    alternative = steps[0]
                    if (steps[1:] != self.pending[1:] or self.more != previous_more or
                            (self.retry.observation_only and not alternative.observation_only) or
                            (self.retry.tool == "focus" and (alternative.tool != "open" or
                             alternative.target != self.retry.target or alternative.app != self.retry.app))):
                        raise Refused("Recovery changed the original task.")
                if any(step.tool == "uia" and not step.automatic for step in steps) and (
                        self.history or self.more or len(steps) != 1):
                    raise Refused("Request the control change separately.")
                self.unchanged = steps == self.pending and previous_more == self.more
                self.pending = steps
                packet = (dict(op="keep") if self.unchanged else
                          dict(op="revise", steps=list(map(fingerprint, steps)), more=self.more))
                ack = self.exchange(run=self.run, turn=self.turn, **packet)
                if ack != dict(op="execute", run=self.run, turn=self.turn,
                               verified=self.verified, key=fingerprint(steps[0]), remaining=len(steps)):
                    raise ValueError()
                return proposal
            except (AssistantError, Refused):
                self.stop.set()
                raise
            except Exception:
                self.stop.set()
                raise AssistantError("Native agent stopped. Check the result before retrying.") from None
            finally:
                if not self.valid():
                    self._dispose()

    def finish(self, event):
        self.stop.set()
        if event.get("success") is True:
            if self.pending or self.more or not self.verified or event.get("reason") != "verified":
                raise ValueError()
            return End(True, "\n".join(self.results)[:3000])
        reason = {"limit": "Step limit reached.", "blocked": "No safe next step.",
                  "uncertain": self.message}.get(event.get("reason"), "Agent stopped.")
        return End(False, "\n".join([*self.results, reason])[-3000:])
