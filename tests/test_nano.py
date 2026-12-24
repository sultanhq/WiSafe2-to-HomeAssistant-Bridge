import subprocess
import unittest
from unittest.mock import patch

from wisafe2_firmware import nano


class NanoTests(unittest.TestCase):
    def test_old_bootloader(self):
        # Arrange
        with patch.object(nano.Path, "glob", return_value=[nano.Path("/tools/bin/avrdude")]), patch.object(nano.subprocess, "run") as run:
            run.side_effect = [subprocess.TimeoutExpired("probe", 18), None, None]
            # Act
            nano.program("/dev/test", "nano.hex", True)
            # Assert
            commands = [c.args[0] for c in run.call_args_list]
            self.assertEqual([c[-1] for c in commands], ["-n", "-n", "flash:w:nano.hex:i"])
            self.assertIn("57600", commands[-1])
            self.assertNotIn("-V", commands[-1])

    def test_probe_only(self):
        # Arrange
        with patch.object(nano.Path, "glob", return_value=[nano.Path("/tools/bin/avrdude")]), patch.object(nano.subprocess, "run") as run:
            # Act
            nano.program("/dev/test", "nano.hex", False)
            # Assert
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1], "-n")

    def test_failed_write_resumes(self):
        # Arrange
        with patch.object(nano, "service", return_value={"port": "/dev/null", "protocol": 1}) as api, patch.object(nano, "program", side_effect=RuntimeError):
            # Act
            with self.assertRaises(RuntimeError):
                nano.upgrade(dict(action="flash", confirm_port="/dev/null"), "nano.hex")
            # Assert
            self.assertEqual([c.args[0] for c in api.call_args_list], ["status", "pause", "resume"])

    def test_wrong_port(self):
        # Arrange
        with patch.object(nano, "service", return_value={"port": "/dev/null", "protocol": 1}) as api:
            # Act
            with self.assertRaises(RuntimeError):
                nano.upgrade(dict(action="flash", confirm_port="/dev/other"), "nano.hex")
            # Assert
            api.assert_called_once_with("status")
