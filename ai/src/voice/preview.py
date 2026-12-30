"""Preview-only microphone pipeline and scoring. No input backend."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from queue import Full
from statistics import median
from time import monotonic
from threading import Event

import numpy as np

from .audio.capture import AudioCapture, AudioCaptureConfig
from .audio.utterance_manager import UtteranceConfig, UtteranceManager
from .audio.vad import SileroVadDetector
from .languages import NAME
from .interruption import recognize, emergency_stop
from .live import LivePreview
from .handsfree import QuietGate, TurnFilter, retry_candidate
from .commands import COMMANDS, CommandFilter, Decision
from .recognition import FasterWhisperSttProvider, SttConfig
from .recognition.vosk_stt import VoskProvider

PROMPTS = COMMANDS + ("Stay silent", "Say 'I am reading a book'", "Say 'please do not click'")
SLOT = 3500
GRACE = 4500


class Trial:
    def __init__(self, start, engines):
        self.start = start
        self.end = start + SLOT * len(PROMPTS)
        self.rows = {engine: [[] for _ in PROMPTS] for engine in engines}

    def record(self, engine, onset, decision):
        if self.start <= onset < self.end:
            self.rows[engine][(onset - self.start) // SLOT].append(decision)

    def summary(self):
        report = {}
        for engine, slots in self.rows.items():
            accepted = [[d.command for d in slot if d.command] for slot in slots]
            hits = sum(got == [expected] for got, expected in zip(accepted, COMMANDS))
            latencies = [d.latency_ms for slot in slots for d in slot if d.command]
            inference = [d.inference_ms for slot in slots for d in slot if d.inference_ms >= 0]
            decoded = [d.latency_ms for slot in slots for d in slot if d.inference_ms >= 0]
            candidates = [[d.candidate for d in slot if d.candidate] for slot in slots]
            report[engine] = dict(
                matched_before_filters=sum(got == [expected] for got, expected
                                           in zip(candidates, COMMANDS)),
                no_event=[key for key, slot in zip(COMMANDS, slots) if not slot],
                rejection_counts=dict(Counter(d.reason for slot in slots for d in slot if d.reason)),
                median_decode_end_to_end_ms=median(decoded) if decoded else None,
                diagnostics={key: [dict(candidate=d.candidate, reason=d.reason,
                                        latency_ms=d.latency_ms if d.inference_ms >= 0 else None,
                                        inference_ms=d.inference_ms if d.inference_ms >= 0 else None,
                                        evidence=d.evidence, speech_ms=d.speech_ms)
                                   for d in slot] for key, slot in zip(PROMPTS, slots)},
                correct=hits, prompts=len(COMMANDS), accuracy_pct=round(100*hits/len(COMMANDS), 1),
                negative_prompts=len(slots)-len(COMMANDS),
                false_activations=sum(map(len, accepted[len(COMMANDS):])),
                accepted_by_prompt=dict(zip(PROMPTS, accepted)),
                rejected=[d.reason for slot in slots for d in slot if d.reason],
                median_latency_ms=median(latencies) if latencies else None,
                p95_latency_ms=round(float(np.percentile(latencies, 95)), 1) if latencies else None,
                median_inference_ms=median(inference) if inference else None)
        return report


def retry_audio(samples):
    # The segmenter already observed at least 352 ms of trailing silence.
    # Retain the beginning and at least 128 ms of the tail. Limit gain to 4x.
    wave = samples[:-3584] if samples.size > 8192 else samples
    peak = float(np.max(np.abs(wave)))
    return wave * min(4., .8 / max(peak, .001))


def listen(args, stop, events):
    """Desktop recovery is bounded. A broken microphone cannot kill the cursor."""
    desktop = getattr(args, "desktop", False)
    failures = 0
    while not stop.is_set():
        started = monotonic()
        try:
            _listen_once(args, stop, events, recovering=bool(failures))
            return
        except Exception as exc:
            if stop.is_set():
                return
            if getattr(args, "session_log", None):
                args.session_log.emit("audio_error", error=type(exc).__name__)
            if monotonic()-started > 60:
                failures = 0
            failures += 1
            try:
                if not desktop:
                    events.put(("error", str(exc) or type(exc).__name__), timeout=.25)
                    return
                if failures > 2:
                    events.put(("offline", "Voice offline. Restart GLIDE to retry."), timeout=.25)
                    return
                events.put(("offline", "Voice interrupted. Reconnecting microphone..."), timeout=.25)
            except Full:
                stop.set()
                return
            if stop.wait(.5*failures):
                return


def _listen_once(args, stop, events, recovering=False):
    """A fresh stream, segmenter and decoder generation per attempt."""
    desktop = getattr(args, "desktop", False)
    failed = Event()
    request = getattr(args, "question", None)
    ambient = desktop and request is not None and getattr(args, "hands_free", False)
    live = ambient and getattr(args, "live_voice", False)
    native = live and getattr(args, "voice_backend", "python") == "rust"
    owner = getattr(args, "owner", None)
    if getattr(args, "owner_only", False) and not owner:
        raise RuntimeError("Voice profile unavailable")
    autonomous = getattr(args, "autonomous", False)
    strict = getattr(args, "addressed_only", False)
    language = getattr(args, "language", "en")
    mic_paused = getattr(args, "mic_paused", None) if live else None
    log = getattr(args, "session_log", None)
    limit_ms = 16000 if live else 8000
    turn_filter = TurnFilter(limit_ms-400)
    gate = QuietGate()
    generation = 0

    def send(*event):
        if not failed.is_set() and not stop.is_set():
            events.put(event, timeout=.25)

    def decode(name, provider, utterance):
        result = provider.transcribe(utterance.audio_samples, utterance.audio_duration_ms)
        start = utterance.t_speech_start_monotonic_ms
        end = utterance.t_speech_end_monotonic_ms
        if request is not None and result.transcript_normalized == "hey glide":
            if (result.metrics.min_token_prob >= .85 and end - start <= 2000
                    and 0 <= result.t_stt_complete_monotonic_ms - end <= 1000):
                send("wake")
            return
        decision = filters[name].check(result, start, end)
        send("result", name, start, result.transcript_raw, decision)

    with ExitStack() as stack:
        vad = SileroVadDetector()
        if not vad.using_onnx:
            raise RuntimeError(vad.backend_error)
        providers = {}
        for name in (() if ambient else args.engines):
            if name == "vosk":
                provider = (VoskProvider(args.vosk_model, wake=True) if request is not None
                            else VoskProvider(args.vosk_model))
            else:
                provider = FasterWhisperSttProvider(SttConfig(
                    model_name=args.model, cpu_threads=2, short_commands=True,
                    initial_prompt="Computer voice commands. " + ". ".join(COMMANDS) + "."))
            providers[name] = provider
            stack.callback(provider.close)
        if request is not None:
            # A single unrestricted recognizer avoids a second resident model and
            # prevents a small command grammar from forcing conversation into clicks.
            if native:
                from .recognition.glide_native_stt import RustSpeech
                whisper = RustSpeech(args.rust_model, args.rust_vulkan)
            else:
                whisper = (FasterWhisperSttProvider(SttConfig(
                    model_name=args.model, cpu_threads=2, initial_prompt="", single_pass=True,
                    language=None if language == "auto" else language)) if ambient else None)

            def filtered(wave, duration, turn=None, final=False, clip=None, source="hands_free"):
                if owner and not owner.matches(wave):
                    return None
                if log and owner and clip is not None:
                    log.clip(clip, source)
                result = (whisper.transcribe(wave, duration, turn=turn, final=final)
                          if native else whisper.transcribe(wave, duration))
                if final and log and getattr(log, "full", False) is True:
                    log.emit("asr_final", utterance_id=turn, text=result.transcript_raw,
                             address_match=not strict or bool(NAME.match(result.transcript_raw.strip())))
                if (strict and not NAME.match(result.transcript_raw.strip()) and not emergency_stop(result.transcript_raw)
                        and not (source == "interrupt" and result.transcript_raw.lower().strip(" .!?") == "confirm")):
                    return None
                return result

            def transcribe_turn(clip, ticket, interrupt=None, spoken=""):
                start = clip.t_speech_start_monotonic_ms
                end = clip.t_speech_end_monotonic_ms
                if log:
                    log.emit("decode_start", utterance_id=clip.utterance_id, duration_ms=int(clip.audio_duration_ms))
                started = monotonic()
                result = filtered(clip.audio_samples, clip.audio_duration_ms, clip.utterance_id, True, clip,
                                  "interrupt" if interrupt is not None else "hands_free")
                if result is None:
                    if log:
                        log.emit("decode_end", utterance_id=clip.utterance_id, reason="speaker_or_address")
                    if getattr(args, "live", False):
                        send("notice", "Skipped by voice or address filter.")
                    return
                if log:
                    log.emit("speech_timing", observation_ms=int(end-start),
                             inference_ms=round((monotonic()-started)*1000))
                if interrupt is not None:
                    action = recognize(result, start, end, interrupt, spoken, live=live,
                                     head=getattr(args, "head_tracking", False))
                    if action and ticket == generation and not stop.is_set():
                        send("interrupt", action, result.t_stt_complete_monotonic_ms)
                    if log:
                        log.emit("decode_end", utterance_id=clip.utterance_id, reason="interrupt" if action else "busy_ignored",
                                 elapsed_ms=int(result.t_stt_complete_monotonic_ms-end))
                    return
                if ticket != generation or not args.ambient_enabled.is_set():
                    if log:
                        log.emit("decode_end", utterance_id=clip.utterance_id, reason="superseded")
                    return
                followup = start < args.follow_until
                second = None
                if not autonomous and retry_candidate(result, start, end, followup):
                    wave = retry_audio(clip.audio_samples)
                    second = whisper.transcribe(wave, round(wave.size / 16))
                    if ticket != generation or not args.ambient_enabled.is_set() or stop.is_set():
                        if log:
                            log.emit("decode_end", utterance_id=clip.utterance_id, reason="superseded")
                        return
                turn = turn_filter.accept(result, start, end, followup, second=second, autonomous=autonomous,
                                          paused=getattr(args, "tasks_paused", False),
                                          head=getattr(args, "head_tracking", False))
                if log:
                    log.emit("decode_end", utterance_id=clip.utterance_id, reason=turn_filter.reason,
                             elapsed_ms=int((second or result).t_stt_complete_monotonic_ms-end),
                             retry_silence=round(float(second.metrics.no_speech_prob), 3) if second else None,
                             backend="rust" if native else "python",
                             logprob=None if native else round(float(result.metrics.avg_logprob), 3),
                             silence=None if native else round(float(result.metrics.no_speech_prob), 3))
                if turn:
                    send("turn", turn)
                elif turn_filter.reason in ("confidence", "late", "retry_unconfirmed") and (
                        followup or retry_candidate(result, start, end, followup)):
                    send("unclear")

            def transcribe_question(clip, ticket):
                nonlocal whisper
                try:
                    if whisper is None:
                        whisper = FasterWhisperSttProvider(SttConfig(
                            model_name=args.model, cpu_threads=2, initial_prompt=""))
                    if owner and not owner.matches(clip.audio_samples):
                        send("draft", "", ticket)
                        return
                    if log:
                        log.clip(clip, "explicit")
                    result = whisper.transcribe(clip.audio_samples, clip.audio_duration_ms)
                    if log and getattr(log, "full", False) is True:
                        log.emit("asr_final", utterance_id=clip.utterance_id, text=result.transcript_raw)
                    send("draft", result.transcript_raw.strip(),
                         clip.t_speech_start_monotonic_ms, result.t_stt_complete_monotonic_ms, ticket)
                except Exception:
                    send("draft", "", ticket)

        filters = {name: CommandFilter(name) for name in providers}
        def close_whisper():
            if request is not None and whisper is not None:
                whisper.close()

        stack.callback(close_whisper)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=max(1, len(providers))))
        pending = {}
        preview = LivePreview(pool, whisper, send, log, getattr(args, "live_captions", False),
                              getattr(args, "headset", False) and not (owner or strict)) if live else None
        if preview:
            preview.decode = filtered
            preview.incremental = native
        echo = None
        if live and getattr(args, "echo_cancel", False):
            from .audio.echo import Loopback
            try:
                echo = stack.enter_context(Loopback())
            except Exception:
                send("notice", "Output reference unavailable. Check WASAPI at 44.1/48 kHz or remove --echo-cancel.")
                raise
            delayed = None
        source = AudioCapture
        if native and args.device is None and not getattr(args, "portaudio", False):
            from .audio.glide_native_mic import RustCapture
            source = RustCapture
        capture = source(AudioCaptureConfig(device=args.device, ring_buffer_seconds=.6, prefer_native=live,
                                            callback_stall_ms=1500 if desktop else 500), start_stream=False)
        stack.callback(capture.stop)
        if stop.is_set():
            return
        while mic_paused and mic_paused.is_set():
            if stop.wait(.05):
                return
        if not capture.start():
            raise RuntimeError(capture.last_error[1])
        if not recovering:
            send("ready", capture.device_name)
        config = UtteranceConfig(
            min_speech_duration_ms=96,
            min_silence_duration_ms=448 if ambient else 224,
            max_utterance_seconds=limit_ms/1000 if ambient else 5)
        segmenter = UtteranceManager(config)
        question_segmenter = UtteranceManager(UtteranceConfig(
            min_silence_duration_ms=700, max_utterance_seconds=12))
        question_until = 0
        question_ticket = None
        speaker = getattr(args, "speaker", None)
        last = None
        blocked = recovering or ambient
        sleeping = False
        playback = False
        restricted = prior_target = None
        spoken = ""
        audio_state, next_pulse = "", 0
        peak = 0.0
        quiet = 0
        while not stop.is_set():
            for name, future in list(pending.items()):
                if future.done():
                    future.result()
                    del pending[name]
            if mic_paused and mic_paused.is_set():
                generation += 1
                preview.reset()
                segmenter.reset()
                question_segmenter.reset()
                vad.reset_states()
                question_until = 0
                prior_target = restricted = last = None
                blocked, quiet = True, 0
                if echo:
                    delayed = None
                    echo.enable(False)
                capture.set_software_mute(True)
                if native:
                    pending["reset"] = pool.submit(whisper.reset)
                args.mic_state = audio_state = "muted"
                while mic_paused.is_set():
                    if stop.wait(.04):
                        return
                if not capture.set_software_mute(False) or not capture.start():
                    raise RuntimeError("Could not reopen microphone.")
                gate = QuietGate()
                continue
            ok, error = capture.check_callback_health()
            if not ok:
                # Release held inputs before PortAudio or a slow decoder drains.
                if desktop:
                    failed.set()
                    events.put(("offline", "Microphone stalled. Resetting voice..."), timeout=.25)
                raise RuntimeError(error)
            frame = capture.pop_frame()
            if frame is None:
                continue
            if echo:
                # Let the independent output clock deliver the matching packet.
                delayed, frame = frame, delayed
                if frame is None:
                    continue
            if last and (frame.frame_index != last.frame_index + 1 or
                         frame.captured_monotonic_ms - last.captured_monotonic_ms > 200):
                generation += 1
                segmenter.reset()
                question_segmenter.reset()
                if question_until:
                    send("draft", "", question_ticket)
                    question_until = 0
                vad.reset_states()
                blocked, quiet = True, 0
                playback = False
                send("notice", "Audio gap - waiting for quiet")
            last = frame
            if question_until and question_ticket != getattr(request, "ticket", None):
                question_segmenter.reset()
                question_until = 0
                blocked, quiet = True, 0
            muted = speaker and speaker.muted(frame.captured_monotonic_ms)
            target = getattr(args, "interrupt_target", None) if ambient and not recovering else None
            if ambient:
                state = ("interrupt" if target else "playback" if muted else "explicit" if question_until else
                         "suspended" if not args.ambient_enabled.is_set() and not recovering else
                         "quiet_wait" if blocked and not playback else "decoding" if pending else
                         "speech" if segmenter.in_speech else "ready")
                if log:
                    peak = max(peak, float(np.max(np.abs(frame.samples))))
                if state != audio_state or frame.captured_monotonic_ms >= next_pulse:
                    args.mic_state = audio_state = state
                    next_pulse = frame.captured_monotonic_ms + 5000
                    if log:
                        log.emit("mic", state=state, frame=int(frame.frame_index), peak=round(peak, 5))
                        peak = 0.0
            # Buffered frames can still be inside the playback tail after
            # the UI has cleared the target. Finish the restricted clip.
            if (live and muted and not target and segmenter.in_speech and restricted
                    and restricted[0] in ("speech", "stream") and args.ambient_enabled.is_set()):
                target = restricted
            if echo:
                echo.enable(bool(target or args.ambient_enabled.is_set() or question_until or request.is_set()))
                frame = echo.clean(frame)
            if muted and not target:
                playback = True
            if not target and (muted or (ambient and not recovering and not args.ambient_enabled.is_set()
                         and not question_until and not request.is_set())):
                if not muted:
                    playback = False
                if not sleeping:
                    generation += 1
                    segmenter.reset()
                    question_segmenter.reset()
                    vad.reset_states()
                    sleeping = True
                blocked, quiet = True, 0
                continue
            if playback and ambient and not recovering and args.ambient_enabled.is_set():
                # SAPI's capture-time tail already excluded playback. Waiting for
                # seven more silent blocks here swallowed the entire next turn.
                blocked = False
                gate = QuietGate()
            playback = False
            sleeping = False
            assessment = (gate.evaluate(vad, frame, segmenter.in_speech)
                          if ambient and not question_until else vad.evaluate_frame(frame))
            if frame.frame_index % 4 == 0:
                send("level", assessment.speech_probability)
            if blocked:
                quiet = 0 if assessment.is_speech_continuing else quiet + 1
                blocked = quiet < 7
                if recovering and not blocked:
                    recovering = False
                    send("ready", capture.device_name)
                continue
            if request is not None and request.is_set():
                question_ticket = getattr(request, "ticket", None)
                request.clear()
                generation += 1
                segmenter.reset()
                question_segmenter.reset()
                question_until = frame.captured_monotonic_ms + 7000
                send("listening", question_ticket)
            if question_until:
                if frame.captured_monotonic_ms > question_until and not question_segmenter.in_speech:
                    question_until = 0
                    send("draft", "", question_ticket)
                    continue
                _, clip = question_segmenter.process_frame(frame, assessment)
                if clip is not None:
                    question_until = 0
                    send("transcribing", question_ticket)
                    pending["question"] = pool.submit(transcribe_question, clip, question_ticket)
                    blocked, quiet = True, 0
                continue
            if "question" in pending or ("ambient" in pending and not live):
                # Never start a second transcription halfway through a sentence.
                if ambient and assessment.is_speech_continuing:
                    blocked, quiet = True, 0
                continue
            # Keep the most restrictive route for the entire clip, including
            # any utterance straddling the end of playback or a task.
            if not segmenter.in_speech:
                # Onset needs two consecutive frames. Include the first frame
                # even if the busy state ended just before confirmation.
                restricted = target or prior_target
                spoken = speaker.spoken if restricted and speaker and (muted or restricted[0] == "speech") else ""
            elif target and not restricted:
                restricted = target
                spoken = speaker.spoken if speaker and (muted or target[0] == "speech") else ""
            if restricted and restricted[0] in ("request", "stream") and speaker and muted:
                # More sentences may have entered playback since speech onset.
                spoken = speaker.spoken
            prior_target = target if assessment.is_speech_onset_candidate else None
            if ambient and not segmenter.in_speech:
                # A short reply window after a handled request allows quicker follow-ups.
                followup = frame.captured_monotonic_ms < args.follow_until
                config.min_silence_duration_ms = 256 if target else (352 if followup else 480)
            onset, utterance = segmenter.process_frame(frame, assessment)
            if preview:
                if onset:
                    preview.reset(onset.t_speech_start_monotonic_ms)
                    # Leave time for a first decode before cutting off a lead-in.
                    config.min_silence_duration_ms = 288 if restricted else 416
                if "ambient" not in pending:
                    preview.poll(segmenter, config, frame.captured_monotonic_ms, restricted, spoken)
            if onset and restricted and live and getattr(args, "head_tracking", False) and restricted[0] != "tool":
                send("head_onset", onset.t_speech_start_monotonic_ms)
            if onset and not restricted and getattr(args, "desktop", False):
                send("onset", onset.t_speech_start_monotonic_ms)
            if utterance is None:
                continue
            start = utterance.t_speech_start_monotonic_ms
            end = utterance.t_speech_end_monotonic_ms
            if ambient:
                if log and not owner:
                    log.clip(utterance, "interrupt" if restricted is not None else "hands_free")
                if preview:
                    send("partial_end", start)
                    stopped = preview.stopped
                    preview.reset()
                    # Capture the beginning of a fast follow-up even while the
                    # previous final decodes. Never build a queue of actions.
                    if "ambient" in pending and restricted and not stopped and "interrupt" not in pending:
                        pending["interrupt"] = pool.submit(transcribe_turn, utterance, generation, restricted, spoken)
                        continue
                    if stopped or "ambient" in pending:
                        if log:
                            log.emit("decode_skipped", utterance_id=utterance.utterance_id,
                                     reason="partial_stop" if stopped else "decoder_busy")
                        continue
                if end-start > limit_ms-400 or utterance.audio_duration_ms >= limit_ms:
                    if log:
                        log.emit("decode_skipped", utterance_id=utterance.utterance_id, reason="too_long")
                    blocked, quiet = True, 0
                    continue
                pending["ambient"] = pool.submit(transcribe_turn, utterance, generation, restricted, spoken)
                continue
            if end - start > 4000:
                blocked, quiet = True, 0
            for name, provider in providers.items():
                if blocked or name in pending:
                    reason = "too long" if blocked else "busy"
                    send("result", name, start, "", Decision("", reason, 0, -1, speech_ms=end-start))
                else:
                    pending[name] = pool.submit(decode, name, provider, utterance)
