"""Read-only workspace inspection and conditional launches."""
import sys
from unittest.mock import Mock
import pytest

import agent_browser
import agent_local
import agent_mcp
import agent_screen
import agent_windows
from agent_policy import Plan, Refused
from agent_runner import Runner
from agent_workflow import classify
from voice.handsfree import addressed


@pytest.mark.parametrize("phrase,target", [
    ("What's on my screen?", "overview"), ("What changed on my screen?", "changes"),
    ("What's on my second screen?", "secondary"), ("Which monitor is VS Code on?", "code"),
    ("Where is Calculator?", "calculator"), ("Which window is active?", "active"),
])
def test_hands_free_workspace(phrase, target):
    workflow = classify(addressed(phrase), 4)
    assert workflow.steps == (Plan("workspace", target),)
    assert not workflow.approval


def test_multi_monitor_diff():
    screens = [(0,0,1920,1080), (-1280,0,0,1024)]
    assert agent_screen.placement((-1000,0,100,400), screens) == (2, "right")
    assert agent_screen.placement((-10,0,1920,1080), screens) == (1, "full")
    assert agent_screen.placement((2000,0,2200,400), screens) is None
    old = agent_screen.checked(dict(displays=2, windows=[["notepad",1,"left",True]]))
    new = agent_screen.checked(dict(displays=2, windows=[["notepad",2,"right",False]]))
    report = agent_screen.describe(new,"changes",old).message
    assert "display 2 right" in report and "display 1 left" in report
    assert "No change" in agent_screen.describe(new,"changes",new).message
    assert "Notepad" in agent_screen.describe(new,"secondary").message
    assert "Notepad" not in agent_screen.describe(new,"primary").message


@pytest.mark.parametrize("data", [
    dict(displays=True, windows=[]), dict(displays=1, windows=[["notepad",2,"left",False]]),
    dict(displays=1, windows=[],title="secret"), dict(displays=1, windows=[["click here",1,"left",True]]),
    dict(displays=1, windows=[["code",1,"left",True]]*2)])
def test_untrusted_metadata(data):
    with pytest.raises(ValueError):
        agent_screen.checked(data)


def test_new_mcp_capability_and_cancelled_result():
    agent_mcp.validate("workspace_map", {})
    with pytest.raises(ValueError):
        agent_mcp.validate("workspace_map", {"title":True})
    runner = Runner()
    try:
        runner.mcp.call = Mock(return_value={"displays":1,"windows":[]})
        check = Mock(side_effect=[True, False])
        assert not runner.local(Plan("workspace","overview"),check).verified
        assert runner.workspace is None
    finally:
        runner.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows display APIs")
def test_real_windows_workspace_mcp():
    assert agent_screen.checked(agent_mcp.call("workspace_map", {}, lambda: True, timeout=8))[0] >= 1


def test_conditional_and_observe():
    flow = classify(addressed("Get Notepad ready, then list open windows"),4)
    assert flow.steps == (Plan("ensure","notepad"), Plan("workspace","overview"))
    assert not flow.approval
    for text in ("Get PowerShell ready", "Get Notepad ready then delete files",
                 "Open Notepad then list open windows then open Calculator"):
        with pytest.raises(Refused):
            classify(text, 4)


@pytest.mark.parametrize("windows,starts", [([4,4],0), ([4,8],0), ([None,7],0), ([None,None,7],1)])
def test_existing_changed_or_missing_window(tmp_path,monkeypatch,windows,starts):
    exe = tmp_path / "notepad.exe"
    exe.touch()
    monkeypatch.setattr(agent_windows,"executable",lambda _:exe)
    monkeypatch.setattr(agent_windows,"find_window",Mock(side_effect=windows))
    monkeypatch.setattr(agent_windows,"focus",Mock(return_value=False))
    spawn = Mock()
    spawn.return_value.poll.return_value = None
    monkeypatch.setattr(agent_windows,"spawn",spawn)
    outcome = agent_windows.perform(Plan("ensure","notepad"),lambda:True,0)
    assert spawn.call_count == starts and outcome.verified == bool(starts)


def test_private_observations():
    flow = classify(addressed("Check Notepad for errors"),4)
    assert flow.approval and flow.steps[0].target == "errors"
    hint = agent_local.explain_errors("private content: KeyError: secret")
    assert "dictionary" in hint and "secret" not in hint
    from agent_web import make
    step = make("inspect", {"role":"heading","name":"Python"}, "Find Python in headings")
    request = Mock(side_effect=[{"started":True},{"rows":[{"role":"heading","label":"Python tutorial"}]}])
    result = agent_browser.automate(step,lambda:True,request)
    assert "Python tutorial" in result.message
    assert request.call_args_list[0].kwargs["args"]["name"] == "Python"
