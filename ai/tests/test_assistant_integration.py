"""Regression tests for hands-free interruption, screen privacy and background work."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import agent_browser
import agent_local
import agent_server
import glide
import glide_assistant
from agent_policy import Plan, Refused
from agent_privacy import excluded, filtered
from agent_requests import RequestPool
from agent_screen import WorkspaceWatch, checked, describe
from agent_workflow import classify
from voice.handsfree import addressed
from voice.interruption import recognize
from voice.questions import requires_disclosure_review
from voice.session_log import protected


def interrupt(text, target=("speech", 7, (1, "head")), spoken="A programming language.", confidence=-.2):
    result = SimpleNamespace(transcript_raw=text, t_stt_complete_monotonic_ms=1300,
                             metrics=SimpleNamespace(avg_logprob=confidence, no_speech_prob=.04))
    return recognize(result, 300, 900, target, spoken)


def session():
    c = Mock(assistant_active=True, armed=False, epoch=1, mode="head", voice_since=200,
             armed_since=200, held_until=0, scroll_until=0)
    c.hand.down = False
    speaker = Mock(sequence=7, spoken="A programming language.")
    speaker.muted.return_value = True
    d = glide.Dialogue(Event(), Mock(), speaker, runner=Mock())
    d.hands_free = d.barge_in = True
    return d, c


@pytest.mark.parametrize("phrase", ["yes", "open calculator", "hey Glide click here",
    "I told him to stop", "Glide approve", "Wait, what is my password?",
    "Wait, explain it and click here", "Wait. Open Chrome", "Wait, tell me how to launch Notepad"])
def test_busy_audio_never_authorizes_commands(phrase):
    assert interrupt(phrase) is None


def test_echo_and_low_confidence():
    assert not interrupt("Glide stop", spoken="You can say Glide, stop.")
    assert not interrupt("Wait, explain recursion", spoken="Explain recursion in Python.")
    assert not interrupt("Stop", confidence=-.65)
    assert not interrupt("Wait, explain recursion", target=("tool", 1, (1, "head")))


def test_contextual_barge_rejects_model_action(monkeypatch):
    d, c = session()
    monkeypatch.setattr(glide, "clock", lambda: 1500)
    d.last_answer = ((1, "head"), 8000, "An answer")
    d.history = (("Explain recursion", "An answer"),)
    event = interrupt("Wait, explain it with an example instead.")
    assert d.barge(event, c, 1400)
    d.speaker.cancel.set.assert_called_once()
    d.pool.submit.assert_called_once_with(glide.resolve, "explain it with an example", history=d.history)
    d.future.result.return_value = glide.Reply("", "click")
    d.update(-1, c)
    assert not d.task and not d.proposal and not d.future
    c.command.assert_not_called()


def test_stale_session_playback_and_review():
    d, c = session()
    action = interrupt("Actually, cancel that.")
    assert not d.barge(action, c, 4000)
    c.epoch = 2
    assert not d.barge(action, c, 1300)
    c.epoch = 1
    d.speaker.sequence = 8
    assert not d.barge(action, c, 1300)
    d.speaker.sequence = 7
    d.draft = "Needs review"
    assert not d.barge(action, c, 1300)
    d.draft = ""
    d.review_questions = True
    assert not d.barge(interrupt("Glide, explain recursion"), c, 1300)
    assert d.barge(action, c, 1300)
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("kind", ["tool", "request"])
def test_busy_cancellation(kind):
    d, c = session()
    d.session = d._session(c)
    d.running = kind == "tool"
    future = d.future = Mock() if not d.running else None
    target = d.interruption_target(c)
    assert target[0] == kind
    assert d.barge(interrupt("Actually cancel that", target), c, 1300)
    assert not d.running and not d.future
    if future:
        future.abort_request.assert_called_once()
    else:
        d.runner.cancel.assert_called_once()


def test_abort_interrupts_transport_and_next_request_runs(monkeypatch):
    entered, aborted = Event(), Event()
    conn = Mock()
    conn.sock.shutdown.side_effect = lambda *_: aborted.set()

    def wait():
        entered.set()
        assert aborted.wait(2)
        raise OSError()

    conn.getresponse.side_effect = wait
    monkeypatch.setattr(glide_assistant.http.client, "HTTPSConnection", Mock(return_value=conn))
    monkeypatch.setattr(glide_assistant, "_credentials", lambda _: ("fixture", glide_assistant.Routing()))
    with RequestPool(max_workers=1) as pool:
        future = pool.submit(glide_assistant.ask, "Example")
        assert entered.wait(2)
        future.abort_request()
        with pytest.raises(glide_assistant.AssistantError):
            future.result(timeout=2)
        assert pool.submit(str, 1).result(timeout=1) == "1"


@pytest.mark.parametrize("value", ["Bitwarden", "Payroll - Banking", "one-time code", "API_KEY=hello",
                                    "gsk_abcdef123", "pass\u200bword", "OTP 1 2 3 4 5 6", "Confidential.docx"])
def test_masking(value):
    assert excluded(value) and value not in filtered(value)
    assert protected(value) and requires_disclosure_review(value)


def test_custom_privacy(monkeypatch, tmp_path):
    monkeypatch.setenv("GLIDE_PRIVATE", "Project Apollo;notepad.exe")
    assert excluded("Notes · PROJECT APOLLO") and not excluded("Hello")
    assert protected("Tell me about Project Apollo") and requires_disclosure_review("Explain Project Apollo")
    monkeypatch.setattr(agent_server, "inventory", lambda: [
        dict(name="notes", path=r"C:\Notepad.exe"), dict(name="safe", path=r"C:\safe.exe")])
    assert [row["name"] for row in agent_server.invoke("list_apps", {})] == ["safe"]
    monkeypatch.setattr("agent_windows.known", lambda _: tmp_path)
    for name in ["Project Apollo.txt", "Project ok.txt"]:
        (tmp_path/name).touch()
    assert agent_server.files("documents", "project")["names"] == ["Project ok.txt"]
    result = agent_browser.automate(Plan("web", "inspect"), lambda: True,
        Mock(side_effect=[{"started":True},{"rows":[{"role":"heading","label":"Project Apollo"}]}]))
    assert not result.verified and "Apollo" not in result.message


def test_approved_ocr_rechecked_before_publication(tmp_path, monkeypatch):
    target = (1, 2, (), "notes")
    monkeypatch.setattr(agent_local, "notepad", lambda: target)
    monkeypatch.setattr(agent_local.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    proc = Mock(returncode=0)
    proc.communicate.return_value = (b"API key is hidden", None)
    popen = Mock()
    popen.return_value.__enter__ = Mock(return_value=proc)
    popen.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(agent_local.subprocess, "Popen", popen)
    (tmp_path/"glide_perception.exe").touch()
    with pytest.raises(Refused, match="Protected"):
        agent_local.read_window(tmp_path, "ocr", lambda: True, target)


def test_workspace_scope_and_extended_display():
    first = dict(displays=2, windows=[["notepad", 1, "left", True], ["code", 2, "left", False]])
    second = dict(displays=2, windows=[["calculator", 1, "left", True], ["code", 2, "right", False]])
    step, = classify(addressed("What changed on my extended monitor?"), 2).steps
    assert step.target == "secondary_changes"
    done = Event()
    log = Mock()
    log.emit.side_effect = lambda *_a, **_kw: done.set()
    watch = WorkspaceWatch(Mock(side_effect=[first, second]), log)
    try:
        scope = (4, "head")
        watch.configure(scope)
        assert done.wait(1)
        done.clear()
        watch.configure(scope, True)
        assert done.wait(1)
        baseline = watch.baseline(scope, checked(second))
        assert baseline == checked(first)
        message = describe(checked(second), step.target, baseline).message
        assert "VS Code" in message and "Notepad" not in message and "Calculator" not in message
        watch.configure(None)
        assert watch.baseline(scope, checked(second)) is None
        assert not watch.latest and not watch.previous
        assert "notepad" not in str(log.emit.call_args_list)
    finally:
        watch.close()
    assert not watch.worker.is_alive()


def test_background_progress_only_retries_reads(monkeypatch):
    monkeypatch.setattr(agent_browser, "sleep", lambda _: None)
    from agent_web import make
    step = make("play",{"role":"result","position":1},"play first")
    operations, labels = [], []

    def request(ident, op, valid, **kwargs):
        operations.append(op)
        if op=="verify":
            return {"ok":True} if operations.count(op)>1 else {"wait":True}
        return {"begin":{"started":True},"prepare":{"ticket":"once","host":"example.org","destination":"","target":"Lesson"},"apply":{"applied":True}}[op]

    assert agent_browser.automate(step, lambda: True, request, background=True, progress=labels.append).verified
    assert operations == ["begin","prepare","apply","verify","verify"]
    assert len(labels) == 4
