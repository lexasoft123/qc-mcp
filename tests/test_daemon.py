"""Offline tests for the daemon's wire protocol — no device, no hardware.

A fake transport stands in for the HID backend, so these exercise exactly the
part that is ours: fan-out of device->host reports to every attached client,
disjoint request_id ranges, and the write path.
"""
import os
import select
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from qc_mcp.daemon import Daemon, SocketTransport, endpoint_alive  # noqa: E402
from qc_mcp.backend import BridgeError  # noqa: E402
from qc_mcp import protocol as P  # noqa: E402
from qc_mcp.transport import QCError, QuadCortex  # noqa: E402


class FakeIO:
    """Minimal stand-in for the HID transport."""

    def __init__(self):
        self.written = []
        self._queue = []
        self._lock = threading.Lock()

    def push(self, report_id, data):
        with self._lock:
            self._queue.append((report_id, bytes(data)))

    def read_reports(self, timeout=0.1):
        with self._lock:
            out, self._queue = self._queue, []
        if not out:
            time.sleep(min(timeout, 0.01))
        return out

    def set_report(self, report_id, data, include_id=False):
        self.written.append((report_id, bytes(data), include_id))

    def close(self):
        pass


class FakeQC:
    firmware = "4.1.0"
    device_type = "QC"

    def __init__(self, device_id="serial:one"):
        self.device_id = device_id
        self.io = FakeIO()
        self._send_lock = threading.Lock()

    def close(self):
        self.io.close()


class DaemonTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "daemon.sock")
        self.start_daemon()

    def start_daemon(self):
        self.qc = FakeQC()
        self.daemon = Daemon(self.qc, self.path, mode="direct")
        self.thread = threading.Thread(target=self.daemon.serve_forever, daemon=True)
        self.thread.start()
        for _ in range(100):
            if endpoint_alive(self.path):
                break
            time.sleep(0.02)
        else:
            self.fail("daemon never started listening")

    def tearDown(self):
        self.daemon.close()

    def test_endpoint_alive_is_not_just_a_file(self):
        self.assertTrue(endpoint_alive(self.path))
        self.daemon.close()
        self.assertFalse(endpoint_alive(self.path))

    def test_attached_tools_recover_after_restart_without_replaying_writes(self):
        from qc_mcp import server
        with patch.multiple(server, _qc=None, _attach_socket=self.path, _configured_device_id=None,
                            _selected_device_id=None, _catalog_cache=None, _catalog_source=None):
            try:
                old = server._conn()
                old.send("Grid")
                self.assertIs(server._conn(), old)
                self.assertEqual(len(self.qc.io.written), 1)
                old._reamp_incomplete = True
                self.daemon.close()
                self.assertTrue(select.select([old.io.link.sock], [], [], 3)[0])
                with self.assertRaisesRegex(BridgeError, "no qc-mcp daemon"):
                    server._conn()
                self.start_daemon()
                self.qc.device_id = "serial:two"
                self.assertIn("expected 'serial:one'", server.connect()["error"])
                self.qc.device_id = "serial:one"
                self.assertIn("Reconnected (attached", server.connect()["status"])
                current = server._conn()
                self.assertIsNot(current, old)
                self.assertEqual(current.io.status()["device_id"], "serial:one")
                with self.assertRaisesRegex(QCError, "temporary reamp"):
                    current.save_verified("name")
                self.assertFalse(self.qc.io.written)
            finally:
                server.disconnect()

    def test_hello_hands_out_disjoint_request_id_ranges(self):
        a = SocketTransport(self.path).open()
        b = SocketTransport(self.path).open()
        try:
            self.assertEqual(a.firmware, "4.1.0")
            self.assertNotEqual(a.req_base, b.req_base)
            self.assertGreaterEqual(abs(a.req_base - b.req_base), 0x10000)
        finally:
            a.close()
            b.close()

    def test_writes_reach_the_device(self):
        io = SocketTransport(self.path).open()
        try:
            io.set_report(0, b"\x01\x02\x03", include_id=True)
            for _ in range(100):
                if self.qc.io.written:
                    break
                time.sleep(0.02)
            self.assertEqual(self.qc.io.written, [(0, b"\x01\x02\x03", True)])
        finally:
            io.close()

    @unittest.skipUnless(sys.platform == "darwin", "macOS injection FIFOs")
    def test_patchbay_and_mcp_share_a_bridge_without_changing_reports(self):
        from qc_mcp.bridge import FifoBridge
        path = os.path.join(self.dir, "inject")
        os.mkfifo(path, 0o600)
        os.mkfifo(path + ".v2", 0o600)
        legacy = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, legacy)
        tagged = os.open(path + ".v2", os.O_RDONLY | os.O_NONBLOCK)
        bridge = FifoBridge(inject_path=path)
        self.addCleanup(bridge.close)
        self.daemon.mode = "bridge"
        self.qc.io.set_tagged_report = bridge.set_tagged_report
        patchbay = SocketTransport(self.path, source="patchbay").open()
        mcp = SocketTransport(self.path).open()
        self.addCleanup(patchbay.close)
        self.addCleanup(mcp.close)
        first, last = P.message_to_reports(b"a" * 140)
        single = P.message_to_reports(b"b" * 20)[0]
        with patch("qc_mcp.bridge.list_devices", return_value=[]):
            try:
                self.assertTrue(bridge._open_inject())
                patchbay.set_report(2, first[1:], True)
                mcp.set_report(2, single[1:], True)
                patchbay.set_report(2, last[1:], True)
                self.assertEqual(os.read(tagged, 390), b"M" + single + b"P" + first + b"P" + last)
            finally:
                os.close(tagged)
            self.assertTrue(bridge._open_inject())
            patchbay.set_report(2, single[1:], True)
            self.assertEqual(os.read(legacy, 130), single)

    def test_clients_flush_whole_messages_under_the_heartbeat_lock(self):
        a = SocketTransport(self.path).open()
        b = SocketTransport(self.path).open()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        write = self.qc.io.set_report

        def checked_write(*args, **kwargs):
            self.assertTrue(self.qc._send_lock.locked())
            write(*args, **kwargs)

        self.qc.io.set_report = checked_write
        first, middle, last = P.message_to_reports(b"a" * 300)
        a.set_report(first[0], first[1:], True)
        QuadCortex(io=b).send("Grid", proto_bytes=b"b" * 150)
        a.set_report(middle[0], middle[1:], True)
        a.set_report(last[0], last[1:], True)
        rx = P.Reassembler()
        messages = [m for _, data, _ in self.qc.io.written for m in rx.feed(data)]
        self.assertEqual(messages, [P.encode_message("Grid", b"b" * 150), b"a" * 300])

    def test_failed_write_stops_the_message_and_reaches_the_client(self):
        io = SocketTransport(self.path).open()
        self.addCleanup(io.close)
        client = QuadCortex(io=io)
        self.qc.io.BENIGN_WRITE_CODES = {0, 31}
        results = iter([31, 0x48F, 0])
        self.qc.io.set_report = lambda *args, **kwargs: next(results)
        with self.assertRaisesRegex(BridgeError, "status 0x48f, report 2 of 3"):
            client.send("Grid", proto_bytes=b"a" * 300)
        client.send("Grid")

    def test_incomplete_message_is_discarded_on_disconnect(self):
        first, last = P.message_to_reports(b"a" * 150)
        a = SocketTransport(self.path).open()
        a.set_report(first[0], first[1:], True)
        a.close()
        b = SocketTransport(self.path).open()
        self.addCleanup(b.close)
        with self.assertRaisesRegex(BridgeError, "without a first report"):
            b.set_report(last[0], last[1:], True)
        self.assertFalse(self.qc.io.written)

    def test_every_client_sees_every_report(self):
        a = SocketTransport(self.path).open()
        b = SocketTransport(self.path).open()
        try:
            self.qc.io.push(0, b"\xaa\xbb")
            got_a, got_b = [], []
            deadline = time.time() + 3
            while time.time() < deadline and not (got_a and got_b):
                got_a += a.read_reports(timeout=0.05)
                got_b += b.read_reports(timeout=0.05)
            self.assertEqual(got_a, [(0, b"\xaa\xbb")])
            self.assertEqual(got_b, [(0, b"\xaa\xbb")])
        finally:
            a.close()
            b.close()

    def test_status_counts_clients(self):
        io = SocketTransport(self.path).open()
        try:
            st = io.status()
            self.assertEqual(st["mode"], "direct")
            self.assertEqual(st["firmware"], "4.1.0")
            self.assertEqual(st["device_id"], self.qc.device_id)
            self.assertGreaterEqual(st["clients"], 1)
        finally:
            io.close()

    def test_device_selection_keeps_two_daemons_isolated(self):
        second = FakeQC("serial:two")
        other_path = os.path.join(self.dir, "second.sock")
        daemon = Daemon(second, other_path, mode="direct")
        thread = threading.Thread(target=daemon.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(daemon.close)
        for _ in range(100):
            if endpoint_alive(other_path):
                break
            time.sleep(0.02)
        else:
            self.fail("second daemon never started listening")

        a = SocketTransport(self.path, device_id=self.qc.device_id).open()
        self.addCleanup(a.close)
        b = SocketTransport(other_path, device_id=second.device_id).open()
        self.addCleanup(b.close)
        self.assertEqual(a.device_id, self.qc.device_id)
        self.assertEqual(b.device_id, second.device_id)

        wrong = SocketTransport(self.path, device_id=second.device_id)
        with self.assertRaisesRegex(BridgeError, "serves 'serial:one', expected 'serial:two'"):
            wrong.open()
        self.assertIsNone(wrong.link)

        a.set_report(0, b"one")
        b.set_report(0, b"two")
        self.assertEqual(self.qc.io.written, [(0, b"one", False)])
        self.assertEqual(second.io.written, [(0, b"two", False)])

    def test_second_listener_cannot_replace_live_daemon(self):
        second = Daemon(FakeQC("serial:two"), self.path, mode="direct")
        with self.assertRaisesRegex(BridgeError, "already listening"):
            second.serve_forever()
        second.close()
        self.assertTrue(endpoint_alive(self.path))

    def test_unidentified_daemon_requires_attachment_without_selector(self):
        self.qc.device_id = None
        io = SocketTransport(self.path).open()
        self.addCleanup(io.close)
        self.assertIsNone(io.device_id)
        with self.assertRaisesRegex(BridgeError, "did not identify its device"):
            SocketTransport(self.path, device_id="serial:one").open()


if __name__ == "__main__":
    r = unittest.main(exit=False, verbosity=0).result
    total = r.testsRun
    print(f"{total - len(r.failures) - len(r.errors)}/{total} passed")
    sys.exit(1 if (r.failures or r.errors) else 0)
