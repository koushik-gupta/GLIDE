import io
import unittest

from ai.src.voice.schemas import VoiceEventEnvelope, VoiceEventType
from ai.src.voice.transport import (
    ParentProcessWatchdog, VoiceEventStreamWriter, read_bounded_line,
)


class VoiceTransportTests(unittest.TestCase):
    def test_bounded_reader_accepts_line(self):
        self.assertEqual(read_bounded_line(io.StringIO("abc\n"), 8), ("abc\n", False, False))

    def test_bounded_reader_detects_eof(self):
        self.assertEqual(read_bounded_line(io.StringIO(""), 8), ("", True, False))

    def test_bounded_reader_drains_oversized_line_and_keeps_next_line(self):
        stream = io.StringIO("0123456789\nok\n")
        self.assertEqual(read_bounded_line(stream, 8), ("", False, True))
        self.assertEqual(read_bounded_line(stream, 8), ("ok\n", False, False))

    def test_event_writer_assigns_monotonic_sequences(self):
        sink = io.StringIO()
        writer = VoiceEventStreamWriter(sink)
        self.assertEqual(writer.next_sequence(), 1)
        self.assertEqual(writer.next_sequence(), 2)
        self.assertTrue(writer.emit(VoiceEventEnvelope(
            event_type=VoiceEventType.HEALTH, sequence=writer.next_sequence())))
        self.assertIn('"sequence":3', sink.getvalue())

    def test_event_writer_rejects_after_close(self):
        sink = io.StringIO()
        writer = VoiceEventStreamWriter(sink)
        writer.close()
        self.assertFalse(writer.emit(VoiceEventEnvelope(
            event_type=VoiceEventType.HEALTH, sequence=1)))

    def test_watchdog_eof_callback_is_idempotent(self):
        seen = []
        watchdog = ParentProcessWatchdog(None, seen.append)
        watchdog.notify_eof()
        watchdog.notify_eof()
        self.assertEqual(seen, ["control_stdin_eof"])


if __name__ == "__main__":
    unittest.main()
