"""Local STT provider contract and transcript normalization."""
from __future__ import annotations
import abc, re
from dataclasses import dataclass
from typing import Optional
import numpy as np
from ..schemas import SttMetrics
from ..schemas import now_monotonic_ms

_PUNCT_RE=re.compile(r"[^a-z0-9\s\-]")
_MULTI_SPACE_RE=re.compile(r"\s+")
def normalize_transcript(raw_text:str)->str:
    return _MULTI_SPACE_RE.sub(" ",_PUNCT_RE.sub(" ",raw_text.strip().lower())).strip()

@dataclass
class SttConfig:
    model_name:str="base.en"
    compute_type:str="int8"
    cpu_threads:int=4
    beam_size:int=1
    language:Optional[str]="en"
    model_dir:Optional[str]=None
    short_commands:bool=False
    initial_prompt:str="GLIDE voice commands: click, pause, resume, scroll, stop, cancel"
    single_pass:bool=False

@dataclass(frozen=True)
class SttResult:
    transcript_raw:str
    transcript_normalized:str
    metrics:SttMetrics
    t_stt_complete_monotonic_ms:int

class SttProvider(abc.ABC):
    @abc.abstractmethod
    def transcribe(self,audio_samples_16k:np.ndarray,audio_duration_ms:int)->SttResult: ...
    @abc.abstractmethod
    def close(self)->None: ...
