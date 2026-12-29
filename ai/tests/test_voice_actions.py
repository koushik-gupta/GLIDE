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
    from agent_web import make
    site = "yt" if "yt" in phrase.lower() else "youtube"
    step = make("search", {"site":site,"value":"jazz","newTab":new},phrase)
    request = Mock(side_effect=[{"started":True},{"ticket":"once","host":"example.org","destination":"","target":"Lesson"}, {"applied":True},{"ok":True}])
    assert agent_browser.automate(step, lambda: True, request).verified
    assert request.call_args_list[0].kwargs["args"]["newTab"] == new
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
    from agent_web import make, arguments
    text = "Search for jazz and play the second video in a new tab on example.org"
    search = make("search",{"site":"example.org","value":"jazz","newTab":True},text)
    play = make("play",{"role":"result","position":2},text)
    assert arguments(search)["value"] == "jazz" and arguments(play)["position"] == 2


def test_recent_session_commands():
    assert classify(addressed("Refresh app"), 4).steps == (Plan("refresh", ""),)
    assert classify("search for Java course and play the first video",4,browser=True) == "planner"


def test_native_resolution_and_local_grant(tmp_path, monkeypatch):
    import agent_discovery as discovery
    import glide_native
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    worker = Mock()
    monkeypatch.setattr(glide_native, "Worker", lambda _: worker)
    worker.call.return_value = dict(ids=["Example.App_abcdefghijklm!App"], site=None)
    flow = discovery.resolve(*discovery.lookup("Open WhatsApp"))
    assert flow.steps[0].tool == "store"
    grant = discovery.grant(flow)
    assert not grant.exists()
    discovery.remember(grant)
    assert grant.exists()
    worker.call.return_value = dict(ids=[], site="https://excalidraw.com/")
    for phrase, browser in [("Open Excel Draw on Chrome", "chrome"),
                            ("Open eggs, jelly, draw on edge", "edge")]:
        assert discovery.lookup(phrase) == ("excalidraw", browser)
        flow = discovery.resolve("excalidraw", browser)
        assert not discovery.grant(flow).exists()
        assert flow.steps[0].url == "https://excalidraw.com/"
    worker.call.return_value = dict(ids=["cmd.exe /c anything"])
    with pytest.raises(Refused):
        discovery.resolve("unknown", "browser")
    assert not discovery.lookup("Open Notepad and close Calculator")


def test_dynamic_menu_review(monkeypatch):
    import agent_discovery as discovery
    import glide_assistant
    text = addressed("Help me get Notepad and Calculator ready")
    assert text
    menu = discovery.choices(text, (), False, False)
    assert [s.target for s in menu] == ["calculator", "calculator", "notepad", "notepad"]
    monkeypatch.setattr(glide_assistant, "ask", lambda *a, **k: '{"steps":[2,0]}')
    result = discovery.select(text, menu, 4)
    assert result.approval and result.steps == (Plan("open","notepad"), Plan("open","calculator"))
    for invalid in ('{"steps":[0,0]}','{"steps":[-1]}','{"steps":[true]}','{"steps":[]}', '{"steps":[5]}'):
        monkeypatch.setattr(glide_assistant, "ask", lambda *a, **k: invalid)
        with pytest.raises(glide_assistant.AssistantError):
            discovery.select(text, menu, 4)
