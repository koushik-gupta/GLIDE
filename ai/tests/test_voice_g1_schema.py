import io
import json
import unittest

from ai.src.voice.schemas import (
    MAX_EVENT_BYTES, SCHEMA_VERSION, HardwareMuteStatus, ListeningMode,
    ListeningState, SchemaValidationError, SttMetrics, VoiceControlEnvelope,
    VoiceControlType, VoiceEventEnvelope, VoiceEventType,
    decode_voice_control_line, decode_voice_event_line,
    encode_voice_control_line, encode_voice_event_line,
)


class VoiceSchemaTests(unittest.TestCase):
    def test_event_round_trip_and_prefix(self):
        event = VoiceEventEnvelope(
            event_type=VoiceEventType.WORKER_READY,
            sequence=1,
            listening_mode=ListeningMode.ALWAYS_ON,
            listening_state=ListeningState.LISTENING,
            hardware_mute=HardwareMuteStatus.UNKNOWN,
        )
        line = encode_voice_event_line(event)
        self.assertTrue(line.startswith("GLIDE_VOICE_EVENT "))
        self.assertEqual(decode_voice_event_line(line).event_type, VoiceEventType.WORKER_READY)

    def test_transcript_requires_valid_monotonic_timestamps_and_metrics(self):
        event = VoiceEventEnvelope(
            event_type=VoiceEventType.TRANSCRIPT, sequence=1, utterance_id="u1",
            t_speech_start_monotonic_ms=100, t_speech_end_monotonic_ms=200,
            t_stt_complete_monotonic_ms=199, stt_metrics=SttMetrics(),
        )
        with self.assertRaises(SchemaValidationError):
            event.validate()

    def test_event_sequence_must_be_positive_integer(self):
        with self.assertRaises(SchemaValidationError):
            VoiceEventEnvelope.from_dict({"schema_version": SCHEMA_VERSION,
                "event_type": "voice.health", "sequence": True})

    def test_control_round_trip(self):
        ctrl = VoiceControlEnvelope(command_type=VoiceControlType.SET_MUTE,
                                    request_id="mute-1", muted=True)
        line = encode_voice_control_line(ctrl)
        decoded = decode_voice_control_line(line)
        self.assertEqual(decoded.request_id, "mute-1")
        self.assertTrue(decoded.muted)

    def test_control_tail_guard_is_bounded(self):
        ctrl = VoiceControlEnvelope(command_type=VoiceControlType.TTS_LOCKOUT,
                                    tail_guard_ms=5001)
        with self.assertRaises(SchemaValidationError):
            ctrl.validate()

    def test_oversized_event_is_rejected(self):
        event = VoiceEventEnvelope(event_type=VoiceEventType.HEALTH, sequence=1,
                                   utterance_id="x" * MAX_EVENT_BYTES)
        with self.assertRaises(SchemaValidationError):
            encode_voice_event_line(event)

    def test_unknown_prefix_is_ignored(self):
        self.assertIsNone(decode_voice_event_line("UNRELATED message"))

    def test_malformed_json_is_rejected(self):
        with self.assertRaises(SchemaValidationError):
            decode_voice_event_line("GLIDE_VOICE_EVENT {not-json}")


if __name__ == "__main__":
    unittest.main()
