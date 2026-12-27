import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from threading import Event
import time
from unittest.mock import Mock

import pytest

import agent_browser
import agent_local
import agent_mcp
from agent_policy import plan, Plan, Refused
from agent_workflow import classify
from agent_runner import Runner
import glide


def test_real_reusable_mcp_server():
    session = agent_mcp.Session()
    try:
        invoke = lambda: session.call("system_status", {}, lambda: True)
        assert "cpu" in invoke()
        original = session.proc
        assert "memory" in invoke() and session.proc is original
        original.kill()
        original.wait()
        assert "cpu" in invoke() and session.proc is not original
        proc = session.proc
    finally:
        session.close()
    assert proc.poll() is not None
    with pytest.raises(TimeoutError):
        invoke()


@pytest.mark.parametrize("phrase", [
    "Search YouTube for Python and play the first video",
    "Hey Glide, search for Python on YouTube and play the first result.",
    "Open YouTube and search for Python then play the first one",
])
def test_browser_plan(phrase):
    flow = classify(phrase, 3)
    assert flow.steps == (Plan("web", "youtube", "Python"),)
    assert not flow.approval


def test_review_and_non_execution():
    assert not plan("search youtube for my address and play the first video").automatic
    assert not plan("read this page").automatic
    assert not plan("read Notepad").automatic
    assert not plan("create a note saying Hello").automatic
    assert agent_local.syntax("print('test')").verified
    assert not agent_local.syntax("if :").verified
    assert agent_local.syntax("raise RuntimeError").verified


@pytest.mark.parametrize("text", [
    "Search YouTube for Python and play the first video then delete files",
    "Search YouTube for x and click a video",
    "Search YouTube for x and play the first video and open Chrome",
    "Search YouTube for https://example.com and play the first result",
    "Open YouTube and play first", "create a note saying delete my data",
])
def test_bad_chain(text):
    with pytest.raises(Refused):
        classify(text, 3)


def test_browser_verification(monkeypatch):
    monkeypatch.setattr(agent_browser, "sleep", lambda _: None)
    calls = []
    def request(ident, op, check, **fields):
        calls.append(op)
        if len(calls) == 2:
            return {"wait": True}
        if op == "playing":
            return {"playing": calls.count(op) == 2}
        return {"ok": True}

    step = Plan("web", "youtube", "lesson")
    assert agent_browser.automate(step, lambda: True, request).verified
    assert calls == ["search", "candidate", "candidate", "commit", "playing", "playing"]
    calls.clear()
    with pytest.raises(Refused):
        agent_browser.automate(step, lambda: len(calls) < 3, request)
    assert "commit" not in calls


def test_browser_unverified(monkeypatch):
    monkeypatch.setattr(agent_browser, "sleep", lambda _: None)
    request = Mock(return_value={"ok": True})
    outcome = agent_browser.automate(Plan("web", "youtube", "lesson"), lambda: True, request)
    assert not outcome.verified
    assert [c.args[1] for c in request.call_args_list].count("commit") == 1


def test_draft_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_local, "known", lambda _: tmp_path)
    assert agent_local.draft("hello", lambda: True).verified
    assert agent_local.draft("world", lambda: True).verified
    with pytest.raises(Refused):
        agent_local.draft("no", lambda: False)
    assert sorted(p.read_text() for p in tmp_path.rglob("*.txt")) == ["hello", "world"]


def test_window_change_before_read(monkeypatch, tmp_path):
    monkeypatch.setattr(agent_local, "notepad", lambda: (400, 50))
    with pytest.raises(Refused):
        agent_local.read_window(tmp_path, "ocr", lambda: True, (200, 50))


def test_review_ui_and_no_cloud(monkeypatch, tmp_path):
    c = Mock(armed=True, epoch=1, mode="head", held_until=0, scroll_until=0)
    c.hand.down = False
    runner = Runner(tmp_path)
    try:
        d = glide.Dialogue(Event(), Mock(), runner=runner)
        d.typed("search youtube for birds and play the first result", c)
        assert "--browser" in d.text and not d.task and not d.draft
        monkeypatch.setattr(agent_local, "notepad", lambda: (1, 2))
        d.typed("read Notepad", c)
        assert d.proposal and runner.target == (1, 2)
        d.update(88, c)
        assert not runner.job
        d.pool.submit.assert_not_called()
    finally:
        runner.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows browser host")
def test_native_roundtrip(monkeypatch):
    folder = Path(__file__).resolve().parents[2]/"build"/"bin"/"Debug"
    if not (folder/"glide_browser.exe").exists():
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("Missing browser relay")
        pytest.skip("Build the Windows helper first")
    browser = agent_browser.Browser(folder)
    try:
        import psutil
        monkeypatch.setattr(agent_browser, "executable", lambda _: Path(psutil.Process().exe()))
        with subprocess.Popen([str(browser.binary), "chrome-extension://"+"a"*32+"/"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as relay:
            try:
                for _ in range(60):
                    try:
                        browser.connect()
                        break
                    except Refused:
                        time.sleep(.03)
                assert browser.connected
                data = json.dumps({"id": "abc", "ok": True}).encode()
                relay.stdin.write(struct.pack("<I", len(data))+data)
                relay.stdin.flush()
                assert browser.request("abc", "outline", lambda: True)["ok"]
                length = struct.unpack("<I", relay.stdout.read(4))[0]
                assert json.loads(relay.stdout.read(length))["op"] == "outline"
            finally:
                relay.kill()
    finally:
        browser.close()


def test_live_preview_local_and_cancellable(monkeypatch):
    from island.state import Link, snapshot
    c = Mock(armed=True, epoch=1, mode="head", held_until=0, scroll_until=0)
    c.hand.down = False
    c.client.connected = True
    c.hand.health.return_value = dict(bridge_active=True, bridge_epoch=1)
    c.pointer.status = "tracking"
    ready, exit_read = Event(), Event()

    def simulate(folder, mode, check, target, update):
        assert mode == "watch" and check()
        update("Local only")
        ready.set()
        exit_read.wait(2)
        update("late")
        return agent_local.Outcome("Ignored")

    runner = Runner(Path.cwd())
    monkeypatch.setattr(agent_local, "read_window", simulate)
    monkeypatch.setattr(agent_local, "notepad", lambda: (7, 8))
    d = glide.Dialogue(Event(), Mock(), runner=runner)
    try:
        d.typed("Watch Notepad", c)
        assert "10 seconds" in d.proposal and not runner.job
        d.update(89, c)
        assert ready.wait(2)
        link = Link()
        link.view = snapshot(d, c, True, 0, 1)
        assert link.view.phase == "observing" and link.view.detail == "Local only"
        shown = link.view.identity
        runner.preview = "Updated"
        link.view = snapshot(d, c, True, 0, 1)
        assert not link.post(89, shown=shown)
        assert link.post(88, shown=shown)
        d.update(link.read()[0], c)
        exit_read.set()
        runner.job.result(timeout=2)
        assert not d.running and runner.preview is None
        d.pool.submit.assert_not_called()
    finally:
        exit_read.set()
        runner.close()


def test_last_answer_is_session_bound_and_create_only(monkeypatch):
    c = Mock(armed=True, epoch=1, mode="head", held_until=0, scroll_until=0)
    c.hand.down = False
    d = glide.Dialogue(Event(), Mock(), runner=Mock())
    code = "```python\nraise RuntimeError()\n```"
    d.last_answer = ((1, "head"), glide.clock()+120000, code)
    d.typed("Save last answer", c)
    assert d.proposal and code in d.proposal
    d.runner.submit.assert_not_called()
    d.update(88, c)
    assert not d.last_answer
    d.typed("Save last answer", c)
    assert not d.task and not d.draft and not d.proposal
    assert agent_local.check_answer(code).verified
    assert not agent_local.check_answer(code+"\n"+code).verified
    d.last_answer = ((1, "head"), glide.clock()+120000, code)
    c.epoch = 2
    d.update(-1, c)
    assert not d.last_answer
