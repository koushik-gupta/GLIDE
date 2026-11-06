"""Voice worker supervision and observation-only coordinator."""
from __future__ import annotations
import collections, logging, os, subprocess, sys, threading, time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional, Protocol
from .schemas import (HardwareMuteStatus,ListeningMode,ListeningState,ObservationRecord,
    SchemaValidationError,SpeechStartAnchor,VoiceControlEnvelope,VoiceControlType,
    VoiceEventEnvelope,VoiceEventType,decode_voice_event_line,now_monotonic_ms)
from .transport import VoiceControlStreamWriter,read_bounded_line
log=logging.getLogger("glide.voice.coordinator")

class AnchorProviderProtocol(Protocol):
    def snapshot_speech_start_anchor(self,utterance_id:str,t_speech_start_monotonic_ms:int)->SpeechStartAnchor: ...

@dataclass(frozen=True)
class VoiceRuntimeStatus:
    enabled:bool
    worker_alive:bool
    worker_ready:bool
    listening_mode:str
    listening_state:str
    software_muted:bool
    hardware_mute:str
    device_name:str
    restart_count:int
    fault_latched:bool
    last_transcript:str
    last_utterance_id:str
    last_error_code:str
    last_error_message:str
    observation_only_g1:bool=True
    def to_dict(self):
        return {"enabled":self.enabled,"worker_alive":self.worker_alive,"worker_ready":self.worker_ready,
            "listening_mode":self.listening_mode,"listening_state":self.listening_state,
            "software_muted":self.software_muted,"hardware_mute":self.hardware_mute,
            "device_name":self.device_name,"restart_count":self.restart_count,
            "fault_latched":self.fault_latched,"last_transcript":self.last_transcript,
            "last_utterance_id":self.last_utterance_id,"last_error_code":self.last_error_code,
            "last_error_message":self.last_error_message,"observation_only_g1":True}

class VoiceCoordinator:
    OBSERVATION_ONLY_G1=True
    MAX_RESTARTS_IN_WINDOW=3
    RESTART_WINDOW_S=60.0
    def __init__(self,anchor_provider:Optional[AnchorProviderProtocol]=None,*,enabled=True,
        manage_worker_process=True,worker_script:Optional[str]=None,python_exe:Optional[str]=None,
        start_muted=False,extra_worker_args=None,on_observation:Optional[Callable]=None,
        backoff_delays=(0.25,0.75,1.5),restart_window_s=60.0,max_restarts=3,control_request_callback=None):
        self._anchor_provider=anchor_provider; self._enabled=bool(enabled)
        self._manage_worker=bool(manage_worker_process); self._worker_script=Path(worker_script or Path(__file__).with_name("worker_main.py"))
        self._python_exe=python_exe or sys.executable; self._start_muted=bool(start_muted)
        self._extra_worker_args=list(extra_worker_args or []); self._on_observation=on_observation; self._control_request_callback=control_request_callback
        self._backoff_delays=tuple(backoff_delays); self._restart_window_s=float(restart_window_s)
        self._max_restarts=int(max_restarts)
        self._lock=threading.RLock(); self._stop_event=threading.Event()
        self._worker_proc=None; self._ctrl_writer=None; self._supervisor_thread=None
        self._worker_alive=False; self._worker_ready=False
        self._software_muted=self._start_muted
        self._listening_mode=ListeningMode.SOFTWARE_MUTED if self._start_muted else ListeningMode.ALWAYS_ON
        self._listening_state=ListeningState.MUTED if self._start_muted else ListeningState.INITIALIZING
        self._hardware_mute=HardwareMuteStatus.UNKNOWN; self._device_name=""
        self._restart_timestamps:Deque[float]=collections.deque(); self._restart_count=0; self._fault_latched=False
        self._last_seq=0; self._worker_pid=0; self._malformed_events_rejected=0; self._anchors:Dict[str,SpeechStartAnchor]={}
        self._observations:Deque[ObservationRecord]=collections.deque(maxlen=256)
        self._last_transcript=""; self._last_utterance_id=""; self._last_error_code=""; self._last_error_message=""

    @property
    def observations(self):
        with self._lock:return list(self._observations)
    @property
    def malformed_events_rejected(self):
        with self._lock:return self._malformed_events_rejected
    def get_anchor(self,utterance_id):
        with self._lock:return self._anchors.get(utterance_id)
    def status(self):
        with self._lock:
            return VoiceRuntimeStatus(self._enabled,self._worker_alive,self._worker_ready,
                self._listening_mode.value,self._listening_state.value,self._software_muted,
                self._hardware_mute.value,self._device_name,self._restart_count,self._fault_latched,
                self._last_transcript,self._last_utterance_id,self._last_error_code,self._last_error_message,True)
    def start(self):
        with self._lock:
            if not self._enabled:self._listening_state=ListeningState.STOPPED;return False
            self._stop_event.clear()
            if not self._manage_worker:return True
            if self._supervisor_thread and self._supervisor_thread.is_alive():return True
            self._supervisor_thread=threading.Thread(target=self._supervise_worker_loop,name="glide-voice-supervisor",daemon=True)
            self._supervisor_thread.start();return True
    def stop(self):
        self._stop_event.set()
        with self._lock:
            writer,proc=self._ctrl_writer,self._worker_proc
            self._ctrl_writer=None;self._worker_proc=None;self._worker_alive=False;self._worker_ready=False
            self._listening_state=ListeningState.STOPPED;self._anchors.clear()
        if writer:
            writer.send(VoiceControlEnvelope(command_type=VoiceControlType.SHUTDOWN,reason="coordinator_stop"));writer.close()
        if proc:
            try:proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:proc.wait(timeout=.5)
                except subprocess.TimeoutExpired:proc.kill()
        th=self._supervisor_thread
        if th and th.is_alive() and th is not threading.current_thread():th.join(timeout=1.5)
    def set_software_mute(self,muted):
        target=bool(muted)
        envelope=VoiceControlEnvelope(command_type=VoiceControlType.SET_MUTE,muted=target)
        with self._lock:
            writer=self._ctrl_writer
            callback=self._control_request_callback
            external=not self._manage_worker
        # In externally supervised mode, Rust owns the worker and its health
        # events are the sole authority for the reported mute state.
        if external:
            return bool(callback(envelope)) if callback else False
        sent=writer.send(envelope) if writer else False
        if sent:
            with self._lock:
                self._software_muted=target
                self._listening_mode=ListeningMode.SOFTWARE_MUTED if target else ListeningMode.ALWAYS_ON
                if target:
                    self._listening_state=ListeningState.MUTED
                    self._anchors.clear()
        return sent
    def notify_tts_playback(self,speaking,tail_guard_ms=250):
        with self._lock:self._anchors.clear();writer=self._ctrl_writer;callback=self._control_request_callback;external=not self._manage_worker
        envelope=VoiceControlEnvelope(command_type=VoiceControlType.TTS_LOCKOUT,
            tts_speaking=bool(speaking),tail_guard_ms=max(0,min(5000,int(tail_guard_ms))))
        if external and callback:return bool(callback(envelope))
        return writer.send(envelope) if writer else False
    def ingest_event_line(self,raw_line):
        try:env=decode_voice_event_line(raw_line)
        except SchemaValidationError as exc:
            with self._lock:self._malformed_events_rejected+=1
            log.warning("Rejected invalid voice event: %s",exc);return None
        if env is not None:self.handle_event(env)
        return env
    def handle_event(self,env:VoiceEventEnvelope):
        notify=None
        with self._lock:
            # A supervised worker restart creates a new PID and a fresh sequence epoch.
            if env.worker_pid and self._worker_pid and env.worker_pid != self._worker_pid:
                self._last_seq = 0
                self._anchors.clear()
                self._worker_ready = False
            if env.worker_pid:
                self._worker_pid = env.worker_pid
            if env.sequence<=self._last_seq:
                self._malformed_events_rejected+=1;return
            self._last_seq=env.sequence;self._worker_alive=env.event_type!=VoiceEventType.WORKER_SHUTDOWN
            self._listening_mode=env.listening_mode;self._listening_state=env.listening_state
            self._software_muted=env.software_muted;self._hardware_mute=env.hardware_mute
            if env.device_name:self._device_name=env.device_name
            if env.event_type==VoiceEventType.WORKER_READY:
                self._worker_ready=True;self._last_error_code="";self._last_error_message=""
            elif env.event_type==VoiceEventType.SPEECH_START:
                if self._anchor_provider:
                    anchor=self._anchor_provider.snapshot_speech_start_anchor(env.utterance_id,env.t_speech_start_monotonic_ms)
                else:
                    anchor=SpeechStartAnchor(env.utterance_id,env.t_speech_start_monotonic_ms,now_monotonic_ms(),
                        "primary",0,0,"IDLE","UNKNOWN",True,False,"OPEN")
                self._anchors[env.utterance_id]=anchor
                while len(self._anchors)>64:self._anchors.pop(next(iter(self._anchors)))
            elif env.event_type==VoiceEventType.TRANSCRIPT:
                anchor=self._anchors.pop(env.utterance_id,None)
                self._last_transcript=env.transcript_normalized;self._last_utterance_id=env.utterance_id
                notify=ObservationRecord(env.utterance_id,env.transcript_raw,env.transcript_normalized,
                    env.t_speech_start_monotonic_ms,env.t_speech_end_monotonic_ms,
                    env.t_stt_complete_monotonic_ms,now_monotonic_ms(),env.stt_metrics,anchor,True,None)
                self._observations.append(notify)
            elif env.event_type in (VoiceEventType.RECOGNITION_ERROR,VoiceEventType.AUDIO_DEVICE_FAILURE):
                self._anchors.pop(env.utterance_id,None);self._last_error_code=env.error_code;self._last_error_message=env.error_message
            elif env.event_type==VoiceEventType.WORKER_SHUTDOWN:
                self._worker_ready=False;self._worker_alive=False;self._anchors.clear()
        if notify is not None and self._on_observation:
            try:self._on_observation(notify)
            except Exception:log.exception("Observation callback failed")
    def _supervise_worker_loop(self):
        while not self._stop_event.is_set() and not self._fault_latched:
            src_root = Path(__file__).resolve().parents[1]
            cmd=[self._python_exe,"-u","-m","voice.worker_main","--supervisor-pid",str(os.getpid())]
            # Runtime mute is user-controlled state; preserve it across child restarts.
            with self._lock:
                restart_muted = self._software_muted
            if restart_muted:cmd.append("--start-muted")
            cmd.extend(self._extra_worker_args)
            env=dict(os.environ,GLIDE_SUPERVISED="1",GLIDE_SUPERVISOR_PID=str(os.getpid()))
            prior_path=env.get("PYTHONPATH","")
            env["PYTHONPATH"]=str(src_root)+(os.pathsep+prior_path if prior_path else "")
            try:proc=subprocess.Popen(cmd,cwd=str(src_root),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,bufsize=1,env=env)
            except Exception as exc:
                with self._lock:self._last_error_code="WORKER_SPAWN_FAILED";self._last_error_message=str(exc)
                if not self._record_crash_and_allow_restart():return
                continue
            with self._lock:self._worker_proc=proc;self._worker_alive=True;self._ctrl_writer=VoiceControlStreamWriter(proc.stdin)
            def drain(pipe):
                for line in pipe:
                    if line.strip():log.debug("[voice-worker] %s",line.rstrip())
            threading.Thread(target=drain,args=(proc.stderr,),daemon=True).start()
            if proc.stdout:
                while not self._stop_event.is_set():
                    line,eof,oversized=read_bounded_line(proc.stdout)
                    if eof:break
                    if oversized:
                        with self._lock:self._malformed_events_rejected+=1
                    elif line.strip():self.ingest_event_line(line)
            try:proc.wait(timeout=.5)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            with self._lock:
                writer=self._ctrl_writer
                self._worker_proc=None;self._ctrl_writer=None;self._worker_alive=False;self._worker_ready=False;self._anchors.clear()
                if self._stop_event.is_set():self._listening_state=ListeningState.STOPPED
            if writer:
                writer.close()
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    try:pipe.close()
                    except Exception:log.debug("Failed to close exited voice worker pipe", exc_info=True)
            if self._stop_event.is_set():
                return
            if not self._record_crash_and_allow_restart():return
    def _record_crash_and_allow_restart(self):
        now=time.monotonic()
        with self._lock:
            while self._restart_timestamps and now-self._restart_timestamps[0]>self._restart_window_s:self._restart_timestamps.popleft()
            if len(self._restart_timestamps)>=self._max_restarts:
                self._fault_latched=True;self._listening_state=ListeningState.STOPPED
                self._last_error_code="VOICE_DISABLED_FAULT";self._last_error_message="Voice worker exceeded restart budget; hand/gaze remain active"
                return False
            idx=len(self._restart_timestamps);self._restart_timestamps.append(now);self._restart_count+=1
            delay=self._backoff_delays[min(idx,len(self._backoff_delays)-1)]
        self._stop_event.wait(delay)
        return not self._stop_event.is_set()
