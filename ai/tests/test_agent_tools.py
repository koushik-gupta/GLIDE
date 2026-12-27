"""Offline policy, actual dialogue gate and Windows adapter contract."""
from concurrent.futures import Future
import os
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

import agent_runner
import agent_windows as windows
import glide
from agent_policy import Plan, Refused, plan
from island.state import snapshot
from voice import preview


@pytest.mark.parametrize("phrase, expected", [
    ("Hey Glide, open my browser", Plan("open", "browser")),
    ("Could you please open Notepad for me?", Plan("open", "notepad")),
    ("Launch Google Chrome.", Plan("open", "chrome")),
    ("Open the calculator", Plan("open", "calculator")),
    ("Switch to VS Code", Plan("focus", "code")),
    ("Focus Microsoft Edge", Plan("focus", "edge")),
    ("Show me my downloads folder", Plan("folder", "downloads")),
    ("Open File Explorer", Plan("open", "explorer")),
    ("Take me to GitHub", Plan("visit", "github")),
    ("Open YouTube and search for relaxing music", Plan("search", "youtube", "relaxing music")),
    ("Search You Tube for C++", Plan("search", "youtube", "C++")),
    ("Find Python tutorials on YouTube", Plan("search", "youtube", "Python tutorials")),
    ("Look up Kolkata weather", Plan("search", "google", "Kolkata weather")),
    ("Open my browser and search for Kolkata", Plan("search", "google", "Kolkata")),
    ("Search Google for চাঁদ", Plan("search", "google", "চাঁদ")),
    ("What is the capital of India?", None),
    ("Put this movie on hold", None),
    ("How do I open Notepad?", None),
])
def test_local_plan(phrase, expected):
    assert plan(phrase) == expected


@pytest.fixture
def session():
    c = Mock(armed=True, epoch=7, mode="head", held_until=0, scroll_until=0, message="Ready")
    c.hand.down = False
    c.hand.health.return_value = {"bridge_active": True, "bridge_epoch": 7}
    c.client.connected = True
    runner = Mock()
    runner.submit.return_value = True
    runner.poll.return_value = None
    d = glide.Dialogue(Event(), Mock(), runner=runner)
    return d, c


@pytest.mark.parametrize("phrase", [
    "Delete my files", "Please delete everything in Downloads", "Send a message to Joe",
    "click send", "send an email", "post to social media", "transfer money to Alex",
    "open notepad and delete a file", "open chrome and click", "open PowerShell",
    "open ../../windows", "open chrome --user-data-dir=x", "open calc.exe",
    "open https://google.com.evil.invalid", "open file:///secret", "open github.com@evil.com",
    "open javascript:alert(1)", "open a.bat", "launch cmd", "open \\\\server\\share",
    "search google for someone and send a message", "do not open notepad", "open my .env",
    "Open Notepad\nOpen Google", "search youtube for test\u202eabc", "open YouTube and play first",
    "search for " + "a"*151, "search for x then open calculator", "run a command",
    "open google and search for my password", "ｄｅｌｅｔｅ my photos", "open chrome;shutdown",
])
def test_refuse_locally_even_with_enter_and_y(session, phrase):
    d, c = session
    d.typed(phrase, c)
    for key in (13, 89):
        d.update(key, c)
    assert not d.task and not d.draft and not d.proposal
    d.pool.submit.assert_not_called()
    d.runner.submit.assert_not_called()
    c.command.assert_not_called()


@pytest.mark.parametrize("args", [
    ("delete", "downloads"), ("send", "email"), ("open", "notepad", "/bad"),
    ("search", "google", ""), ("search", "github", "x"), ("folder", ".."),
    ("visit", "github.com"), ("open", ["chrome"]), ("search", "google", "x\n"),
])
def test_invalid_structure(args):
    with pytest.raises(Refused):
        Plan(*args)


def test_destination_is_fixed_and_query_encoded():
    p = plan("Search YouTube for C++ & R&D #1&redirect=evil")
    url = urlsplit(p.url)
    assert (url.scheme, url.netloc, url.path, url.fragment) == ("https", "www.youtube.com", "/results", "")
    assert parse_qs(url.query) == {"search_query": [p.query]}
    assert plan("Open Google").url == "https://www.google.com/"


def test_voice_automatic_search_and_result(session):
    d, c = session
    d.cloud = False
    d.speaker = Mock()
    d.speaker.muted.return_value = False
    d.begin(c)
    assert snapshot(d, c, True, 0, 1).phase == "listening"
    d.transcribing = True
    assert snapshot(d, c, True, 0, 1).phase == "thinking"
    d.review("Search YouTube for GLIDE")
    assert not d.proposal
    d.update(-1, c)
    d.update(-1, c)
    task, valid = d.runner.submit.call_args.args
    assert task == Plan("search", "youtube", "GLIDE") and valid()
    c.hand.health.return_value["bridge_epoch"] = 9
    assert not valid()
    d.runner.poll.return_value = "Launch requested"
    d.update(-1, c)
    assert not d.running and not d.proposal and not valid()
    d.speaker.say.assert_called_once_with("Launch requested")
    d.runner.submit.assert_called_once()
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("cause", ["expired", "X", "epoch", "disarm", "mode", "hold", "scroll",
                                   "pinch", "stop", "microphone", "not armed"])
def test_stale_approval(session, cause, monkeypatch):
    d, c = session
    if cause == "not armed":
        c.armed = False
    d.typed("Open Notepad", c)
    if cause == "expired":
        monkeypatch.setattr(glide, "clock", Mock(return_value=d.expiry))
    elif cause == "epoch":
        c.epoch += 2
    elif cause == "disarm":
        c.armed = False
    elif cause == "mode":
        c.mode = "hand"
    elif cause == "hold":
        c.held_until = 1
    elif cause == "scroll":
        c.scroll_until = 1
    elif cause == "pinch":
        c.hand.down = True
    elif cause == "stop":
        d.stopping.set()
    elif cause == "microphone":
        d.interrupt()
    elif cause == "X":
        d.update(88, c)
    d.update(89, c)
    assert not d.proposal and not d.running
    d.runner.submit.assert_not_called()


def test_groq_cannot_name_a_tool(session):
    d, c = session
    d.typed("What time is it?", c)
    d.pool.submit.return_value.result.return_value = glide.Reply("", "open notepad")
    d.update(13, c)
    d.update(89, c)
    d.runner.submit.assert_not_called()
    assert not d.proposal


def test_worker_no_backlog_or_late_execution(monkeypatch):
    now = [0.]
    monkeypatch.setattr(agent_runner, "monotonic", lambda: now[0])
    r = agent_runner.Runner()
    try:
        future = Future()
        future.set_running_or_notify_cancel()
        submit = Mock(return_value=future)
        monkeypatch.setattr(r.pool, "submit", submit)
        p = Plan("open", "edge")
        assert r.submit(p, lambda: True)
        valid = submit.call_args.args[-1]
        assert valid() and not r.submit(p, lambda: True)
        now[0] = 5
        assert "Timed out" in r.poll() and not valid()
        assert not r.submit(p, lambda: True)
        future.set_result("late")
        assert r.submit(p, lambda: True)
        r.cancel()
        assert not submit.call_args.args[-1]() and not valid()
    finally:
        r.close()


def test_spawn_drops_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "private")
    monkeypatch.setenv("PRIVATE_SECRET", "private")
    popen = Mock()
    monkeypatch.setattr(windows.subprocess, "Popen", popen)
    exe = tmp_path / "browser.exe"
    windows.spawn(exe, ["https://www.google.com/"])
    kwargs = popen.call_args.kwargs
    assert not kwargs["shell"] and kwargs["close_fds"]
    assert "private" not in kwargs["env"].values()
    assert popen.call_args.args[0][0] == str(exe)


@pytest.mark.parametrize("request_text", ["Open Chrome", "Open YouTube", "Open Downloads",
                                          "Search Google for C++", "Switch to Notepad"])
def test_adapters(monkeypatch, tmp_path, request_text):
    exe = tmp_path / "app.exe"
    exe.touch()
    spawn = Mock()
    spawn.return_value.poll.return_value = None
    focus = Mock(return_value=True)
    monkeypatch.setattr(windows, "browser", lambda: "chrome")
    monkeypatch.setattr(windows, "executable", lambda _: exe)
    monkeypatch.setattr(windows, "known", lambda _: tmp_path)
    monkeypatch.setattr(windows, "spawn", spawn)
    monkeypatch.setattr(windows, "find_window", lambda *args: 123)
    monkeypatch.setattr(windows, "focus", focus)
    task = plan(request_text)
    windows.execute(task, lambda: False)
    spawn.assert_not_called()
    focus.assert_not_called()
    result = windows.execute(task, lambda: True)
    if task.tool == "focus":
        assert "Switched" in result
        focus.assert_called_once()
        spawn.assert_not_called()
    elif task.tool == "folder":
        spawn.assert_called_once_with(exe, [str(tmp_path)])
    elif task.tool == "open":
        spawn.assert_called_once_with(exe, [])
    else:
        spawn.assert_called_once_with(exe, [task.url])


@pytest.mark.skipif(os.name != "nt", reason="Windows known folders and executable paths")
def test_real_windows_paths():
    assert windows.executable("notepad").is_file()
    assert windows.executable("explorer").is_file()
    assert windows.known("programs").is_dir()
    assert windows.known("downloads").is_absolute()
    assert set(windows.FOLDERS) <= set(windows.FOLDER_IDS)
    # Exercise Win32 enumeration without starting or focusing an application.
    windows.find_window("explorer", windows.executable("explorer"))


def test_desktop_stall_reopens_only_after_quiet(monkeypatch):
    stop = Event()
    events = Queue()
    captures = []

    class Capture:
        device_name = "fake microphone"

        def __init__(self, config, **kwargs):
            assert config.callback_stall_ms == 1500
            self.n = 0
            self.closed = False
            captures.append(self)

        def check_callback_health(self):
            return len(captures) == 2, "stalled"

        def pop_frame(self):
            self.n += 1
            if self.n > 7:
                stop.set()
                return None
            return SimpleNamespace(frame_index=self.n, captured_monotonic_ms=self.n*32)

        def start(self):
            return True

        def stop(self):
            self.closed = True

    monkeypatch.setattr(preview, "AudioCapture", Capture)
    vad = Mock(using_onnx=True)
    vad.evaluate_frame.return_value = SimpleNamespace(is_speech_continuing=False, speech_probability=0.)
    monkeypatch.setattr(preview, "SileroVadDetector", lambda: vad)
    monkeypatch.setattr(preview, "VoskProvider", Mock())
    monkeypatch.setattr(stop, "wait", lambda delay: False)
    args = SimpleNamespace(desktop=True, engines=["vosk"], device=None, vosk_model=None)
    preview.listen(args, stop, events)
    assert len(captures) == 2 and all(c.closed for c in captures)
    assert [item[0] for item in events.queue] == ["ready", "offline", "offline", "level", "ready"]
    assert vad.evaluate_frame.call_count == 7


def test_permanent_microphone_error_is_bounded(monkeypatch):
    stop = Event()
    events = Queue()
    monkeypatch.setattr(stop, "wait", lambda delay: False)
    attempts = Mock(side_effect=OSError("device private detail"))
    monkeypatch.setattr(preview, "_listen_once", attempts)
    preview.listen(SimpleNamespace(desktop=True), stop, events)
    assert attempts.call_count == 3 and not stop.is_set()
    assert all(k == "offline" and "private" not in m for k, m in events.queue)
    assert "Restart" in events.queue[-1][1]
    preview.listen(SimpleNamespace(desktop=False), stop, events)
    assert attempts.call_count == 4 and events.queue[-1][0] == "error"


def test_stall_threshold_only_for_desktop():
    from voice.audio.capture import AudioCapture, AudioCaptureConfig
    mic = AudioCapture(AudioCaptureConfig(callback_stall_ms=1500), start_stream=False)
    mic._stream_active = True
    mic._last_frame_monotonic_ms = 1000
    assert mic.check_callback_health(1531)[0]
    assert not mic.check_callback_health(2501)[0]


def test_visible_confirmation_is_exact_and_hidden_keys_cannot_run(monkeypatch, session):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from island.state import Link
    from island.window import Island
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    d, c = session
    d.typed("Search YouTube for my PySide6 & C++", c)
    link = Link()
    link.view = snapshot(d, c, True, 0, 1)
    w = Island(link, start_collapsed=True)
    try:
        w.show()
        app.processEvents()
        QTest.keyClick(w, Qt.Key_Y)
        assert link.read() == (-1, "")
        QTest.mouseClick(w, Qt.LeftButton)
        w.anim.setCurrentTime(w.anim.duration())
        assert "PySide6 & C++" in w.readout.toPlainText()
        QTest.keyClick(w, Qt.Key_Y)
        d.update(link.read()[0], c)
        d.runner.submit.assert_called_once()
    finally:
        w.close()


def test_recheck_before_dispatch_and_no_repeat(monkeypatch, tmp_path):
    exe = tmp_path / "notepad.exe"
    exe.touch()
    monkeypatch.setattr(windows, "executable", lambda _: exe)
    spawn = Mock()
    monkeypatch.setattr(windows, "spawn", spawn)
    assert "Cancelled" in windows.execute(Plan("open", "notepad"), Mock(side_effect=[True, False]))
    spawn.assert_not_called()


def test_timeout_or_stop_during_authorization(monkeypatch):
    runner = agent_runner.Runner()
    job = Future()
    monkeypatch.setattr(runner.pool, "submit", Mock(return_value=job))
    def check():
        runner.cancel()
        return True
    try:
        assert runner.submit(Plan("open", "notepad"), check)
        assert not runner.pool.submit.call_args.args[-1]()
    finally:
        runner.close()


@pytest.mark.parametrize("request_text", ["Open Notepad", "Open Calculator", "Visit GitHub",
                                          "Open my Downloads folder", "Search Google for C++ tutorials"])
def test_automatic_dispatch(session, request_text):
    d, c = session
    d.typed(request_text, c)
    d.update(-1, c)
    d.runner.submit.assert_called_once()
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("request_text", ["Open VS Code", "Search Google for my address",
                                          "Search Google for 123 456 789", "Search YouTube for a@b.com"])
def test_review_before_dispatch(session, request_text):
    d, c = session
    d.typed(request_text, c)
    assert d.proposal
    d.update(-1, c)
    d.update(13, c)
    d.runner.submit.assert_not_called()
    d.update(89, c)
    d.runner.submit.assert_called_once()


@pytest.mark.parametrize("phrase,action", [("centre", "center"), ("calibrate", "calibrate"),
                                           ("switch to hand mode", "hand mode")])
def test_wake_command_local_and_epoch_bound(session, phrase, action):
    d, c = session
    c.pointer.status = "calibrating"
    d.begin(c)
    d.review(phrase, c)
    assert c.command.call_args.args[0] == action
    assert not d.draft and not d.proposal
    d.begin(c)
    c.epoch += 2
    d.review(phrase, c)
    c.command.assert_called_once()
    d.pool.submit.assert_not_called()


def test_activity_shows_only_destination(session):
    d, c = session
    d.typed("Open VS Code", c)
    assert d.proposal and not d.activity
    d.update(89, c)
    assert snapshot(d, c, True, 0, 1).activity == "Opening VS Code"
    d.interrupt()
    d.typed("Search Google for yellow flowers", c)
    d.update(-1, c)
    assert snapshot(d, c, True, 0, 2).activity == "Searching Google"
