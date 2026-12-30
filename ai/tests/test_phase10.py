"""Offline phase 10 fixtures. Never open a real microphone or send a request."""
from argparse import ArgumentParser
from concurrent.futures import Future
from io import BytesIO
import json
import sys
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from agent_windows import Outcome
from agent_workflow import Workflow, classify
from desktop_audio import Speaker
import glide
import glide_assistant as gateway
from voice import languages, streaming
from voice.audio.echo import cancel_echo, Loopback
from voice.audio.native import NativeMic
from voice.handsfree import addressed
from voice.intent import Reply
from voice.interruption import recognize
from voice.owner import Owner, unit
from voice.questions import ordinary_question, requires_disclosure_review
from voice.session_log import protected


def event(text, finish=None):
    value = dict(choices=[dict(delta=dict(content=text), finish_reason=finish)])
    return b"data: " + json.dumps(value, ensure_ascii=False).encode() + b"\r\n\r\n"


DONE = b"data: [DONE]\n"


def test_answer_only_stream_uses_groq_without_actions(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "mock_key_never_sent")
    response = BytesIO(b": keep-alive\n" + event("বাংলা ") + event("উত্তর।", "stop") + DONE)
    response.status = 200
    conn = Mock()
    conn.getresponse.return_value = response
    monkeypatch.setattr(gateway.http.client, "HTTPSConnection", Mock(return_value=conn))
    chunks = []
    answer = streaming.answer("বাংলায় বলো", publish=chunks.append, history=(("topic", "context"),))
    assert chunks == ["বাংলা ", "বাংলা উত্তর।"]
    assert answer == Reply(chunks[-1])
    payload = json.loads(conn.request.call_args.args[2])
    assert payload["stream"] and "response_format" not in payload and "tools" not in payload
    assert payload["messages"][-2]["content"] == "context"
    conn.close.assert_called_once()


@pytest.mark.parametrize("content", [
    event("truncated"), event("partial", "length")+DONE, DONE,
    b'data: {"choices":[{"delta":{"tool_calls":[1]}}]}\n'+DONE,
    event("x") + b"data: [DONE]\n", pytest.param(b"x"*66000, id="oversized-event"),
])
def test_invalid_stream_fails_closed(content):
    with pytest.raises(ValueError):
        streaming.read_answer(BytesIO(content), Mock())


def test_sentence_playback_before_final_once_and_without_code(monkeypatch):
    spoken, started = [], Event()
    def speech(text, cancel):
        spoken.append(text)
        started.set()
        return "done"
    monkeypatch.delenv("GLIDE_PIPER_EN", raising=False)
    monkeypatch.setattr("desktop_audio.speak", speech)
    s = Speaker()
    try:
        chat = streaming.AnswerStream()
        chat.publish("First sen")
        chat.drain(s)
        assert not s.busy.is_set()
        chat.publish("First sentence. Next")
        chat.drain(s)
        assert started.wait(1) and spoken == ["First sentence."]
        chat.drain(s)
        chat.drain(s, "First sentence. Next one. ```delete files```")
        s.pool.shutdown()
        assert spoken == ["First sentence.", "Next one."] and not s.busy.is_set()
    finally:
        s.close()


def test_neural_speech_uses_selected_voice_and_stops_between_blocks(monkeypatch):
    monkeypatch.setenv("GLIDE_PIPER_HI", "local.onnx")
    voice = Mock()
    voice.synthesize.return_value = [NS(sample_rate=16000, audio_float_array=np.ones(1600, np.float32))]
    loader = Mock(return_value=voice)
    monkeypatch.setitem(sys.modules, "piper", NS(PiperVoice=NS(load=loader)))
    cancel = Event()
    output = Mock()
    output.__enter__ = Mock(return_value=output)
    output.__exit__ = Mock(return_value=False)
    output.write.side_effect = lambda block: cancel.set()
    monkeypatch.setitem(sys.modules, "sounddevice", NS(OutputStream=lambda **kw: output))
    s = Speaker()
    s.cancel = cancel
    assert s._synthesize("नमस्ते") == "cancelled"
    output.write.assert_called_once()
    output.abort.assert_called_once()
    loader.assert_called_once_with("local.onnx")
    s.close()


def session(monkeypatch):
    monkeypatch.setattr(glide, "clock", lambda: 1500)
    d = glide.Dialogue(Event(), Mock(), Mock(sequence=4, spoken="First. Second.", completed=6), runner=Mock())
    d.live_voice = d.hands_free = d.barge_in = True
    d.session = (1, "head")
    c = Mock(assistant_active=True, armed=False, epoch=1, mode="head", voice_since=5,
             armed_since=5, held_until=0, scroll_until=0)
    c.hand.down = False
    return d, c


def interrupt(phrase, target):
    stt = NS(transcript_raw=phrase, metrics=NS(avg_logprob=-.1, no_speech_prob=.01),
             t_stt_complete_monotonic_ms=1200)
    return recognize(stt, 100, 1100, target, "", live=True)


def test_pending_stream_aborts_and_old_deltas_cannot_speak(monkeypatch):
    d, c = session(monkeypatch)
    d.pool.submit.return_value = Future()
    d._ask("Explain recursion", 100, automatic=True)
    old = d.stream
    old.publish("A function calls itself. Then")
    d.update(-1, c)
    assert d.speaker.append_stream.call_count == 1
    assert d.interruption_target(c)[0] == "stream"
    d.update(88, c)
    old.publish("A malicious late reply.")
    d.update(-1, c)
    d.speaker.cancel.set.assert_called()
    assert d.speaker.append_stream.call_count == 1 and d.future is None


def test_midstream_redirect_can_resume_after_app(monkeypatch):
    d, c = session(monkeypatch)
    d.pool.submit.return_value = Future()
    d._ask("Explain recursion", 50, automatic=True)
    d.stream.publish("First. Second")
    d.update(-1, c)
    target = d.interruption_target(c)
    assert d.barge(interrupt("Wait, first open VS Code", target), c, 1500)
    assert d.task.target == "code" and d.saved_answer
    d._finish_tool("Opened")
    d.session = (1, "head")
    d.review("Continue explaining", c)
    assert d.pool.submit.call_args.args == (streaming.answer, "Explain recursion")
    assert not d.saved_answer


def test_resume_spoken_answer_at_sentence_boundary_without_model(monkeypatch):
    d, c = session(monkeypatch)
    d.last_answer = (d.session, 6000, "First. Second.")
    d.history = (("Explain recursion", "First. Second."),)
    assert d.barge(interrupt("Glide open Calculator", d.interruption_target(c)), c, 1500)
    d._finish_tool("Opened")
    d.session = (1, "head")
    d.review("Continue explaining", c)
    d.pool.submit.assert_not_called()
    d.speaker.append_stream.assert_called_once_with("Second.")


@pytest.mark.parametrize("verified", [True, False])
def test_pause_at_verified_boundary_and_recheck_permission(monkeypatch, verified):
    d, c = session(monkeypatch)
    plan = classify("Open Notepad and Calculator", 5)
    d._stage(Workflow(plan.steps, reviewed=True), 200)
    d.running, d.task, d.proposal = True, None, ""
    d.runner.poll.return_value = Outcome("result", verified)
    assert d.barge(interrupt("Pause task", d.interruption_target(c)), c, 1400)
    d.update(-1, c)
    assert not d.running and not d.task
    d.session = (1, "head")
    d.review("resume task", c)
    if verified:
        assert d.workflow.steps == plan.steps[1:] and d.proposal
    else:
        assert not d.task and not d.task_stack
    d.runner.submit.assert_not_called()


def test_expired_context_never_restores(monkeypatch):
    d, c = session(monkeypatch)
    d.task_stack.append(glide.PausedTask((0, 'head'), 1450, 1000, workflow=Mock()))
    d.saved_answer = ((0, "head"), 7000, (), "Why?", "")
    d.update(-1, c)
    assert not d.task_stack and d.saved_answer is None


@pytest.mark.parametrize("phrase,expected", [
    ("Glide, calculator kholo", "open calculator"), ("ग्लाइड कैलकुलेटर खोलो।", "open calculator"),
    ("গ্লাইড নোটপ্যাড খোলো", "open notepad"), ("हिंदी में बताओ", "explain that in Hindi"),
    ("বাংলায় বলো", "explain that in Bengali"), ("video roko", "pause video"),
    ("नोटपैड मत खोलो", ""), ("ও বলল নোটপ্যাড খোলো", ""), ("calculator mat kholo", ""),
])
def test_exact_language_commands(phrase, expected):
    assert addressed(phrase, True) == expected


@pytest.mark.parametrize("text", ["Recursion kya hai?", "रिकर्शन क्या है?", "রিকারশন কী?"])
def test_multilingual_chat_is_answer_only(monkeypatch, text):
    d, c = session(monkeypatch)
    assert ordinary_question(addressed(text))
    d.review(addressed(text), c)
    assert d.answer_only and d.pool.submit.call_args.args[0] == streaming.answer


@pytest.mark.parametrize("text", ["मेरा बैंक खाता क्या है", "আমার ফোন নম্বর কী", "mera pin kya hai"])
def test_sensitive_chat_is_reviewed(monkeypatch, text):
    d, c = session(monkeypatch)
    assert protected(text) and requires_disclosure_review(text)
    d.review(text, c)
    assert d.draft and not d.pool.submit.called


def test_options_do_not_select_english_only_model_for_auto():
    p = ArgumentParser()
    p.add_argument("--model")
    languages.options(p)
    args = p.parse_args(["--language", "auto"])
    languages.configure(args, p, True)
    assert args.model == "base"
    with pytest.raises(SystemExit):
        languages.configure(p.parse_args(["--language", "bn", "--model", "tiny.en"]), p, True)


def test_speaker_matching_rejects_short_silence_and_other_person():
    owner = Owner.__new__(Owner)
    owner.profile = unit([1, 0])
    owner.model = Mock()
    assert not owner.matches(np.zeros(16000)) and not owner.matches(np.ones(1000))
    owner.model.compute.side_effect = [[1, .1], [.1, 1], [0, 0]]
    assert owner.matches(np.ones(16000))
    assert not owner.matches(np.ones(16000))
    assert not owner.matches(np.ones(16000))


def test_echo_reduces_delayed_media_and_preserves_near_end():
    rng = np.random.default_rng(2026)
    playback = rng.normal(0, .1, 6400).astype(np.float32)
    near = rng.normal(0, .018, 512).astype(np.float32)
    echo = playback[4100:4612]*.8 + playback[3990:4502]*.35
    residual = cancel_echo(near+echo, playback)
    assert np.linalg.norm(residual-near) < np.linalg.norm(near)*.25
    np.testing.assert_array_equal(cancel_echo(near, playback), near)
    assert np.linalg.norm(cancel_echo(echo, playback)) < .02*np.linalg.norm(echo)


def test_loopback_discards_output_on_pause():
    loop = Loopback()
    loop.converter, loop.keep, loop.channels = NativeMic(48000), (None, 0), 2
    loop.enable(True)
    for _ in range(3):
        loop.receive(np.ones((1440, 2), np.float32).tobytes(), 1440, None, False)
    assert len(loop.frames) == 2
    loop.enable(False)
    assert not loop.frames and loop.converter.last is None and not loop.converter.tail.any()


def test_adaptive_filter_reuses_delays_during_louder_speech():
    rng = np.random.default_rng(100)
    path = []
    for scale in (0., 1.25):
        playback = rng.normal(0, .1, 7168).astype(np.float32)
        voice = rng.normal(0, scale*.1, 512).astype(np.float32)
        echo = playback[5100:5612]*.67 + playback[4990:5502]*.21
        result = cancel_echo(voice + echo, playback, path)
        assert path
        assert np.linalg.norm(result-voice) < np.linalg.norm(echo)*.05


@pytest.mark.parametrize("phrase", [
    "In this video we open Chrome", "उसने कहा रिकर्शन क्या है",
    "সে বলল রিকারশন কী", "Usne kaha recursion kya hai",
    "Open Calculator and like and subscribe",
])
def test_reported_speech_does_not_reach_chat(phrase):
    assert addressed(phrase) == ""


def test_address_and_owner_filters_on_microphone_loop(monkeypatch):
    from queue import Queue
    from voice import preview
    from voice.audio.capture import AudioFrame
    from voice.audio.vad import VadFrameAssessment
    stop, enabled, events = Event(), Event(), Queue()
    enabled.set()
    owner = Mock()
    owner.matches.return_value = False
    args = NS(question=Event(), desktop=True, hands_free=True, live_voice=True, live=True,
              model="base", language="auto", ambient_enabled=enabled, follow_until=0, device=None,
              owner=owner, addressed_only=True, owner_only=True)
    capture = Mock(device_name="fixture")
    capture.check_callback_health.return_value = True, ""
    counter = iter(range(1, 100))

    def frame():
        i = next(counter, None)
        if not i:
            stop.wait(.05)
            stop.set()
            return None
        stop.wait(.001)
        return AudioFrame(np.full(512, .1 if 10 <= i <= 54 else 0, np.float32), 16000, i*32, i)

    def detect(f):
        high = bool(f.samples[0])
        return VadFrameAssessment(float(high), high, high, False, 0, 0)

    capture.pop_frame.side_effect = frame
    provider = Mock()
    provider.transcribe.return_value.transcript_raw = "Open Calculator"
    factory = Mock(return_value=provider)
    monkeypatch.setattr(preview, "AudioCapture", Mock(return_value=capture))
    monkeypatch.setattr(preview, "SileroVadDetector", lambda: Mock(using_onnx=True, evaluate_frame=detect))
    monkeypatch.setattr(preview, "FasterWhisperSttProvider", factory)
    for match in (False, True):
        stop.clear()
        counter = iter(range(1, 100))
        owner.matches.return_value = match
        preview._listen_once(args, stop, events)
        assert factory.call_args.args[0].language is None
        assert owner.matches.called and provider.transcribe.called == match
        messages = [events.get_nowait()[0] for _ in range(events.qsize())]
        assert "notice" in messages and not {"turn", "interrupt", "partial"}.intersection(messages)


def test_enrollment_resamples_and_persists_only_protected_vector(monkeypatch, tmp_path):
    pytest.importorskip("av")
    from voice import owner
    monkeypatch.setattr(owner, "PROFILE", tmp_path/"owner.dpapi")
    monkeypatch.setattr("builtins.input", lambda _: "")
    microphone = NS(query_devices=lambda *_: {"default_samplerate": 44100},
                    rec=lambda n, **_: np.full((n, 1), .1, np.float32))
    monkeypatch.setitem(sys.modules, "sounddevice", microphone)
    protect = Mock(return_value=b"encrypted")
    monkeypatch.setitem(sys.modules, "win32crypt", NS(CryptProtectData=protect))
    profile = Owner.__new__(Owner)
    profile.vector = Mock(return_value=unit([1, 0]))
    profile.enroll(None)
    assert all(len(c.args[0]) == 80000 for c in profile.vector.call_args_list)
    assert len(protect.call_args.args[0]) == 8
    assert list(tmp_path.iterdir()) == [owner.PROFILE]
    assert owner.PROFILE.read_bytes() == b"encrypted"


def test_log_calculator_after_cancelled_playback_then_continue(monkeypatch):
    from voice.handsfree import Turn
    d, c = session(monkeypatch)
    d.speaker.muted.return_value = False
    d.speaker.cancel.is_set.return_value = True
    d.ambient_ready = True
    d.last_answer = (d.session, 120000, "First. Second.")
    d.history = (("Explain binary search", "First. Second."),)
    assert d.ambient(Turn("open calculator", 200, 800, ""), c, Mock(), 1500)
    assert d.task.target == "calculator"
    d._finish_tool("Calculator opened")
    assert d.ambient(Turn("Continue explaining", 900, 1200, ""), c, Mock(), 1500)
    d.speaker.append_stream.assert_called_once_with("Second.")
    assert d.history[0][0] == "Explain binary search"
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("phrase,rank", [("Click the first video.",1), ("play second result",2),
                                         ("open the third one",3)])
def test_select_current_results_without_pointer_or_new_search(phrase, rank, monkeypatch):
    import agent_browser
    from voice.commands import interpret
    body = addressed(phrase)
    assert body and not interpret(body)
    from agent_web import make
    step = make("play",{"role":"result","position":rank},body)
    request = Mock(side_effect=[{"started":True},{"ticket":"once","host":"example.org","destination":"","target":"Lesson"}, {"applied":True},{"ok":True}])
    assert agent_browser.automate(step, lambda:True, request).verified
    assert [c.args[1] for c in request.call_args_list] == ["begin","prepare","apply","verify"]
    assert request.call_args_list[0].kwargs["args"]["position"] == rank


def test_screen_check_uses_local_workspace():
    step, = classify(addressed("check what's on the screen"), 5).steps
    assert (step.tool, step.target) == ("workspace", "overview")


def test_slow_interruption_keeps_launch_deadline():
    target = ("speech", 1, (1, "head"))
    stt = NS(transcript_raw="Wait, explain it simpler", metrics=NS(avg_logprob=-.1, no_speech_prob=.01),
             t_stt_complete_monotonic_ms=3126)
    assert recognize(stt, 100, 1000, target, "", live=True).question
    stt.transcript_raw = "Glide open calculator"
    assert not recognize(stt, 100, 1000, target, "", live=True)


def test_stop_midstream_then_resume_explanation(monkeypatch):
    d, c = session(monkeypatch)
    d.pool.submit.return_value = Future()
    d._ask("Explain recursion", 100, automatic=True)
    d.stream.publish("Recursion is a technique. It")
    d.update(-1, c)
    assert d.barge(interrupt("Glide stop", d.interruption_target(c)), c, 1500)
    assert d.saved_answer and not d.future
    d.session = (1, "head")
    d.review(addressed("Now continue explaining"), c)
    assert d.pool.submit.call_args.args == (streaming.answer, "Explain recursion")
    assert d.pool.submit.call_count == 2


def test_resume_after_speech_cut_and_missing_app(monkeypatch):
    d, c = session(monkeypatch)
    d.history = (("What is Python", "First. Second."),)
    d.last_answer = (d.session, 9000, "First. Second.")
    d.quiet_reply(d.interruption_target(c), 100, c, 1200)
    d.review("Open WhatsApp", c)
    assert "WhatsApp Web" in d.text
    d.session = (1, "head")
    d.review("continue explaining", c)
    d.speaker.append_stream.assert_called_once_with("Second.")
    d.pool.submit.assert_not_called()


def test_session_local_routes():
    from agent_policy import product, Refused
    for phrase in ("Do two into four.", "Open Calculator and calculate 2 into 4."):
        flow = classify(addressed(phrase), 5)
        assert flow.steps[-1].tool == "product"
        assert product(flow.steps[-1].query) == "2 times 4 is 8."
    assert flow.steps[0].target == "calculator"
    with pytest.raises(Refused):
        classify("Open Calculator and calculate 2 into 4 and open Chrome", 5)
    assert classify(addressed("Tell me what's on the screen."), 5).steps[0].tool == "workspace"
    assert classify(addressed("Open WhatsApp Web."), 5).steps[0].target == "whatsapp web"


@pytest.mark.parametrize("camera_off, hint", [(False, "Ctrl+Shift+G"), (True, "camera")])
def test_paused_calibration_feedback(monkeypatch, camera_off, hint):
    d, c = session(monkeypatch)
    c.voice_only = camera_off
    d.ambient_ready = True
    d.speaker.muted.return_value = False
    turn = NS(text="Calibrate", command="calibrate", start=100, end=1100)
    assert d.ambient(turn, c, None, 1500)
    assert hint in d.text
    c.command.assert_not_called()
