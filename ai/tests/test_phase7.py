import io
import json
import os
from threading import Event
from unittest.mock import Mock

import pytest

import agent_catalog as catalog
import agent_mcp as mcp
import agent_server as server
import agent_windows as windows
from agent_policy import Plan, Refused, plan
from agent_runner import Runner
from agent_workflow import classify, propose
import glide

APP = catalog.App("spotify", r"C:\Program Files\Spotify\Spotify.exe", (1, 2, 3, 4))


def test_local_multi_step_and_recovery():
    flow = classify("Open Spotify and Notepad", 3, (APP,))
    assert flow.steps[0].app == APP and flow.approval and APP.path in flow.label
    focus = classify("switch to Spotify", 3, (APP,))
    assert not focus.approval
    assert focus.recover_focus(0, 3).steps[0] == flow.steps[0]
    assert classify("open spotify then visit linkedin", 3, (APP,)).steps[-1].automatic
    with pytest.raises(Refused):
        classify("Open Spotify and Notepad", 3, (APP, APP))
    with pytest.raises(Refused):
        classify("Open Spotify and Missing", 3, (APP,))


def test_ui_review_and_cancel():
    c = Mock(armed=True, epoch=7, mode="head", held_until=0, scroll_until=0, message="Ready")
    c.hand.down = False
    runner = Runner()
    try:
        runner.catalog = (APP,)
        runner.submit = Mock(return_value=True)
        d = glide.Dialogue(Event(), Mock(), runner=runner, cloud=False)
        d.typed("Open Spotify", c)
        assert APP.path in d.proposal
        d.update(88, c)
        runner.submit.assert_not_called()
        d.typed("Open Spotify", c)
        d.update(89, c)
        assert runner.submit.call_args.args[0].app == APP
        assert "spotify" in d.activity.lower()
        d.pool.submit.assert_not_called()
    finally:
        runner.close()


def test_cloud_cannot_inject_local_tools(monkeypatch):
    import agent_workflow
    reply = {"steps": [dict(tool="open", target="notepad", query=""),
                       dict(tool="domain", target="example.org", query="")]}
    monkeypatch.setattr(agent_workflow, "ask", lambda *a, **k: json.dumps(reply))
    with pytest.raises(agent_workflow.AssistantError):
        propose("Set up Notepad and Calculator and example.org", 4)


@pytest.mark.parametrize("phrase", ["open 127.0.0.1", "open x.local", "open x.com:443",
    "open user@x.com", "open xn--foo.com", "open test.com/path", "open x..com",
    "open test.com and delete files", "open spotify and send a message",
    "find file .. in downloads", "find file secret in programs", "find file a in unknown",
    "open Spotify then open missing", "open spotify.exe"])
def test_no_dispatch(phrase):
    with pytest.raises(Refused):
        classify(phrase, 5, (APP,))


def test_domains_and_catalog():
    p = plan("Go to python dot org")
    assert p.url == "https://python.org/" and not p.automatic and p.url in p.label
    assert plan("open linked in").automatic
    assert plan("find app Spotify").query == "spotify"
    assert plan("refresh apps").automatic
    assert not catalog.App("spotify", r"C:\Foo\cmd.exe", APP.stamp).safe()
    assert not catalog.App("spotify", r"C:\Foo\..\test.exe", APP.stamp).safe()


def test_changed_installation_rejected(monkeypatch):
    monkeypatch.setattr(catalog, "roots", lambda: ())
    monkeypatch.setattr(catalog, "inspect", lambda *args: None)
    spawn = Mock()
    monkeypatch.setattr(windows, "spawn", spawn)
    with pytest.raises(Refused):
        windows.perform(plan("Open Spotify", (APP,)), lambda: True)
    spawn.assert_not_called()


def test_read_only_files(tmp_path, monkeypatch):
    monkeypatch.setattr(windows, "known", lambda f: tmp_path)
    for name in ["Report.pdf", "report.exe", ".report.txt", "report.env"]:
        (tmp_path/name).touch()
    (tmp_path/"sub").mkdir()
    (tmp_path/"sub"/"report.docx").touch()
    step = plan("Find file report in Downloads")
    assert server.invoke("find_files", dict(folder=step.target, query=step.query)) == {
        "names": ["Report.pdf"], "limited": False}
    with pytest.raises(ValueError):
        server.invoke("find_files", dict(folder="programs", query="report"))
    with pytest.raises(ValueError):
        server.invoke("delete", {})


def test_real_stdio_status_and_discovery():
    runner = Runner()
    try:
        assert runner.submit(plan("Check system status"), lambda: True)
        result = runner.job.result(timeout=6)
        assert result.verified and "Memory" in result.message
        assert isinstance(mcp.discover(lambda: True), tuple)
    finally:
        runner.close()


def test_no_process_after_cancel_or_unknown_tool(monkeypatch):
    launch = Mock()
    monkeypatch.setattr(mcp.subprocess, "Popen", launch)
    with pytest.raises(TimeoutError):
        mcp.call("list_apps", {}, lambda: False)
    with pytest.raises(ValueError):
        mcp.call("run_shell", {}, lambda: True)
    launch.assert_not_called()


@pytest.mark.parametrize("bad", [b'{}\n', b'x'*270000, b'{"id":1,"id":1}\n', b''],
                         ids=["missing", "oversized", "duplicate", "eof"])
def test_malformed_stdio(bad):
    proc = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(bad))
    with pytest.raises(ValueError):
        mcp.exchange(proc, "list_apps", {}, lambda: True, float("inf"))


def test_tool_schema_drift():
    init = dict(protocolVersion=mcp.VERSION, capabilities={"tools": {}},
                serverInfo={"name": "glide-local", "version": "1"})
    listed = {"tools": [mcp.schema(n) for n in mcp.REGISTRY] + [{"name": "shell"}]}
    response = b"".join(json.dumps(dict(jsonrpc="2.0", id=i, result=v)).encode()+b"\n"
                        for i, v in enumerate([init, listed], 1))
    proc = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(response))
    with pytest.raises(ValueError):
        mcp.exchange(proc, "list_apps", {}, lambda: True, float("inf"))
    assert b"tools/call" not in proc.stdin.getvalue()


@pytest.mark.skipif(os.name != "nt", reason="Windows PE validation")
def test_windows_gui_identity():
    import win32api
    from pathlib import Path
    root = Path(win32api.GetWindowsDirectory())
    assert catalog.inspect("explorer", root/"explorer.exe", [root])
    assert not catalog.inspect("explorer", root/"explorer.exe", [root/"Temp"])
