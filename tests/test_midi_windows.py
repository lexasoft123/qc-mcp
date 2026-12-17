"""Offline Windows MIDI provider tests. Never call installed drivers or tools."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from qc_mcp import midi_windows as win
from qc_mcp.midi_monitor import Monitor


class WindowsPorts(unittest.TestCase):
    def setUp(self):
        self.monitor = Monitor()
        self.addCleanup(self.monitor.close)

    def test_console_comes_only_from_installed_tools(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, ProgramFiles=folder, PATH=folder):
            (Path(folder) / "midi.exe").touch()
            self.assertIsNone(win.midi_console())
            exe = Path(folder) / "Windows MIDI Services" / "Tools" / "midi.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            self.assertEqual(win.midi_console(), str(exe))

    def test_packaged_helper_creates_pairs_without_a_console(self):
        for route, name in win.DAW_NAMES.items():
            port = Mock()
            pair = [name + " 1", name + " Link 2"]
            port.get_ports.side_effect = [[], [name], pair, pair, pair]
            with patch.object(sys, "platform", "win32"), patch.object(Path, "is_file", return_value=True), \
                    patch.object(win, "midi_console") as console, patch.object(win.time, "sleep"), \
                    patch.object(subprocess, "run", return_value=Mock(returncode=0)) as run:
                self.assertTrue(self.monitor._open(route, port))
                self.assertEqual(run.call_args.args[0], [str(Path(win.__file__).resolve().with_name("patchbay-midi.exe")), route])
                port.open_port.assert_called_once_with(1)
                console.assert_not_called()

    def test_native_creation_failure_is_not_replayed(self):
        port = Mock()
        port.get_ports.return_value = []
        with patch.object(Path, "is_file", return_value=True), patch.object(win, "midi_console") as console, \
                patch.object(subprocess, "run", return_value=Mock(returncode=4)) as run:
            self.assertIsNone(win.prepare("dawIn", port))
            run.assert_called_once()
            console.assert_not_called()

    def test_services_pairs_open_only_the_link_side_after_registration(self):
        with patch.object(sys, "platform", "win32"), \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(win, "midi_console", return_value="console"), \
                patch.object(subprocess, "run") as run, patch.object(win.time, "sleep"):
            run.side_effect = [Mock(returncode=3), Mock(returncode=0)] * 2
            for route, name in win.DAW_NAMES.items():
                port = Mock()
                pair = [name + " 1", "Other 2", name + " Link 3"]
                port.get_ports.side_effect = [[], [name], pair, pair, pair]
                self.assertTrue(self.monitor._open(route, port))
                port.open_port.assert_called_once_with(2)
                self.assertEqual(run.call_args.args[0], [
                    "console", "loopback", "create", "--name-a", name,
                    "--name-b", name + " Link", "--unique-identifier", "PBQC" + route.upper()])
                port.get_ports.side_effect = None
                port.get_ports.return_value = pair
                self.assertEqual(win.prepare(route, port), name + " Link")
            self.assertEqual(run.call_count, 4)

    def test_ambiguous_partial_or_changed_pair_cannot_send(self):
        pair = ["Patchbay Out", "Patchbay Out Link"]
        with patch.object(sys, "platform", "win32"), patch.object(subprocess, "run") as load:
            for names in [pair[1:], pair + ["Patchbay Out 2"], pair + ["Patchbay Out Link 3"]]:
                port = Mock()
                port.get_ports.return_value = names
                self.assertFalse(self.monitor._open("dawOut", port))
                port.open_port.assert_not_called()
            port = Mock()
            port.get_ports.side_effect = [pair, pair[1:]]
            self.assertFalse(self.monitor._open("dawOut", port))
            port.open_port.assert_not_called()
            load.assert_not_called()

    def test_missing_helper_then_console_timeout_does_not_open_another_port(self):
        port = Mock()
        port.get_ports.return_value = ["Patchbay Out X", "Quad Cortex"]
        with patch.object(sys, "platform", "win32"), \
                patch.object(Path, "is_file", return_value=False), \
                patch.object(win, "midi_console", return_value="console"), \
                patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("console", 5)) as run:
            self.assertFalse(self.monitor._open("dawOut", port))
            run.assert_called_once()
            port.open_port.assert_not_called()


if __name__ == "__main__":
    unittest.main()
