"""Cold cache, background verification and the user-only File READ on a simulated QC."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from fakedevice import FakeQuadCortex, keep_protocol_version
from qc_mcp import cloud_sampler, protocol as P
from qc_mcp.transport import QCError, QuadCortex


class DownloadsSnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "new" / "session"
        session = patch.object(cloud_sampler.cloud_session, "default_session_path", return_value=self.path)
        session.start()
        self.addCleanup(session.stop)
        self.qc = Mock(spec=QuadCortex)
        self.version = self.qc._cached_version.return_value
        self.version.device_serial_number = "QC1"
        self.item = dict(cloud_id="abc", name="Downloaded", date_ms=12, tags=["Clean"])
        self.folder = dict(is_downloads=True, key="cloud-0-1", files=[self.item])
        self.qc.list_directory.return_value = {"presets": [self.folder]}

    def test_snapshot_is_display_only_and_never_opens_or_marks_a_preview(self):
        sampler = cloud_sampler.Sampler(self.qc, None)
        live = sampler.downloads({})
        self.qc.list_directory.assert_called_once_with(strict=True, omit_factory_content=True)
        with sampler._journal() as db:
            db.execute("INSERT INTO previews VALUES ('abc', 0, 12, 'Downloaded')")
        restarted = cloud_sampler.Sampler(self.qc, None)
        self.assertEqual(restarted.downloads({"snapshot": True}), live)
        self.assertIsNone(restarted.live)
        self.assertFalse(restarted.entries)
        with self.assertRaisesRegex(QCError, "Sync this preset"):
            restarted.open({"product_id": "abc"})
        self.qc.recall_verified.assert_not_called()
        self.assertEqual(self.qc.list_directory.call_count, 1)
        self.assertTrue(restarted.downloads({})["products"][0]["temporary"])
        self.assertEqual(restarted.downloads({"snapshot": True}), live)
        self.version.device_serial_number = "QC2"
        self.assertEqual(restarted.downloads({"snapshot": True})["products"], [])
        with self.assertRaisesRegex(QCError, "Sync this preset"):
            restarted.open({"product_id": "abc"})
        self.qc.recall_verified.assert_not_called()
        self.folder["files"].clear()
        self.assertEqual(restarted.downloads({})["products"], [])
        self.version.device_serial_number = "QC1"
        self.assertEqual(restarted.downloads({"snapshot": True}), live)
        self.version.device_serial_number = ""
        self.assertEqual(restarted.downloads({"snapshot": True})["products"], [])

    def test_refresh_rechecks_cached_capture_by_key_without_recall(self):
        sampler = cloud_sampler.Sampler(self.qc, None)
        capture = {"key": "a" * 64, "name": "Same name"}
        fast = self.qc.list_directory.return_value
        fast["captures"] = [{"is_downloads": True, "files": [capture]}]
        full = {"captures": fast["captures"] + [
            {"files": [{"key": "c" * 64, "device": 1}]},
            {"is_factory": True, "files": [{"key": "c" * 64}]},
        ]}
        self.qc.list_directory.side_effect = lambda **kw: full if kw.get("captures_only") else fast
        sampler.downloads({})
        preset = P.message_class("RecallPreset")().preset
        for _ in range(4):
            preset.chains.add()
        model = preset.chains[0].models.add(hash=QuadCortex.CAPTURE_V2)
        for _ in range(QuadCortex.CAPTURE_FILE_NAME_PARAM + 1):
            model.params.add()
        model.params[-1].param_values.add(string_value="b" * 64 + "Same name")
        factory = preset.chains[0].models.add()
        factory.CopyFrom(model)
        factory.params[-1].param_values[0].string_value = "c" * 64 + "Installed amp"
        blocks = sampler._readback("abc", preset)[0]["blocks"]
        self.assertTrue(blocks[0]["unlistedCapture"])
        self.assertNotIn("unlistedCapture", blocks[1])
        self.assertEqual(blocks[1]["captureType"], "amp_head")
        refreshed = sampler.downloads({"refresh": True})["products"][0]["grid"]
        self.assertEqual(refreshed[0]["blocks"][1]["captureType"], "amp_head")

        def block(**options):
            return sampler.downloads(options)["products"][0]["grid"][0]["blocks"][0]

        self.assertNotIn("unlistedCapture", block(snapshot=True))
        self.assertTrue(block(refresh=True)["unlistedCapture"])
        capture["key"] = "b" * 64
        self.assertNotIn("unlistedCapture", block(refresh=True))
        self.assertEqual(sum(bool(c.kwargs.get("captures_only")) for c in self.qc.list_directory.call_args_list), 1)
        self.qc.recall_verified.assert_not_called()

    def test_refresh_replaces_the_snapshot_only_with_verified_downloads(self):
        sampler = cloud_sampler.Sampler(self.qc, None)
        with patch.object(cloud_sampler.time, "monotonic", return_value=15) as clock:
            sampler.downloads({})
            self.item["name"] = "New"
            self.assertEqual(sampler.downloads({})["products"][0]["name"], "Downloaded")
            clock.return_value += 61
            latest = sampler.downloads({})
        self.assertEqual(latest["products"][0]["name"], "New")
        self.qc.list_directory.return_value = {"presets": [{"is_downloads": False}]}
        with self.assertRaises(QCError):
            sampler.downloads({"refresh": True})
        self.assertFalse(sampler.entries)
        self.assertEqual(sampler.downloads({"snapshot": True}), latest)
        self.qc.list_directory.return_value = {"presets": [dict(self.folder, files=[])]}
        self.assertEqual(sampler.downloads({"refresh": True})["products"], [])
        self.assertEqual(sampler.downloads({"snapshot": True})["products"], [])

    def test_corrupt_cache_cannot_supply_products_or_prevent_fresh_reads(self):
        sampler = cloud_sampler.Sampler(self.qc, None)
        sampler.downloads({})
        path = self.path.with_name("downloads-v1.sqlite")
        db = sqlite3.connect(path)
        with db:
            db.execute("UPDATE downloads SET products=?", ('[{"name":"bad","productId":"abc","tags":{}}]',))
        db.close()
        self.assertFalse(sampler.downloads({"snapshot": True})["products"])
        path.write_bytes(b"bad")
        self.assertFalse(sampler.downloads({"snapshot": True})["products"])
        self.assertTrue(sampler.downloads({"refresh": True})["products"])

    def test_user_content_request_is_opt_in_and_correlated(self):
        keep_protocol_version(self)
        fake = FakeQuadCortex()
        qc = QuadCortex(io=fake)
        qc.open()
        self.addCleanup(qc.close)

        def answer(request):
            for name, rid in (("other", request.request_id + 1), ("ours", request.request_id)):
                msg = P.message_class("File")(action=P.ACTION["UPDATE"], request_id=rid)
                msg.folder.key = name
                fake.push("File", msg)

        fake.on("File", answer)
        for kwargs in ({"omit_factory_content": True}, {}):
            catalog = qc.list_directory(timeout_ms=1000, quiet_ms=0, strict=True, **kwargs)
            self.assertEqual([f["key"] for f in catalog["presets"]], ["ours"])
            self.assertEqual(fake.messages("File")[-1].HasField("omit_factory_content"), bool(kwargs))

    def test_capture_filter_reads_factory_files_without_requesting_a_download(self):
        keep_protocol_version(self)
        fake = FakeQuadCortex()
        qc = QuadCortex(io=fake)
        qc.open()
        self.addCleanup(qc.close)

        def answer(request):
            self.assertEqual(request.action, P.ACTION["READ"])
            self.assertEqual(request.type, 2)
            self.assertFalse(request.omit_factory_content)
            reply = P.message_class("File")(action=P.ACTION["UPDATE"], type=2,
                                            request_id=request.request_id)
            reply.folder.is_factory = True
            reply.folder.key = "1_f"
            reply.folder.files.add(key="a" * 64)
            fake.push("File", reply)

        fake.on("File", answer)
        rows = qc.list_directory(strict=True, captures_only=True, quiet_ms=0, timeout_ms=1000)
        self.assertTrue(rows["captures"][0]["is_factory"])
        with self.assertRaises(ValueError):
            qc.list_directory(captures_only=True, downloads_only=True)

    def test_incomplete_capture_scan_never_reports_missing_files(self):
        sampler = cloud_sampler.Sampler(self.qc, None)
        live = {"captures": [{"is_downloads": True, "files": []}]}
        for incomplete in [live, {"captures": [{"is_factory": True, "files": [{"key": "other"}]}]}]:
            self.qc.list_directory.return_value = incomplete
            block = {"name": "Amp", "captureKey": "a" * 64}
            sampler._check_captures([[{"blocks": [block]}]], live)
            self.assertNotIn("unlistedCapture", block)
            self.assertIsNone(sampler.factory_captures)

    def test_preview_reads_only_the_requested_downloads_folder(self):
        keep_protocol_version(self)
        fake = FakeQuadCortex()
        qc = QuadCortex(io=fake)
        qc.open()
        self.addCleanup(qc.close)
        def answer(request):
            self.assertTrue(request.omit_factory_content and request.HasField("type"))
            self.assertEqual(request.type, 0)
            for other, kind, expected in [(1, 0, "stale"), (0, 2, "capture"), (0, 0, "preset")]:
                reply = P.message_class("File")(action=P.ACTION["UPDATE"], type=kind,
                                                request_id=request.request_id + other)
                reply.folder.key = "cloud-0-1"
                reply.folder.is_downloads = True
                reply.folder.files.add(name=expected)
                fake.push("File", reply)
        fake.on("File", answer)
        rows = qc.list_directory(strict=True, omit_factory_content=True, downloads_only=True)
        self.assertEqual(rows["presets"][0]["files"][0]["name"], "preset")


if __name__ == "__main__":
    unittest.main()
