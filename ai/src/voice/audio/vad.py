"""Silero ONNX VAD with explicit test-only deterministic energy fallback and TTS lockout."""
from __future__ import annotations
import logging, os, threading, time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
import numpy as np
from ..schemas import now_monotonic_ms
from .capture import AudioFrame
log=logging.getLogger("glide.voice.vad")

@dataclass
class VadConfig:
    sample_rate_hz:int=16000
    onset_threshold:float=0.50
    offset_threshold:float=0.35
    default_tts_tail_guard_ms:int=250
    onnx_model_path:Optional[str]=None
    allow_energy_fallback:bool=False

@dataclass(frozen=True)
class VadFrameAssessment:
    speech_probability:float
    is_speech_onset_candidate:bool
    is_speech_continuing:bool
    suppressed_by_tts:bool
    evaluated_monotonic_ms:int
    inference_latency_ms:float

class SileroVadDetector:
    def __init__(self, config:Optional[VadConfig]=None):
        self._cfg=config or VadConfig()
        if not (0.0 <= self._cfg.offset_threshold <= self._cfg.onset_threshold <= 1.0):
            raise ValueError("VAD thresholds must satisfy 0 <= offset <= onset <= 1")
        self._lock=threading.RLock()
        self._session=None; self._using_onnx=False
        self._tts_speaking=False; self._tts_lockout_until_ms=0
        self._state=None; self._h=None; self._c=None; self._context=np.zeros((1,64),np.float32)
        self._init_backend()

    @property
    def using_onnx(self): return self._using_onnx

    def _resolve_onnx_path(self):
        paths=[]
        if self._cfg.onnx_model_path: paths.append(Path(self._cfg.onnx_model_path))
        env=os.environ.get("GLIDE_SILERO_VAD_ONNX_PATH","").strip()
        if env: paths.append(Path(env))
        try:
            import faster_whisper
            assets=Path(faster_whisper.__file__).resolve().parent/"assets"
            paths.extend([assets/"silero_vad.onnx",assets/"silero_vad_v6.onnx"])
        except Exception: pass
        paths.append(Path(__file__).resolve().parents[3]/"models"/"silero_vad.onnx")
        return next((p for p in paths if p.is_file()),None)

    def _init_backend(self):
        path=self._resolve_onnx_path()
        if path:
            try:
                import onnxruntime as ort
                opts=ort.SessionOptions(); opts.intra_op_num_threads=1; opts.inter_op_num_threads=1
                self._session=ort.InferenceSession(str(path),sess_options=opts,providers=["CPUExecutionProvider"])
                self._input_names=[x.name for x in self._session.get_inputs()]
                self._reset_states_locked(); self._using_onnx=True; return
            except Exception as exc: log.warning("Silero ONNX initialization failed: %s",exc)
        if not self._cfg.allow_energy_fallback:
            raise RuntimeError("Silero VAD ONNX model unavailable; set GLIDE_SILERO_VAD_ONNX_PATH or install model assets")

    def _reset_states_locked(self):
        self._state=np.zeros((2,1,128),np.float32)
        self._h=np.zeros((2,1,64),np.float32); self._c=np.zeros((2,1,64),np.float32)
        self._context=np.zeros((1,64),np.float32)

    def reset_states(self):
        with self._lock: self._reset_states_locked()

    def set_tts_lockout(self,speaking:bool,tail_guard_ms:Optional[int]=None):
        now=now_monotonic_ms()
        guard=self._cfg.default_tts_tail_guard_ms if tail_guard_ms is None else max(0,int(tail_guard_ms))
        with self._lock:
            was=self._tts_speaking; self._tts_speaking=bool(speaking)
            if speaking: self._tts_lockout_until_ms=now+60000
            elif was: self._tts_lockout_until_ms=now+guard
            self._reset_states_locked()

    def is_tts_locked_out(self,now_ms=None):
        now=now_monotonic_ms() if now_ms is None else int(now_ms)
        with self._lock: return self._tts_speaking or now<self._tts_lockout_until_ms

    def evaluate_frame(self,frame:AudioFrame):
        started=time.perf_counter(); now=now_monotonic_ms()
        with self._lock:
            locked=self._tts_speaking or frame.captured_monotonic_ms<self._tts_lockout_until_ms or now<self._tts_lockout_until_ms
            if locked:
                self._reset_states_locked(); prob=0.0
            else: prob=self._infer_locked(frame.samples)
        return VadFrameAssessment(prob,prob>=self._cfg.onset_threshold,prob>=self._cfg.offset_threshold,
                                  locked,now_monotonic_ms(),(time.perf_counter()-started)*1000)

    def _infer_locked(self,samples):
        x=np.asarray(samples,dtype=np.float32).reshape(1,-1)
        if x.shape[1]<512: x=np.pad(x,((0,0),(0,512-x.shape[1])))
        elif x.shape[1]>512: x=x[:,:512]
        if self._using_onnx:
            try:
                if "state" in self._input_names:
                    inp=np.concatenate([self._context,x],axis=1)
                    out,state=self._session.run(None,{"input":inp,"state":self._state,
                        "sr":np.array(self._cfg.sample_rate_hz,dtype=np.int64)})
                    self._state=state; self._context=x[:,-64:]
                else:
                    out,h,c=self._session.run(None,{"input":x,"sr":np.array([self._cfg.sample_rate_hz],dtype=np.int64),
                                                    "h":self._h,"c":self._c})
                    self._h,self._c=h,c
                return float(np.clip(np.asarray(out).squeeze(),0,1))
            except Exception:
                log.exception("Silero ONNX inference failed closed"); self._reset_states_locked(); return 0.0
        rms=float(np.sqrt(np.mean(np.square(x))))
        return float(np.clip((rms-0.015)/0.085,0,1))
