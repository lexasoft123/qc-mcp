"""USBPcap wire fixtures. No driver, UAC, MIDI device or REAPER required."""
import io
import struct
import sys
import unittest
from unittest.mock import Mock, patch

from qc_mcp import midi_usbpcap as usb
from qc_mcp.midi_monitor import Monitor

BUS = r"\\.\USBPcap2"
DEVICE = bytes.fromhex("12 01 00 02 00 00 00 40 2a 15 0a 88 00 01 01 02 03 01")
CONFIG = bytes.fromhex("""
09 02 34 00 02 01 00 80 32
09 04 00 00 01 03 00 00 00   07 05 03 02 40 00 00
09 04 04 00 02 01 03 00 06   09 05 04 02 00 02 00 00 00   09 05 84 02 00 02 00 00 00
""")


def frame(payload, ep=4, kind=3, address=7, info=None):
    if info is None:
        info = ep >> 7
    stage = b"\x03" if kind == 2 else b""
    return struct.pack("<HQIHBHHBBI", 27+len(stage), 0, 0, 0, info, 2, address,
                       ep, kind, len(payload)) + stage + payload


class UsbTest(unittest.TestCase):
    def setUp(self):
        self.monitor = Monitor()
        self.capture = usb.Capture(7)
        self.addCleanup(self.monitor.close)

    def push(self, *args, **kwargs):
        self.capture.feed(frame(*args, **kwargs), 123, self.monitor.record)

    def verify(self):
        self.push(DEVICE, 128, 2)
        self.push(CONFIG, 128, 2)

    def test_disconnect_invalidates_capture(self):
        tap = usb.UsbTap.__new__(usb.UsbTap)
        tap.device, tap.check_at = "qc-a", 0
        with patch.object(usb, "list_devices", return_value=[dict(device_id="qc-b")]):
            self.assertEqual(tap.status(), "failed")

    def test_device_selection_includes_composite_children(self):
        buses = ('interface {value=' + BUS + '}{display=USBPcap2}\n').encode()
        child = b"value {arg=5}{value=7_2}{display=Quad Cortex}{enabled=false}{parent=7}\n"
        with patch.object(usb.subprocess, "check_output",
                          side_effect=[buses, child+child, buses, child+child.replace(b"7_", b"9_")]):
            self.assertEqual(usb.find_device("tool"), (BUS, 7))
            with self.assertRaises(ValueError):
                usb.find_device("tool")

    def test_requires_matching_identity_and_midi_descriptor(self):
        with self.assertRaises(ValueError):
            self.push(DEVICE.replace(b"\x2a\x15", b"\x00\x00"), 128, 2)
        self.push(CONFIG, 128, 2)
        packet = bytes.fromhex("0b b0 24 7f")
        self.push(packet)
        self.verify()
        for kwargs in (dict(address=9), dict(ep=3), dict(kind=0), dict(info=1), dict(ep=0x84, info=0)):
            self.push(packet, **kwargs)
        self.assertFalse(self.monitor.drain()["events"])
        with self.assertRaises(ValueError):
            usb.midi_endpoints(CONFIG[:9]+bytes(43))

    def test_cc_pc_clock_sysex_and_input(self):
        self.verify()
        self.push(bytes.fromhex("0b b0 24 7f 0c c1 15 00 04 f0 01 02 0f f8 00 00"))
        self.push(bytes.fromhex("0b bf 16 55"), 0x84)
        self.push(bytes.fromhex("06 03 f7 00"))
        events = self.monitor.drain()["events"]
        self.assertEqual([(e["route"], e["data"]) for e in events], [
            ("qcDest", [176,36,127]), ("qcDest", [193,21]), ("qcDest", [248]),
            ("qcIn", [191,22,85]), ("qcDest", [240,1,2,3,247])])

    def test_direct_command_and_stream_lifecycle(self):
        proc = Mock()
        data = bytearray(struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 249))
        for raw in [frame(DEVICE, 128, 2), frame(CONFIG, 128, 2), frame(b"\x0b\xb0\x24\x7f")]:
            data.extend(struct.pack("<IIII", 123, 456000, len(raw), len(raw)) + raw)
        proc.stdout = io.BytesIO(data)
        proc.poll.return_value = None
        with patch.object(sys, "platform", "win32"), patch.object(usb, "executable", return_value="tool"), \
             patch.object(usb, "list_devices", return_value=[dict(device_id="QC")]), \
             patch.object(usb, "find_device", return_value=(BUS, 7)), \
             patch.object(usb.subprocess, "Popen", return_value=proc) as popen:
            self.monitor.direct()
            self.monitor.usb.thread.join(1)
            self.assertEqual(popen.call_args.args[0], ["tool", "-d", BUS, "--devices", "7",
                                                     "--inject-descriptors", "-o", "-"])
        proc.terminate.assert_called_once()
        proc.poll.return_value = 1
        batch = self.monitor.drain()
        self.assertEqual(batch["events"][0]["at"], 123456)
        self.assertFalse(batch["direct"])
        self.assertEqual(batch["usb"], "failed")

    def test_usb_releases_exclusive_winmm_input_only_after_ready(self):
        port = self.monitor.ports["qcIn"] = Mock()
        tap = self.monitor.usb = Mock(active=False)
        tap.status.return_value = "pending"
        self.assertFalse(self.monitor.drain()["direct"])
        port.close_port.assert_not_called()
        tap.capture.endpoints = {4, 132}
        tap.active = True
        tap.status.return_value = "active"
        self.assertTrue(self.monitor.drain()["direct"])
        port.close_port.assert_called_once()
        self.monitor.close()
        tap.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
