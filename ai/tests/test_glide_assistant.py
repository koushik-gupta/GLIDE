import json
from concurrent.futures import Future
from threading import Event
from unittest.mock import Mock

import pytest

import glide_assistant as gateway
from glide import Dialogue
from voice.intent import resolve, Reply
from unified_control import UnifiedControl


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GLIDE_LLM_MODEL", raising=False)
    return tmp_path / ".env"


def test_settings(config, monkeypatch):
    with pytest.raises(gateway.AssistantError):
        gateway.settings(config)
    config.write_text('GROQ_API_KEY="test_key_0123456789"\nGLIDE_LLM_MODEL=test/model', encoding="utf-8-sig")
    assert gateway.settings(config) == ("test_key_0123456789", "test/model")
    monkeypatch.setenv("GROQ_API_KEY", "other_key_12345678")
    assert gateway.settings(config)[0] == "other_key_12345678"


def test_setup_never_overwrites_files(config, monkeypatch):
    import assistant
    monkeypatch.setattr(assistant, "ROOT", config.parent)
    monkeypatch.setattr(assistant, "settings", Mock(side_effect=gateway.AssistantError("missing")))
    assistant.main()
    assert config.read_text() == "GROQ_API_KEY=\n"
    config.write_text("OTHER=keep")
    assistant.main()
    assert config.read_text() == "OTHER=keep"


@pytest.mark.parametrize("status", [200, 302, 401, 429, 503, "timeout", "invalid"])
def test_only_confirmed_text_no_redirects_or_error_secrets(monkeypatch, status):
    key = "test_key_0123456789"
    monkeypatch.setenv("GROQ_API_KEY", key)
    monkeypatch.setenv("GLIDE_LLM_MODEL", "test/model")
    connect = Mock()
    monkeypatch.setattr(gateway.http.client, "HTTPSConnection", connect)
    conn = connect.return_value
    response = conn.getresponse.return_value
    response.status = 200 if status == "invalid" else status
    response.read.return_value = (b"{}" if status == "invalid" else
                                  b'{"choices":[{"message":{"content":"click"}}]}')
    if status == "timeout":
        conn.getresponse.side_effect = TimeoutError(key)
    if status == 200:
        assert gateway.ask("test") == "click"
    else:
        with pytest.raises(gateway.AssistantError) as error:
            gateway.ask("test")
        assert key not in str(error.value)
    connect.assert_called_once_with("api.groq.com", timeout=18)
    method, path, body, headers = conn.request.call_args.args
    assert method == "POST" and path == "/openai/v1/chat/completions"
    assert key not in body and headers["Authorization"] == "Bearer " + key
    assert json.loads(body)["messages"][-1] == {"role": "user", "content": "test"}
    assert "tools" not in json.loads(body)
    conn.close.assert_called_once()


def test_draft_confirmation_and_slow_reply():
    pool, control = Mock(), Mock()
    control.held_until = control.hand.down = control.scroll_until = 0
    pending = Future()
    pool.submit.return_value = pending
    d = Dialogue(Event(), pool)
    d.begin(control)
    assert d.request.is_set()
    d.review("secret")
    d.update(ord("x"))
    d.update(13)
    pool.submit.assert_not_called()
    d.review("test")
    d.update(13)
    d.update(13)
    pool.submit.assert_called_once_with(resolve, "test")
    pending.set_result(Reply("click"))
    d.update(-1)
    assert d.text == "click"
    control.command.assert_not_called()


@pytest.fixture
def controller(monkeypatch):
    monkeypatch.setattr("unified_control.estimate", lambda *args, **kwargs: None)
    client = Mock(paused=False)
    client.query_health.return_value = dict(bridge_epoch=5, bridge_active=True, bridge_center=False,
        backend_ready=True, hand_mode=True, hand_buttons=True, voice_controls=True)
    c = UnifiedControl(client)
    c.armed = True
    c.epoch = c.head.epoch = 5
    c.head.sent = (.5, .5)
    c.head.status = "tracking"
    c.head.step = Mock()
    c.onset(100)
    return c


@pytest.mark.parametrize("cmd,count", [("click", 1), ("double click", 2), ("right click", 1)])
def test_click_once_at_anchor(controller, cmd, count):
    c = controller
    c.head.sent = (.51, .5)
    c.command(cmd, 100, 600)
    c.command(cmd, 100, 601)
    assert c.client.move.call_args.args == (.5, .5)
    assert c.client.set_button.call_count == c.client.release_all.call_count == count


@pytest.mark.parametrize("cause", ["lost", "release", "timeout", "override", "hand mode"])
def test_end_hold(controller, cause):
    c = controller
    c.command("hold", 100, 500)
    assert c.held_until
    if cause == "lost":
        c.head.status = "lost"
        c.step(None, 900)
    elif cause == "override":
        c.client.query_health.return_value.update(bridge_epoch=8, bridge_active=False)
        c.step(None, 900)
    elif cause == "timeout":
        c.step(None, 8600)
    else:
        c.command(cause, 800, 1200)
    assert not c.held_until
    c.client.release_all.assert_called_once()


def test_scroll_bounded_and_no_click_after_drift(controller):
    c = controller
    c.head.sent = (.8, .8)
    c.step(None, 400)
    c.command("click", 100, 500)
    c.client.set_button.assert_not_called()
    c.onset(600)
    c.command("scroll up", 600, 900)
    c.step(None, 980)
    c.step(None, 4100)
    c.client.scroll.assert_called_once_with(vertical=1, source="voice-5", timeout=.35)


def test_voice_resume_cannot_override_native_pause(controller):
    c = controller
    c.client.query_health.return_value.update(bridge_epoch=8, bridge_active=False)
    c.step(None, 500)
    c.command("resume", 700, 1000)
    c.command("head mode", 800, 1200)
    c.client.resume.assert_not_called()


def test_unarmed_command_and_switch(controller):
    c = controller
    c.command("pause", 100, 300)
    c.command("resume", 700, 850)
    assert c.armed and c.anchor
    c.client.resume.assert_not_called()
    c.client.pause.assert_not_called()
    c.command("hand mode", 900, 1100)
    assert c.mode == "hand" and c.anchor is None
    c.command("head mode", 1200, 1400)
    assert c.mode == "head"


def test_voice_scroll_stops_on_request(controller):
    c = controller
    c.command("scroll down", 100, 500)
    c.step(None, 550)
    c.command("stop scrolling", 600, 900)
    c.step(None, 1000)
    c.client.scroll.assert_called_once_with(vertical=-1, source="voice-5", timeout=.35)


@pytest.mark.parametrize("direction,sign", [("up", 1), ("down", -1)])
def test_voice_wheel_immediate_after_drift(controller, direction, sign):
    c = controller
    c.head.sent = (.8, .8)
    c.step(None, 400)
    assert c.anchor is None
    c.command("scroll " + direction, 100, 500)
    c.client.scroll.assert_called_once_with(vertical=sign, source="voice-5", timeout=.35)
    c.step(None, 710)
    assert c.client.scroll.call_count == 2
    c.head.status = "lost"
    c.step(None, 940)
    assert c.client.scroll.call_count == 2 and not c.scroll_until
    c.client.move.assert_not_called()


@pytest.mark.parametrize("state", ["paused", "lost", "hold", "old"])
def test_no_voice_scroll_outside_valid_session(controller, state):
    c = controller
    if state == "paused":
        c.armed = False
    elif state == "lost":
        c.head.status = "lost"
    elif state == "hold":
        c.held_until = 5000
    else:
        c.since = 300
    c.command("scroll down", 100, 500)
    c.client.scroll.assert_not_called()


def test_rejected_wheel_stops(controller):
    controller.client.scroll.return_value = False
    controller.command("scroll up", 100, 500)
    assert not controller.scroll_until
    assert "rejected" in controller.message
