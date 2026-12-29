"""Assistant recovery without launching real tools, audio or a network request."""
import json
from threading import Event
from unittest.mock import Mock

import pytest

import desktop_audio as audio
import glide
from island.state import snapshot
from voice.handsfree import Turn, addressed
from voice.session_log import ConversationLog


def assistant():
    c = Mock(armed=False, assistant_active=True, epoch=10, mode="head",
             voice_since=100, armed_since=100, held_until=0, scroll_until=0)
    c.hand.down = False
    c.pointer.status = "paused"
    d = glide.Dialogue(Event(), Mock(), runner=Mock())
    d.speaker = Mock()
    d.speaker.muted.return_value = False
    d.speaker.busy.is_set.return_value = False
    d.hands_free = d.ambient_ready = True
    d.runner.submit.return_value = True
    return d, c


def test_question_then_notepad_then_another_question(tmp_path, monkeypatch):
    d, c = assistant()
    log = d.log = ConversationLog(tmp_path)
    now = 1200
    monkeypatch.setattr(glide, "clock", lambda: now)
    try:
        for prompt, answer in [("What is Python?", "A programming language."),
                               ("Okay, now open Notepad", "Notepad opened."),
                               ("What is the capital of India?", "New Delhi.")]:
            text = addressed(prompt, followup=True)
            assert d.ambient(Turn(text, now-700, now-200, ""), c, Mock(), now)
            if d.task:
                d.update(-1, c)
                d.runner.poll.return_value = glide.Outcome(answer, True)
            else:
                d.future.result.return_value = glide.Reply(answer)
            d.update(-1, c)
            assert not d.future and not d.task and not d.running
            d.speaker.say.assert_called_with(answer)
            d.speaker.muted.return_value = d.speaker.busy.is_set.return_value = True
            d.settle_display(now)
            assert snapshot(d, c, True, 0, 0).phase == "speaking"
            d.speaker.muted.return_value = d.speaker.busy.is_set.return_value = False
            d.settle_display(now+1000)
            v = snapshot(d, c, True, 0, 0)
            assert v.phase == "reply" and v.detail == answer and v.ambient
            log.state(v, True)
            now += 2000
        d.settle_display(now+10000)
        assert snapshot(d, c, True, 0, 0).phase == "idle"
        assert d.runner.submit.call_count == 1
        assert d.pool.submit.call_count == 2
    finally:
        log.close()
    events = [json.loads(line) for line in log.path.read_text().splitlines()]
    assert [e["text"] for e in events if e["event"] == "user"] == [
        "What is Python", "open Notepad", "What is the capital of India"]
    assert [e["text"] for e in events if e["event"] == "assistant"] == [
        "A programming language.", "Notepad opened.", "New Delhi."]
    assert events[-1]["event"] == "end"


@pytest.mark.parametrize("failure", ["timeout", "cancel"])
def test_hung_windows_voice_can_be_terminated(monkeypatch, failure):
    child = Mock()
    child.poll.return_value = None
    cancel = Event()
    def stuck(payload, timeout):
        assert payload == b"Hello" and timeout < 1
        if failure == "cancel":
            cancel.set()
        raise audio.subprocess.TimeoutExpired("voice", timeout)
    child.communicate.side_effect = stuck
    spawn = Mock(return_value=child)
    monkeypatch.setattr(audio.subprocess, "Popen", spawn)
    monkeypatch.setenv("GROQ_API_KEY", "not-for-speech")
    monkeypatch.setattr(audio, "monotonic", Mock(side_effect=[0, 1, 120]))
    assert audio.speak("Hello", cancel) == ("timeout" if failure == "timeout" else "cancelled")
    child.kill.assert_called_once()
    child.wait.assert_called_once()
    assert "GROQ_API_KEY" not in spawn.call_args.kwargs["env"]
    assert "Hello" not in str(spawn.call_args.args)


def test_timeout_falls_back_to_available_mic(monkeypatch):
    monkeypatch.setattr(audio, "speak", Mock(return_value="timeout"))
    speaker = audio.Speaker()
    speaker.say("Hello")
    speaker.pool.shutdown()
    assert speaker.disabled and not speaker.busy.is_set()
    assert not speaker.muted((speaker.quiet_until + 1) * 1000)
    speaker.say("Never wait for a second stalled voice.")
    audio.speak.assert_called_once()


def test_explicit_capture_timeout_cancel_and_retry(monkeypatch):
    d, c = assistant()
    now = 0
    monkeypatch.setattr(glide, "clock", lambda: now)
    d.begin(c)
    first = d.request.ticket
    now = 26000
    assert "timed out" in d.update(-1, c)
    assert not d.waiting and not d.request.is_set()
    d.begin(c)
    assert d.request.ticket != first
    d.update(88, c)
    assert not d.waiting and not d.request.is_set()
    d.pool.submit.assert_not_called()


def test_private_conversations_and_ui_state(tmp_path):
    log = ConversationLog(tmp_path)
    try:
        log.conversation("user", "What is my password secretvalue", source="typed")
        log.conversation("assistant", "gsk_12345", source="cloud")
        log.conversation("assistant", "hidden contents", source="tool", private=True)
        log.state(Mock(phase="reply", status="voice only", ambient=True, detail="hidden contents"),
                  True, (0, False, "reply"))
    finally:
        log.close()
    raw = log.path.read_text()
    assert "hidden contents" not in raw and "secretvalue" not in raw and "gsk_" not in raw
    assert raw.count("[redacted]") == 3 and "ui_delay_ms" in raw


def test_display_does_not_erase_pending_review():
    d, c = assistant()
    d.typed("What is my address?", c)
    d.settle_display(0)
    d.settle_display(100000)
    assert d.draft and snapshot(d, c, True, 0, 0).phase == "review"
    d.pool.submit.assert_not_called()


def test_debug_recording_preserves_audio_and_long_transcripts(tmp_path):
    import wave
    import numpy as np
    from voice.audio.utterance_manager import CompletedUtterance
    log = ConversationLog(tmp_path, full=True)
    clip = CompletedUtterance("first", np.linspace(-1, 1, 1600), 16000, 1, 101, 100)
    text = "Read tab " + "বাংলা" * 1500
    try:
        log.clip(clip, "hands_free")
        for _ in range(350):
            log.conversation("user", text, source="hands_free", private=True)
    finally:
        log.close()
    rows = [json.loads(line) for line in log.path.read_text().splitlines()]
    assert len(rows) == 353 and rows[-2]["text"] == text
    assert rows[1]["utterance_id"] == "first"
    with wave.open(str(tmp_path / rows[1]["audio"])) as audio:
        assert (audio.getnframes(), audio.getframerate(), audio.getsampwidth()) == (1600, 16000, 2)
