"""Native turn protocol through the live dialogue, with no real model or OS actions."""
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock

import pytest
import agent_dynamic
import agent_runner
import glide
import glide_native
from agent_requests import RequestPool
from agent_runner import Runner
from agent_windows import Outcome


@pytest.fixture
def live(monkeypatch):
    binary = Path(os.getenv("GLIDE_TEST_NATIVE", glide_native.EXE))
    if not binary.is_file():
        pytest.skip("Build the native runtime first")
    monkeypatch.setattr(glide_native, "EXE", binary)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    c = Mock(armed=True, mode="head", epoch=5, held_until=0, scroll_until=0)
    c.hand.down = False
    c.client.connected = True
    c.hand.health.return_value = dict(bridge_epoch=5, bridge_active=True)
    runner = Runner()
    runner.desktop = Mock()
    runner.mcp.tools = Mock(return_value=[])
    perform = Mock(return_value=Outcome("private result", True))
    monkeypatch.setattr(agent_runner, "perform", perform)
    with RequestPool(max_workers=1) as pool:
        d = glide.Dialogue(Event(), pool, runner=runner)
        try:
            yield d, c, perform
        finally:
            d.interrupt()
            runner.close()


def model(monkeypatch, *answers):
    requests = []
    def ask(text, *, system, **kwargs):
        assert "private result" not in system
        options = json.JSONDecoder().raw_decode(system.split("Available tools ")[1])[0]
        ids = {o["name"]:o["id"] for o in options}
        answer = answers[len(requests)]
        requests.append(system)
        if callable(answer):
            answer = answer()
        if isinstance(answer, tuple):
            steps, more = answer
            return json.dumps({"steps":[{"id":ids[t], "arguments":{}} for t in steps], "more":more})
        return json.dumps(answer)
    monkeypatch.setattr(agent_dynamic, "ask", ask)
    return requests


def pump(d, c, until, key=-1):
    end = monotonic() + 12
    d.update(key, c)
    while not until():
        assert monotonic() < end, (d.text, d.activity)
        sleep(.005)
        d.update(-1, c)


def launch(d, c):
    d.typed("Prepare Notepad and Calculator", c)
    assert d.agent is not None
    pump(d, c, lambda: d.proposal or not d.agent)
    assert d.proposal, d.text


def test_verified_plan_keeps_original_permission(live, monkeypatch):
    d, c, perform = live
    calls = model(monkeypatch, (["open notepad","open calculator"], False), {"keep":True})
    launch(d, c)
    perform.assert_not_called()
    pump(d, c, lambda: not d.agent, 89)
    assert [call.args[0].target for call in perform.call_args_list] == ["notepad", "calculator"]
    assert '"status": "verified"' in calls[1]
    assert "2 steps verified" in d.text


def test_new_scope_requires_review_and_can_be_cancelled(live, monkeypatch):
    d, c, perform = live
    model(monkeypatch, (["open notepad"], True), (["open calculator"], False))
    launch(d, c)
    pump(d, c, lambda: bool(d.proposal) or not d.agent, 89)
    assert "Calculator" in d.proposal and perform.call_count == 1
    d.update(88, c)
    assert d.agent is None and perform.call_count == 1


def test_ambiguous_outcome_does_not_replan(live, monkeypatch):
    d, c, perform = live
    perform.return_value = Outcome("unverified launch")
    calls = model(monkeypatch, (["open notepad","open calculator"], False))
    launch(d, c)
    pump(d, c, lambda: not d.agent, 89)
    assert len(calls) == perform.call_count == 1
    assert "unverified launch" in d.text


def test_duplicate_across_revisions_stopped_before_dispatch(live, monkeypatch):
    d, c, perform = live
    model(monkeypatch, (["open notepad"], True), (["open notepad"], False))
    launch(d, c)
    pump(d, c, lambda: not d.agent, 89)
    assert perform.call_count == 1 and not d.proposal


def test_missing_window_replanned_and_approved(live, monkeypatch):
    d, c, perform = live
    perform.side_effect = [Outcome("not present", missing_window=True), Outcome("opened", True)]
    calls = model(monkeypatch, (["focus notepad"], False), (["open notepad"], False))
    launch(d, c)
    pump(d, c, lambda: d.proposal or not d.agent, 89)
    assert "missing_window" in calls[1] and perform.call_count == 1
    assert d.proposal
    pump(d, c, lambda: not d.agent, 89)
    assert perform.call_count == 2 and "opened" in d.text


def test_old_epoch_discards_delayed_plan(live, monkeypatch):
    d, c, perform = live
    waiting, resume = Event(), Event()
    def second():
        waiting.set()
        resume.wait(3)
        return {"keep":True}
    model(monkeypatch, (["open notepad","open calculator"], False), second)
    launch(d, c)
    try:
        pump(d, c, waiting.is_set, 89)
        c.epoch += 1
        d.update(-1, c)
    finally:
        resume.set()
    assert d.agent is None and d.future is None and perform.call_count == 1


def test_local_plan_never_calls_provider(live, monkeypatch):
    d, c, perform = live
    d.cloud = False
    ask = Mock(side_effect=AssertionError("unexpected provider"))
    monkeypatch.setattr(agent_dynamic, "ask", ask)
    d.typed("Open Notepad and Calculator", c)
    assert d.agent and d.agent.local
    pump(d, c, lambda: not d.agent or d.proposal)
    assert not d.proposal
    assert [x.args[0].target for x in perform.call_args_list] == ["notepad", "calculator"]
    ask.assert_not_called()


def test_review_mode_can_deny_next_turn(live, monkeypatch):
    d, c, perform = live
    d.review_questions = True
    calls = model(monkeypatch, (["open notepad","open calculator"], False))
    d.typed("Prepare Notepad and Calculator", c)
    assert d.draft and not calls
    pump(d, c, lambda: bool(d.proposal), 89)
    pump(d, c, lambda: d.agent_result is not None, 89)
    d.update(88, c)
    assert not d.agent and len(calls) == perform.call_count == 1


def test_no_action_answer(live, monkeypatch):
    d, c, perform = live
    model(monkeypatch, {"answer":"Which application should I use?"})
    d.typed("Prepare Notepad and Calculator", c)
    pump(d, c, lambda: not d.agent)
    assert d.text == "Which application should I use?"
    perform.assert_not_called()


def test_empty_browser_read_can_replan_to_a_local_read(live, monkeypatch):
    from agent_mcp import schema
    d, c, perform = live
    d.runner.browser = Mock()
    d.runner.browser.run.return_value = Outcome("private result", observation="empty")
    d.runner.mcp.tools.return_value = [schema("system_status")]
    d.runner.mcp.call = Mock(return_value={"cpu":3, "memory":20})
    calls = model(monkeypatch, (["Read visible headings of the connected HTTPS tab locally"], False),
                  (["system_status"], False))
    d.typed("Inspect the current page or report system usage", c)
    pump(d, c, lambda: d.proposal or not d.agent)
    assert d.proposal
    pump(d, c, lambda: d.proposal or not d.agent, 89)
    assert "empty" in calls[1] and "system status" in d.proposal
    d.runner.mcp.call.assert_not_called()
    pump(d, c, lambda: not d.agent, 89)
    assert "cpu" in d.text and d.runner.mcp.call.call_count == 1
    perform.assert_not_called()


def test_invalid_recovery_cannot_escalate_read_to_launch(live, monkeypatch):
    from agent_mcp import schema
    d, c, perform = live
    d.runner.mcp.tools.return_value = [schema("list_apps")]
    d.runner.mcp.call = Mock(return_value=[])
    model(monkeypatch, (["list_apps"], False), (["open calculator"], False))
    launch(d, c)
    pump(d, c, lambda: not d.agent, 89)
    assert "Recovery changed" in d.text
    perform.assert_not_called()
