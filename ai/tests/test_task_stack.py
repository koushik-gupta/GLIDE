"""Use the same event-driven hosted worker and planner as the correction tests."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import glide
from agent_policy import Refused
from agent_web import make
from agent_windows import Outcome
from agent_workflow import Workflow
from test_agent_correction import live, barrier, OK, READ, search
from voice.handsfree import TurnFilter


def say(t, phrase):
    t.d.session = t.d._session(t.c)
    t.d.review(phrase, t.c)


def park(t, value="cats", phrase="pause"):
    t.answers.append([search(value)])
    agent = t.start("search " + value)
    t.drain()
    assert t.hear(phrase)
    t.d.update(-1, t.c)
    assert not t.d.agent and t.d.task_stack[-1].agent is agent
    return agent


def test_wait_for_verified_boundary_and_resume(live):
    t = live
    blocked, entered, release = barrier(OK)
    t.run.side_effect = blocked
    t.answers.extend([[READ, search("cats")], [search("cats")]])
    agent = t.start("read page then search cats")
    t.drain()
    worker = agent.worker
    worker.close = Mock()
    t.approve()
    try:
        assert entered.wait(4)
        assert t.hear("hold on")
        t.d.update(-1,t.c)
        assert t.d.running and not t.d.task_stack and not worker.close.called
    finally:
        release.set()
    t.finish()
    worker.close.assert_called_once()
    assert t.c.release.called and not agent.worker and agent.verified == 1
    t.c.client.release_all.assert_called_once_with(timeout=.35)
    assert "paused" in t.d.text and len(t.calls)==1
    assert len(agent.attempted)==1 and agent.history[0]["status"]=="verified"
    t.d.pending_permission = Mock()
    say(t,"go back to what you were doing")
    t.drain()
    resumed = t.d.agent
    assert resumed is not agent and resumed.offset==resumed.verified==1
    assert resumed.worker.limit==3 and resumed.history==agent.history
    assert t.d.proposal and not t.d.pending_permission and t.run.call_count==1
    t.approve()
    t.finish()
    assert [call.args[0].target for call in t.run.call_args_list]==["read","search"]
    assert "2 steps verified" in t.d.text


def test_edit_before_direct_interrupt_stays_with_original(live):
    t = live
    t.answers.extend([[READ, search("cats")],[search("birds")],[search("dogs")]])
    first = t.start("read page then search cats")
    t.drain()
    t.approve()
    assert t.hear("actually search dogs instead")
    assert t.hear("hold on, search birds")
    t.finish()
    assert first.goal.endswith("search dogs") and first.verified==1
    assert not first.corrections and not t.d.history
    assert t.calls[1][0]=="search birds" and "dogs" not in t.calls[1][1]
    assert "birds" in t.d.proposal and "dogs" not in t.d.proposal
    t.approve()
    t.finish()
    assert len(t.d.task_stack)==1 and not t.d.running
    say(t,"continue")
    t.drain()
    assert "dogs" in t.d.proposal and "birds" not in t.calls[-1][1]
    assert t.d.agent.verified==1 and not t.d.task_stack


def test_pause_while_provider_busy_and_review_again(live):
    t = live
    slow, entered, release = barrier([search("cats")])
    t.answers.extend([slow,[search("cats")]])
    agent = t.start()
    try:
        assert entered.wait(4)
        agent.private_history = True
        assert t.hear("wait")
    finally:
        release.set()
    t.drain()
    assert not t.d.proposal and not agent.worker
    say(t,"resume")
    assert "Share" in t.d.proposal and len(t.calls)==1
    t.approve()
    t.drain()
    assert "cats" in t.d.proposal and not t.run.called
    t.approve()
    t.finish()
    assert t.run.call_count==1


def test_depth_lifo_and_foreground_stop(live):
    t = live
    for value in ("cats","dogs","birds"):
        park(t,value)
    assert "3 tasks paused" in t.d.text
    t.answers.append([search("fish")])
    active = t.start("search fish")
    t.drain()
    assert t.hear("pause and open calculator")
    assert "cannot pause" in t.d.text.lower()
    assert t.d.agent is active and len(t.d.task_stack)==3 and not t.d.pause_after_step
    assert t.hear("stop") and "resume" in t.d.text.lower()
    for value in ("birds","dogs","cats"):
        t.answers.append([search(value)])
        say(t,"resume task")
        t.drain()
        assert t.d.agent.goal=="search "+value
        assert t.hear("stop")
    assert not t.d.task_stack


@pytest.mark.parametrize("phrase", ["stop everything","cancel all","stop"])
def test_cancel_stack(live, phrase):
    t = live
    park(t)
    if phrase=="stop":
        say(t,phrase)
    else:
        t.answers.append([search("dogs")])
        agent=t.start("search dogs")
        t.drain()
        assert t.hear("actually search birds instead")
        assert t.hear(phrase)
        assert not agent.corrections and not t.d.agent
    assert not t.d.task_stack and not t.run.called


def test_ttl_and_exhausted_budget(live):
    t = live
    park(t)
    t.d.task_stack[0]=replace(t.d.task_stack[0],paused_at=glide.clock()-600001)
    say(t,"resume")
    assert "expired" in t.d.text and not t.d.agent
    agent=park(t)
    agent.verified=agent.limit
    say(t,"resume")
    assert "out of steps" in t.d.text and not t.d.agent and not t.run.called


def test_local_suffix_asks_again_without_model(live):
    t = live
    steps=(make("read",{},"read"),make("inspect",{},"inspect"))
    t.start("read and inspect",Workflow(steps))
    t.drain()
    t.approve()
    assert t.hear("pause")
    t.finish()
    say(t,"resume")
    t.drain()
    assert t.d.proposal and t.d.task==steps[1] and not t.calls
    t.approve()
    t.finish()
    assert [c.args[0] for c in t.run.call_args_list]==list(steps)


def test_failed_boundary_and_bad_correction(live):
    t = live
    t.answers.append([READ,search("cats")])
    agent = t.start("read page then search cats")
    t.drain()
    t.run.return_value = Outcome("uncertain")
    t.approve()
    assert t.hear("pause and search dogs")
    t.finish()
    assert not t.d.agent and not t.d.task_stack and len(t.calls)==1
    agent.corrections.append("delete files")
    old = agent.corrections
    with pytest.raises(Refused):
        agent.revise()
    assert not agent.corrections and agent.corrections is not old


def test_replay_rejected_on_resume(live):
    t = live
    t.answers.extend([[READ,search("cats")],[READ]])
    t.start("read page then search cats")
    t.drain()
    t.approve()
    assert t.hear("pause")
    t.finish()
    say(t,"resume")
    t.drain()
    assert "repeated" in t.d.text and not t.d.agent and t.run.call_count==1


def test_explicit_side_request_uses_disclosure_gate(live):
    t = live
    t.answers.append([search("cats")])
    t.start()
    t.drain()
    assert not t.hear("I told him to search dogs")
    assert t.hear("pause and search my address")
    t.d.update(-1,t.c)
    assert t.d.draft=="search my address" and len(t.calls)==1
    assert t.hear("stop") and not t.d.draft and len(t.d.task_stack)==1


@pytest.mark.parametrize("phrase",["resume","continue","go back to what you were doing","cancel all","stop everything","stop"])
def test_idle_final_overrides_media_only_with_stack(live,phrase):
    t=live
    park(t)
    now=glide.clock()
    result=SimpleNamespace(native=True,metrics=None,transcript_raw=phrase,t_stt_complete_monotonic_ms=now)
    turn=TurnFilter().accept(result,now-500,now,paused=True)
    t.d.ambient_ready=True
    t.answers.append([search("cats")])
    media=Mock()
    assert t.d.ambient(turn,t.c,media,now)
    media.submit.assert_not_called()
    assert not t.d.task_stack
    if phrase in ("resume","continue","go back to what you were doing"):
        t.drain()
        assert t.d.agent and "cats" in t.d.proposal
    else:
        assert not t.d.agent


def test_private_step_review_pauses_before_next_call(live):
    t=live
    t.answers.extend([[READ,search("cats")],[search("cats")]])
    agent=t.start("read page then search cats")
    t.drain()
    t.d.review_questions=True
    t.approve()
    t.finish()
    assert t.d.agent_result and t.hear("pause")
    t.d.update(-1,t.c)
    t.drain()
    assert agent.verified==1 and len(t.calls)==1 and not t.d.agent
    say(t,"resume")
    assert "Share" in t.d.proposal and len(t.calls)==1
    t.approve()
    t.drain()
    assert "cats" in t.d.proposal and t.run.call_count==1


def test_pause_during_retry_keeps_repair_constraints(live):
    t=live
    slow, entered, release = barrier([("inspect",{})])
    t.answers.extend([[READ],slow,[search("dogs")]])
    t.run.return_value=Outcome("empty",observation="empty")
    t.start("read page about dogs")
    t.drain()
    t.approve()
    t.d.runner.job.result(timeout=4)
    t.d.update(-1,t.c)
    try:
        assert entered.wait(4) and t.hear("pause")
    finally:
        release.set()
    t.drain()
    say(t,"resume")
    t.drain()
    assert "Recovery changed" in t.d.text and t.run.call_count==1


def test_unconfirmed_release_blocks_side_request(live):
    t=live
    t.c.client.release_all.return_value=False
    t.answers.append([search("cats")])
    agent=t.start()
    t.drain()
    assert t.hear("pause and search dogs")
    t.d.update(-1,t.c)
    assert "release unconfirmed" in t.d.text
    assert not agent.worker and not t.d.agent and not t.d.task_stack and len(t.calls)==1


@pytest.mark.parametrize("phrase", ["wait", "hold on"])
@pytest.mark.parametrize("inflight", [False, True])
def test_full_stack_halts_foreground_at_boundary(live, phrase, inflight):
    t = live
    for value in ("cats", "dogs", "birds"):
        park(t, value)
    saved = list(t.d.task_stack)
    t.answers.append([READ, search("fish")])
    agent = t.start("read page then search fish")
    t.drain()
    if inflight:
        t.approve()
        t.d.runner.job.result(timeout=4)
    assert t.hear(phrase)
    t.approve()
    t.drain()
    assert t.d.task_stack == saved and "three" in t.d.text.lower()
    assert not t.d.agent and not t.d.running and not agent.worker
    assert t.run.call_count == agent.verified == int(inflight)


def test_unclear_edit_before_pause_keeps_original(live):
    t = live
    t.answers.append([search("cats")])
    agent = t.start()
    t.drain()
    assert t.hear("actually open calculator")
    assert t.hear("pause")
    t.d.update(-1, t.c)
    assert t.d.task_stack[-1].agent is agent and agent.goal == "search cats"
    assert "unclear" in t.d.text.lower() and not t.run.called


@pytest.mark.parametrize("phrase", ["wait", "hold on"])
def test_full_stack_halts_staged_local_workflow(live, phrase):
    t = live
    for value in ("cats", "dogs", "birds"):
        park(t, value)
    saved = list(t.d.task_stack)
    t.d.session = t.d._session(t.c)
    t.d._stage(Workflow((make("read", {}, "read"),)), glide.clock())
    assert t.hear(phrase)
    t.approve()
    assert t.d.task_stack == saved and "three" in t.d.text.lower()
    assert not t.d.running and not t.d.task and not t.run.called
