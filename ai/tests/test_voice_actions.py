"""Whole-command regression tests. No live processes or browser required."""
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import agent_browser
import agent_windows
from agent_policy import Plan, Refused
from agent_runner import Runner
from agent_workflow import classify
from voice.handsfree import addressed


@pytest.mark.parametrize("phrase, target", [
    ("Close calculator.", "calculator"), ("Glide, close the Notepad window", "notepad"),
    ("Can you close VS Code?", "code"), ("Close Chrome", "chrome")])
def test_close_named(phrase, target):
    flow = classify(addressed(phrase), 3)
    assert not flow.approval and flow.steps == (Plan("close", target),)


@pytest.mark.parametrize("phrase", ["Close everything", "Close Notepad and open Chrome",
                                    "Close Terminal", "Close the window", "Close all apps"])
def test_close_rejects_ambiguous_requests(phrase):
    with pytest.raises(Refused):
        classify(phrase, 5)


@pytest.mark.parametrize("case", ["ok", "changed", "cancelled", "dialog", "protected", "prompt"])
def test_close_never_replays_or_confirms(monkeypatch, case):
    gui = Mock()
    gui.GetWindow.return_value = 0
    gui.GetClassName.return_value = "#32770" if case == "dialog" else "Notepad"
    gui.GetWindowText.return_value = "passwords" if case == "protected" else "Example"
    gui.IsWindow.return_value = case == "prompt"
    monkeypatch.setitem(sys.modules, "win32gui", gui)
    monkeypatch.setitem(sys.modules, "win32process", Mock())
    monkeypatch.setattr(agent_windows, "sleep", lambda _: None)
    monkeypatch.setattr(agent_windows, "find_window", Mock(side_effect=[8, 9 if case == "changed" else 8]))
    def run():
        return agent_windows.close_window("notepad", Path("notepad.exe"), "Notepad", lambda: case != "cancelled")
    if case in ("dialog", "protected"):
        with pytest.raises(Refused):
            run()
    else:
        assert run().verified == (case == "ok")
    if case in ("ok", "prompt"):
        gui.PostMessage.assert_called_once_with(8, 16, 0, 0)
    else:
        gui.PostMessage.assert_not_called()


@pytest.mark.parametrize("phrase,new", [
    ("Search YT for jazz", False), ("Search jazz on yt", False),
    ("Search YouTube in a new tab for jazz", True),
    ("Search for jazz on YouTube in a new tab", True),
    ("Search on yt for jazz in a new tab", True)])
def test_plain_search_routes_to_extension_without_playing(phrase,new):
    step, = classify(addressed(phrase), 3).steps
    assert step == Plan("search", "youtube", "jazz", new_tab=new)
    request = Mock(return_value={"ok": True, "reused": not new})
    assert agent_browser.automate(step, lambda: True, request).verified
    request.assert_called_once()
    assert request.call_args.args[1] == "search"
    assert request.call_args.kwargs.get("newTab", False) == new
    runner = Runner()
    try:
        runner.browser = Mock()
        runner.browser.run.return_value = agent_windows.Outcome("Search", True)
        assert runner.submit(step, lambda: True)
        assert runner.job.result(timeout=2).verified
        runner.browser.run.assert_called_once()
    finally:
        runner.close()


def test_rank_and_new_tab_are_separate_from_query():
    step, = classify("Search YouTube for jazz and play the second video in a new tab", 3).steps
    assert step == Plan("web", "youtube2", "jazz", new_tab=True)
