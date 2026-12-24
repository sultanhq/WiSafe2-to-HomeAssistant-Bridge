"""Dependency-free regression tests for receive-only protocol handling."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("protocol", Path(__file__).parents[1] / "custom_components/wisafe2/protocol.py")
protocol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protocol)


class ProtocolTests(unittest.TestCase):
    def test_partial_and_multiple_lines(self):
        # Arrange
        reader = protocol.LineBuffer()
        # Act
        first = reader.feed(b'{"heart')
        rest = reader.feed(b'Beat":"1"}\r\n{"heartBeat":"2"}\n')
        # Assert
        self.assertEqual(first, [])
        self.assertEqual(rest, [b'{"heartBeat":"1"}', b'{"heartBeat":"2"}'])

    def test_overflow_resynchronises(self):
        # Arrange
        reader = protocol.LineBuffer()
        # Act
        result = reader.feed(b"x" * (protocol.MAX_LINE + 1) + b'\n{"heartBeat":"1"}\n')
        # Assert
        self.assertEqual(reader.overflows, 1)
        self.assertEqual(result, [b'{"heartBeat":"1"}'])

    def test_legacy_heartbeat(self):
        # Arrange
        line = '{"heartBeat":"2"}'
        # Act
        version, kind, data = protocol.decode(line)
        # Assert
        self.assertEqual((version, kind), (1, "heartbeat"))
        self.assertEqual(data["heartBeat"], "2")

    def test_v2_startup_and_late_detection(self):
        # Arrange
        lines = ['{"type":"bridge","event":"startup","firmware":"2.0.1","protocol":2,"radio":"ready"}',
                 '{"type":"heartbeat","uptime":123456,"radio":"ready"}']
        # Act / Assert
        for text in lines:
            self.assertEqual(protocol.decode(text)[0], 2)

    def test_test_and_alarm_semantics(self):
        # Arrange
        cases = [("FIRE_TEST", "FIRE TEST"), ("CO_TEST", "CARBON MONOXIDE TEST"),
                 ("CO_EMERGENCY", "CARBON MONOXIDE EMERGENCY"),
                 ("FIRE_EMERGENCY", "FIRE EMERGENCY"), ("MISSING", "MISSING")]
        # Act / Assert
        for raw, expected in cases:
            _, kind, data = protocol.decode('{"type":"event","device":"4A4304","model":"E702","event":"' + raw + '","result":"PASS"}')
            self.assertEqual(kind, "event")
            self.assertEqual(data["device"], "4a4304")
            self.assertEqual(data["model"], "E702")
            self.assertEqual(data["event"], expected)

    def test_ack_is_not_detector_event(self):
        # Arrange
        line = '{"type":"command_result","id":17,"command":"sound_fire","result":"accepted"}'
        # Act
        version, kind, data = protocol.decode(line)
        # Assert
        self.assertEqual((version, kind), (2, "command_result"))
        self.assertNotIn("device", data)

    def test_invalid_frames(self):
        # Arrange
        lines = ['[]', '{', '{"heartBeat":null}', '{"type":"event","device":"xyz","event":"MISSING"}',
                 '{"type":"heartbeat","protocol":3,"radio":"ready"}',
                 '{"device":"4A4304","event":"UNRECOGNISED"}',
                 '{"type":"heartbeat","radio":"bogus"}']
        # Act / Assert
        for line in lines:
            with self.subTest(line=line), self.assertRaises(ValueError):
                protocol.decode(line)

    def test_unknown_event_does_not_infer_clear(self):
        # Arrange
        line = '{"type":"event","device":"4A4304","event":"NEW_ENUM","battery":"OK"}'
        # Act
        _, _, data = protocol.decode(line)
        # Assert
        self.assertNotIn("event", data)
        self.assertEqual(data["battery"], "OK")


if __name__ == "__main__":
    unittest.main()
