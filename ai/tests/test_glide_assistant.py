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


@pytest.mark.parametrize("status", ["calibrating", "lost", "voice only"])
@pytest.mark.parametrize("action", ["click", "scroll down"])
def test_stationary_voice_without_tracking(controller, status, action):
    from input_client import CursorInfo
    c = controller
    c.voice_only = status == "voice only"
    c.head.status = status
    c.client.query_cursor.return_value = CursorInfo(x=.27, y=.36, ok=True, fresh=True)
    c.step(None, 200)
    c.onset(300)
    c.step(None, 450)
    c.command(action, 300, 600)
    c.command(action, 300, 620)
    assert c.client.scroll.call_count == int(action == "scroll down")
    assert c.client.set_button.call_count == int(action == "click")
    assert not c.scroll_until and not c.held_until
    c.client.move.assert_not_called()


@pytest.mark.parametrize("reason", ["drift", "monitor", "stale", "hold", "override"])
def test_stationary_voice_never_uses_changed_target(controller, reason):
    from input_client import CursorInfo
    c = controller
    c.head.status = "lost"
    cursor = CursorInfo(x=.27, y=.36, ok=True, fresh=True)
    c.client.query_cursor.return_value = cursor
    c.onset(300)
    if reason == "drift":
        cursor.x = .28
    if reason == "monitor":
        cursor.display_id = "other"
    if reason == "stale":
        cursor.fresh = False
    if reason == "override":
        c.reset(400)
    c.command("hold" if reason == "hold" else "click", 300, 600)
    c.client.set_button.assert_not_called()


@pytest.mark.parametrize("phrase", ["centre", "center", "please centre the cursor",
                                    "calibrate", "recalibrate", "calibrate tracking"])
def test_spoken_center_during_loss(controller, phrase):
    from input_client import CursorInfo
    from voice.commands import interpret
    c = controller
    c.head.status = "lost"
    c.head.pointer.calibrated_span = 100
    c.client.query_cursor.return_value = CursorInfo(x=.9, y=.1, ok=True, fresh=True)
    c.step(None, 450)
    c.command(interpret(phrase), 300, 600)
    assert c.client.move.call_args.args == (.5, .5)
    assert c.head.pointer.calibrated_span == (None if "calibrate" in phrase else 100)
    c.command("center", 300, 700)
    c.client.move.assert_called_once()


def test_switch_mode_without_pose(controller):
    controller.head.status = "lost"
    controller.step(None, 550)
    controller.command("hand mode", 300, 600)
    assert controller.mode == "hand"


def test_audio_gap_does_not_restart_calibration(controller):
    c = controller
    c.audio_gap(200)
    assert c.head.epoch == 5 and c.anchor is None
    c.command("hand mode", 100, 500)
    assert c.mode == "head"


def test_stuck_driver_cannot_block_voice_loop(monkeypatch):
    import glide
    started, unblock = Event(), Event()
    tracker = Mock()
    def stalled(**kwargs):
        started.set()
        unblock.wait(3)
        return glide.TrackerFrame(None, 0, 0, 0)
    tracker.read_with_status.side_effect = stalled
    monkeypatch.setattr(glide, "HybridTracker", lambda **kwargs: tracker)
    feed = glide.CameraFeed(0, "head")
    try:
        assert started.wait(2)
        assert feed.read("head").status == glide.FrameStatus.CAMERA_PROCESSING_STALL
        assert feed.worker.is_alive()
    finally:
        unblock.set()
        feed.close()
    tracker.stop.assert_called_once()


def test_missing_camera_falls_back_to_voice(monkeypatch):
    import glide
    tracker = Mock()
    tracker.start.return_value = False
    monkeypatch.setattr(glide, "HybridTracker", lambda **kwargs: tracker)
    feed = glide.CameraFeed(0, "head")
    feed.close()
    assert feed.read("head") is None
    tracker.stop.assert_called_once()


def test_stationary_command_can_finish_after_calibration(controller):
    from input_client import CursorInfo
    c = controller
    c.head.status = "calibrating"
    c.client.query_cursor.return_value = CursorInfo(x=.5, y=.5, ok=True, fresh=True)
    c.onset(300)
    c.step(None, 400)
    c.head.status = "tracking"
    c.step(None, 500)
    c.command("click", 300, 700)
    c.client.set_button.assert_called_once()
    c.client.move.assert_not_called()


def test_wake_calibration_uses_fresh_pose_and_waits_for_lock(monkeypatch):
    from types import SimpleNamespace
    from head.pose import Pose
    from input_client import CursorInfo
    import glide
    import unified_control
    from head import desktop

    client = Mock(paused=False)
    client.query_health.return_value = dict(bridge_epoch=5, bridge_active=True, bridge_center=False,
        backend_ready=True, hand_mode=True, hand_buttons=True, voice_controls=True)
    client.query_cursor.return_value = CursorInfo(x=.8, y=.1, ok=True, fresh=True)
    c = UnifiedControl(client)
    t = [10.]
    timer = SimpleNamespace(perf_counter=lambda: t[0])
    monkeypatch.setattr(unified_control, "time", timer)
    monkeypatch.setattr(desktop, "time", timer)
    monkeypatch.setattr(glide, "clock", lambda: 10200)
    monkeypatch.setattr(unified_control, "estimate", lambda f, **k: f.pose)

    def tick(ts, span=100):
        t[0] = ts
        pose = Pose(ts, 0, 0, 0, .8, .5, .5, 345, 200, span) if span else None
        return c.step(SimpleNamespace(capture_t=ts, pose=pose), round(1000*ts))

    tick(10.)
    c.head.pointer.calibrated_span = 100
    d = Dialogue(Event(), Mock(), runner=Mock())
    d.begin(c)
    t[0] = 10.2
    d.review("Please calibrate.", c)
    assert c.message == "Calibrating"
    assert c.head.pointer.calibrated_span is None
    assert c.head.sent == (.5, .5)
    tick(10.2)
    assert c.head.pointer.seed is None
    assert tick(11., None) == "Show your face"
    assert tick(11.05, 120) == "Hold still"
    assert tick(11.15, 120) is None
    assert tick(11.28, 120) == "Calibrated"
    assert c.head.pointer.calibrated_span == 120
    assert c.head.pointer.reference == pytest.approx((90*345/120, 75*200/120))
    assert tick(11.36, 120) is None
    client.move.assert_called_once()
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("reason,expected", [
    ("paused", "Paused"), ("camera", "Voice only"), ("stale", "Repeat"),
    ("epoch", "Session changed"), ("drag", "Release")])
def test_calibration_blockers_are_visible(controller, reason, expected):
    c = controller
    if reason == "paused":
        c.armed = False
    if reason == "camera":
        c.voice_only = True
    if reason == "stale":
        c.voice_since = 450
    if reason == "epoch":
        c.client.query_health.return_value.update(bridge_epoch=9)
    if reason == "drag":
        c.hand.down = True
    c.command("calibrate", 300, 600)
    assert c.message.startswith(expected)
    assert c.calibration_start is None
    c.client.move.assert_not_called()


def test_followup_payload_has_two_bounded_turns_and_no_tools(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test_key_0123456789")
    connect = Mock()
    monkeypatch.setattr(gateway.http.client, "HTTPSConnection", connect)
    conn = connect.return_value
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"choices":[{"message":{"content":"reply"}}]}'
    history = (("old", "old answer"), ("q" * 400, "a" * 900), ("why", "because"))
    gateway.ask("simplify that", history=history)
    payload = json.loads(conn.request.call_args.args[2])
    assert "tools" not in payload
    assert payload["messages"][1:] == [
        {"role": "user", "content": "q" * 300},
        {"role": "assistant", "content": "a" * 800},
        {"role": "user", "content": "why"},
        {"role": "assistant", "content": "because"},
        {"role": "user", "content": "simplify that"},
    ]


def test_native_head_commands_through_handsfree(controller):
    from voice.handsfree import TurnFilter
    from voice.recognition.glide_native_stt import NativeResult, NativeMetrics
    c = controller
    c.assistant_active = True
    d = Dialogue(Event(), Mock())
    d.hands_free = d.ambient_ready = d.live_voice = True
    decoder = TurnFilter()

    def say(text, start):
        c.onset(start)
        result = NativeResult(text, text, NativeMetrics(30), start+650)
        turn = decoder.accept(result, start, start+400, head=True)
        assert turn and d.ambient(turn, c, None, start+700)

    say("Hold.", 100)
    assert c.held_until and c.client.set_button.call_count == 1
    say("Release!", 1100)
    c.client.release_all.assert_called_once()
    assert not c.held_until and c.head.epoch == 5
    say("Scroll down.", 2100)
    assert c.direction == -1 and c.scroll_until
    say("Scroll up.", 3100)
    assert c.direction == 1 and c.client.scroll.call_count == 2
    say("Stop scrolling.", 4100)
    assert not c.scroll_until


@pytest.mark.parametrize("command", ["scroll down", "scroll up", "hold", "release"])
def test_native_head_command_during_reply(controller, command):
    from voice.interruption import recognize
    from voice.recognition.glide_native_stt import NativeResult, NativeMetrics
    c = controller
    c.assistant_active = True
    d = Dialogue(Event(), Mock(), Mock(sequence=1))
    d.hands_free = d.live_voice = d.barge_in = True
    target = d.interruption_target(c)
    if command == "release":
        c.held_until = 7000
    result = NativeResult(command, command, NativeMetrics(30), 800)
    args = (result, 100, 550, target)
    assert not recognize(*args, command, live=True, head=True)
    assert not recognize(*args, "", live=True)
    action = recognize(*args, "Something else", live=True, head=True)
    assert action.pointer == command and d.barge(action, c, 850)
    assert not c.held_until if command == "release" else bool(c.held_until or c.scroll_until)


@pytest.mark.parametrize("phrase,count", [("Click.", 1), ("Double click", 2), ("Right click", 1)])
def test_armed_native_click(controller, phrase, count):
    from voice.handsfree import TurnFilter
    from voice.recognition.glide_native_stt import NativeResult, NativeMetrics
    result = NativeResult(phrase, phrase, NativeMetrics(40), 700)
    assert not TurnFilter().accept(result, 100, 500)
    turn = TurnFilter().accept(result, 100, 500, head=True)
    d = Dialogue(Event(), Mock())
    d.hands_free = d.live_voice = d.ambient_ready = True
    controller.assistant_active = True
    assert d.ambient(turn, controller, None, 750)
    assert controller.client.set_button.call_count == count
    assert controller.client.release_all.call_count == count
    assert not d.ambient(turn, controller, None, 760)
    assert controller.client.set_button.call_count == count
