import asyncio
from concurrent.futures import Future
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import desktop_audio as audio
from glide import Dialogue
from voice.intent import Reply
from voice.commands import GRAMMAR, interpret


@pytest.mark.parametrize("phrase,command", [
    ("Can you please click on this?", "click"),
    ("Please double-click here", "double click"),
    ("Would you switch to hand mode for me?", "hand mode"),
    ("Use head tracking", "head mode"),
    ("Scroll the page down a little", "scroll down"),
    ("Could you scroll up a bit?", "scroll up"),
    ("Let go now", "release"),
    ("Please click and hold", "hold"),
    ("Go ahead and center the cursor", "center"),
    ("play the video", "play video"),
    ("Pause", "pause video"),
    ("play", "play video"),
    ("Resume", "play video"),
    ("Pause the YouTube video right now", "pause video"),
    ("Could you please play the video for me?", "play video"),
    ("play you tube", "play video"),
])
def test_natural_phrase(phrase, command):
    assert interpret(phrase) == command
    assert set(phrase.lower().strip("?").replace("-", " ").split()) <= set(" ".join(GRAMMAR).split())


@pytest.mark.parametrize("phrase", [
    "Don't pause", "please do not click", "play and pause", "never click that",
    "if I say click", "click [unk]", "can you explain how to play the video",
    "pause tracking", "resume tracking", "pause glide", "resume glide",
    "pause tracking and play the video", "I said click here", "do not play it please"
])
def test_no_partial_actions(phrase):
    assert not interpret(phrase)


@pytest.mark.parametrize("command", ["play video", "pause video"])
def test_media_uses_requested_operation_only(command):
    session = SimpleNamespace(try_pause_async=AsyncMock(return_value=True),
                              try_play_async=AsyncMock(return_value=True))
    manager = Mock()
    manager.get_current_session.return_value = session
    assert asyncio.run(audio._playback(manager, command, lambda: True)) == command + " requested"
    assert session.try_pause_async.await_count == int(command == "pause video")
    assert session.try_play_async.await_count == int(command == "play video")
    assert "expired" in asyncio.run(audio._playback(manager, command, lambda: False))
    assert session.try_play_async.await_count + session.try_pause_async.await_count == 1
    manager.get_current_session.return_value = None
    assert "No media" in asyncio.run(audio._playback(manager, command, lambda: True))


def test_media_rechecks_arm_and_session(monkeypatch):
    media = audio.Media()
    control = SimpleNamespace(armed=False, epoch=8, armed_since=100)
    submit = Mock()
    monkeypatch.setattr(media.pool, "submit", submit)
    try:
        media.submit("play video", control, 150, 300)
        control.armed = True
        media.submit("play video", control, 90, 300)
        submit.assert_not_called()
        media.submit("play video", control, 150, 300)
        valid = submit.call_args.args[-1]
        assert valid()
        control.epoch += 4
        assert not valid()
    finally:
        media.close()


def test_reply_is_spoken_once_and_can_be_interrupted():
    speaker = Mock()
    speaker.muted.return_value = False
    dialogue = Dialogue(Event(), Mock(), speaker)
    dialogue.future = Future()
    dialogue.expiry = float("inf")
    dialogue.future.set_result(Reply("Pause the video"))
    dialogue.update(-1)
    dialogue.update(ord("x"))
    speaker.say.assert_called_once_with("Pause the video")
    speaker.cancel.set.assert_called_once()
    speaker.muted.return_value = True
    dialogue.begin(Mock())
    assert not dialogue.request.is_set()


def test_speech_mutes_during_playback_and_drops_buffered_audio(monkeypatch):
    speaker = audio.Speaker()
    started = Event()
    def fake_speak(text, cancel):
        started.set()
        cancel.wait(2)
    monkeypatch.setattr(audio, "speak", fake_speak)
    try:
        speaker.say("click")
        assert started.wait(1) and speaker.muted()
    finally:
        speaker.cancel.set()
        speaker.pool.shutdown()
    assert not speaker.busy.is_set()
    assert speaker.muted((speaker.quiet_until - .1) * 1000)
    assert not speaker.muted((speaker.quiet_until + .1) * 1000)


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows projections")
def test_windows_media_bindings_available():
    import pythoncom
    from win32com.client import Dispatch
    from winrt.runtime import ApartmentType, init_apartment
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
    assert callable(Dispatch) and callable(pythoncom.CoInitialize)
    assert callable(init_apartment) and ApartmentType.MULTI_THREADED is not None
    assert callable(GlobalSystemMediaTransportControlsSessionManager.request_async)
