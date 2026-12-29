"""Drive the real planner, dialogue and runner with a scripted native pipe and model."""
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import agent_dynamic
import agent_web
import glide
import glide_native
from agent_autonomy import corrected_goal
from agent_policy import Refused
from agent_requests import RequestPool
from agent_runner import Runner
from agent_windows import Outcome
from agent_workflow import Workflow
from voice.interruption import recognize


class Harness:
    """Only the hosted protocol, including the terminal more=False boundary."""
    def __init__(self, mode):
        assert mode == "agent"
        self.turn = self.verified = 0
        self.steps = []

    def close(self):
        pass

    def call(self, packet, **kwargs):
        op = packet.get("op")
        if not op:
            self.limit = packet["limit"]
        else:
            assert packet["turn"] == self.turn and packet["run"] == str(id(self))
        if op in ("revise", "keep"):
            if op == "revise":
                self.steps, self.more = packet["steps"], packet["more"]
            return dict(op="execute", run=str(id(self)), turn=self.turn, verified=self.verified,
                        key=self.steps[0], remaining=len(self.steps))
        retry = False
        if op:
            assert op == "result" and packet["key"] == self.steps[0]
            retry = packet["status"] == "replaceable"
            if packet["status"] == "verified":
                self.verified += 1
                self.steps.pop(0)
            if packet["status"] == "uncertain" or not retry and not self.steps and not self.more:
                return dict(op="end", run=str(id(self)), verified=self.verified,
                            success=packet["status"] == "verified", reason=packet["status"])
        self.turn += 1
        return dict(op="plan", run=str(id(self)), turn=self.turn, verified=self.verified,
                    budget=self.limit-self.verified, retry=retry)


def search(value):
    return ("search", {"value":value})


READ = ("read", {})
OK = Outcome("verified", True)


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(glide_native, "Worker", Harness)
    runner = Runner()
    runner.browser = Mock()
    runner.browser.run.return_value = OK
    runner.mcp.tools = Mock(return_value=[])
    control = Mock(armed=True, assistant_active=True, mode="head", epoch=4, held_until=0,
                   scroll_until=0, armed_since=0, voice_since=0)
    control.hand.down = False
    control.hand.health.return_value = dict(bridge_epoch=4, bridge_active=True)
    answers, calls = [], []

    def ask(text, *, system, **kwargs):
        menu, _ = json.JSONDecoder().raw_decode(system.split("Available tools ")[1])
        ids = {row["name"]:row["id"] for row in menu}
        calls.append((text,system))
        steps = answers.pop(0)
        if callable(steps):
            steps = steps()
        return json.dumps({"steps":[{"id":ids["Browser "+name],"arguments":args}
                                    for name,args in steps]})

    monkeypatch.setattr(agent_dynamic, "ask", ask)
    with RequestPool(max_workers=1) as pool:
        d = glide.Dialogue(Event(), pool, runner=runner)
        d.live_voice = d.hands_free = d.barge_in = True
        d.limit, d.retry_limit = 4, 1

        def start(goal="search cats", local=None):
            d.session = d._session(control)
            d._start_agent(goal, glide.clock(), local)
            return d.agent

        def hear(text, target=None):
            now = glide.clock()
            result = SimpleNamespace(native=True, metrics=None, transcript_raw=text,
                                     t_stt_complete_monotonic_ms=now)
            action = recognize(result,now-700,now,target or d.interruption_target(control),"",live=True)
            return bool(action and d.barge(action,control,now))

        def drain():
            for _ in range(8):
                if not d.future:
                    return
                d.future.exception(timeout=4)
                d.update(-1,control)
            pytest.fail("planner did not settle")

        def finish():
            runner.job.result(timeout=4)
            d.update(-1,control)
            drain()

        try:
            yield SimpleNamespace(d=d, c=control, start=start, hear=hear, drain=drain, finish=finish,
                                  approve=lambda:d.update(89,control), calls=calls, answers=answers,
                                  run=runner.browser.run)
        finally:
            d.interrupt()
            runner.close()


def barrier(result):
    entered, release = Event(), Event()

    def blocked(*args):
        entered.set()
        assert release.wait(4)
        return result

    return blocked, entered, release


def test_planning_edits_do_not_wait_for_agent_lock(live):
    t = live
    blocked, entered, release = barrier([search("cats")])
    t.answers.extend([blocked,[search("birds")]])
    agent = t.start()
    try:
        assert entered.wait(4) and agent.lock.locked()
        assert not t.hear("actually I was talking to my friend")
        assert not t.hear("not really, I think so")
        assert t.hear("actually search dogs instead")
        assert t.hear("not cats, fish")
        assert "Correction received" in t.d.text
        assert t.hear("no, make it birds")
        assert agent.goal == "search cats" and not t.run.called
    finally:
        release.set()
    t.drain()
    assert t.d.agent is agent and [x[0] for x in t.calls] == ["search cats","search birds"]
    assert "birds" in t.d.proposal and "cats" not in t.d.proposal
    t.approve()
    t.finish()
    assert t.run.call_count == 1


@pytest.mark.parametrize("steps", [[READ, search("cats")], [search("cats")]])
def test_inflight_and_last_step_keep_verified_prefix(live, steps):
    t = live
    blocked, entered, release = barrier(OK)
    t.run.side_effect = blocked
    t.answers.extend([steps, [search("dogs")]])
    agent = t.start("read page then search cats" if len(steps)>1 else "search cats")
    end = t.d.agent_deadline
    t.drain()
    t.approve()
    try:
        assert entered.wait(4)
        assert t.hear("not cats, dogs")
        assert t.d.running and len(t.calls)==1 and not agent.verified
    finally:
        release.set()
    t.finish()
    assert t.d.agent is agent and agent.verified == 1 and t.d.agent_deadline == end
    assert '"status": "verified"' in t.calls[1][1] and '"remaining": 3' in t.calls[1][1]
    assert "cats" not in t.calls[1][0] and "dogs" in t.d.proposal
    t.d.update(-1,t.c)
    assert t.run.call_count == 1
    t.approve()
    t.finish()
    assert t.run.call_count == 2 and "2 steps verified" in t.d.text
    assert agent_web.arguments(t.run.call_args.args[0]) == {"value":"dogs"}


def test_correction_during_retry(live):
    t = live
    blocked, entered, release = barrier([("inspect",{})])
    t.answers.extend([[READ],blocked,[search("dogs")]])
    t.run.side_effect = [Outcome("empty", observation="empty"),OK]
    agent = t.start("read the page")
    t.drain()
    t.approve()
    t.d.runner.job.result(timeout=4)
    t.d.update(-1,t.c)
    try:
        assert entered.wait(4) and agent.retry
        assert t.hear("instead search dogs")
    finally:
        release.set()
    t.drain()
    assert not agent.retry and agent.retries==0 and "dogs" in t.d.proposal
    t.approve()
    t.finish()
    assert [c.args[0].target for c in t.run.call_args_list] == ["read","search"]


def test_private_edit_needs_both_decisions(live):
    t = live
    t.answers.extend([[search("cats")],[search("my address")]])
    t.start()
    t.d.future.result(timeout=4)  # native acknowledgement arrived, UI has not accepted it
    assert t.hear("change that to my address")
    t.drain()
    assert "Share" in t.d.proposal and len(t.calls)==1
    t.approve()
    t.drain()
    assert len(t.calls)==2 and "my address" in t.d.proposal and not t.run.called
    t.d.update(88,t.c)
    assert not t.d.agent and not t.run.called


def test_stop_discards_edits_and_late_transcript(live):
    t = live
    blocked, entered, release = barrier([search("cats")])
    t.answers.extend([blocked,[search("books")]])
    t.start()
    try:
        assert entered.wait(4)
        old = t.d.interruption_target(t.c)
        assert t.hear("actually make it dogs")
        assert t.hear("stop")
        assert t.d.agent is None
    finally:
        release.set()
    t.start("search books")
    assert not t.hear("actually search dogs instead",old)
    t.drain()
    assert "books" in t.d.proposal and not t.run.called and len(t.calls)==2


def test_fixed_plan_reports_refusal(live):
    t = live
    t.d.speaker = Mock()
    step = agent_web.make("read",{},"read page")
    agent = t.start("read page",Workflow((step,)))
    assert t.hear("actually search dogs instead")
    assert "can't be changed" in t.d.text
    t.d.speaker.say.assert_called_once()
    t.drain()
    assert agent.goal=="read page" and not t.calls and t.d.task==step


@pytest.mark.parametrize("edit", ["actually delete my files","change that to dogs"])
def test_sensitive_or_superseded_value_never_executes(live,edit):
    t = live
    t.answers.extend([[search("cats")],[search("cats")]])
    t.start()
    t.d.future.result(timeout=4)
    assert t.hear(edit)
    t.drain()
    assert not t.d.agent and not t.run.called
    if "delete" in edit:
        assert len(t.calls)==1


def test_printable_bounded_goal_and_following_steps():
    goal="Search YouTube for cats and play the first result"
    assert corrected_goal(goal,"make it dogs") == goal.replace("cats","dogs")
    for original,edit in [(goal,"make it dogs\nopen Chrome"),("search "+"a"*3990,"make it "+"b"*181),
                          ("search cats "+"x"*3988,"not cats, puppies"),(goal,"not apples, pears")]:
        with pytest.raises(Refused):
            corrected_goal(original,edit)


def test_late_transcript_replaces_staged_action_before_approval(live):
    t = live
    t.answers.extend([[search("cats")],[search("dogs")]])
    t.start()
    target = t.d.interruption_target(t.c)
    t.drain()
    assert "cats" in t.d.proposal
    assert t.hear("actually make it dogs",target)
    t.approve()  # an approval for cats cannot authorize dogs
    t.drain()
    assert not t.run.called and "dogs" in t.d.proposal


def test_terminal_receipt_before_ui_poll_and_no_replay(live):
    t = live
    t.answers.extend([[READ],[READ,search("dogs")]])
    t.start("read page then search cats")
    t.drain()
    t.approve()
    target = t.d.interruption_target(t.c)
    t.d.runner.job.result(timeout=4)
    t.d.update(-1,t.c)
    t.d.future.result(timeout=4)
    assert t.hear("not cats, dogs",target)
    t.drain()
    assert len(t.calls)==2 and "repeated" in t.d.text
    assert t.run.call_count==1 and not t.d.agent


def test_old_argument_inside_replacement_word_is_invalid(live):
    t = live
    t.answers.extend([[search("cat")],[search("cat")]])
    t.start("search cat")
    t.drain()
    assert t.hear("change that to catfish")
    t.d.update(-1,t.c)
    t.drain()
    assert t.calls[-1][0] == "search catfish" and not t.run.called and not t.d.agent


def test_review_mode_correction_waits_for_disclosure_and_stop(live):
    t = live
    t.answers.append([search("cats")])
    t.start()
    t.drain()
    t.d.review_questions = True
    assert t.hear("actually search dogs instead")
    t.drain()
    t.d.update(-1,t.c)
    assert "Share" in t.d.proposal and len(t.calls)==1
    assert t.hear("stop") and not t.d.agent and not t.run.called


def test_uncertain_effect_and_exhausted_budget_stop(live):
    t = live
    for result in (Outcome("uncertain"),OK):
        t.d.limit = 1
        t.run.return_value = result
        t.answers.append([search("cats")])
        t.start()
        t.drain()
        t.approve()
        assert t.hear("actually search dogs instead")
        t.finish()
        assert not t.d.agent
    assert len(t.calls)==t.run.call_count==2


def test_partial_transcript_cannot_commit_a_correction():
    from voice.live import LivePreview
    send = Mock()
    preview = LivePreview(None,None,send)
    preview.reset(100)
    result = SimpleNamespace(native=True,metrics=None,transcript_raw="actually search dogs",
                             t_stt_complete_monotonic_ms=900)
    preview.apply(result,SimpleNamespace(),900,("tool",object(),(4,"head")),"")
    assert not preview.stopped and all(c.args[0]!="interrupt" for c in send.call_args_list)


@pytest.mark.parametrize("phase", ["planning", "execution"])
@pytest.mark.parametrize("phrase, replacement", [
    ("search dogs instead", "dogs"),
    ("actually not cats, dogs", "dogs"),
    ("wait, make it dogs", "dogs"),
    ("not cats, dogs", "dogs"),
    ("not now, later", None),
    ("not cat, dog", None),
    ("not really, I think so", None),
    ("we should search dogs instead", None),
    ("wait, I was talking to someone", None),
    ("actually I prefer dogs", None),
])
def test_edit_phrases_at_busy_boundaries(live, phase, phrase, replacement):
    t = live
    goal = "read snow boots then search cats"
    steps = [READ, search("cats")]
    planning = phase == "planning"
    block, entered, release = barrier(steps if planning else OK)
    t.answers.append(block if planning else steps)
    agent = t.start(goal)
    if not planning:
        t.run.side_effect = block
        t.drain()
        t.approve()
    expected = goal.replace("cats", replacement or "cats")
    t.answers.append([search(replacement or "cats")])
    try:
        assert entered.wait(4)
        assert t.hear(phrase) == bool(replacement)
    finally:
        release.set()
    if planning:
        t.drain()
    else:
        t.finish()
    assert t.d.agent is agent and agent.goal == expected and not agent.pausing
    assert agent.verified == (0 if planning else 1)
    if replacement:
        assert "dogs" in t.d.proposal and "cats" not in t.d.proposal


@pytest.mark.parametrize("reply", ["continue", "actually search dogs", "stop"])
def test_unclear_edit_holds_until_voice_decision(live, reply):
    t = live
    t.answers.append([search("cats")])
    agent = t.start()
    t.drain()
    deadline = t.d.agent_deadline
    assert t.hear("actually open calculator")
    t.approve()
    t.drain()
    assert t.d.agent is agent and agent.goal == "search cats"
    assert "continue" in t.d.text.lower() and not t.d.proposal
    t.approve()
    assert not t.run.called and not t.d.future and len(t.calls) == 1
    value = "cats" if reply == "continue" else "dogs"
    t.answers.append([search(value)])
    assert t.hear(reply)
    if reply == "stop":
        assert not t.d.agent and not t.run.called
        return
    t.d.update(-1, t.c)
    t.drain()
    assert t.d.agent_deadline == deadline and value in t.d.proposal and not t.run.called
    t.approve()
    t.finish()
    assert t.run.call_count == 1


def test_failed_edit_batch_keeps_verified_state_and_private_review(live):
    t = live
    t.answers.extend([[READ, search("cats")], [search("cats")]])
    agent = t.start("read page then search cats")
    t.drain()
    t.approve()
    agent.private_history = True
    assert t.hear("not cats, dogs")
    assert t.hear("actually click the second result")
    t.finish()
    assert agent.goal == "read page then search cats" and not agent.replacements
    assert agent.verified == 1 and t.d.agent is agent
    assert t.hear("continue")
    t.d.update(-1, t.c)
    assert "Share" in t.d.proposal and len(t.calls) == 1
    t.approve()
    t.drain()
    assert "cats" in t.d.proposal and t.run.call_count == 1
    t.approve()
    t.finish()
    assert [c.args[0].target for c in t.run.call_args_list] == ["read", "search"]


def test_change_only_matching_instruction():
    goal = "search cats then click the first result and read page"
    assert corrected_goal(goal, "click the second result") == goal.replace("first", "second")
    with pytest.raises(Refused):
        corrected_goal("search cats and search birds", "make it dogs")


def test_change_click_after_search_requires_new_approval(live):
    t = live
    first = ("click", {"position": 1, "role": "result"})
    second = ("click", {"position": 2, "role": "result"})
    goal = "search cats then click the first result and read page"
    t.answers.extend([[search("cats"), first, READ], [second, READ]])
    agent = t.start(goal)
    t.drain()
    t.approve()
    assert t.hear("actually click the second result")
    t.finish()
    assert t.d.agent is agent and agent.goal == goal.replace("first", "second")
    assert t.d.proposal and agent.verified == t.run.call_count == 1
    assert agent_web.arguments(t.d.task)["position"] == 2
    assert agent.pending[1].target == "read"


def test_continue_after_unclear_edit_during_staged_retry(live):
    t = live
    inspect = ("inspect", {})
    t.answers.extend([[READ], [inspect], [inspect]])
    t.run.side_effect = [Outcome("empty", observation="empty"), OK]
    agent = t.start("read page")
    t.drain()
    t.approve()
    t.finish()
    assert agent.retry and t.d.proposal
    assert t.hear("make it dogs")
    t.d.update(-1, t.c)
    assert t.hear("continue")
    t.d.update(-1, t.c)
    t.drain()
    assert t.d.agent is agent and agent.retry and t.d.proposal
    t.approve()
    t.finish()
    assert [c.args[0].target for c in t.run.call_args_list] == ["read", "inspect"]


def test_search_edit_cannot_cross_a_second_search():
    with pytest.raises(Refused):
        corrected_goal("search cats then search for birds", "make it dogs")


def test_conversational_not_really_is_not_a_value_edit(live):
    t = live
    t.answers.append([search("really good books")])
    agent = t.start("search really good books")
    t.drain()
    assert not t.hear("not really, I think so")
    assert not agent.corrections and "really good books" in t.d.proposal


def clarify(t):
    t.answers.append([search("cats")])
    agent = t.start()
    t.drain()
    assert t.hear("actually open calculator")
    t.d.update(-1, t.c)
    assert agent.clarifying and not t.d.proposal
    return agent


@pytest.mark.parametrize("phrase", ["search dogs", "I meant dogs", "I meant search dogs"])
def test_plain_reply_only_during_clarification(live, phrase):
    t = live
    agent = clarify(t)
    for chatter in ("we should search dogs", "how are you", "open notepad", "I meant to tell you yesterday"):
        assert not t.hear(chatter)
    assert agent.clarifying and not agent.corrections
    t.answers.append([search("dogs")])
    assert t.hear(phrase)
    t.d.update(-1, t.c)
    t.drain()
    assert agent.goal == "search dogs" and not agent.clarifying
    assert "dogs" in t.d.proposal and not t.run.called
    assert not t.hear(phrase)
    t.approve()
    t.finish()
    assert t.run.call_count == 1


def test_plain_reply_requires_private_review_then_approval(live):
    t = live
    clarify(t)
    t.answers.append([search("my address")])
    assert t.hear("I meant my address")
    t.d.update(-1, t.c)
    assert "Share" in t.d.proposal and len(t.calls) == 1
    t.approve()
    t.drain()
    assert "my address" in t.d.proposal and not t.run.called


def test_clarification_timeout_starts_after_playback(live, monkeypatch):
    t = live
    now = 10000
    monkeypatch.setattr(glide, "clock", lambda: now)
    speaker = t.d.speaker = Mock()
    speaker.muted.return_value = True
    agent = clarify(t)
    now += 20000
    t.d.update(-1, t.c)
    assert t.d.agent is agent
    speaker.muted.return_value = False
    t.d.update(-1, t.c)
    now += 29999
    t.d.update(-1, t.c)
    assert t.d.agent is agent and not t.hear("I like dogs")
    now += 1
    t.d.update(-1, t.c)
    assert not t.d.agent and not agent.worker and not t.run.called
    assert "timed out" in t.d.text.lower() and "stopped" in t.d.text.lower()
    speaker.say.assert_called_with(t.d.text)


def test_clarification_respects_task_deadline_without_speech(live, monkeypatch):
    t = live
    now = 10000
    monkeypatch.setattr(glide, "clock", lambda: now)
    clarify(t)
    assert t.d.expiry == now + 30000
    t.d.agent_deadline = now + 5000
    now += 5000
    t.d.update(-1, t.c)
    assert "timed out" in t.d.text.lower() and not t.d.agent and not t.run.called


def test_hold_on_during_clarification_preserves_original(live):
    t = live
    agent = clarify(t)
    t.answers.append([search("dogs")])
    assert t.hear("hold on, search dogs")
    t.d.update(-1, t.c)
    t.drain()
    assert t.d.task_stack[-1].agent is agent and agent.goal == "search cats"
    assert "dogs" in t.d.proposal and not t.run.called


def test_late_plain_reply_cannot_change_continued_task(live):
    t = live
    agent = clarify(t)
    now = glide.clock()
    result = SimpleNamespace(native=True, metrics=None, transcript_raw="search dogs",
                             t_stt_complete_monotonic_ms=now)
    reply = recognize(result, now-700, now, t.d.interruption_target(t.c), "", live=True)
    assert reply and t.hear("continue")
    assert not t.d.barge(reply, t.c, now)
    assert not agent.corrections
