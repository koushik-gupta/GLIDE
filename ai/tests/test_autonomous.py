"""The front end sends speech and steering only, never executes a proposed tool."""
import json
from queue import Queue
from threading import Event
from unittest.mock import Mock

import pytest

import glide
import glide_native
from agent_autonomous import DesktopSession
from test_agent_correction import live
from voice.handsfree import Turn


@pytest.fixture
def pipe(monkeypatch):
    proc = Mock()
    packets, replies = [], Queue()
    replies.put(b'{"ready":2}')
    started = Event()

    def write(line):
        packet = json.loads(line)
        packets.append(packet)
        if packet["op"] == "run":
            started.set()
        if packet["op"] == "stop":
            replies.put(b'{"op":"end","success":false}')

    proc.stdin.write.side_effect = write
    proc.stdout.readline.side_effect = lambda _: replies.get(timeout=4)
    spawn = Mock(return_value=proc)
    monkeypatch.setattr(glide_native, "spawn", spawn)
    monkeypatch.setenv("GLIDE_PROVIDER", "ollama")
    monkeypatch.setenv("GLIDE_LLM_MODEL", "local")
    monkeypatch.setenv("GLIDE_PRIVATE", "Excluded")
    return started, packets, replies, spawn


@pytest.mark.parametrize("goal", [
    "Draft the sentence but don't send it", "Find the existing tab and scroll down", "Invert selection",
])
def test_hands_free_goal_reaches_native_without_review(live, pipe, goal):
    started, packets, replies, spawn = pipe
    d = live.d
    d.autonomous_seconds, d.ambient_ready = 60, True
    now = glide.clock()
    assert d.ambient(Turn(goal, now-700, now, ""), live.c, None, now)
    assert started.wait(4)
    spawn.assert_called_once_with("autonomous")
    assert packets == [dict(op="run", goal=goal, limit=4, seconds=60, provider="ollama",
                            model="local", key="", exclude="Excluded")]
    assert not d.draft and not d.proposal and not d.agent
    replies.put(b'{"op":"status","activity":"Acting","step":1}')
    replies.put(b'{"op":"end","success":true,"summary":"Finished"}')
    assert d.future.result(timeout=4) == "Finished"
    d.update(-1, live.c)
    assert not d.desktop_session and not d.future and not live.run.called
    live.c.client.release_all.assert_called()


def test_voice_steering_is_ordered_and_stop_releases(live, pipe):
    started, packets, _, _ = pipe
    live.d.autonomous_seconds = 60
    live.d.ambient_ready = True
    now = glide.clock()
    assert live.d.ambient(Turn("search cats", now-700, now, ""), live.c, None, now)
    assert started.wait(4)
    future = live.d.future
    assert live.hear("pause") and live.d.desktop_session.paused
    assert live.hear("actually search dogs instead")
    assert live.hear("resume") and not live.d.desktop_session.paused
    assert live.hear("stop")
    future.result(timeout=4)
    assert packets[1:] == [{"op":"pause"}, {"op":"correct","text":"actually search dogs instead"},
                           {"op":"resume"}, {"op":"stop"}]
    live.c.client.release_all.assert_called()
    assert not live.d.desktop_session


@pytest.mark.parametrize("reply", [b"", b"bad data", b'{"op":"click","approved":true}'])
def test_disconnect_or_invalid_packet_releases_without_dispatch(pipe, reply):
    _, packets, replies, _ = pipe
    replies.put(reply)
    release = Mock()
    task = DesktopSession("goal", 2, 30, lambda: True, release)
    assert "stopped" in task.run()
    release.assert_called_once()
    assert len(packets) == 1


def test_cancel_before_start_prevents_worker(pipe):
    release = Mock()
    task = DesktopSession("goal", 2, 30, lambda: True, release)
    task.steer(edit="change")
    task.cancel()
    assert task.run() == "Task stopped."
    pipe[-1].assert_not_called()
    release.assert_called()


@pytest.mark.parametrize("instruction", ["Draft a reply but don't send it", "Invert the selection", "click"])
@pytest.mark.parametrize("native", [True, False])
def test_only_addressed_whole_goals_reach_autonomous_mode(instruction, native):
    from types import SimpleNamespace
    from voice.handsfree import TurnFilter

    result = SimpleNamespace(transcript_raw=instruction, native=native, t_stt_complete_monotonic_ms=1100,
                             metrics=SimpleNamespace(avg_logprob=-.1, no_speech_prob=.1))
    assert TurnFilter().accept(result, 0, 1000, autonomous=True) is None
    result.transcript_raw = "Hey Glide, " + instruction
    turn = TurnFilter().accept(result, 0, 1000, autonomous=True)
    assert turn.text == instruction and not turn.command


def test_follow_up_reuses_only_a_successful_live_native_session(live, pipe):
    _, packets, replies, spawn = pipe
    proc = spawn.return_value
    proc.poll.return_value = None
    d = live.d
    d.autonomous_seconds, d.ambient_ready = 60, True

    for goal in ("Compare these items", "Show the cheaper one"):
        now = glide.clock()
        replies.put(b'{"op":"end","success":true,"session":true,"summary":"Done"}')
        assert d.ambient(Turn(goal, now-700, now, ""), live.c, None, now)
        assert d.future.result(timeout=4) == "Done"
        d.update(-1, live.c)
        assert d.native_idle and not d.desktop_session

    spawn.assert_called_once()
    assert packets[-1] == {"op": "goal", "goal": "Show the cheaper one"}
    proc.poll.return_value = 0
    live.c.epoch += 1
    d.update(-1, live.c)
    proc.stdin.close.assert_called_once()
    assert not d.native_idle


def test_failed_goal_cannot_retain_session(pipe):
    _, _, replies, spawn = pipe
    replies.put(b'{"op":"end","success":false,"session":true}')
    session = DesktopSession("goal", 2, 30, lambda: True, Mock())
    session.run()
    assert not session.reuse_until
    spawn.return_value.stdin.close.assert_called_once()


def test_full_local_debug_timeline(live, pipe, tmp_path):
    from voice.session_log import ConversationLog
    started, packets, replies, _ = pipe
    d = live.d
    log = d.log = ConversationLog(tmp_path, full=True)
    d.autonomous_seconds, d.ambient_ready = 60, True
    now = glide.clock()
    try:
        assert d.ambient(Turn("Read the first tab", now-700, now, "", now), live.c, None, now)
        assert started.wait(4) and packets[0]["debug"]
        assert live.hear("pause")
        assert live.hear("actually search dogs instead")
        assert live.hear("resume")
        replies.put(b'{"op":"status","step":1,"activity":"Acting"}')
        replies.put(b'{"op":"trace","run_id":"abc","trace":{"kind":"tool_result","content":"Found"}}')
        replies.put(json.dumps(dict(op="end", success=True, summary="Read the tab", steps=1,
                                   ms=123, full_summary="Read the tab" + "." * 8000)).encode())
        assert d.future.result(timeout=4) == "Read the tab"
        d.update(-1, live.c)
    finally:
        log.close()
    raw = log.path.read_text()
    assert "Excluded" not in raw and '"key":' not in raw
    events = [json.loads(line) for line in raw.splitlines()]
    assert len({e["turn_id"] for e in events if "turn_id" in e}) == 1
    assert [e["text"] for e in events if e["event"] == "user"] == [
        "Read the first tab", "pause", "actually search dogs instead", "resume"]
    assert [e["text"] for e in events if e["event"] == "assistant"][-1] == "Read the tab"
    assert next(e for e in events if e["event"] == "native_trace")["trace"]["content"] == "Found"
    result = next(e for e in events if e["event"] == "native_result")
    assert result["elapsed_ms"] == 123 and result["summary"] == "Read the tab" + "." * 8000
    assert events[-1]["dropped"] == 0


@pytest.mark.parametrize("text", [
    "Okay, explain machine learning.", "Give me a real-life example of machine learning.",
    "Do you know anything about machine learning?", "Please open Notepad.", "Open Notepad.",
    "Continue explaining.",
])
def test_native_followup_preserves_whole_request_only_inside_window(text):
    from types import SimpleNamespace
    from voice.handsfree import TurnFilter
    result = SimpleNamespace(native=True, metrics=None, transcript_raw=text, t_stt_complete_monotonic_ms=1100)
    assert TurnFilter().accept(result, 0, 1000, autonomous=True) is None
    turn = TurnFilter().accept(result, 0, 1000, autonomous=True, followup=True)
    assert turn and turn.text == text and not turn.command
    for phrase in ("I told him to open Notepad yesterday.", "click", "yes", "don't send it"):
        result.transcript_raw = phrase
        assert TurnFilter().accept(result, 0, 1000, autonomous=True, followup=True) is None


def test_native_followup_starts_after_playback_and_clears_on_disconnect(live, pipe):
    from types import SimpleNamespace
    _, _, replies, spawn = pipe
    spawn.return_value.poll.return_value = None
    d = live.d
    d.autonomous_seconds, d.ambient_ready = 60, True
    now = glide.clock()
    args = SimpleNamespace(follow_until=0)
    replies.put(b'{"op":"end","success":true,"session":true,"summary":"Ready"}')
    assert d.ambient(Turn("how are you?", now-700, now, ""), live.c, None, now)
    assert d.future.result(timeout=4) == "Ready"
    d.speaker = Mock()
    d.update(-1, live.c)
    d.refresh_followup(args, live.c, now+20000)
    assert args.follow_until == 0
    d.speaker.muted.return_value = False
    d.refresh_followup(args, live.c, now+21000)
    assert args.follow_until == now+33000
    live.c.epoch += 1
    d.refresh_followup(args, live.c, now+22000)
    assert args.follow_until == 0
    spawn.return_value.poll.return_value = 0


def test_groq_passes_distinct_fast_model_to_rust(pipe, monkeypatch):
    _, packets, replies, _ = pipe
    monkeypatch.setenv("GLIDE_PROVIDER", "groq")
    monkeypatch.setenv("GLIDE_REASONING_MODEL", "primary")
    monkeypatch.setenv("GLIDE_FAST_MODEL", "backup")
    replies.put(b'{"op":"end","success":true,"summary":"Ready"}')
    assert DesktopSession("hello", 2, 30, lambda: True, Mock()).run() == "Ready"
    assert packets[0]["model"] == "primary"
    assert packets[0]["fast_model"] == "backup"


def test_conversation_is_reply_only_even_when_reusing_a_chat_task(pipe):
    _, packets, replies, spawn = pipe
    spawn.return_value.poll.return_value = None
    previous = None
    for goal in ("how are you?", "Write hello in ChatGPT and send it", "Explain machine learning",
                 "Can you please open notepad and write a poem?"):
        replies.put(b'{"op":"end","success":true,"session":true,"summary":"Ready"}')
        current = DesktopSession(goal, 2, 30, lambda: True, Mock(), previous)
        assert current.run() == "Ready"
        previous = current
    assert [p.get("reply_only", False) for p in packets] == [True, False, True, False]
    assert [p["op"] for p in packets] == ["run", "goal", "goal", "goal"]
    spawn.return_value.poll.return_value = 0
    previous.close_idle()


@pytest.mark.parametrize("words", ["okay, stop", "ok stop", "Hey, GLIDE, stop"])
def test_busy_stop_variants(live, pipe, words):
    started, packets, _, _ = pipe
    d = live.d
    d.autonomous_seconds, d.ambient_ready = 60, True
    now = glide.clock()
    assert d.ambient(Turn("find the page", now-700, now, ""), live.c, None, now)
    assert started.wait(4)
    try:
        assert live.hear(words)
        assert packets[-1] == {"op": "stop"}
        live.c.client.release_all.assert_called()
    finally:
        d.interrupt()


def test_spoken_confirmation_is_one_shot_and_visible(live, pipe, monkeypatch):
    started, packets, replies, _ = pipe
    shown = Event()
    receive = pipe[-1].return_value.stdout.readline.side_effect
    def read(*args):
        if d.desktop_session and getattr(d.desktop_session, "confirmation", None):
            shown.set()
        return receive(*args)
    pipe[-1].return_value.stdout.readline.side_effect = read
    d = live.d
    d.autonomous_seconds, d.ambient_ready = 60, True
    now = glide.clock()
    assert d.ambient(Turn("close this", now-700, now, ""), live.c, None, now)
    assert started.wait(4)
    try:
        assert not live.hear("confirm")
        replies.put(b'{"op":"confirm","id":42,"prompt":"Close document?"}')
        assert shown.wait(2)
        d.update(-1, live.c)
        assert all(t in d.text.lower() for t in ["close document", "confirm", "cancel"])
        assert live.hear("confirm")
        assert packets[-1] == {"op":"confirm", "id":42}
        assert not live.hear("confirm")
        assert live.hear("cancel")
        assert packets[-1] == {"op":"stop"}
    finally:
        d.interrupt()


@pytest.mark.parametrize("prefix", ["Hey, GLIDE,", "Okay, Glide", "Hey! Glide,", "OK. GLIDE,"])
def test_punctuated_wake_word_preserves_goal(prefix):
    from types import SimpleNamespace
    from voice.handsfree import TurnFilter
    result = SimpleNamespace(transcript_raw=prefix + " open the report", native=True,
                             t_stt_complete_monotonic_ms=1100, metrics=None)
    assert TurnFilter().accept(result, 0, 1000, autonomous=True).text == "open the report"


def test_mouse_permission_replaces_worker_when_setting_changes(live, pipe):
    _, packets, replies, spawn = pipe
    spawn.return_value.poll.return_value = None
    d = live.d
    d.autonomous_seconds, d.ambient_ready = 60, True
    for allow in (False, True, False):
        if allow:
            d.allow_mouse.set()
        else:
            d.allow_mouse.clear()
        if packets:
            replies.put(b'{"ready":2}')
        replies.put(b'{"op":"end","success":true,"session":true,"summary":"Done"}')
        now = glide.clock()
        assert d.ambient(Turn("show the item", now-700, now, ""), live.c, None, now)
        assert d.future.result(timeout=4) == "Done"
        d.update(-1, live.c)
        assert packets[-1]["op"] == "run" and packets[-1].get("allow_mouse", False) == allow


def test_diagnostic_question_uses_recorded_error_without_guessing(live, pipe):
    _, packets, replies, _ = pipe
    d = live.d
    d.autonomous_seconds, d.ambient_ready = 60, True
    reason = "Groq rate limited. Resets in 18s."
    replies.put(json.dumps(dict(op="end", success=False, summary=reason)).encode())
    now = glide.clock()
    assert d.ambient(Turn("find the report", now-700, now, ""), live.c, None, now)
    assert d.future.result(timeout=4) == reason
    d.update(-1, live.c)
    now = glide.clock()
    assert d.ambient(Turn("Why did that fail?", now-700, now, ""), live.c, None, now)
    assert d.text == reason and not d.future and len(packets) == 1
    now = glide.clock()
    assert d.ambient(Turn("Why are there so many requests?", now-700, now, ""), live.c, None, now)
    assert reason in d.text and not d.future and len(packets) == 1
