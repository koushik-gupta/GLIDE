"""Drive the real preview, final filter, approval gate and tool worker without a microphone."""
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import agent_dynamic
import agent_runner
import agent_windows
import glide
from agent_policy import Plan, Refused
from agent_web import make
from agent_workflow import Workflow
from test_agent_correction import live, barrier, OK, search
from test_task_stack import park, say
from tool_latency import turns
from voice import session_log
from voice.handsfree import TurnFilter
from voice.live import LivePreview

OPEN = "Hey Glide, open Chrome"


@pytest.fixture
def speech(live, monkeypatch):
    t = live
    t.now = 2100
    for module, name in ((glide, "clock"), (session_log, "clock")):
        monkeypatch.setattr(module, name, lambda: t.now)
    t.d.ambient_ready = True
    t.warm = Mock()
    t.launch = Mock(return_value=OK)
    monkeypatch.setattr(agent_windows, "executable", t.warm)
    monkeypatch.setattr(agent_runner, "perform", t.launch)

    def send(kind, *data):
        if kind == "prepare_launch":
            t.d.prepare_launch(*data, t.c, t.now)
        elif kind == "discard_launch":
            t.d.discard_launch(*data)

    preview = LivePreview(None, None, send)
    preview.reset(1000)

    def result(text):
        return SimpleNamespace(metrics=None, native=True, transcript_raw=text,
                               t_stt_complete_monotonic_ms=t.now)

    def final(text):
        turn = TurnFilter().accept(result(text), 1000, 2000)
        assert turn and t.d.ambient(turn, t.c, None, t.now)

    t.partial = lambda text=OPEN: preview.apply(result(text), SimpleNamespace(), 2000, None, "")
    t.final = final
    return t


def test_warm_once_dispatch_only_after_matching_final(speech):
    t = speech
    t.partial()
    assert not t.d.warmup
    t.partial()
    t.partial()
    t.d.warmup[1].result(timeout=4)
    t.warm.assert_called_once_with("chrome")
    assert not t.d.task and not t.launch.called
    t.final(OPEN)
    assert not t.d.proposal and not t.d.warmup
    t.d.update(-1, t.c)
    t.finish()
    t.launch.assert_called_once()
    assert t.launch.call_args.args[0] == Plan("open", "chrome")


def test_compound_final_uses_whole_plan_and_times_receipts(speech, monkeypatch):
    t = speech
    t.d.runner.log = Mock()
    t.partial()
    t.partial()
    t.d.warmup[1].result(timeout=4)
    t.d.review_questions = True
    goal = "open Chrome and search cats"

    def plan(text, limit, runner):
        assert text == goal
        t.now += 80
        return Workflow((Plan("open", "chrome"), make("search", {"value": "cats"}, text)),
                        reviewed=True, goal=text)

    monkeypatch.setattr(agent_dynamic, "plan", plan)
    t.final("Hey Glide, " + goal)
    assert t.d.draft and not t.launch.called
    t.now += 300
    t.approve()
    t.drain()
    assert t.d.proposal and not t.launch.called and not t.run.called
    t.now += 200

    def receipt(*args, **kwargs):
        t.now += 40
        return OK

    t.launch.side_effect = t.run.side_effect = receipt
    t.approve()
    t.finish()
    t.d.update(-1, t.c)
    t.finish()
    t.launch.assert_called_once()
    t.run.assert_called_once()
    rows = [dict(event="tool_timing", **c.kwargs) for c in t.d.runner.log.emit.call_args_list
            if c.args == ("tool_timing",)]
    assert [r["tool"] for r in rows] == ["open", "web"]
    for row, total in zip(rows, (1720, 1760)):
        assert row["asr_final_ms"] == 1100 and row["plan_ms"] == 80
        assert row["approval_wait_ms"] == 500 and row["tool_exec_ms"] == 40
        assert row["total_ms"] == total and row["verified"]
    summary, = turns(map(json.dumps, rows))
    assert summary["tool_exec_ms"] == 80 and summary["total_ms"] == 1760


@pytest.mark.parametrize("text", ["open Chrome", "Glide open VS Code", "Glide click", "Glide type hello",
    "Glide delete file", "Glide send email", "Glide submit", "Glide open chrome --private",
    "Glide open Chrome and search cats", "Glide read password", "Glide don't open Chrome",
    "Glide not Chrome", "Glide actually open Chrome", "Glide open Chrome instead", "Glide pause"])
def test_unsafe_or_unaddressed(speech, text):
    speech.partial(text)
    speech.partial(text)
    assert not speech.d.warmup and not speech.launch.called


def test_busy_and_review_gates(speech):
    t = speech
    for attr in ("agent", "running", "proposal", "draft", "review_questions", "pending_permission"):
        old = getattr(t.d, attr)
        setattr(t.d, attr, True)
        t.d.prepare_launch(1000, OPEN, t.c, t.now)
        assert not t.d.warmup
        setattr(t.d, attr, old)


def test_policy_can_veto_an_allowlisted_candidate(speech, monkeypatch):
    t = speech
    classify = Mock(return_value=Workflow((Plan("open", "chrome"),), reviewed=True))
    monkeypatch.setattr(glide, "classify", classify)
    monkeypatch.setattr(glide, "requires_disclosure_review", lambda _: True)
    t.d.prepare_launch(1000, OPEN, t.c, t.now)
    assert not t.d.warmup and not classify.called
    monkeypatch.setattr(glide, "requires_disclosure_review", lambda _: False)
    t.d.prepare_launch(1000, OPEN, t.c, t.now)
    assert classify.called and not t.d.warmup


def test_revised_partial_breaks_stability(speech):
    speech.partial()
    speech.partial("Hey Glide, open")
    speech.partial()
    assert not speech.d.warmup
    speech.partial("actually")
    speech.partial()
    speech.partial()
    assert not speech.d.warmup


@pytest.mark.parametrize("word", ["stop", "cancel"])
def test_abort_queued_preparation(speech, word):
    t = speech
    block, entered, release = barrier(None)
    job = t.d.pool.submit(block)
    try:
        assert entered.wait(4)
        t.partial()
        t.partial()
        queued = t.d.warmup[1]
        t.partial(word)
        t.partial()
        t.partial()
        assert queued.cancelled() and not t.d.warmup
    finally:
        release.set()
        job.result(timeout=4)
    assert not t.warm.called and not t.launch.called


def test_refused_revision_still_releases_and_closes(live):
    t = live
    t.answers.append([search("cats")])
    agent = t.start()
    t.drain()
    worker = agent.worker
    worker.close = Mock()
    agent.corrections.append("actually delete everything")
    agent.revise = Mock(side_effect=Refused("blocked"))
    t.d._park(t.c, glide.clock(), None)
    agent.revise.assert_called_once()
    worker.close.assert_called_once()
    t.c.client.release_all.assert_called_once()
    assert not t.d.task_stack and not t.d.agent and not t.d.task
    assert "refused" in t.d.text


def test_resume_prunes_all_expired_frames(live):
    t = live
    park(t)
    frame = t.d.task_stack[-1]
    stale = replace(frame, paused_at=frame.paused_at-t.d.PAUSE_TTL)
    t.d.task_stack[:] = [stale, frame, stale]
    t.answers.append([search("cats")])
    say(t, "resume")
    t.drain()
    assert t.d.proposal and not t.d.task_stack and not t.run.called
