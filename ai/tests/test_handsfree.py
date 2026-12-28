"""Local hands-free behavior without live audio, cloud, or desktop input."""
from queue import Queue
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import glide
from voice import preview
from voice.audio.capture import AudioFrame
from voice.audio.vad import VadFrameAssessment
from voice.handsfree import QuietGate, Turn, TurnFilter, addressed


def result(raw, complete=1550, confidence=-.32, silence=.03):
    return SimpleNamespace(transcript_raw=raw, t_stt_complete_monotonic_ms=complete,
                           metrics=SimpleNamespace(avg_logprob=confidence, no_speech_prob=silence))


@pytest.mark.parametrize("raw", [
    "I opened Notepad", "He told me to open Calculator", "Don't open Calculator",
    "Never click here", "Open Notepad. Actually, wait.", "Thanks for watching!",
    "I was talking to my brother", "I said scroll down", "click", "hold",
    "yes", "confirm", "pause", "play", "did you open that?", "if you can, click here",
    "Please do not open the browser", 'He said “open Notepad”', "Open Calculator? No!",
])
def test_room_speech(raw):
    assert not addressed(raw)


@pytest.mark.parametrize("raw,expected", [
    ("Could you please open Notepad?", "open Notepad"),
    ("Search YouTube for music.", "Search YouTube for music"),
    ("Hey Glide, open Calculator.", "open Calculator"),
    ("Scroll down.", "Scroll down"), ("Please click here", "click here"),
    ("Pause the video.", "Pause the video"), ("What is Python?", "What is Python"),
])
def test_requests(raw, expected):
    assert addressed(raw) == expected


def test_adaptation_and_confidence():
    assert addressed("pause", followup=True) == "pause"
    assert not addressed("click", followup=True)
    f = TurnFilter()
    assert f.accept(result("Open Calculator"), 400, 1000)
    assert not f.accept(result("Open Calculator", 2150), 1150, 1600)
    assert not f.accept(result("open Notepad", 7000), 2000, 2500)
    assert not f.accept(result("click here", 3600, -.62), 2600, 3100)
    assert not f.accept(result("click here", 4900, -.1, .9), 3400, 4200)
    assert not f.accept(result("open Calculator", 15000), 4300, 14500)


def test_silence_skips_inference_and_speech_reopens_gate():
    gate = QuietGate()
    vad = Mock()
    frame = AudioFrame(np.zeros(512, dtype=np.float32), 16000, 500, 1)
    for _ in range(1000):
        assert not gate.evaluate(vad, frame, False).is_speech_continuing
    vad.evaluate_frame.assert_not_called()
    vad.evaluate_frame.return_value = VadFrameAssessment(.95, True, True, False, 0, 0)
    frame.samples.fill(.1)
    assert gate.evaluate(vad, frame, False).is_speech_onset_candidate


@pytest.mark.parametrize("muted", [True, False, "two turns", "interrupt", "crossing"])
def test_real_segmenter_one_model_no_wake(monkeypatch, muted):
    emitted = Event()

    class Events(Queue):
        def put(self, item, *args, **kwargs):
            super().put(item, *args, **kwargs)
            if item[0] in ("turn", "interrupt"):
                emitted.set()

    stop, enabled, events = Event(), Event(), Events()
    enabled.set()
    done = Event()
    class Capture:
        index = 0
        device_name = "fixture"
        def start(self):
            return True

        def stop(self):
            pass

        def check_callback_health(self):
            return True, ""

        def pop_frame(self):
            self.index += 1
            if self.index == 53 and muted == "two turns":
                emitted.wait(2)
                emitted.clear()
            if self.index > (110 if muted == "two turns" else 52):
                done.set()
                stop.wait(.01)
                return None
            active = 11 <= self.index <= 26 or 53 <= self.index <= 81
            samples = np.full(512, .1 if active else 0, dtype=np.float32)
            return AudioFrame(samples, 16000, 32*self.index, self.index)

    def assess(frame):
        high = bool(frame.samples[0])
        return VadFrameAssessment(float(high), high, high, False, 0, 0)

    provider = Mock()
    provider.transcribe.return_value = result("Open Calculator")
    whisper = Mock(return_value=provider)
    vosk = Mock()
    monkeypatch.setattr(preview, "AudioCapture", lambda *a, **k: Capture())
    monkeypatch.setattr(preview, "SileroVadDetector", lambda: Mock(using_onnx=True, evaluate_frame=assess))
    monkeypatch.setattr(preview, "VoskProvider", vosk)
    monkeypatch.setattr(preview, "FasterWhisperSttProvider", whisper)
    speaker = Mock()
    if muted == "two turns":
        provider.transcribe.side_effect = [result("What is Python"), result("Why", 3400)]
        speaker.muted.side_effect = lambda stamp: 53 * 32 <= stamp < 66 * 32
    else:
        speaker.muted.return_value = muted
    args = SimpleNamespace(desktop=True, hands_free=True, engines=["vosk"], device=None,
                           ambient_enabled=enabled, question=Event(), model="tiny.en",
                           speaker=speaker, follow_until=5000 if muted == "two turns" else 0)
    if muted in ("interrupt", "crossing"):
        speaker.spoken = "A programming language."
        args.interrupt_target = ("speech", 1, (1, "head"))
        provider.transcribe.return_value = result("Glide stop" if muted == "interrupt" else "Open Calculator")
        def playback(stamp):
            if muted == "crossing" and stamp >= 12*32:
                args.interrupt_target = None
                return False
            return True
        speaker.muted.side_effect = playback
    thread = Thread(target=preview._listen_once, args=(args,stop,events), daemon=True)
    thread.start()
    try:
        assert done.wait(2)
        if muted is not True and muted != "crossing":
            assert emitted.wait(2)
    finally:
        stop.set()
        thread.join(2)
    assert not thread.is_alive()
    vosk.assert_not_called()
    whisper.assert_called_once()
    provider.close.assert_called_once()
    turns = [e for e in events.queue if e[0] == "turn"]
    if muted in ("interrupt", "crossing"):
        assert not turns and not any(e[0] == "onset" for e in events.queue)
        assert [e[1].question for e in events.queue if e[0] == "interrupt"] == ([""] if muted == "interrupt" else [])
        provider.transcribe.assert_called_once()
        return
    if muted == "two turns":
        assert [event[1].text for event in turns] == ["What is Python", "Why"]
        assert turns[1][1].start == 66 * 32
        assert provider.transcribe.call_count == 2
        return
    assert len(turns) == int(not muted)
    assert provider.transcribe.call_count == len(turns)
    if turns:
        assert turns[0][1] == Turn("Open Calculator",352,864,"")


def session():
    control = Mock(armed=False, assistant_active=True, epoch=10, mode="head",
                   voice_since=100, armed_since=100, held_until=0, scroll_until=0)
    control.hand.down = False
    control.client.connected = True
    control.hand.health.return_value = dict(bridge_active=False, assistant_active=True, bridge_epoch=10)
    d = glide.Dialogue(Event(), Mock(), runner=Mock())
    d.ambient_ready = d.hands_free = True
    return d, control


def test_voice_works_after_mouse_override_without_resuming_pointer():
    d, c = session()
    assert not d.ambient(Turn("click here", 300, 700, "click"), c, Mock(), 1300)
    c.command.assert_not_called()
    assert d.ambient(Turn("Open Calculator", 300, 700, ""), c, Mock(), 1300)
    d.update(-1, c)
    check = d.runner.submit.call_args.args[1]
    assert check()
    c.hand.health.return_value["assistant_active"] = False
    assert not check()
    d.pool.submit.assert_not_called()


def test_manual_pause_staleness_and_approval():
    d, c = session()
    turn = Turn("Read Notepad", 300, 700, "")
    c.assistant_active = False
    assert not d.ambient(turn, c, Mock(), 1300)
    c.assistant_active = True
    assert not d.ambient(turn, c, Mock(), 5000)
    assert d.ambient(turn, c, Mock(), 1300) and d.proposal
    assert not d.ambient(Turn("yes", 1500, 1900, ""), c, Mock(), 2100)
    d.update(-1, c)
    d.runner.submit.assert_not_called()


@pytest.mark.parametrize("raw", ["What is Python?", "Why is the sky blue?", "Is Python interpreted?",
                                 "Could you explain recursion?", "How does a compiler work?"])
def test_automatic_answers(raw):
    d, c = session()
    question = addressed(raw)
    assert question and d.ambient(Turn(question, 300, 700, ""), c, Mock(), 1300)
    assert not d.draft
    d.pool.submit.assert_called_once_with(glide.resolve, question)
    d.future.result.return_value = glide.Reply("Answer")
    d.update(-1, c)
    assert d.text == "Answer"
    d.runner.submit.assert_not_called()


@pytest.mark.parametrize("text", ["What is my account balance", "Explain OTP 123456",
                                  "What is the address of John", "Tell me about a@b.com",
                                  "What is a pin", "Explain ９８７６５４３２１０",
                                  "What is Python then delete everything"])
def test_no_automatic_sensitive_transmission(text):
    d, c = session()
    d.ambient(Turn(text, 300, 700, ""), c, Mock(), 1300)
    d.pool.submit.assert_not_called()
    d.runner.submit.assert_not_called()


def test_auto_answer_cannot_propose_input_or_retry_after_pause():
    for paused in (True, False):
        d, c = session()
        assert d.ambient(Turn("What is Python", 300, 700, ""), c, Mock(), 1300)
        c.assistant_active = not paused
        d.future.result.return_value = glide.Reply("", needs_reasoning=True) if paused else glide.Reply("", "click")
        d.update(-1, c)
        assert not d.future and not d.proposal
        d.pool.submit.assert_called_once()
        c.command.assert_not_called()


def test_optional_manual_review():
    d, c = session()
    d.review_questions = True
    assert d.ambient(Turn("What is Python", 300, 700, ""), c, Mock(), 1300)
    assert d.draft == "What is Python"
    d.pool.submit.assert_not_called()
    d.update(89, c)
    d.pool.submit.assert_called_once_with(glide.resolve, "What is Python")


@pytest.mark.parametrize("raw", ["Hi", "Hello!", "Hey Glide", "Hi, Glide!", "Hello, how are you?",
                                 "Good morning", "Are you there?", "Thank you", "Thanks, Glide!"])
def test_greetings_local_even_without_cloud(raw):
    d, c = session()
    d.cloud = False
    d.speaker = Mock()
    d.speaker.muted.return_value = False
    text = addressed(raw, followup=True)
    assert text and d.ambient(Turn(text, 300, 700, ""), c, Mock(), 1300)
    d.speaker.say.assert_called_once_with(d.text)
    assert not d.draft and not d.task and not d.future
    d.pool.submit.assert_not_called()


def test_long_reply_followup_window():
    d, c = session()
    d.speaker = Mock()
    d.speaker.muted.return_value = False
    args = SimpleNamespace(follow_until=0)
    assert d.ambient(Turn("Hello", 300, 700, ""), c, Mock(), 1300)
    d.speaker.muted.return_value = True
    d.refresh_followup(args, c, 15000)
    assert not args.follow_until
    d.speaker.muted.return_value = False
    d.refresh_followup(args, c, 18000)
    d.refresh_followup(args, c, 19000)
    assert args.follow_until == 30000


def test_consecutive_questions_and_tool(monkeypatch):
    d, c = session()
    monkeypatch.setattr(glide, "clock", lambda: 10000)
    for index, raw in enumerate(["What is recursion?", "Why?", "Make it simpler",
                                 "Give me another example", "What is the capital of India?"]):
        text = addressed(raw, followup=True)
        assert text and d.ambient(Turn(text, 300, 700, ""), c, Mock(), 1300)
        assert d.future and not d.draft
        kwargs = d.pool.submit.call_args.kwargs
        if 0 < index < 4:
            assert len(kwargs["history"]) == min(index, 2)
            assert kwargs["history"][-1][1] == str(index - 1)
        else:
            assert not kwargs
        d.future.result.return_value = glide.Reply(str(index))
        d.update(-1, c)
        assert d.text == str(index) and not d.future
    assert d.pool.submit.call_count == 5
    assert d.ambient(Turn(addressed("Would you mind opening Calculator?"), 300, 700, ""), c, Mock(), 1300)
    assert d.task and not d.history
    assert d.pool.submit.call_count == 5


@pytest.mark.parametrize("change", ["expired", "epoch", "reviewed", "interrupt"])
def test_context_never_crosses_boundary(monkeypatch, change):
    d, c = session()
    now = 10000
    monkeypatch.setattr(glide, "clock", lambda: now)
    d.typed("What is a compiler?", c)
    d.future.result.return_value = glide.Reply("Prior answer")
    d.update(-1, c)
    assert d.history
    if change == "expired":
        now += 120001
    elif change == "epoch":
        c.epoch += 1
    elif change == "interrupt":
        d.interrupt()
    else:
        d.typed("What is my address?", c)
        assert d.draft
        d.pool.submit.return_value.result.return_value = glide.Reply("Private")
        d.update(89, c)
    d.update(-1, c)
    d.typed("How does it work?", c)
    d.pool.submit.assert_called_with(glide.resolve, "How does it work?")
    assert not d.history


@pytest.mark.parametrize("raw", ["Hi, delete everything", "Hello, click here", "He said hello",
                                 "Don't open Calculator", "Would you mind not opening Notepad?"])
def test_no_greeting_or_polite_prefix_bypass(raw):
    assert not addressed(raw, True)


def test_three_frame_hi_is_local_only():
    assert TurnFilter().accept(result("Hi"), 900, 996).text == "Hi"
    for raw in ("click here", "Open Calculator", "What is Python", "Thank you"):
        assert not TurnFilter().accept(result(raw), 900, 996)
    assert not addressed("Thank you.")
    assert addressed("Thank you.", followup=True)


@pytest.mark.parametrize("confidence,silence", [(-.254,.503),(-.323,.641),(-.238,.464)])
def test_borderline_question_needs_two_matching_decodes(confidence, silence):
    raw = result("What is recursion?", confidence=confidence, silence=silence)
    assert TurnFilter().accept(raw, 300, 1000) is None
    assert TurnFilter().accept(raw, 300, 1000, second=result("Open Notepad")) is None
    assert TurnFilter().accept(raw, 300, 1000, second=result("What is recursion", 3900)) is None
    accepted = TurnFilter().accept(raw, 300, 1000, second=result("What is recursion.", 1800, -.31, .51))
    assert accepted.text == "What is recursion" and not accepted.command


@pytest.mark.parametrize("text", ["Open Notepad", "Click here", "Scroll down", "Check Notepad for errors",
                                  "What is my password", "I said what is recursion"])
def test_retry_never_relaxes_action_thresholds(text):
    raw = result(text, silence=.53)
    assert not preview.retry_candidate(raw, 300, 1000, False)
    assert not TurnFilter().accept(raw, 300, 1000, second=raw)


def test_retry_trims_only_tail_and_limits_gain():
    original = np.full(16000, .01, dtype=np.float32)
    wave = preview.retry_audio(original)
    assert wave.size == 12416 and np.allclose(wave, .04) and np.allclose(original, .01)


def test_uncertain_window_stays_local():
    d, c = session()
    assert d.ambient(Turn("Check the errors in an unknown app",300,700,""),c,Mock(),1300)
    assert not d.draft and not d.task and not d.future
    assert "identify the window" in d.text
    d.pool.submit.assert_not_called()


@pytest.mark.parametrize("raw", ["Pull up Notepad", "Fire up Calculator", "Start up Notepad",
                                 "Set up Notepad and Calculator"])
def test_routine_launch_without_keyboard(raw):
    d, c = session()
    assert addressed(raw)
    assert d.ambient(Turn(raw, 300, 700, ""), c, Mock(), 1300)
    d.update(-1, c)
    d.runner.submit.assert_called_once()
    d.pool.submit.assert_not_called()


def test_private_review_enter_inert_y_shares_once():
    d, c = session()
    d.typed("What is my address?", c)
    for key in (10, 13):
        d.update(key, c)
        assert d.draft
        d.pool.submit.assert_not_called()
    d.update(89, c)
    assert not d.draft
    d.pool.submit.assert_called_once_with(glide.resolve, "What is my address?")


def test_normal_speech_automatic_even_with_action_word():
    d, c = session()
    text = "What is open source?"
    assert d.ambient(Turn(text, 300, 700, ""), c, Mock(), 1300)
    assert not d.draft
    d.pool.submit.assert_called_once_with(glide.resolve, text)
