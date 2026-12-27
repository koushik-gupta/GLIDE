"""Offline faster-whisper CPU/int8 provider; audio is never written to disk."""
from __future__ import annotations
import logging,time
from typing import Any,Optional
import numpy as np
from ..schemas import SttMetrics,now_monotonic_ms
from .base import SttConfig,SttProvider,SttResult,normalize_transcript
log=logging.getLogger("glide.voice.stt")

class FasterWhisperSttProvider(SttProvider):
    def __init__(self,config:Optional[SttConfig]=None,*,model_instance:Any=None):
        self._cfg=config or SttConfig(); self._model=model_instance; self._load_latency_ms=0.0
        if self._model is None: self._load_model()
    @property
    def load_latency_ms(self): return self._load_latency_ms
    def _load_model(self):
        try: from faster_whisper import WhisperModel
        except ImportError as exc: raise RuntimeError("faster-whisper is not installed") from exc
        t=time.perf_counter()
        self._model=WhisperModel(self._cfg.model_name,device="cpu",compute_type=self._cfg.compute_type,
            cpu_threads=max(1,int(self._cfg.cpu_threads)),download_root=self._cfg.model_dir)
        self._load_latency_ms=(time.perf_counter()-t)*1000
    def transcribe(self,audio_samples_16k,audio_duration_ms):
        if self._model is None: raise RuntimeError("STT provider is closed")
        wave=np.asarray(audio_samples_16k,dtype=np.float32).reshape(-1)
        if wave.size==0: raise ValueError("audio waveform is empty")
        started=time.perf_counter()
        # The general transcription fallback retries uncertain clips at multiple
        # temperatures. Give each preview command a single deterministic pass.
        options = {}
        if self._cfg.single_pass:
            options = dict(temperature=0.0, without_timestamps=True, condition_on_previous_text=False)
        if self._cfg.short_commands:
            options = dict(temperature=0.0, without_timestamps=True,
                           condition_on_previous_text=False, max_new_tokens=32)
        segments,info=self._model.transcribe(wave,language=self._cfg.language,beam_size=max(1,self._cfg.beam_size),
            initial_prompt=self._cfg.initial_prompt,vad_filter=False, **options)
        segs=list(segments); raw=" ".join(str(s.text).strip() for s in segs).strip()
        probs=[float(getattr(s,"avg_logprob",0.0)) for s in segs]
        no_speech=[float(getattr(s,"no_speech_prob",0.0)) for s in segs]
        # faster-whisper exposes segment log-probability, not a minimum token probability.
        # Keep min_token_prob neutral rather than mislabeling a negative log probability.
        token_probs=[]
        elapsed=(time.perf_counter()-started)*1000
        metrics=SttMetrics(avg_logprob=sum(probs)/len(probs) if probs else 0.0,
            no_speech_prob=sum(no_speech)/len(no_speech) if no_speech else 0.0,
            min_token_prob=0.0,
            audio_duration_ms=max(0,int(audio_duration_ms)),inference_latency_ms=elapsed,
            model_name=self._cfg.model_name,compute_type=self._cfg.compute_type)
        return SttResult(raw,normalize_transcript(raw),metrics,now_monotonic_ms())
    def close(self): self._model=None
