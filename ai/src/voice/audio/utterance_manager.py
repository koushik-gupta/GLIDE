"""Bounded utterance segmentation preserving exact first speech-frame time."""
from __future__ import annotations
import collections, uuid
from dataclasses import dataclass
from typing import Deque, List, Optional, Tuple
import numpy as np
from .capture import AudioFrame
from .vad import VadFrameAssessment

@dataclass
class UtteranceConfig:
    sample_rate_hz:int=16000
    pre_roll_frames:int=6
    onset_confirm_frames:int=2
    min_speech_duration_ms:int=160
    min_silence_duration_ms:int=300
    max_utterance_seconds:float=12.0

@dataclass(frozen=True)
class SpeechOnsetSignal:
    utterance_id:str
    t_speech_start_monotonic_ms:int

@dataclass(frozen=True)
class CompletedUtterance:
    utterance_id:str
    audio_samples:np.ndarray
    sample_rate_hz:int
    t_speech_start_monotonic_ms:int
    t_speech_end_monotonic_ms:int
    audio_duration_ms:int

class UtteranceManager:
    def __init__(self,config:Optional[UtteranceConfig]=None):
        self._cfg=config or UtteranceConfig()
        if self._cfg.sample_rate_hz<=0 or self._cfg.max_utterance_seconds<=0:
            raise ValueError("invalid utterance configuration")
        self._pre_roll:Deque[AudioFrame]=collections.deque(maxlen=max(1,self._cfg.pre_roll_frames))
        self.reset()

    def reset(self):
        self._pre_roll.clear(); self._in_candidate=False; self._in_speech=False
        self._utterance_id=""; self._t_speech_start_ms=0; self._t_last_speech_ms=0
        self._candidate_frames=[]; self._active_frames=[]; self._consecutive_onset=0
        self._silence_accum_ms=0.0; self._speech_accum_ms=0.0

    @property
    def in_speech(self): return self._in_speech
    @property
    def active_utterance_id(self): return self._utterance_id if self._in_speech else ""

    def partial_audio(self):
        """Take a private snapshot for an advisory decode, never a dispatch."""
        if self._in_speech and self._active_frames:
            return np.concatenate([f.samples for f in self._active_frames])

    @property
    def speech_ms(self):
        return self._speech_accum_ms

    @property
    def silence_ms(self):
        return self._silence_accum_ms

    def process_frame(self,frame:AudioFrame,vad:VadFrameAssessment)->Tuple[Optional[SpeechOnsetSignal],Optional[CompletedUtterance]]:
        if vad.suppressed_by_tts:
            self.reset(); return None,None
        frame_ms=max(1.0,frame.duration_ms)
        frame_end=frame.captured_monotonic_ms+int(round(frame_ms))
        if not self._in_speech:
            if vad.is_speech_onset_candidate:
                if not self._in_candidate:
                    self._in_candidate=True; self._t_speech_start_ms=frame.captured_monotonic_ms
                    self._candidate_frames=list(self._pre_roll)+[frame]; self._consecutive_onset=1
                    self._speech_accum_ms=frame_ms
                else:
                    self._candidate_frames.append(frame); self._consecutive_onset+=1; self._speech_accum_ms+=frame_ms
                if self._consecutive_onset>=max(1,self._cfg.onset_confirm_frames):
                    self._in_speech=True; self._utterance_id=f"utt-{uuid.uuid4().hex[:12]}"
                    self._active_frames=list(self._candidate_frames); self._candidate_frames=[]
                    self._t_last_speech_ms=frame_end; self._silence_accum_ms=0
                    return SpeechOnsetSignal(self._utterance_id,self._t_speech_start_ms),None
                return None,None
            self._in_candidate=False; self._candidate_frames=[]; self._consecutive_onset=0; self._speech_accum_ms=0
            self._pre_roll.append(frame); return None,None
        self._active_frames.append(frame)
        if vad.is_speech_continuing:
            self._silence_accum_ms=0; self._speech_accum_ms+=frame_ms; self._t_last_speech_ms=frame_end
        else: self._silence_accum_ms+=frame_ms
        elapsed=frame_end-self._t_speech_start_ms
        if self._silence_accum_ms>=self._cfg.min_silence_duration_ms or elapsed>=self._cfg.max_utterance_seconds*1000:
            if self._speech_accum_ms<self._cfg.min_speech_duration_ms:
                self.reset(); return None,None
            samples=np.concatenate([f.samples for f in self._active_frames]).astype(np.float32,copy=False)
            duration=int(round(samples.size*1000/self._cfg.sample_rate_hz))
            completed=CompletedUtterance(self._utterance_id,samples,self._cfg.sample_rate_hz,
                self._t_speech_start_ms,max(self._t_speech_start_ms,self._t_last_speech_ms),duration)
            self.reset(); return None,completed
        return None,None
