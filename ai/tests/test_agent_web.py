"""Contract and planner boundaries for the paired browser."""
import json
from unittest.mock import Mock

import pytest

import agent_dynamic
import agent_web
from agent_policy import Plan, Refused
from agent_runner import Runner
from agent_workflow import classify
from glide_assistant import AssistantError


@pytest.mark.parametrize("action,args", [
    ("click", {"name": "not in request"}),
    ("click", {"position": True}), ("click", {"position": 0}),
    ("click", {"position": "next", "role": "button"}),
    ("click", {"selector": "*"}), ("click", {"name":"Delete"}),
    ("open", {"site":"example.org/path"}), ("open", {"site":"name@host"}),
    ("search", {"value":"music","newTab":True}),
    ("search", {"site":"example.org","value":"music","newTab":"yes"}),
    ("fill", {"name":"City","value":"123456"}), ("scroll", {"value":"sideways"}),
    ("choose", {"name":"City"}), ("compare", {"order":"arbitrary"}),
    ("youtube2", {}), ("outline", {}), ("submit", {}),
])
def test_reject_unbound_or_obsolete_actions(action, args):
    with pytest.raises(Refused):
        agent_web.make(action, args, "music example.org/path City name@host Delete 123456")


def test_duplicate_fields_rejected():
    with pytest.raises(Refused):
        Plan("web","click",'{"name":"a","name":"b"}')


def test_dynamic_destinations():
    assert agent_web.origin("yt") == agent_web.origin("youtube.com")
    assert agent_web.origin("books.example.travel") == "https://books.example.travel"
    for site in ("127.0.0.1","localhost","local.lan","-demo.test","site:123"):
        assert agent_web.origin(site) is None


@pytest.mark.parametrize("phrase,ops", [
    ("Search YouTube for jazz and play the fourth result", [
        ("search",dict(site="YouTube",value="jazz")),("play",dict(role="result",position=4))]),
    ("Click the first video", [("click",dict(role="result",position=1))]),
    ("Go back and play the next video", [("back",{}),("play",dict(role="result",position="next"))]),
    ("Fill City with Kolkata and choose East for Region", [
        ("fill",dict(name="City",value="Kolkata")),("choose",dict(name="Region",value="East"))]),
    ("Go forward", [("forward",{})]),
    ("Which product is cheapest?", [("compare",dict(order="minimum"))]),
])
def test_paired_request_uses_discovered_schemas(phrase,ops,monkeypatch):
    runner=Runner()
    runner.browser=Mock()
    runner.mcp.tools=Mock(return_value=[])
    def answer(text, *, system, **kwargs):
        menu=json.loads(system.split("Available tools ")[1])
        ids={entry["name"]:entry["id"] for entry in menu}
        return json.dumps({"steps":[{"id":ids["Browser "+key],"arguments":args} for key,args in ops]})
    monkeypatch.setattr(agent_dynamic,"ask",answer)
    try:
        assert classify(phrase,4,browser=True)=="planner"
        flow=agent_dynamic.plan(phrase,4,runner)
        assert flow.approval
        assert [(step.target,agent_web.arguments(step)) for step in flow.steps]==ops
        if phrase != "Go forward":
            ops = ops + [("click",dict(name="Invented"))]
            with pytest.raises(AssistantError):
                agent_dynamic.plan(phrase,4,runner)
        runner.browser.run.assert_not_called()
    finally:
        runner.close()


def test_history_is_addressable_without_wake_word():
    from voice.handsfree import addressed
    assert addressed("Go back and play the next result")
    assert not addressed("I told him to go back and play the next result")
