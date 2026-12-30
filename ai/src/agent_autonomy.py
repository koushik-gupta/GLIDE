"""Host the native agent on GLIDE's permission, provider and tool boundaries."""
from dataclasses import dataclass
import re
import unicodedata
from threading import Event, Lock

import agent_dynamic
import agent_requests
from agent_execution import fingerprint
from agent_policy import Refused, SENSITIVE
from agent_windows import Outcome
from agent_workflow import NEGATED, Workflow, classify
from glide_assistant import AssistantError
from voice.intent import Reply


@dataclass(frozen=True)
class End:
    success: bool
    message: str


def describe(step):
    # App paths, result text, page instructions and window titles never enter a turn.
    return dict(tool=step.tool, target=step.target, arguments=step.query)


# A parked planning turn has no permission to execute or contact the provider.
CORRECT = object()


class Unclear(Refused):
    """A safe edit with no unique target in the current task."""


def literal(value):
    return re.compile(r"(?<!\w)" + re.escape(value) + r"(?!\w)", re.I)


def corrected_goal(goal, edit, replacements=None, *, retry=False):
    """Replace a literal or a search argument, never append competing instructions."""
    if not edit.isprintable() or not goal.isprintable():
        raise Refused("Invalid correction. Task stopped.")
    edit = unicodedata.normalize("NFKC", edit).replace("’", "'").strip()
    if not edit or not edit.isprintable() or len(edit) > 180 or SENSITIVE.search(edit):
        raise Refused("Unsafe correction. Task stopped.")
    pair = re.fullmatch(r"not +([^,]+), *([^,]+)", edit, re.I)
    pair = pair.groups() if pair else None
    value = re.fullmatch(r"(?:make it|change that to) +(.+)", edit, re.I)
    search = re.fullmatch(r"(?:search|look up|find) +(?:for +)?(.+)", edit, re.I)
    clauses = re.split(r"(,? +(?:and then|then|and) +|, +)", goal, flags=re.I)
    if value or search:
        # Retain an explicit destination and later clauses when replacing a query.
        query = re.compile(r"\b(?:search|look up|find) +(?:(?:.+? +)?for +)?"
                           r"(.+?)(?= +(?:on|in) +|[.!?]?$)", re.I)
        matches = [m[1] for clause in clauses[::2] if (m := query.search(clause))]
        if len(matches) == 1 and (value or not re.search(r"\b(?:on|in|for|then|and)\b", search[1], re.I)):
            pair = (matches[0], (value or search)[1])
        elif value or len(matches) > 1:
            raise Unclear("I couldn't identify a single search to change.")
    if pair:
        old, new = (part.strip() for part in pair)
        # Repeated "not X, Y" edits can still refer to the original X.
        if replacements is not None:
            original = old.casefold()
            old = replacements.get(original, old)
            for key, current in replacements.items():
                if current.casefold() == old.casefold():
                    replacements[key] = new
            replacements[original] = new
        goal, count = literal(old).subn(lambda _: new, goal)
        if not old or not new or count != 1:
            raise Unclear("I couldn't identify a single value to change.")
    else:
        # Replace only a uniquely matching instruction, preserving its neighbours.
        verb = edit.split()[0]
        targets = [i for i in range(0, len(clauses), 2) if literal(verb).match(clauses[i])]
        if len(targets) == 1:
            clauses[targets[0]] = edit
            goal = "".join(clauses)
        elif retry and len(clauses) == 1 and search:
            # A failed single read can be redirected to an explicit search.
            goal = edit
        else:
            raise Unclear("Is that a new task? Say hold on followed by the new request.")
    goal = unicodedata.normalize("NFKC", goal).strip()
    if not goal or not goal.isprintable() or len(goal) > 4000 or NEGATED.search(goal) or SENSITIVE.search(goal):
        raise Refused("Invalid correction. Task stopped.")
    return goal


class Agent:
    def __init__(self, goal, runner, limit, retries, local=None):
        self.timing = None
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
        self.corrections = []
        self.replacements = {}
        self.corrected = self.at_plan = self.private_history = False
        self.offset = 0
        self.attempted = set()
        self.pausing = self.resumed = self.clarifying = False

    def resume(self):
        """Transfer only task state. Never reuse a worker, turn, approval or voice target."""
        if not self.stop.is_set() or self.worker or not 0 <= self.verified < self.limit:
            raise Refused("Paused task unavailable or out of steps.")
        fresh = Agent(self.goal, self.runner, self.limit, self.retries, self.local)
        fresh.verified = fresh.offset = self.verified
        fresh.history, fresh.results = self.history.copy(), self.results.copy()
        fresh.attempted = self.attempted.copy()
        fresh.corrected, fresh.private_history = self.corrected, self.private_history
        fresh.replacements = self.replacements.copy()
        fresh.resumed = True
        # Only a fixed sequence or a constrained repair needs the original suffix.
        if self.local or self.retry:
            fresh.pending, fresh.retry, fresh.more = self.pending, self.retry, self.more
        return fresh

    def revise(self):
        # The dialogue thread drains only after the planner future returns.
        from voice.questions import requires_disclosure_review
        edits, self.corrections = self.corrections, []
        if self.history:
            self.private_history |= requires_disclosure_review(self.goal)
        review = self.private_history or requires_disclosure_review(self.goal)
        goal, replacements = self.goal, self.replacements.copy()
        for edit in edits:
            goal = corrected_goal(goal, edit, replacements, retry=bool(self.retry))
            review |= requires_disclosure_review(edit) or requires_disclosure_review(goal)
        classify(goal, self.limit, self.runner.catalog, browser=self.runner.browser is not None)
        self.goal, self.replacements = goal, replacements
        self.corrected = True
        self.pending = ()
        self.retry = None
        self.more = self.unchanged = False
        return review

    def context(self):
        state = dict(attempts=self.history, pending=list(map(describe, self.pending)),
                     more=self.more, remaining=self.limit-self.verified)
        if self.resumed and self.turn == 1:
            state["resumed"] = "Desktop may have changed. Replan only unfinished work."
        return state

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
        self.corrections = []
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
        if type(reply.get("verified")) is not int or reply["verified"] != self.verified - self.offset:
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
        self.attempted.add(fingerprint(step))
        return self.exchange(op="result", run=self.run, turn=self.turn,
                             key=fingerprint(step), tool=step.tool, status=status)

    def advance(self, result=None):
        with self.lock:
            try:
                if not self.valid():
                    raise Refused("Agent cancelled.")
                budget = self.limit-self.verified
                if result is CORRECT and not self.at_plan:
                    # The previous run ended or already acknowledged an unstarted
                    # proposal. Continue with its remaining budget and history.
                    self._dispose()
                    self.run, self.turn, self.offset = None, 0, self.verified
                if not self.at_plan:
                    if self.worker is None:
                        raise Refused("No active native task.")
                    if self.run is None:
                        event = self.exchange(goal=self.goal, limit=budget, local=self.local is not None)
                    else:
                        event = self.receipt(result)
                    budget = self.limit-self.verified
                    if event.get("op") == "end":
                        return self.finish(event)
                    self.turn += 1
                    # A resumed repair still has Python's constrained replacement
                    # check below, but a new native run starts without a retry flag.
                    retry = bool(self.retry) and self.turn > 1
                    if event != dict(op="plan", run=self.run, turn=self.turn, budget=budget,
                                     verified=self.verified-self.offset, retry=retry) or budget <= 0:
                        raise ValueError()
                    self.at_plan = True
                if self.pausing or self.corrections:
                    return CORRECT
                previous_more = self.more
                if self.local is None:
                    try:
                        args = self.goal, budget, self.runner
                        proposal = (self.timing.measure(agent_dynamic.plan, *args, turn=self)
                                    if self.timing else agent_dynamic.plan(*args, turn=self))
                    except AssistantError:
                        if (self.pausing or self.corrections) and self.valid():
                            return CORRECT
                        raise
                    if self.pausing or self.corrections:
                        return CORRECT
                elif not self.history:
                    proposal = self.local
                elif self.retry:
                    proposal = Workflow(self.pending).recover_focus(0, budget)
                else:
                    proposal = Workflow(self.pending, reviewed=self.local.reviewed)

                self.at_plan = False
                if proposal is None or type(proposal) is Reply:
                    answer = type(proposal) is Reply
                    end = self.exchange(op="answer" if answer else "stop", run=self.run, turn=self.turn)
                    if end.get("op") != "end" or end.get("success") is not answer:
                        raise ValueError()
                    if answer:
                        self._dispose()
                        return proposal
                    return self.finish(end)
                steps = proposal.check(budget).steps
                if any(fingerprint(step) in self.attempted for step in steps):
                    raise Refused("A previous step would be repeated. Task stopped.")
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
                self.unchanged = (result is not CORRECT and steps == self.pending and previous_more == self.more
                                  and not (self.resumed and self.turn == 1))
                self.pending = steps
                packet = (dict(op="keep") if self.unchanged else
                          dict(op="revise", steps=list(map(fingerprint, steps)), more=self.more))
                ack = self.exchange(run=self.run, turn=self.turn, **packet)
                if ack != dict(op="execute", run=self.run, turn=self.turn,
                               verified=self.verified-self.offset, key=fingerprint(steps[0]), remaining=len(steps)):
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
        if event.get("success") is True:
            if self.pending or self.more or not self.verified or event.get("reason") != "verified":
                raise ValueError()
            self._dispose()
            return End(True, "\n".join(self.results)[:3000])
        self.stop.set()
        reason = {"limit": "Step limit reached.", "blocked": "No safe next step.",
                  "uncertain": self.message}.get(event.get("reason"), "Agent stopped.")
        return End(False, "\n".join([*self.results, reason])[-3000:])
