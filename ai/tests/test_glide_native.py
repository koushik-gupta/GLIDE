"""Portable tests of the native boundary. No installed model or desktop required."""
from unittest.mock import Mock

import numpy as np
import pytest

import glide_native
from agent_policy import Plan, Refused, plan
from agent_runner import Runner
from agent_workflow import classify
from voice.handsfree import TurnFilter, retry_candidate
from voice.interruption import recognize
from voice.recognition import glide_native_stt as stt


def test_pcm_sent_once_and_abandoned_turn_reset(monkeypatch):
    sent = []

    def decode(header, payload, **kwargs):
        sent.append((header["id"], np.frombuffer(payload, "<f4").tolist()))
        return dict(header, text="hello")

    worker = Mock()
    worker.call.side_effect = decode
    monkeypatch.setattr(stt, "Worker", lambda *args: worker)
    recognizer = stt.RustSpeech("cohere")
    wave = np.arange(4)
    recognizer.transcribe(wave[:2], 1, turn="old", final=False)
    recognizer.transcribe(wave[:3], 1, turn="a", final=False)
    result = recognizer.transcribe(wave, 1, turn="a")
    recognizer.transcribe(wave[:1], 1)
    assert sent == [(1, [0, 1]), (2, [0, 1, 2]), (2, [3]), (3, [0])]
    assert result.metrics.avg_logprob is None
    worker.call.side_effect = lambda *a, **kw: {"id": 1, "final": True, "text": "click"}
    with pytest.raises(RuntimeError):
        recognizer.transcribe(wave, 1)
    recognizer.close()
    worker.close.assert_called_once()


def speech(text, when=1050):
    return stt.NativeResult(text, text, stt.NativeMetrics(50), when)


@pytest.mark.parametrize("text", ["Glide continue explaining", "Glide click the first video",
                                  "Glide list controls", "Glide which tab has Gmail open"])
def test_native_turns(text):
    result = speech(text)
    assert not retry_candidate(result, 100, 1000, False)
    assert TurnFilter().accept(result, 100, 1000)


def test_no_pointer_or_stale_turn_and_interrupt_echo_filter():
    assert not TurnFilter().accept(speech("Glide click here"), 100, 1000)
    assert not TurnFilter().accept(speech("Glide open Chrome", 4000), 100, 1000)
    args = (speech("Glide stop"), 100, 1000, ("speech", 1))
    assert recognize(*args, "", live=True)
    assert not recognize(*args, "Glide stop", live=True)


@pytest.mark.parametrize("text, target, automatic", [
    ("Find the Settings button", "find", True), ("Which tab has Gmail open?", "tabs", True),
    ("List visible controls", "controls", True), ("Focus control Search", "focus", False),
    ("Check box Word wrap", "check", False), ("Uncheck box Word wrap", "uncheck", False)])
def test_ui_policy(text, target, automatic):
    flow = classify(text, 4)
    assert flow.steps[0].target == target and flow.approval != automatic
    assert flow.label
    with pytest.raises(Refused):
        Plan("uia", "click", "Settings")


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setattr(glide_native, "foreground", lambda: (7, 10))
    d = glide_native.Desktop()
    d.worker = Mock()
    return d


WINDOW = {"window": [7, "chrome.exe", "Home"]}


def run(d, text):
    return d.run(plan(text), lambda: True, (7, 10), "run", 0, 3)


def test_filter_tabs(desktop, monkeypatch):
    monkeypatch.setenv("GLIDE_PRIVATE", "payroll")
    desktop.worker.call.side_effect = [WINDOW, {"labels": ["Gmail", "OTP Gmail", "Gmail Payroll", "Docs"]}]
    assert run(desktop, "Which tab has Gmail open").message == "Gmail"


def test_protected_window_never_scanned(desktop, monkeypatch):
    monkeypatch.setenv("GLIDE_PRIVATE", "chrome")
    worker = desktop.worker
    worker.call.return_value = WINDOW
    with pytest.raises(Refused):
        run(desktop, "List controls")
    assert worker.call.call_count == 1 and desktop.worker is None


def test_focus_reauthorize(desktop, monkeypatch):
    monkeypatch.setattr(glide_native, "foreground", Mock(side_effect=[(7, 10), (7, 11)]))
    worker = desktop.worker
    worker.call.side_effect = [WINDOW, {"authorize": "run", "step": 0}]
    with pytest.raises(Refused):
        run(desktop, "Focus field Search")
    assert worker.call.call_count == 2 and desktop.worker is None


def test_unverified_toggle_never_replayed(desktop):
    desktop.worker.call.side_effect = [WINDOW, {"authorize": "run", "step": 0}, {"verified": False}]
    assert not run(desktop, "Check box Word wrap").verified
    assert desktop.worker.call.call_count == 3


def test_workflow_binds_named_application(desktop):
    runner = Runner()
    try:
        flow = classify("Open Notepad then list controls", 4)
        with pytest.raises(Refused):
            runner.prepare(flow)
        runner.desktop = desktop
        runner.workspace_session = (3, "assistant")
        runner.prepare(flow)
        assert runner.native_run[0] == "notepad"
        desktop.worker.call.return_value = WINDOW
        with pytest.raises(Refused):
            desktop.run(flow.steps[-1], lambda: True, "notepad", "run", 1, 3)
        with pytest.raises(Refused):
            runner.prepare(classify("Open Notepad then focus field Search", 4))
    finally:
        runner.close()


def test_private_pipe_binary_audio_and_timeout(monkeypatch):
    import sys
    # Launch a real subprocess speaking the same framed protocol.
    monkeypatch.setattr(glide_native, "EXE", sys.executable)
    child = """
import json, sys, time
print('{"ready":1}', flush=True)
header = json.loads(sys.stdin.buffer.readline())
pcm = sys.stdin.buffer.read(header["samples"]*4)
print(json.dumps({"received": list(pcm)}), flush=True)
time.sleep(10)
"""
    worker = glide_native.Worker("-c", child)
    try:
        payload = bytes([0, 10, 13, 255])*2048
        assert worker.call({"samples": 2048}, payload)["received"] == list(payload)
        with pytest.raises(Refused):
            worker.call({"samples": 0}, timeout=.1)
        assert worker.proc.poll() is not None
    finally:
        worker.close()
