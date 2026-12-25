"""Offline receive-buffer checks for direct USB sessions."""
from itertools import islice
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from qc_mcp import hidbuffer, linuxhid, winhid
from qc_mcp import protocol as P
from qc_mcp.transport import QuadCortex


def _reports(message):
    return P.message_to_reports(message, report_id=P.REPORT_QC_TO_HOST)


def _enqueue(io, reports):
    for report in reports:
        io._rx.append(report[0], report)


class HIDReceiveBufferTests(unittest.TestCase):
    def test_idle_queues_retain_only_the_newest_reports(self):
        backends = [winhid.WinHIDTransport, linuxhid.LinuxHIDTransport]
        if sys.platform == "darwin":
            from qc_mcp.bridge import FifoBridge
            from qc_mcp.iohid import IOHIDTransport
            backends.extend((IOHIDTransport, FifoBridge))

        cap = hidbuffer._RX_CAP
        template = _reports(b"data")[0]
        # Distinguish each report so the test checks order and which reports were
        # retained, as well as how many.
        reports = [template[:3] + i.to_bytes(4, "little") + template[7:]
                   for i in range(3 * cap)]
        expected = [(P.REPORT_QC_TO_HOST, report) for report in reports[-cap:]]
        for backend in backends:
            with self.subTest(backend=backend.__name__):
                io = backend()
                _enqueue(io, reports)
                self.assertEqual(len(io._rx._reports), cap)
                self.assertEqual(io.read_reports(0), expected)
                self.assertEqual(io.read_reports(0), [])

    def test_overflow_resumes_at_the_next_buffered_start(self):
        with patch.object(hidbuffer, "_RX_CAP", 4):
            io = linuxhid.LinuxHIDTransport()
        discarded = _reports(b"a" * (P.CHUNK_MAX + 1))
        kept = _reports(b"b" * (P.CHUNK_MAX + 1))
        single = _reports(b"next")
        # Eviction leaves a LAST at the head just before the complete messages.
        _enqueue(io, discarded + kept + single)
        self.assertEqual([report for _, report in io.read_reports(0)], kept + single)

    def test_overflow_cannot_complete_a_message_from_an_earlier_drain(self):
        with patch.object(hidbuffer, "_RX_CAP", 4):
            io = linuxhid.LinuxHIDTransport()
        qc = QuadCortex(io=io)
        interrupted = _reports(P.encode_message("File", b"a" * (6 * P.CHUNK_MAX)))
        _enqueue(io, interrupted[:1])
        qc._collect(0)
        self.assertEqual(qc._pending, [])

        # Overflow between drains, with no new FIRST. LAST arrives in its own
        # later batch and must still be discarded.
        _enqueue(io, interrupted[1:-1])
        qc._collect(0)
        _enqueue(io, interrupted[-1:])
        qc._collect(0)
        self.assertEqual(qc._pending, [])

        body = P.message_class("File")(type=2)
        body.folder.key = "fresh"
        body.folder.name = "Fresh " + "b" * P.CHUNK_MAX
        fresh = P.encode_message("File", body.SerializeToString())
        reports = _reports(fresh)
        _enqueue(io, reports[:1])
        qc._collect(0)
        self.assertEqual(qc._pending, [])
        _enqueue(io, reports[1:])
        qc._collect(0)
        self.assertEqual([(obj, raw) for _, obj, raw, _ in qc._pending], [(body, fresh)])

    def test_large_directory_keeps_every_folder_when_drained_in_batches(self):
        io = linuxhid.LinuxHIDTransport()
        qc = QuadCortex(io=io)
        read_reports = io.read_reports
        folder_keys = [f"factory-{i:03d}" for i in range(120)]
        stream = []
        for folder_key in folder_keys:
            body = P.message_class("File")(action=P.ACTION["UPDATE"], type=2)
            body.folder.key = folder_key
            body.folder.name = folder_key
            body.folder.is_factory = True
            for i in range(256):
                body.folder.files.add(name=f"Factory Capture {i:03d}", key=f"{i:064x}")
            stream.extend(_reports(P.encode_message("File", body.SerializeToString())))
        self.assertGreater(len(stream), hidbuffer._RX_CAP)
        batch_size = 503
        self.assertFalse(stream[batch_size][2] & P.FLAG_FIRST)
        source = iter(stream)

        def read_batch(_timeout):
            _enqueue(io, islice(source, batch_size))
            return read_reports(0)

        with patch.object(qc, "send") as send, patch.object(io, "read_reports", read_batch):
            catalog = qc.list_directory(timeout_ms=10_000, quiet_ms=0)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], "File")
        folders = catalog["captures"]
        self.assertEqual([folder["key"] for folder in folders], folder_keys)
        expected = [f"{i:064x}" for i in range(256)]
        for folder in folders:
            self.assertEqual([file["key"] for file in folder["files"]], expected)


if __name__ == "__main__":
    unittest.main()
