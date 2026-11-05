"""
Typed, validated wire schemas for GLIDE Voice V1-G1.

The V1-G1 boundary is observation-only: these envelopes carry audio-worker
health and transcript observations. They do not authorize or dispatch actions.
"""
from __future__ import annotations

import enum
import json
import math
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

SCHEMA_VERSION = 1
MAX_EVENT_BYTES = 8192
MAX_TRANSCRIPT_CHARS = 1024
MAX_ERROR_CHARS = 512
VOICE_EVENT_PREFIX = "GLIDE_VOICE_EVENT "
VOICE_CTRL_PREFIX = "GLIDE_VOICE_CTRL "


def now_monotonic_ms() -> int:
    return time.monotonic_ns() // 1_000_000


class SchemaValidationError(ValueError):
    """An incoming voice frame violates the versioned wire contract."""


class ListeningMode(str, enum.Enum):
    ALWAYS_ON = "ALWAYS_ON"
    SOFTWARE_MUTED = "SOFTWARE_MUTED"


class ListeningState(str, enum.Enum):
    INITIALIZING = "INITIALIZING"
    LISTENING = "LISTENING"
    SPEECH_ACTIVE = "SPEECH_ACTIVE"
    TRANSCRIBING = "TRANSCRIBING"
    MUTED = "MUTED"
    TTS_LOCKOUT = "TTS_LOCKOUT"
    DEGRADED_NO_MIC = "DEGRADED_NO_MIC"
    STOPPED = "STOPPED"


class HardwareMuteStatus(str, enum.Enum):
    UNMUTED = "UNMUTED"
    MUTED = "MUTED"
    UNKNOWN = "UNKNOWN"


class VoiceEventType(str, enum.Enum):
    WORKER_READY = "voice.worker_ready"
    HEALTH = "voice.health"
    LISTENING_STATE = "voice.listening_state"
    MUTE_STATE = "voice.mute_state"
    SPEECH_START = "voice.speech_start"
    SPEECH_END = "voice.speech_end"
    TRANSCRIPT = "voice.transcript"
    RECOGNITION_ERROR = "voice.recognition_error"
    AUDIO_DEVICE_FAILURE = "voice.audio_device_failure"
    WORKER_SHUTDOWN = "voice.worker_shutdown"


class VoiceControlType(str, enum.Enum):
    SET_MUTE = "voice.set_mute"
    TTS_LOCKOUT = "voice.tts_lockout"
    PING = "voice.ping"
    SHUTDOWN = "voice.shutdown"


def _finite_float(value: Any, field_name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise SchemaValidationError(f"{field_name} must be numeric") from exc
    if not math.isfinite(result):
        raise SchemaValidationError(f"{field_name} must be finite")
    return result


@dataclass(frozen=True)
class SttMetrics:
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    min_token_prob: float = 0.0
    audio_duration_ms: int = 0
    inference_latency_ms: float = 0.0
    model_name: str = "base.en"
    compute_type: str = "int8"

    def validate(self) -> None:
        for name in ("avg_logprob", "no_speech_prob", "min_token_prob", "inference_latency_ms"):
            _finite_float(getattr(self, name), name)
        if self.audio_duration_ms < 0 or isinstance(self.audio_duration_ms, bool):
            raise SchemaValidationError("audio_duration_ms must be non-negative")
        if not self.model_name or len(self.model_name) > 64:
            raise SchemaValidationError("model_name must contain 1..64 characters")
        if not self.compute_type or len(self.compute_type) > 32:
            raise SchemaValidationError("compute_type must contain 1..32 characters")

    def to_dict(self) -> Dict[str, Any]:
        self.validate()
        return {
            "avg_logprob": round(float(self.avg_logprob), 4),
            "no_speech_prob": round(float(self.no_speech_prob), 4),
            "min_token_prob": round(float(self.min_token_prob), 4),
            "audio_duration_ms": int(self.audio_duration_ms),
            "inference_latency_ms": round(float(self.inference_latency_ms), 2),
            "model_name": self.model_name,
            "compute_type": self.compute_type,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SttMetrics":
        if not isinstance(data, dict):
            raise SchemaValidationError("stt_metrics must be a JSON object")
        obj = cls(
            avg_logprob=_finite_float(data.get("avg_logprob", 0.0), "avg_logprob"),
            no_speech_prob=_finite_float(data.get("no_speech_prob", 0.0), "no_speech_prob"),
            min_token_prob=_finite_float(data.get("min_token_prob", 0.0), "min_token_prob"),
            audio_duration_ms=int(data.get("audio_duration_ms", 0)),
            inference_latency_ms=_finite_float(data.get("inference_latency_ms", 0.0), "inference_latency_ms"),
            model_name=str(data.get("model_name", "base.en"))[:64],
            compute_type=str(data.get("compute_type", "int8"))[:32],
        )
        obj.validate()
        return obj


@dataclass(frozen=True)
class VoiceEventEnvelope:
    event_type: VoiceEventType
    sequence: int
    emitted_monotonic_ms: int = field(default_factory=now_monotonic_ms)
    utterance_id: str = ""
    listening_mode: ListeningMode = ListeningMode.ALWAYS_ON
    listening_state: ListeningState = ListeningState.LISTENING
    software_muted: bool = False
    hardware_mute: HardwareMuteStatus = HardwareMuteStatus.UNKNOWN
    t_speech_start_monotonic_ms: int = 0
    t_speech_end_monotonic_ms: int = 0
    t_stt_complete_monotonic_ms: int = 0
    transcript_raw: str = ""
    transcript_normalized: str = ""
    stt_metrics: Optional[SttMetrics] = None
    device_name: str = ""
    error_code: str = ""
    error_message: str = ""
    worker_pid: int = 0
    schema_version: int = SCHEMA_VERSION

    def validate(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise SchemaValidationError(f"Unsupported schema_version: {self.schema_version}")
        if not isinstance(self.event_type, VoiceEventType):
            raise SchemaValidationError("event_type must be VoiceEventType")
        if not isinstance(self.sequence, int) or isinstance(self.sequence, bool) or self.sequence < 1:
            raise SchemaValidationError("sequence must be an integer >= 1")
        if self.emitted_monotonic_ms < 0:
            raise SchemaValidationError("emitted_monotonic_ms must be non-negative")
        if len(self.transcript_raw) > MAX_TRANSCRIPT_CHARS or len(self.transcript_normalized) > MAX_TRANSCRIPT_CHARS:
            raise SchemaValidationError("Transcript exceeds MAX_TRANSCRIPT_CHARS")
        if len(self.error_message) > MAX_ERROR_CHARS:
            raise SchemaValidationError("error_message exceeds MAX_ERROR_CHARS")
        if self.event_type in (VoiceEventType.SPEECH_START, VoiceEventType.SPEECH_END, VoiceEventType.TRANSCRIPT):
            if not self.utterance_id.strip():
                raise SchemaValidationError(f"{self.event_type.value} requires utterance_id")
            if self.t_speech_start_monotonic_ms <= 0:
                raise SchemaValidationError("speech start timestamp must be positive")
        if self.event_type in (VoiceEventType.SPEECH_END, VoiceEventType.TRANSCRIPT):
            if self.t_speech_end_monotonic_ms < self.t_speech_start_monotonic_ms:
                raise SchemaValidationError("speech end cannot precede speech start")
        if self.event_type == VoiceEventType.TRANSCRIPT:
            if self.t_stt_complete_monotonic_ms < self.t_speech_end_monotonic_ms:
                raise SchemaValidationError("STT completion cannot precede speech end")
            if self.stt_metrics is None:
                raise SchemaValidationError("voice.transcript requires stt_metrics")
            self.stt_metrics.validate()

    def to_dict(self) -> Dict[str, Any]:
        self.validate()
        result = {
            "schema_version": self.schema_version,
            "event_type": self.event_type.value,
            "sequence": self.sequence,
            "emitted_monotonic_ms": self.emitted_monotonic_ms,
            "utterance_id": self.utterance_id,
            "listening_mode": self.listening_mode.value,
            "listening_state": self.listening_state.value,
            "software_muted": self.software_muted,
            "hardware_mute": self.hardware_mute.value,
            "t_speech_start_monotonic_ms": self.t_speech_start_monotonic_ms,
            "t_speech_end_monotonic_ms": self.t_speech_end_monotonic_ms,
            "t_stt_complete_monotonic_ms": self.t_stt_complete_monotonic_ms,
            "transcript_raw": self.transcript_raw,
            "transcript_normalized": self.transcript_normalized,
            "device_name": self.device_name[:256],
            "error_code": self.error_code[:128],
            "error_message": self.error_message,
            "worker_pid": self.worker_pid,
        }
        if self.stt_metrics is not None:
            result["stt_metrics"] = self.stt_metrics.to_dict()
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VoiceEventEnvelope":
        if not isinstance(data, dict):
            raise SchemaValidationError("Voice event envelope must be an object")
        version = data.get("schema_version")
        if not isinstance(version, int) or isinstance(version, bool) or version != SCHEMA_VERSION:
            raise SchemaValidationError(f"Unsupported or missing schema_version: {version!r}")
        try:
            event_type = VoiceEventType(data.get("event_type"))
            mode = ListeningMode(data.get("listening_mode", ListeningMode.ALWAYS_ON.value))
            state = ListeningState(data.get("listening_state", ListeningState.LISTENING.value))
            hw = HardwareMuteStatus(data.get("hardware_mute", HardwareMuteStatus.UNKNOWN.value))
        except (TypeError, ValueError) as exc:
            raise SchemaValidationError(f"Invalid voice event enum: {exc}") from exc
        sequence = data.get("sequence")
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
            raise SchemaValidationError(f"Invalid sequence: {sequence!r}")
        metrics_raw = data.get("stt_metrics")
        event = cls(
            schema_version=version, event_type=event_type, sequence=sequence,
            emitted_monotonic_ms=int(data.get("emitted_monotonic_ms", 0)),
            utterance_id=str(data.get("utterance_id", "")), listening_mode=mode,
            listening_state=state, software_muted=bool(data.get("software_muted", False)),
            hardware_mute=hw,
            t_speech_start_monotonic_ms=int(data.get("t_speech_start_monotonic_ms", 0)),
            t_speech_end_monotonic_ms=int(data.get("t_speech_end_monotonic_ms", 0)),
            t_stt_complete_monotonic_ms=int(data.get("t_stt_complete_monotonic_ms", 0)),
            transcript_raw=str(data.get("transcript_raw", "")),
            transcript_normalized=str(data.get("transcript_normalized", "")),
            stt_metrics=SttMetrics.from_dict(metrics_raw) if metrics_raw is not None else None,
            device_name=str(data.get("device_name", ""))[:256],
            error_code=str(data.get("error_code", ""))[:128],
            error_message=str(data.get("error_message", "")),
            worker_pid=int(data.get("worker_pid", 0)),
        )
        event.validate()
        return event


@dataclass(frozen=True)
class VoiceControlEnvelope:
    command_type: VoiceControlType
    request_id: str = field(default_factory=lambda: f"vctrl-{uuid.uuid4().hex[:12]}")
    muted: bool = False
    tts_speaking: bool = False
    tail_guard_ms: int = 250
    reason: str = ""
    schema_version: int = SCHEMA_VERSION

    def validate(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise SchemaValidationError(f"Unsupported schema_version: {self.schema_version}")
        if not isinstance(self.command_type, VoiceControlType):
            raise SchemaValidationError("command_type must be VoiceControlType")
        if not self.request_id.strip():
            raise SchemaValidationError("request_id must be non-empty")
        if not isinstance(self.muted, bool) or not isinstance(self.tts_speaking, bool):
            raise SchemaValidationError("muted and tts_speaking must be booleans")
        if not isinstance(self.tail_guard_ms, int) or isinstance(self.tail_guard_ms, bool) or not 0 <= self.tail_guard_ms <= 5000:
            raise SchemaValidationError("tail_guard_ms must be between 0 and 5000")
        if len(self.reason) > 256:
            raise SchemaValidationError("reason exceeds 256 characters")

    def to_dict(self) -> Dict[str, Any]:
        self.validate()
        return {
            "schema_version": self.schema_version, "command_type": self.command_type.value,
            "request_id": self.request_id, "muted": self.muted,
            "tts_speaking": self.tts_speaking, "tail_guard_ms": self.tail_guard_ms,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VoiceControlEnvelope":
        if not isinstance(data, dict):
            raise SchemaValidationError("Voice control envelope must be an object")
        version = data.get("schema_version")
        if not isinstance(version, int) or isinstance(version, bool) or version != SCHEMA_VERSION:
            raise SchemaValidationError(f"Unsupported schema_version: {version!r}")
        try:
            command = VoiceControlType(data.get("command_type"))
        except (TypeError, ValueError) as exc:
            raise SchemaValidationError(f"Unknown command_type: {data.get('command_type')!r}") from exc
        if "muted" in data and not isinstance(data["muted"], bool):
            raise SchemaValidationError("muted must be a boolean")
        if "tts_speaking" in data and not isinstance(data["tts_speaking"], bool):
            raise SchemaValidationError("tts_speaking must be a boolean")
        obj = cls(
            schema_version=version, command_type=command,
            request_id=str(data.get("request_id") or f"vctrl-{uuid.uuid4().hex[:12]}"),
            muted=data.get("muted", False), tts_speaking=data.get("tts_speaking", False),
            tail_guard_ms=int(data.get("tail_guard_ms", 250)),
            reason=str(data.get("reason", "")),
        )
        obj.validate()
        return obj


@dataclass(frozen=True)
class SpeechStartAnchor:
    utterance_id: str
    t_speech_start_monotonic_ms: int
    anchor_captured_monotonic_ms: int
    display_id: str
    cursor_x: int
    cursor_y: int
    owner_modality: str
    session_state: str
    paused: bool
    mouse_override_active: bool
    hand_pinch_state: str


@dataclass(frozen=True)
class ObservationRecord:
    utterance_id: str
    transcript_raw: str
    transcript_normalized: str
    t_speech_start_monotonic_ms: int
    t_speech_end_monotonic_ms: int
    t_stt_complete_monotonic_ms: int
    t_received_monotonic_ms: int
    stt_metrics: SttMetrics
    anchor: Optional[SpeechStartAnchor]
    observation_only: bool = True
    dispatched_action: Optional[str] = None


def _encode(prefix: str, obj: Dict[str, Any]) -> str:
    line = prefix + json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
    if len(line.encode("utf-8")) > MAX_EVENT_BYTES:
        raise SchemaValidationError(f"Encoded frame exceeds {MAX_EVENT_BYTES} bytes")
    return line


def encode_voice_event_line(event: VoiceEventEnvelope) -> str:
    return _encode(VOICE_EVENT_PREFIX, event.to_dict())


def decode_voice_event_line(line: str) -> Optional[VoiceEventEnvelope]:
    if len(line.encode("utf-8", errors="replace")) > MAX_EVENT_BYTES:
        raise SchemaValidationError(f"Incoming line exceeds {MAX_EVENT_BYTES} bytes")
    stripped = line.strip()
    if not stripped.startswith(VOICE_EVENT_PREFIX):
        return None
    try:
        data = json.loads(stripped[len(VOICE_EVENT_PREFIX):])
    except (ValueError, TypeError) as exc:
        raise SchemaValidationError(f"Malformed voice event JSON: {exc}") from exc
    return VoiceEventEnvelope.from_dict(data)


def encode_voice_control_line(ctrl: VoiceControlEnvelope) -> str:
    return _encode(VOICE_CTRL_PREFIX, ctrl.to_dict())


def decode_voice_control_line(line: str) -> Optional[VoiceControlEnvelope]:
    if len(line.encode("utf-8", errors="replace")) > MAX_EVENT_BYTES:
        raise SchemaValidationError(f"Incoming line exceeds {MAX_EVENT_BYTES} bytes")
    stripped = line.strip()
    if not stripped.startswith(VOICE_CTRL_PREFIX):
        return None
    try:
        data = json.loads(stripped[len(VOICE_CTRL_PREFIX):])
    except (ValueError, TypeError) as exc:
        raise SchemaValidationError(f"Malformed voice control JSON: {exc}") from exc
    return VoiceControlEnvelope.from_dict(data)
