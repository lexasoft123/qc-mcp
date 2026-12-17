"""Offline Windows MIDI provider tests. Never call installed drivers or tools."""
import ctypes as c
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from qc_mcp import midi_windows as win
from qc_mcp.midi_monitor import Monitor


class WindowsPorts(unittest.TestCase):
    def setUp(self):
        self.monitor = Monitor()
        self.addCleanup(self.monitor.close)

    def test_driver_load_uses_system32_and_accepts_both_dll_names(self):
        with patch.object(c, "WinDLL", create=True, side_effect=[OSError(), "driver"]) as load:
            self.assertEqual(win.virtual_driver(), "driver")
        self.assertEqual(load.call_args_list, [
            call(name, winmode=0x800, use_last_error=True)
            for name in ("teVirtualMIDI64.dll", "teVirtualMIDI.dll")])

    def test_console_comes_only_from_installed_tools(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, ProgramFiles=folder, PATH=folder):
            (Path(folder) / "midi.exe").touch()
            self.assertIsNone(win.midi_console())
            exe = Path(folder) / "Windows MIDI Services" / "Tools" / "midi.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            self.assertEqual(win.midi_console(), str(exe))

    def test_virtual_driver_receives_and_sends_without_forwarding(self):
        dll = Mock()
        dll.virtualMIDICreatePortEx2.side_effect = [100, 101]
        rt = Mock()
        rt.MidiIn.return_value.get_ports.return_value = []
        rt.MidiOut.return_value.get_ports.return_value = []
        with patch.dict(sys.modules, rtmidi=rt), patch.object(sys, "platform", "win32"), \
                patch.object(c, "WINFUNCTYPE", getattr(c, "WINFUNCTYPE", c.CFUNCTYPE), create=True), \
                patch.object(win, "virtual_driver", return_value=dll):
            self.assertEqual(self.monitor.start()["routes"], ["dawIn", "dawOut"])
        rx, tx = dll.virtualMIDICreatePortEx2.call_args_list
        self.assertEqual([rx.args[0], tx.args[0]], ["Patchbay In", "Patchbay Out"])
        data = c.create_string_buffer(bytes([240] + [4]*18 + [247]))
        rx.args[1](100, data, 20, 0)
        tx.args[1](101, data, 20, 0)
        events = self.monitor.drain()["events"]
        self.assertEqual([(e["route"], e["size"], len(e["data"])) for e in events],
                         [("dawIn", 20, 16)])
        dll.virtualMIDISendData.assert_not_called()
        msg = dict(kind="cc", channel=1, controller=22, value=0)
        self.monitor.send(msg)
        dll.virtualMIDISendData.assert_called_once_with(101, b"\xb0\x16\x00", 3)
        self.assertEqual(self.monitor.drain()["events"][0]["route"], "dawOut")
        dll.virtualMIDISendData.return_value = False
        with self.assertRaises(OSError):
            self.monitor.send(msg)
        self.assertEqual(self.monitor.drain()["events"], [])
        self.monitor.close()
        self.monitor.close()
        self.assertEqual(dll.virtualMIDIClosePort.call_args_list, [call(100), call(101)])

    def test_services_pairs_open_only_the_link_side_after_registration(self):
        with patch.object(sys, "platform", "win32"), \
                patch.object(win, "virtual_driver", return_value=None), \
                patch.object(win, "midi_console", return_value="console"), \
                patch.object(subprocess, "run") as run, patch.object(win.time, "sleep"):
            for route, name in win.DAW_NAMES.items():
                port = Mock()
                pair = [name + " 1", "Other 2", name + " Link 3"]
                port.get_ports.side_effect = [[], [name], pair, pair, pair]
                self.assertTrue(self.monitor._open(route, port))
                port.open_port.assert_called_once_with(2)
                self.assertEqual(run.call_args.args[0], [
                    "console", "loopback", "create", "--name-a", name,
                    "--name-b", name + " Link", "--unique-identifier", "PBQC" + route.upper()])
                self.assertTrue(run.call_args.kwargs["check"])
                port.get_ports.side_effect = None
                port.get_ports.return_value = pair
                self.assertEqual(win.prepare(route, port, Mock()), name + " Link")
            self.assertEqual(run.call_count, 2)

    def test_ambiguous_partial_or_changed_pair_cannot_send(self):
        pair = ["Patchbay Out", "Patchbay Out Link"]
        with patch.object(sys, "platform", "win32"), patch.object(win, "virtual_driver") as load:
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

    def test_failed_driver_then_console_timeout_does_not_open_another_port(self):
        port = Mock()
        port.get_ports.return_value = ["Patchbay Out X", "Quad Cortex"]
        with patch.object(sys, "platform", "win32"), \
                patch.object(win, "virtual_driver", return_value=Mock()), \
                patch.object(win, "VirtualPort", side_effect=OSError()), \
                patch.object(win, "midi_console", return_value="console"), \
                patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("console", 5)) as run:
            self.assertFalse(self.monitor._open("dawOut", port))
            run.assert_called_once()
            port.open_port.assert_not_called()


if __name__ == "__main__":
    unittest.main()
