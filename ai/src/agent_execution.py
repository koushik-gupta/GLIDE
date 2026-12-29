"""Bind one approved GLIDE workflow to one native task record."""
from hashlib import sha256

import glide_native
from agent_policy import Refused


def fingerprint(step):
    return sha256(repr(step).encode("utf-8")).hexdigest()


class Execution:
    def __init__(self, workflow, session, retries):
        self.steps = workflow.steps
        self.session = session
        self.retries = retries
        self.index = 0
        self.worker = self.run = None
        self.replacement = None
        self.closed = False

    def close(self):
        self.closed = True
        if self.worker:
            worker, self.worker = self.worker, None
            worker.close()

    def exchange(self, step, valid, op, **fields):
        packet = dict(run=self.run, seq=self.index + 1, key=fingerprint(step),
                      epoch=self.session[0], op=op, **fields)
        reply = self.worker.call(packet, valid=valid)
        count = self.index + int(fields.get("status") == "verified")
        expected = {k: packet[k] for k in ("run", "seq", "key", "op")}
        expected.update(verified=count, remaining=len(self.steps) - count)
        if (reply != expected or any(type(reply[k]) is not type(v) for k, v in expected.items())
                or not valid()):
            raise Refused("Native task acknowledgement mismatch. Stopped.")

    def dispatch(self, step, valid):
        if self.closed or not valid():
            raise Refused("Task expired.")
        if self.replacement:
            if not self.replacement(step):
                raise Refused("Replacement outside the approved task.")
            self.replacement = None
        elif self.steps[self.index] != step:
            raise Refused("Task step changed.")
        if self.worker is None:
            self.worker = glide_native.Worker("execution")
            reply = self.worker.call(dict(op="begin", steps=list(map(fingerprint, self.steps)),
                                          epoch=self.session[0], retries=self.retries), valid=valid)
            self.run = reply.get("run")
            if type(self.run) is not str or not self.run:
                raise Refused("Invalid native task.")
        self.exchange(step, valid, "dispatch", tool=step.tool, ready=valid())

    def result(self, step, outcome, valid):
        status = "uncertain"
        if outcome.verified is True:
            status = "verified"
        elif self.retries > 0:
            if step.tool == "mcp" and outcome.observation in ("empty", "unavailable"):
                self.replacement = lambda other: other.tool == step.tool and other != step
            elif step.tool == "focus" and outcome.missing_window is True:
                self.replacement = lambda other: (other.tool == "open" and other.target == step.target
                                                  and other.app == step.app)
            if self.replacement:
                self.retries -= 1
                status = "replaceable"
        self.exchange(step, valid, "result", status=status)
        if status == "verified":
            self.index += 1
        if status == "uncertain" or self.index == len(self.steps):
            self.close()
