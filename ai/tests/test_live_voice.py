"""Exercise live speech steering with local synthetic frames and no real desktop input."""
import sys
from queue import Queue
from threading import Thread, Event
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

import desktop_audio
from glide import Dialogue
from voice import preview
from voice.audio.capture import AudioCapture, AudioCaptureConfig, AudioFrame
from voice.audio.native import NativeMic
from voice.audio.vad import VadFrameAssessment
from voice.handsfree import addressed
from voice.interruption import recognize
from voice.live import LivePreview
from voice.vocabulary import correct


def result(text, now=1200):
    return NS(transcript_raw=text, t_stt_complete_monotonic_ms=now,
              metrics=NS(avg_logprob=-.21, no_speech_prob=.04, inference_latency_ms=100))


@pytest.mark.parametrize("rate", [44100, 48000])
def test_resampler_continuity_and_alias_rejection(rate):
    def run(freq):
        mic = NativeMic(rate)
        wave = np.sin(2*np.pi*freq*np.arange(mic.packet*32)/rate).astype(np.float32)
        frames = []
        for i, block in enumerate(wave.reshape(32, -1)):
            sample = mic.push(AudioFrame(np.stack((block, block), axis=1), rate, 30*i, i))
            if sample:
                frames.append(sample)
        assert len(frames) == 30
        assert np.all(np.diff([f.captured_monotonic_ms for f in frames]) == 32)
        assert all(f.samples.shape == (512,) and f.sample_rate_hz == 16000 for f in frames)
        continuous = np.concatenate([f.samples for f in frames])
        if freq == 1000:
            expected = np.sin(2*np.pi*freq*(np.arange(len(continuous))/16000-48/rate))
            assert np.max(np.abs(continuous[64:]-expected[64:])) < .005
        return np.std(continuous[64:])
    assert run(1000) > .68
    assert run(12000) < .005


def test_native_gap_invalidates_tail():
    mic = NativeMic(48000)
    for i in (1, 2, 6, 7):
        frame = mic.push(AudioFrame(np.full(1440, float(i<3), np.float32), 48000, i*30, i))
    assert frame.frame_index == 3 and not np.any(frame.samples)


@pytest.mark.parametrize("success", [True, False, "start_error"])
def test_native_device_fallback(monkeypatch, success):
    rates = []
    def stream(samplerate, channels, **kwargs):
        rates.append((samplerate, channels))
        if not success and samplerate != 16000:
            raise RuntimeError()
        candidate = Mock()
        if success == "start_error" and samplerate != 16000:
            candidate.start.side_effect = RuntimeError("unsupported at start")
        return candidate
    sd = NS(InputStream=stream, query_devices=lambda *_: dict(default_samplerate=48000, max_input_channels=2))
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    mic = AudioCapture(AudioCaptureConfig(device=1, prefer_native=True), start_stream=False)
    assert mic.start()
    try:
        success = success is True
        assert rates == ([(48000, 2)] if success else [(48000, 2), (48000, 1), (16000, 1)])
        for _ in range(2):
            mic._on_audio_callback(np.ones((1440, 2) if success else (512, 1), np.float32), 1440 if success else 512)
        a = mic.pop_frame(0)
        if success:
            assert a is None
            a = mic.pop_frame(0)
        assert a.samples.shape == (512,)
        assert mic.set_software_mute(True)
        assert mic.pop_frame(0) is None
    finally:
        mic.stop()


@pytest.mark.parametrize("raw", ["Write a note saying open V S code", "Search for Git Hub",
                                 'Open "Git Hub"', "Never open V S Code", "He told me to open V S code"])
def test_leave_payloads_alone(raw):
    assert correct(raw) == raw


def test_only_whole_app_names():
    assert addressed("Hey Glide, open V S Code.") == "open VS Code"
    assert addressed("Open Chat G P T") == "Open ChatGPT"
    assert addressed("Open Git Hub") == "Open GitHub"
    assert not addressed("Do not open V S code")
    assert addressed("Open Chrome, actually open Calculator.") == "open Calculator"
    phrase = "Open Chrome, actually open Calculator and delete files"
    assert correct(phrase) == phrase


def test_partial_revisions_do_not_dispatch_or_log_words():
    send, log = Mock(), Mock()
    live = LivePreview(None, None, send, log, captions=True)
    live.reset(100)
    config = NS()
    def decode(text):
        live.apply(result(text), config, 1100, None, "")
    decode("Can you open")
    assert config.min_silence_duration_ms > 700
    decode("Open calculator")
    assert config.min_silence_duration_ms < 350
    decode("Open calculator")
    decode("Open Notepad")
    decode("What is my password")
    assert all(c.args[0] == "partial" for c in send.call_args_list)
    assert [c.args[1].revision for c in send.call_args_list] == [1, 2, 3, 4]
    assert send.call_args_list[2].args[1].caption == "Open Notepad"
    assert not send.call_args_list[-1].args[1].caption
    assert "Notepad" not in str(log.mock_calls) and "password" not in str(log.mock_calls)


def test_full_debug_keeps_revised_speech_without_dispatch(tmp_path):
    import json
    from voice.session_log import ConversationLog
    log = ConversationLog(tmp_path, full=True)
    send = Mock()
    live = LivePreview(None, None, send, log)
    live.reset(100)
    try:
        for phrase in ("open calculator", "open notepad"):
            live.apply(result(phrase), NS(), 1100, None, "")
    finally:
        log.close()
    rows = [json.loads(line) for line in log.path.read_text().splitlines()]
    assert [row["text"] for row in rows if row["event"] == "asr_partial"] == [
        "open calculator", "open notepad"]
    assert all(call.args[0] == "partial" for call in send.call_args_list)


def test_old_partial_is_dropped():
    send, pool = Mock(), Mock()
    pool.submit.return_value.result.return_value = result("Glide stop")
    live = LivePreview(pool, Mock(), send)
    segment = NS(active_utterance_id="first", in_speech=True, silence_ms=0, speech_ms=600,
                 partial_audio=lambda: np.ones(10240, np.float32))
    live.reset(100)
    target = ("tool", 1, (2,"head"))
    live.poll(segment, NS(), 700, target, "")
    live.reset(720)
    segment.active_utterance_id = "second"
    live.poll(segment, NS(), 800, target, "")
    send.assert_not_called()


def test_stop_while_busy_and_hold_clarification():
    send = Mock()
    live = LivePreview(None, None, send)
    live.reset(100)
    target = ("speech", 1, (2,"head"))
    live.apply(result("Wait"), NS(), 1100, target, "")
    send.assert_called_once_with("quiet_reply", target, 100)
    assert not live.stopped
    live.apply(result("Stop now"), NS(), 1100, target, "")
    assert live.stopped and send.call_args.args[0] == "interrupt"


def dialogue():
    c = Mock(assistant_active=True, armed=False, epoch=1, mode="head", voice_since=10,
             armed_since=10, held_until=0, scroll_until=0)
    c.hand.down = False
    speaker = Mock(sequence=3, spoken="An answer")
    speaker.muted.return_value = True
    d = Dialogue(Event(), Mock(), speaker, runner=Mock())
    d.live_voice = d.hands_free = d.barge_in = True
    return d, c


def test_quiet_reply_retains_one_bound_followup():
    d, c = dialogue()
    d.history = (("Explain recursion", "An answer"),)
    d.last_answer = ((1, "head"), 3000, "An answer")
    target = d.interruption_target(c)
    d.quiet_reply(target, 150, c, 350)
    d.speaker.muted.return_value = False
    event = recognize(result("Give me an example"), 150, 1100, target, "An answer", live=True)
    assert d.barge(event, c, 1250) and d.answer_only
    assert d.pool.submit.call_args.kwargs["history"] == d.history
    assert not d.barge(event, c, 1260)


def test_pending_answer_can_be_superseded_by_one_local_action():
    d, c = dialogue()
    d.session, d.answer_only = (1, "head"), True
    task = d.future = Mock()
    target = d.interruption_target(c)
    action = recognize(result("Open Calculator"), 100, 1100, target, "", live=True)
    assert d.barge(action, c, 1300)
    task.abort_request.assert_called_once()
    assert d.task.target == "calculator" and not d.proposal and not d.future
    assert not d.barge(action, c, 1300)
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("text", ["Open Calculator", "Glide, click here", "Glide open calculator then open notepad",
                                  "Glide open calculator if I say yes", "Glide approve", "Glide open cmd",
                                  "Don't open Calculator", "I told him to open calculator"])
def test_no_unaddressed_or_unsafe_rerouting(text):
    d, c = dialogue()
    assert not recognize(result(text), 100, 1100, d.interruption_target(c), "", live=True)


def test_headset_microphone_loop_reuses_one_recognizer(monkeypatch):
    stop, enabled, events = Event(), Event(), Queue()
    enabled.set()
    target = ("speech", 7, (1, "head"))
    args = NS(question=Event(), desktop=True, hands_free=True, live_voice=True,
              model="tiny.en", interrupt_target=target, ambient_enabled=enabled, headset=True,
              speaker=NS(spoken="A different answer", muted=lambda _: True), follow_until=0, device=None)
    capture = Mock(device_name="fixture")
    capture.check_callback_health.return_value = True, ""
    counter = iter(range(1, 95))
    def frame():
        i = next(counter, None)
        if i is None:
            stop.wait(.01)
            return None
        stop.wait(.002)
        return AudioFrame(np.full(512, .1 if 10 <= i <= 54 else 0, np.float32), 16000, i*32, i)
    capture.pop_frame.side_effect = frame
    provider = Mock()
    def decode(wave, ms):
        raw = "Wait, explain that" if np.any(wave[-512:]) else "Wait, explain that in simple terms."
        return result(raw, 320+ms)
    provider.transcribe.side_effect = decode
    factory = Mock(return_value=provider)
    def detect(f):
        high = bool(f.samples[0])
        return VadFrameAssessment(float(high), high, high, False, 0, 0)
    monkeypatch.setattr(preview, "AudioCapture", Mock(return_value=capture))
    monkeypatch.setattr(preview, "SileroVadDetector", lambda: Mock(using_onnx=True, evaluate_frame=detect))
    monkeypatch.setattr(preview, "FasterWhisperSttProvider", factory)
    worker = Thread(target=preview._listen_once, args=(args, stop, events), daemon=True)
    worker.start()
    seen = []
    try:
        while True:
            message = events.get(timeout=2)
            seen.append(message[0])
            if message[0] == "interrupt":
                assert message[1].question == "explain that in simple terms"
                break
    finally:
        stop.set()
        worker.join(2)
    factory.assert_called_once()
    assert seen.count("quiet_reply") == 1 and "partial" in seen and "turn" not in seen
    assert provider.transcribe.call_count >= 2 and not worker.is_alive()
    provider.close.assert_called_once()


def test_brief_speech(monkeypatch):
    speech = Mock(return_value="done")
    monkeypatch.setattr(desktop_audio, "speak", speech)
    speaker = desktop_audio.Speaker(feedback="brief")
    speaker.say("First sentence. The longer answer remains on screen.")
    speaker.pool.shutdown()
    assert speech.call_args.args[0] == "First sentence."


@pytest.mark.parametrize("review", [True, False])
def test_pending_question_correction_keeps_topic_and_respects_review(review):
    d, c = dialogue()
    d.session, d.answer_only = (1, "head"), True
    d.current_question = "Explain recursion"
    d.review_questions = review
    task = d.future = Mock()
    target = d.interruption_target(c)
    event = recognize(result("Wait, explain it with an example instead."), 100, 1100, target, "", live=True)
    assert d.barge(event, c, 1300) == (not review)
    if review:
        task.abort_request.assert_not_called()
        d.pool.submit.assert_not_called()
    else:
        task.abort_request.assert_called_once()
        assert d.pool.submit.call_args.args[1] == "Explain recursion, explain it with an example"


def test_local_microphone_lab(monkeypatch, capsys):
    import voice_preview
    def listen(args, stop, events):
        assert args.ambient_enabled.is_set() and args.live_voice
        assert not getattr(args, "speaker", None) and not getattr(args, "session_log", None)
        events.put(("partial", NS(revision=1, caption="Open Calculator")))
        events.put(("turn", NS(text="Open Notepad", end=1000)))
        events.put(("turn", NS(text="My password is pineapple", end=1200)))
    monkeypatch.setattr(voice_preview, "listen", listen)
    voice_preview.live_test(NS())
    output = capsys.readouterr().out
    assert "Open Calculator" in output and "Open Notepad" in output and "pineapple" not in output
