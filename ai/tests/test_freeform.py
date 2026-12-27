"""Free-form interpretation, explicit confirmation and keyboard ownership."""
from concurrent.futures import Future
from threading import Event
from unittest.mock import Mock

import pytest

import glide
from glide_assistant import AssistantError
from voice import intent
from voice.commands import COMMANDS, interpret


@pytest.mark.parametrize("phrase", [
    "pause the cursor", "stop tracking", "resume GLIDE", "please disable controls",
    "freeze the pointer", "could you turn off tracking for a while", "activate glide",
    "resume tracking", "stop the assistant", "can you pause the tracking?",
])
def test_keyboard_only(monkeypatch, phrase):
    cloud = Mock()
    monkeypatch.setattr(intent, "ask", cloud)
    assert not interpret(phrase)
    assert intent.resolve(phrase) == intent.Reply(intent.KEYS)
    cloud.assert_not_called()


def test_strict_intent_schema(monkeypatch):
    cloud = Mock(return_value='{"action":"scroll down","reply":""}')
    monkeypatch.setattr(intent, "ask", cloud)
    assert intent.resolve("Let me read the next section below").action == "scroll down"
    fmt = cloud.call_args.kwargs["response_format"]["json_schema"]
    allowed = fmt["schema"]["properties"]["action"]["enum"]
    assert fmt["strict"] and set(allowed) == set(COMMANDS) | {"none"}
    assert not set(allowed) & {"resume", "pause", "pause tracking", "resume tracking"}


@pytest.mark.parametrize("raw", [
    "click", "null", "[]", '{"action":null,"reply":""}',
    '{"action":"click","reply":"","code":"malicious"}',
    '{"action":"none","action":"click","reply":""}',
])
def test_malformed_model_reply(monkeypatch, raw):
    monkeypatch.setattr(intent, "ask", Mock(return_value=raw))
    with pytest.raises(AssistantError):
        intent.resolve("help")


@pytest.mark.parametrize("raw", [
    '{"action":"pause tracking","reply":""}', '{"action":"shell","reply":""}',
    '{"action":"click","reply":"Are you sure?"}', '{"action":"none","reply":"click"}',
])
def test_invalid_action_or_plain_text_never_executes(monkeypatch, raw):
    monkeypatch.setattr(intent, "ask", Mock(return_value=raw))
    assert not intent.resolve("What do I do here?").action


@pytest.mark.parametrize("phrase", ["Do not click", "Don't click", "Click and then scroll",
                                    "Click or hold", "If possible, don’t click this"])
def test_model_cannot_override_negative_or_compound_request(monkeypatch, phrase):
    monkeypatch.setattr(intent, "ask", Mock(return_value='{"action":"click","reply":""}'))
    assert not intent.resolve(phrase).action


@pytest.fixture
def pending_request(monkeypatch):
    now = [100]
    monkeypatch.setattr(glide, "clock", lambda: now[0])
    c = Mock(armed=True, mode="head", epoch=5, since=50, held_until=0, scroll_until=0)
    c.hand.down = False
    c.pointer.status = "tracking"
    c.pointer.epoch = 5
    future = Future()
    pool = Mock()
    pool.submit.return_value = future
    d = glide.Dialogue(Event(), pool)
    d.begin(c)
    d.review("Select what's under the pointer")
    pool.submit.assert_called_once()
    d.update(13, c)
    return d, c, future, now


def test_one_shot_target_confirmation(pending_request):
    d, c, future, now = pending_request
    future.set_result(intent.Reply("", "click"))
    d.update(121, c)
    assert d.proposal == "click"
    d.update(13, c)
    c.command.assert_not_called()
    now[0] += 300
    d.update(ord("Y"), c)
    d.update(ord("Y"), c)
    c.onset.assert_called_once_with(400)
    c.command.assert_called_once_with("click", 400, 400)


@pytest.mark.parametrize("reason", ["timeout", "cancel", "epoch", "mode", "lost", "pinch", "disarm", "scroll"])
def test_stale_confirmation_discarded(pending_request, reason):
    d, c, future, now = pending_request
    future.set_result(intent.Reply("", "click"))
    d.update(-1, c)
    if reason == "timeout":
        now[0] += 10000
    elif reason == "cancel":
        d.update(ord("x"), c)
    elif reason == "epoch":
        c.epoch = 9
    elif reason == "mode":
        c.mode = "hand"
    elif reason == "lost":
        c.pointer.status = "lost"
    elif reason == "pinch":
        c.hand.down = True
    elif reason == "disarm":
        c.armed = False
    elif reason == "scroll":
        c.scroll_until = 200
    d.update(ord("y"), c)
    assert not d.proposal
    c.command.assert_not_called()


def test_delayed_media_action_after_rearm(pending_request):
    d, c, future, now = pending_request
    media = Mock()
    c.epoch = 9
    future.set_result(intent.Reply("", "pause video"))
    d.update(-1, c, media)
    d.update(ord("y"), c, media)
    media.submit.assert_not_called()


def test_media_does_not_click(pending_request):
    d, c, future, now = pending_request
    media = Mock()
    future.set_result(intent.Reply("", "play video"))
    d.update(-1, c, media)
    d.update(ord("y"), c, media)
    media.submit.assert_called_once_with("play video", c, 100, 100)
    c.command.assert_not_called()


@pytest.mark.parametrize("reason", ["timeout", "cancel", "tracking interruption"])
def test_pending_result_cannot_replay(pending_request, reason):
    d, c, future, now = pending_request
    future.set_running_or_notify_cancel()
    if reason == "timeout":
        now[0] += 20001
    elif reason == "tracking interruption":
        c.since = 150
    d.update(ord("x") if reason == "cancel" else -1, c)
    future.set_result(intent.Reply("", "click"))
    d.update(-1, c)
    d.update(ord("y"), c)
    c.command.assert_not_called()
    assert not d.proposal
