"""Exercise the MCP direct lifecycle with framed reports and a fake native HID."""

import os
import random
import sys
import threading
import time
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from qc_mcp import lockfile, protocol as P, server as S, transport as T  # noqa: E402


class FakeHID:
    BENIGN_WRITE_CODES = frozenset({0, 0xe0005000})

    def __init__(self, number, lifecycle):
        self.number = number
        self.lifecycle = lifecycle
        self.rx = P.Reassembler()
        self.lock = threading.Lock()
        self.input = []
        self.sent = []
        self.pointer_mode = "normal"
        self.serial = "test-unit"
        self.answer_scene = False
        self.grid_status = 0
        self.closed = threading.Event()
        self.blocked_write = threading.Event()
        self.release_write = threading.Event()
        self.fragments_sent = 0
        self.block_fragments = False

    def open(self):
        self.lifecycle.append(("open", self.number))

    def close(self):
        self.lifecycle.append(("close", self.number))
        self.closed.set()

    def _reply(self, command, obj):
        frames = P.message_to_reports(P.encode_message(command, obj.SerializeToString()),
                                      report_id=P.REPORT_QC_TO_HOST)
        with self.lock:
            self.input.extend((P.REPORT_QC_TO_HOST, frame) for frame in frames)

    def set_report(self, report_id, data, include_id=False):
        if self.block_fragments and data[1] != P.FLAG_SINGLE:
            self.fragments_sent += 1
            self.blocked_write.set()
            self.release_write.wait(5)
        for raw in self.rx.feed(bytes([report_id]) + data, has_report_id=True):
            cmd, pb, _ = P.decode_message(raw)
            command = P.COMMANDS[cmd]
            msg = P.message_class(command).FromString(pb)
            self.sent.append((command, msg))
            if command == "Version" and msg.action == P.ACTION["READ"]:
                reply = type(msg)(action=P.ACTION["UPDATE"], request_id=msg.request_id,
                                  zenos_git_hash="4.1.1", custom_name=f"QC {self.number}",
                                  device_serial_number=self.serial)
                self._reply(command, reply)
            elif command == "SetlistPosition" and msg.action == P.ACTION["READ"]:
                if self.pointer_mode == "echo":
                    self._reply(command, msg)
                rid = 0 if self.pointer_mode == "stale" else msg.request_id
                if self.pointer_mode != "silent":
                    reply = type(msg)(action=P.ACTION["UPDATE"], request_id=rid,
                                      folder_key="/presets/My Presets", position=2)
                    self._reply(command, reply)
            elif command == "Scene" and self.answer_scene and msg.action == P.ACTION["READ"]:
                self._reply(command, type(msg)(action=P.ACTION["UPDATE"],
                                                request_id=msg.request_id, selected_scene=0))
            elif command == "RecallPreset" and msg.action == P.ACTION["READ"]:
                reply = type(msg)(action=P.ACTION["UPDATE"], request_id=msg.request_id)
                for _ in range(4):
                    reply.preset.chains.add()
                model = reply.preset.chains[0].models.add(hash=4005)
                model.params.add()
                model.params.add().param_values.add(float_value=.5)
                self._reply(command, reply)
            elif command == "Grid":
                return self.grid_status
        return 0

    def read_reports(self, timeout=0.1):
        time.sleep(min(timeout, 0.005))
        with self.lock:
            reports, self.input = self.input, []
        return reports

    def messages(self, command):
        return [message for name, message in self.sent if name == command]


class DirectRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.lifecycle = []
        self.devices = [FakeHID(i, self.lifecycle) for i in range(3)]
        context = ExitStack()
        self.addCleanup(context.close)
        context.enter_context(patch.dict(os.environ, {}))
        context.enter_context(patch.multiple(S, _qc=None, _attach_socket=None,
                                             _configured_device_id=None,
                                             _selected_device_id=None))
        self.inventory = context.enter_context(patch.object(S.backend, "list_devices",
                                                           return_value=[]))
        for attr in ("_bridge_running", "_bridge_endpoints", "_cortex_running"):
            context.enter_context(patch.object(S, attr, return_value=False))
        context.enter_context(patch.object(S, "_claim"))
        context.enter_context(patch.object(lockfile, "read", return_value=None))
        context.enter_context(patch.object(lockfile, "release"))
        self.open_hid = context.enter_context(patch.object(T, "open_hid", side_effect=self.devices))

    def tearDown(self):
        for device in self.devices:
            device.release_write.set()
        S._disconnect()

    def connect(self):
        status = S.connect(mode="direct")
        self.assertIn("Connected (direct, exclusive)", status.get("status", ""), status)
        return S._qc

    def test_existing_connection_probes_wire_and_ignores_outgoing_echo(self):
        qc = self.connect()
        hid = self.devices[0]
        hid.pointer_mode = "echo"
        prior_reads = len(hid.messages("SetlistPosition"))
        prior_versions = len(hid.messages("Version"))
        self.assertEqual(S.connect(mode="direct"), {"status": "already connected (direct mode)"})
        self.assertIs(S._qc, qc)
        self.assertEqual(len(hid.messages("SetlistPosition")), prior_reads + 1)
        self.assertEqual(len(hid.messages("Version")), prior_versions)
        self.assertEqual(self.lifecycle, [("open", 0)])

    def test_select_switch_and_recover_exact_target(self):
        self.inventory.return_value = [{"device_id": "first"}, {"device_id": "second"}]
        for hid, device_id in zip(self.devices, ("first", "first", "second")):
            hid.device_id = device_id
        self.assertIn("Multiple Quad Cortex", S.connect()["error"])
        self.open_hid.assert_not_called()
        self.assertEqual(S.connect(device_id="first")["device_id"], "first")
        self.assertIn("Disconnect", S.connect(device_id="second")["error"])
        self.devices[0].pointer_mode = "silent"
        self.assertEqual(S.connect(device_id="first")["device_id"], "first")
        self.assertEqual(S.device_info()["device_id"], "first")
        S.disconnect()
        self.assertEqual(S.connect(device_id="second")["device_id"], "second")
        self.assertEqual([call.kwargs["device_id"] for call in self.open_hid.call_args_list],
                         ["first", "first", "second"])
        self.assertEqual(S.list_connected_devices()["selected_device_id"], "second")

    def test_explicit_connect_discards_stale_pointer_and_verifies_new_handle(self):
        old = self.connect()
        self.devices[0].pointer_mode = "stale"
        status = S.connect(mode="direct")
        self.assertIn("Reconnected (direct, exclusive)", status.get("status", ""), status)
        self.assertEqual(self.lifecycle, [("open", 0), ("close", 0), ("open", 1)])
        before, after = self.devices[:2]
        self.assertTrue(all(msg.connected for msg in before.messages("Connection")))
        self.assertNotEqual(before.messages("SetlistPosition")[-1].request_id,
                            after.messages("SetlistPosition")[-1].request_id)
        with self.assertRaises(T.QCError):
            old.set_param(0, 0, 1, 0.5)
        self.assertFalse(before.messages("Grid") or after.messages("Grid"))

    def test_timeout_triggers_recovery_before_next_tool_without_replaying_edit(self):
        qc = self.connect()
        old, new = self.devices[:2]
        old.pointer_mode = "silent"
        grid = P.message_class("Grid")(action=P.ACTION["UPDATE"], request_id=qc.next_request_id())
        with self.assertRaisesRegex(T.QCError, "no response to Grid"):
            qc.request("Grid", grid, timeout_ms=10, strict=True)
        self.assertEqual(self.lifecycle, [("open", 0)])
        self.assertEqual(S.device_info()["device_name"], "QC 1")
        self.assertEqual(len(old.messages("Grid")), 1)
        self.assertFalse(new.messages("Grid"))

    def test_request_timeout_on_a_live_session_does_not_replace_handle(self):
        qc = self.connect()
        with self.assertRaisesRegex(T.QCError, "no response to Scene"):
            qc.read_state("Scene", timeout_ms=10, strict=True)
        self.assertEqual(S.device_info()["device_name"], "QC 0")
        self.assertFalse(qc.direct_needs_check)
        self.assertEqual(self.lifecycle, [("open", 0)])

    def test_failed_write_stops_scene_batch_without_replay(self):
        self.connect()
        old, new = self.devices[:2]
        old.answer_scene = True
        old.grid_status = 5
        with self.assertRaisesRegex(T.QCError, "the device may have received it"):
            S.set_parameter_scenes(0, 0, 1, [0.2, 0.4])
        self.assertEqual(len(old.messages("Grid")), 1)
        self.assertEqual(self.lifecycle, [("open", 0)])
        self.assertEqual(S.device_info()["device_name"], "QC 1")
        self.assertFalse(new.messages("Grid"))

    def test_benign_native_status_does_not_abort_edit(self):
        qc = self.connect()
        self.devices[0].grid_status = 0xe0005000
        S.set_parameter(0, 0, 1, 0.5)
        self.assertFalse(qc.direct_needs_check)
        self.assertEqual(len(self.devices[0].messages("Grid")), 1)

    def test_blocked_native_write_defers_close_and_stops_later_fragments(self):
        qc = self.connect()
        old = self.devices[0]
        old.block_fragments = True
        with patch.object(T.DirectHID, "TIMEOUT", 0.3):
            with self.assertRaisesRegex(T.QCError, "native HID set_report timed out"):
                qc.send("Grid", proto_bytes=random.Random(51).randbytes(512))
            self.assertTrue(old.blocked_write.is_set())
            error = S.connect(mode="direct").get("error", "")
            self.assertIn("Could not release the direct USB-HID handle", error)
            self.assertEqual(self.lifecycle, [("open", 0)])
            self.assertIs(S._qc, qc)
            old.release_write.set()
            self.assertTrue(old.closed.wait(2))
        self.assertIn("Reconnected", S.connect(mode="direct").get("status", ""))
        self.assertEqual(old.fragments_sent, 1)
        self.assertFalse(self.devices[1].messages("Grid"))
        self.assertEqual(self.lifecycle, [("open", 0), ("close", 0), ("open", 1)])

    def test_reopened_identity_alone_is_insufficient_and_keeps_write_guard(self):
        old = self.connect()
        old._reamp_incomplete = True
        for device in self.devices[:2]:
            device.pointer_mode = "stale"
        error = S.connect(mode="direct").get("error", "")
        self.assertIn("did not answer a liveness check", error)
        self.assertIs(S._qc, old)
        self.assertTrue(self.devices[1].closed.is_set())
        self.assertIn("Reconnected", S.connect(mode="direct").get("status", ""))
        with self.assertRaisesRegex(T.QCError, "temporary reamp routing"):
            S._qc.save_verified("name")

    def test_busyness_does_not_retire_a_running_exchange(self):
        qc = self.connect()
        ready = threading.Event()
        stop = threading.Event()

        def exchange():
            with qc._io_lock:
                ready.set()
                stop.wait(5)

        worker = threading.Thread(target=exchange, daemon=True)
        worker.start()
        try:
            self.assertTrue(ready.wait(2))
            self.assertIn("busy", S.connect(mode="direct").get("error", ""))
            with self.assertRaisesRegex(T.QCError, "busy"):
                S.disconnect()
            self.assertIs(S._qc, qc)
            self.assertEqual(self.lifecycle, [("open", 0)])
        finally:
            stop.set()
            worker.join(timeout=2)

    def test_recovery_refuses_to_open_if_app_started(self):
        qc = self.connect()
        self.devices[0].pointer_mode = "silent"
        with patch.object(S, "_cortex_running", return_value=True):
            self.assertIn("Cortex Control is running", S.connect("direct").get("error", ""))
        self.assertIs(S._qc, qc)
        self.assertTrue(self.devices[0].closed.is_set())
        self.open_hid.assert_called_once_with(seize=True, finish_cancellation=True)

    def test_recovery_refuses_to_open_if_another_process_claimed_the_device(self):
        self.connect()
        self.devices[0].pointer_mode = "silent"
        owner = {"owner": "daemon", "mode": "direct", "pid": os.getpid() + 1}
        with patch.object(lockfile, "read", return_value=owner):
            self.assertIn("already held by daemon", S.connect("direct").get("error", ""))
        self.open_hid.assert_called_once_with(seize=True, finish_cancellation=True)

    def test_other_unit_cannot_receive_an_edit_during_automatic_recovery(self):
        self.connect()
        old, other = self.devices[:2]
        old.grid_status = 5
        other.serial = "other-unit"
        with self.assertRaisesRegex(T.QCError, "the device may have received it"):
            S.set_parameter(0, 0, 1, 0.1)
        with self.assertRaisesRegex(T.QCError, "original Quad Cortex"):
            S.set_parameter(0, 0, 1, 0.2)
        self.assertEqual(len(old.messages("Grid")), 1)
        self.assertFalse(other.messages("Grid"))
        self.assertEqual(S.device_info()["device_name"], "QC 2")

    def test_shared_bridge_and_attached_connect_never_probe_or_reset(self):
        for mode in ("shared", "bridge", "attached"):
            with self.subTest(mode=mode), patch.object(T, "open_bridge", return_value=self.devices[0]):
                qc = T.QuadCortex(share=mode == "shared", bridge=mode == "bridge",
                                  io=self.devices[0] if mode == "attached" else None,
                                  managed_direct=True)
                S._qc = qc
                self.assertIn("already connected", S.connect("direct").get("status", ""))
                self.assertIs(S._qc, qc)
                self.assertFalse(qc.managed_direct)
                S._disconnect()
                self.assertEqual(self.devices[0].sent, [])


@unittest.skipUnless(sys.platform == "darwin", "IOKit backend")
class IOKitRecoveryTest(unittest.TestCase):
    def test_signed_native_benign_status(self):
        from qc_mcp import iohid

        hid = iohid.IOHIDTransport()
        hid.dev = 1
        signed = 0xe0005000 - (1 << 32)
        with patch.object(iohid.IOKit, "IOHIDDeviceSetReport", return_value=signed):
            self.assertIn(hid.set_report(2, b"payload"), hid.BENIGN_WRITE_CODES)

    def test_close_releases_iokit_refs_only_after_the_reader_stops(self):
        from qc_mcp import iohid

        hid = iohid.IOHIDTransport(seize=True)
        hid.dev, hid.mgr = 1, 2
        hid._thread = Mock()
        hid._thread.is_alive.side_effect = [True, False]
        with patch.object(iohid.IOKit, "IOHIDDeviceClose") as close_device, \
             patch.object(iohid.CF, "CFRelease") as release:
            with self.assertRaisesRegex(RuntimeError, "reader is still stopping"):
                hid.close()
            close_device.assert_not_called()
            release.assert_not_called()
            hid.close()
            hid.close()
        close_device.assert_called_once_with(1, iohid.kIOHIDOptionsTypeSeizeDevice)
        self.assertEqual([call.args for call in release.call_args_list], [(1,), (2,)])


class WindowsRecoveryTest(unittest.TestCase):
    def test_write_timeout_waits_for_cancellation_before_releasing_event(self):
        from qc_mcp import winhid

        hid = winhid.WinHIDTransport(finish_cancellation=True)
        hid._h = 1
        driver = Mock()
        driver.CreateEventW.return_value = 2
        driver.WriteFile.return_value = 0
        driver.WaitForSingleObject.return_value = winhid.WAIT_TIMEOUT
        with patch.object(winhid, "_k32", driver), \
             patch.object(winhid, "_err", return_value=winhid.ERROR_IO_PENDING):
            self.assertEqual(hid.set_report(2, b"payload"), winhid.WAIT_TIMEOUT)
        self.assertEqual([call[0] for call in driver.method_calls], [
            "CreateEventW", "WriteFile", "WaitForSingleObject", "CancelIoEx",
            "GetOverlappedResult", "CloseHandle",
        ])
        self.assertEqual(driver.GetOverlappedResult.call_args.args[-1], 1)

    def test_close_retains_windows_handle_until_reader_finishes(self):
        from qc_mcp import winhid

        hid = winhid.WinHIDTransport(finish_cancellation=True)
        hid._h = 1
        hid._thread = Mock()
        hid._thread.is_alive.side_effect = [True, False]
        driver = Mock()
        with patch.object(winhid, "_k32", driver):
            with self.assertRaisesRegex(RuntimeError, "input cancellation is still pending"):
                hid.close()
            self.assertEqual(hid._h, 1)
            driver.CloseHandle.assert_not_called()
            hid.close()
        driver.CloseHandle.assert_called_once_with(1)


class LinuxRecoveryTest(unittest.TestCase):
    def test_epipe_write_is_benign(self):
        import errno
        from qc_mcp import linuxhid

        hid = linuxhid.LinuxHIDTransport()
        hid._fd = 1
        with patch.object(linuxhid.os, "write", side_effect=OSError(errno.EPIPE, "Broken pipe")):
            self.assertIn(hid.set_report(2, b"payload"), hid.BENIGN_WRITE_CODES)

    def test_close_retains_hidraw_fd_until_reader_finishes(self):
        from qc_mcp import linuxhid

        hid = linuxhid.LinuxHIDTransport()
        hid._fd = 1
        hid._thread = Mock()
        hid._thread.is_alive.side_effect = [True, False]
        with patch.object(linuxhid.os, "close") as close_fd:
            with self.assertRaisesRegex(RuntimeError, "input reader is still stopping"):
                hid.close()
            self.assertEqual(hid._fd, 1)
            close_fd.assert_not_called()
            hid.close()
        close_fd.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
