"""Supervised, isolated V1-G1 audio worker. Never imports InputClient or dispatches actions."""
from __future__ import annotations
import argparse,logging,os,sys,threading,time
from typing import IO,Optional
from .audio.capture import AudioCapture,AudioCaptureConfig,probe_hardware_mute
from .audio.vad import SileroVadDetector,VadConfig
from .audio.utterance_manager import UtteranceConfig,UtteranceManager
from .recognition.base import SttConfig,SttProvider
from .recognition.faster_whisper_stt import FasterWhisperSttProvider
from .schemas import *
from .transport import VoiceEventStreamWriter,ParentProcessWatchdog,read_bounded_line
log=logging.getLogger("glide.voice.worker")

class VoiceWorkerRuntime:
    def __init__(self,*,capture=None,vad=None,utterance_mgr=None,stt=None,event_writer=None,
                 ctrl_in_stream:Optional[IO[str]]=None,supervisor_pid=None,start_muted=False,
                 health_interval_s=2.0,hardware_mute_probe=None):
        self._capture=capture or AudioCapture(
            AudioCaptureConfig(start_muted=start_muted),
            start_stream=False,
        )
        self._vad=vad or SileroVadDetector(VadConfig())
        self._utterance_mgr=utterance_mgr or UtteranceManager(UtteranceConfig())
        self._stt=stt or FasterWhisperSttProvider(SttConfig())
        self._writer=event_writer or VoiceEventStreamWriter(sys.stdout)
        self._ctrl_in=ctrl_in_stream if ctrl_in_stream is not None else sys.stdin
        self._supervisor_pid=supervisor_pid;self._health_interval_s=max(.1,float(health_interval_s))
        self._lock=threading.RLock();self._stop_event=threading.Event()
        self._sequence=0;self._state=ListeningState.MUTED if self._capture.software_muted else ListeningState.INITIALIZING
        self._hardware_mute_probe=hardware_mute_probe or probe_hardware_mute
        self._hw_mute=self._hardware_mute_probe();self._device_fault_reported=False
        self._shutdown_reason="normal_shutdown"
        self._watchdog=ParentProcessWatchdog(supervisor_pid,self._on_supervisor_lost)
        self._control_thread=None
    def _emit_event(self,event_type,**kwargs):
        with self._lock:
            self._sequence+=1;state=self._state;hw=self._hw_mute
        muted=self._capture.software_muted
        env=VoiceEventEnvelope(event_type=event_type,sequence=self._sequence,
            listening_mode=ListeningMode.SOFTWARE_MUTED if muted else ListeningMode.ALWAYS_ON,
            listening_state=state,software_muted=muted,hardware_mute=hw,
            device_name=self._capture.device_name,worker_pid=os.getpid(),**kwargs)
        return self._writer.emit(env)
    def run(self):
        self._watchdog.start()
        self._control_thread=threading.Thread(target=self._control_loop,name="glide-voice-control",daemon=True)
        self._control_thread.start()
        try:
            if getattr(self._vad, "backend_error", "") and not getattr(self._vad, "_cfg", VadConfig()).allow_energy_fallback:
                self._state = ListeningState.DEGRADED_NO_MIC
                self._emit_event(VoiceEventType.RECOGNITION_ERROR,
                    error_code="VAD_MODEL_UNAVAILABLE", error_message=self._vad.backend_error)
            if getattr(self._stt, "startup_error", ""):
                self._state = ListeningState.DEGRADED_NO_MIC
                self._emit_event(VoiceEventType.RECOGNITION_ERROR,
                    error_code="STT_MODEL_UNAVAILABLE", error_message=self._stt.startup_error)
            pipeline_degraded = bool(
                getattr(self._vad, "backend_error", "")
                and not getattr(self._vad, "_cfg", VadConfig()).allow_energy_fallback
            ) or bool(getattr(self._stt, "startup_error", ""))
            if not self._capture.software_muted and not self._capture.stream_active:
                if not self._capture.start():
                    self._state = ListeningState.DEGRADED_NO_MIC
                    code, msg = self._capture.last_error
                    self._emit_event(
                        VoiceEventType.AUDIO_DEVICE_FAILURE,
                        error_code=code or "AUDIO_DEVICE_OPEN_FAILED",
                        error_message=msg,
                    )
            if self._capture.software_muted:
                self._state = ListeningState.MUTED
            elif pipeline_degraded or not self._capture.stream_active:
                self._state = ListeningState.DEGRADED_NO_MIC
            else:
                self._state = ListeningState.LISTENING
            self._emit_event(VoiceEventType.WORKER_READY)
            last_health=time.monotonic()
            while not self._stop_event.is_set():
                if time.monotonic()-last_health>=self._health_interval_s:
                    self._hw_mute=self._hardware_mute_probe()
                    self._emit_event(VoiceEventType.HEALTH);last_health=time.monotonic()
                healthy,msg=self._capture.check_callback_health()
                if not healthy and not self._capture.software_muted:
                    self._utterance_mgr.reset();self._vad.reset_states()
                    self._state=ListeningState.DEGRADED_NO_MIC
                    if not self._device_fault_reported:
                        code,err=self._capture.last_error;self._emit_event(VoiceEventType.AUDIO_DEVICE_FAILURE,
                            error_code=code or "AUDIO_CALLBACK_STALLED",error_message=msg or err or "Audio stream interrupted")
                        self._device_fault_reported=True
                        close_stalled = getattr(self._capture, "close_stalled_stream", None)
                        if callable(close_stalled):
                            close_stalled()
                    time.sleep(.05);continue
                frame=self._capture.pop_frame(.04)
                if frame is not None:self.process_audio_frame(frame)
            return 0
        finally:self.shutdown(self._shutdown_reason)
    def process_audio_frame(self,frame):
        assessment=self._vad.evaluate_frame(frame)
        onset,completed=self._utterance_mgr.process_frame(frame,assessment)
        if onset:
            self._state=ListeningState.SPEECH_ACTIVE
            self._emit_event(VoiceEventType.SPEECH_START,utterance_id=onset.utterance_id,
                t_speech_start_monotonic_ms=onset.t_speech_start_monotonic_ms)
        if completed:
            self._state=ListeningState.TRANSCRIBING
            self._emit_event(VoiceEventType.SPEECH_END,utterance_id=completed.utterance_id,
                t_speech_start_monotonic_ms=completed.t_speech_start_monotonic_ms,
                t_speech_end_monotonic_ms=completed.t_speech_end_monotonic_ms)
            try:
                result=self._stt.transcribe(completed.audio_samples,completed.audio_duration_ms)
                self._state=ListeningState.LISTENING
                if result.transcript_normalized:
                    self._emit_event(VoiceEventType.TRANSCRIPT,utterance_id=completed.utterance_id,
                        t_speech_start_monotonic_ms=completed.t_speech_start_monotonic_ms,
                        t_speech_end_monotonic_ms=completed.t_speech_end_monotonic_ms,
                        t_stt_complete_monotonic_ms=result.t_stt_complete_monotonic_ms,
                        transcript_raw=result.transcript_raw,transcript_normalized=result.transcript_normalized,
                        stt_metrics=result.metrics)
                else:self._emit_event(VoiceEventType.LISTENING_STATE)
            except Exception as exc:
                self._state=ListeningState.LISTENING
                self._emit_event(VoiceEventType.RECOGNITION_ERROR,utterance_id=completed.utterance_id,
                    t_speech_start_monotonic_ms=completed.t_speech_start_monotonic_ms,
                    t_speech_end_monotonic_ms=completed.t_speech_end_monotonic_ms,
                    error_code="STT_INFERENCE_ERROR",error_message=str(exc)[:400])
    def handle_control_envelope(self,ctrl):
        if ctrl.command_type==VoiceControlType.SET_MUTE:
            self._utterance_mgr.reset();self._vad.reset_states()
            ok=self._capture.set_software_mute(ctrl.muted)
            pipeline_degraded = bool(
                getattr(self._vad, "backend_error", "")
                and not getattr(self._vad, "_cfg", VadConfig()).allow_energy_fallback
            ) or bool(getattr(self._stt, "startup_error", ""))
            self._state = (
                ListeningState.MUTED if ctrl.muted and ok
                else (ListeningState.LISTENING if (not ctrl.muted and ok and not pipeline_degraded)
                      else ListeningState.DEGRADED_NO_MIC)
            )
            if not ctrl.muted and ok and self._capture.stream_active:
                self._device_fault_reported = False
            if not ok:
                code, message = self._capture.last_error
                self._emit_event(VoiceEventType.AUDIO_DEVICE_FAILURE,
                    error_code=code or "AUDIO_MUTE_TRANSITION_FAILED",
                    error_message=message or "Audio device mute transition failed")
            self._emit_event(VoiceEventType.MUTE_STATE)
        elif ctrl.command_type==VoiceControlType.TTS_LOCKOUT:
            self._vad.set_tts_lockout(ctrl.tts_speaking,ctrl.tail_guard_ms)
            if ctrl.tts_speaking:self._utterance_mgr.reset();self._state=ListeningState.TTS_LOCKOUT
            elif not self._capture.software_muted:self._state=ListeningState.LISTENING
            self._emit_event(VoiceEventType.LISTENING_STATE)
        elif ctrl.command_type==VoiceControlType.SHUTDOWN:
            self._shutdown_reason=ctrl.reason or "supervisor_shutdown";self._stop_event.set()
        elif ctrl.command_type==VoiceControlType.PING:
            self._hw_mute = self._hardware_mute_probe()
            self._emit_event(VoiceEventType.HEALTH)
    def _on_supervisor_lost(self,reason):
        self._shutdown_reason="supervisor_lost:"+reason;self._capture.stop();self._stop_event.set()
    def _control_loop(self):
        while not self._stop_event.is_set():
            try:line,eof,oversized=read_bounded_line(self._ctrl_in)
            except Exception:eof=True;line="";oversized=False
            if eof:
                if self._supervisor_pid is not None or os.environ.get("GLIDE_SUPERVISED")=="1":
                    self._watchdog.notify_eof("control_stdin_eof")
                return
            if oversized or not line.strip():continue
            try:
                ctrl=decode_voice_control_line(line)
                if ctrl:self.handle_control_envelope(ctrl)
            except SchemaValidationError as exc:log.warning("Rejected malformed control line: %s",exc)
            except Exception as exc:
                log.exception("Voice control command failed safely: %s", exc)
                self._state = ListeningState.DEGRADED_NO_MIC
                try:self._emit_event(VoiceEventType.RECOGNITION_ERROR,error_code="VOICE_CONTROL_FAILED",error_message=str(exc)[:MAX_ERROR_CHARS])
                except Exception:pass
    def shutdown(self,reason="normal_shutdown"):
        self._stop_event.set();self._watchdog.stop();self._capture.stop()
        try:self._stt.close()
        except Exception:pass
        self._emit_event(VoiceEventType.WORKER_SHUTDOWN,error_message=str(reason)[:MAX_ERROR_CHARS])
        self._writer.close()

def build_arg_parser():
    p=argparse.ArgumentParser(description="GLIDE supervised V1-G1 voice worker")
    p.add_argument("--supervisor-pid",type=int);p.add_argument("--start-muted",action="store_true")
    p.add_argument("--model",default="base.en");p.add_argument("--compute-type",default="int8")
    p.add_argument("--cpu-threads",type=int,default=4);p.add_argument("--allow-energy-vad-fallback",action="store_true")
    return p
def main(argv=None):
    args=build_arg_parser().parse_args(argv)
    if args.supervisor_pid is None:
        raw=os.environ.get("GLIDE_SUPERVISOR_PID","")
        if raw.isdigit():args.supervisor_pid=int(raw)
    # Load VAD/STT before opening PortAudio; model initialization can delay callbacks.
    # VoiceWorkerRuntime.run() starts capture after these components are ready.
    capture=AudioCapture(AudioCaptureConfig(start_muted=args.start_muted), start_stream=False)
    vad=SileroVadDetector(VadConfig(allow_energy_fallback=args.allow_energy_vad_fallback))
    try:
        stt=FasterWhisperSttProvider(SttConfig(model_name=args.model,compute_type=args.compute_type,cpu_threads=args.cpu_threads))
    except Exception as exc:
        class UnavailableStt:
            def __init__(self, error): self.startup_error = str(error)
            def transcribe(self, *_args, **_kwargs):
                raise RuntimeError(self.startup_error)
            def close(self):
                return None
        stt=UnavailableStt(exc)
    return VoiceWorkerRuntime(capture=capture,vad=vad,stt=stt,supervisor_pid=args.supervisor_pid).run()
if __name__=="__main__":
    logging.basicConfig(level=logging.INFO,stream=sys.stderr)
    raise SystemExit(main())
