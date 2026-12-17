"""Tests for the isolated Patchbay MIDI client. No real ports opened."""
import sys
import unittest
from unittest.mock import Mock, patch

from qc_mcp import midi_monitor as midi
from qc_mcp.midi_tap import Decoder, Tap


class MonitorTests(unittest.TestCase):
    def test_driver_batches_running_status_realtime_and_fragmented_sysex(self):
        import struct
        tap = self.monitor.tap = Tap.__new__(Tap)
        tap.decoder, tap.active, tap.port = Decoder(), True, None
        packet = bytes([176, 43, 3, 35, 248, 127, 192, 6, 240] + [4]*18)
        tap.request = Mock(return_value=struct.pack('<BIQH', 1, 2, 123, len(packet))
                           + packet + struct.pack('<QHB', 124, 1, 247))
        batch = self.monitor.drain()
        self.assertEqual(batch["dropped"], 2)
        self.assertEqual([e["data"] for e in batch["events"][:-1]],
                         [[176, 43, 3], [248], [176, 35, 127], [192, 6]])
        last = batch["events"][-1]
        self.assertEqual((last["at"], last["size"], len(last["data"]), last["route"]),
                         (124, 20, 16, 'qcDest'))
        tap.request.return_value = bytes(5)
        self.assertFalse(self.monitor.drain()["direct"])

    def setUp(self):
        self.monitor = midi.Monitor()
        self.addCleanup(self.monitor.close)

    def test_virtual_ports_and_qc_are_distinct_and_never_thru(self):
        rt = Mock()
        qc, daw, out = Mock(), Mock(), Mock()
        rt.MidiIn.side_effect = [qc, daw]
        rt.MidiOut.return_value = out
        qc.get_ports.return_value = ["Synth", "Quad Cortex"]
        with patch.dict(sys.modules, rtmidi=rt), patch.object(sys, "platform", "darwin"), \
                patch('qc_mcp.midi_tap.Tap', return_value=None):
            self.assertEqual(self.monitor.start()["routes"], ["qcIn", "dawIn", "dawOut"])
        qc.open_port.assert_called_once_with(1)
        daw.open_virtual_port.assert_called_once_with("Patchbay In")
        out.open_virtual_port.assert_called_once_with("Patchbay Out")
        for port in (qc, daw):
            port.set_callback.call_args.args[0](([192, 6], 0), None)
        out.send_message.assert_not_called()
        self.monitor.send(dict(kind="cc", channel=16, controller=22, value=85))
        out.send_message.assert_called_once_with([191, 22, 85])
        events = self.monitor.drain()["events"]
        self.assertEqual([x["route"] for x in events], ["qcIn", "dawIn", "dawOut"])
        self.assertEqual(self.monitor.drain(), dict(events=[], dropped=0, direct=False))
        self.monitor.close()
        for port in (qc, daw, out):
            port.close_port.assert_called_once()

    def test_windows_midi_control_names(self):
        names = ["Microsoft GS Wavetable Synth 0", "Quad Cortex mini MIDI Control 1",
                 "Quad Cortex MIDI Control 2", "Quad Cortex mini MIDI Control Copy 3",
                 "Quad Cortex mini MIDI Control 0"]
        self.assertEqual(midi.qc_ports(names), [1, 2, 4])

    def test_windows_only_opens_named_loopbacks_and_skips_ambiguous_qcs(self):
        rt = Mock()
        qc, daw, out = Mock(), Mock(), Mock()
        rt.MidiIn.side_effect = [qc, daw]
        rt.MidiOut.return_value = out
        qc.get_ports.return_value = ["Quad Cortex 1", "Quad Cortex mini 2"]
        daw.get_ports.return_value = ["Synth", "Patchbay In 1"]
        out.get_ports.return_value = ["Other", "Patchbay Out 2"]
        with patch.dict(sys.modules, rtmidi=rt), patch.object(sys, "platform", "win32"):
            self.assertEqual(self.monitor.start()["routes"], ["dawIn", "dawOut"])
        qc.open_port.assert_not_called()
        out.open_port.assert_called_once_with(1)
        self.monitor.send(dict(kind="pc", channel=1, value=0))
        out.send_message.assert_called_once_with([192, 0])

    def test_bad_or_failed_send_never_appears_in_log(self):
        out = self.monitor.ports["dawOut"] = Mock()
        msg = dict(kind="cc", channel=1, controller=0, value=1)
        for bad in [dict(kind="raw"), dict(channel=0), dict(channel=17), dict(value=True),
                    dict(value=-1), dict(controller=128)]:
            with self.assertRaises(ValueError):
                self.monitor.send({**msg, **bad})
        out.send_message.assert_not_called()
        out.send_message.side_effect = RuntimeError("port closed")
        with self.assertRaises(RuntimeError):
            self.monitor.send(msg)
        self.assertFalse(self.monitor.drain()["events"])

    def test_bounded_buffer_and_sysex_preview(self):
        for i in range(midi.LIMIT + 2):
            self.monitor.record("qcIn", [248])
        self.monitor.record("qcIn", [240] + [1]*100 + [247])
        result = self.monitor.drain()
        self.assertEqual(result["dropped"], 3)
        self.assertEqual(len(result["events"]), midi.LIMIT)
        last = result["events"][-1]
        self.assertEqual((last["size"], len(last["data"])), (102, 16))


if __name__ == "__main__":
    unittest.main()
