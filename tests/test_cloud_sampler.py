"""Synced preset recall and USB routing, without a device."""
import base64
import io
import threading
import tempfile
from pathlib import Path
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from qc_mcp import audio_io, autolevel, cloud_sampler, protocol as P
from qc_mcp.transport import QCError, QuadCortex


class PresetStatusTests(unittest.TestCase):
    def setUp(self):
        self.qc = QuadCortex(io=Mock())
        self.qc.send = Mock()

    def reply(self, name, request_id, action="UPDATE", **fields):
        msg = P.message_class(name)(action=P.ACTION[action], request_id=request_id, **fields)
        self.qc._pending.append((P.NAME_TO_CMD[name], msg, b"", msg.SerializeToString()))

    def test_batch_sends_before_waiting_and_keeps_unrelated_traffic(self):
        qc = self.qc
        def collect(_):
            ids = {name: msg.request_id for (name, msg), _ in qc.send.call_args_list
                   if msg.action == P.ACTION["READ"]}
            self.assertEqual(len(set(ids.values())), 3)
            self.reply("Scene", 0, selected_scene=7)
            self.reply("Scene", ids["PresetDirty"], selected_scene=6)
            self.reply("PresetDirty", ids["PresetDirty"], action="READ")
            self.reply("PresetDirty", ids["PresetDirty"], is_dirty=True)
            self.reply("Scene", ids["Scene"], selected_scene=0)
            self.reply("SetlistPosition", ids["SetlistPosition"], folder_key="Songs", position=3)
        qc._collect = collect
        pointer, scene, dirty = qc.read_preset_status()
        self.assertEqual((pointer["position"], scene, dirty.is_dirty), (3, 0, True))
        self.assertEqual(len(qc._pending), 3)

    def test_missing_clean_reply_never_uses_a_stale_one(self):
        self.reply("PresetDirty", self.qc._req_id + 2, is_dirty=False)
        def collect(_):
            pointer, dirty = self.qc.send.call_args_list
            self.reply("SetlistPosition", pointer.args[1].request_id, folder_key="Songs", position=4)
            self.reply("PresetDirty", dirty.args[1].request_id, action="READ")
        self.qc._collect = collect
        with patch("qc_mcp.transport.time.monotonic", side_effect=[0, 0, 5]):
            with self.assertRaisesRegex(QCError, "PresetDirty"):
                self.qc.read_preset_status(with_scene=False)

    def test_restore_cannot_overwrite_a_changed_selection(self):
        for pointer in [None, {"downloads_key": "other"}]:
            with self.subTest(pointer=pointer), patch.object(
                    self.qc, "get_setlist_position", return_value=pointer) as read:
                with self.assertRaisesRegex(QCError, "selection changed"):
                    self.qc.recall_verified("Songs", 4, expected_before={"downloads_key": "abc"})
                read.assert_called_once()
                self.qc.send.assert_not_called()


class CloudSamplerTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.original = dict(folder_key="Songs", position=4, is_factory=False,
                             is_downloads=False, downloads_key="", plugin_key="")
        self.target = dict(self.original, is_downloads=True, downloads_key="abc")
        self.grid = P.message_class("RecallPreset")().preset
        for row in range(4):
            lane = self.grid.chains.add()
            for col in range(8):
                lane.models.add(hash=16005 if (row, col) == (3, 7) else 0)
        self.grid.chains[0].in_portid = 1
        self.grid.chains[0].out_portid = 17
        self.grid.chains[3].out_portid = 19
        self.grid.chains[2].split_control_points.add(split=5, mix=7)

        qc = self.qc = Mock(spec=QuadCortex, device_id=None, _io_lock=threading.RLock(),
                            _reamp_incomplete=False)
        qc._cached_version.return_value.device_serial_number = ""
        qc.get_setlist_position.return_value = self.original
        qc.get_current_preset.side_effect = lambda: deepcopy(self.grid)
        qc.read_message.return_value = P.message_class("PresetDirty")(action=P.ACTION["UPDATE"])
        qc._active_scene.return_value = 1
        qc.read_preset_status.side_effect = lambda with_scene=True: (
            qc.get_setlist_position(), qc._active_scene() if with_scene else None,
            qc.read_message("PresetDirty", strict=True))
        qc.list_directory.return_value = {"presets": [
            {"is_downloads": local, "files": [{"cloud_id": key, "name": "Same name"}]}
            for local, key in [(False, "def"), (True, "abc")]]}

        def recall(*args, downloads_key, **kwargs):
            pointer = self.target if downloads_key else self.original
            qc.get_setlist_position.return_value = pointer
            qc._active_scene.return_value = 0
            return deepcopy(self.grid), pointer

        def route(row, **kwargs):
            for field, value in kwargs.items():
                setattr(self.grid.chains[row], field, value)

        qc.recall_verified.side_effect = recall
        qc.set_routing.side_effect = route
        self.events = []
        self.s = cloud_sampler.Sampler(qc, self.events.append)
        self.assertEqual([x["productId"] for x in self.s.downloads({})["products"]], ["abc"])
        self.di = np.array([0, .1, -.2], dtype="<f4")
        self.msg = {"channels": [base64.b64encode(self.di).decode()],
                    "product_id": "abc", "_cancel": threading.Event()}
        for target, attr, args in [(audio_io, "find_device", ()), (autolevel, "ROUTING_SETTLE_S", (0,)),
                                   (audio_io, "play_and_record", ())]:
            mock = patch.object(target, attr, *args)
            self.addCleanup(mock.stop)
            mock.start()
        self.audio = audio_io.play_and_record

    def test_working_grid_preview_never_recalls_or_saves(self):
        self.qc.read_message.return_value.is_dirty = True
        self.grid.name = "Unsaved"
        # Row 3's unmerged split is the only path to Out.
        first, second, third, _ = self.grid.chains
        first.out_portid = 16
        second.in_portid = 1
        third.split_control_points[0].mix = -1
        before = deepcopy(self.grid)
        self.audio.return_value = self.di, 48000
        self.assertIn("audio", self.s.reamp(dict(self.msg, product_id=None)))
        self.audio.return_value = self.di * 1e-5, 48000
        with self.assertRaisesRegex(QCError, "No usable USB"):
            self.s.reamp(dict(self.msg, product_id=None))
        self.audio.side_effect = RuntimeError("interrupted")
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.s.reamp(dict(self.msg, product_id=None))
        self.assertEqual(self.grid, before)
        self.qc.recall_verified.assert_not_called()
        self.qc.save_preset.assert_not_called()

    def test_working_grid_preview_respects_leveling_recording(self):
        recorder = audio_io.sampler()
        with patch.object(recorder, "state", recorder.ARMED):
            with self.assertRaisesRegex(QCError, "Stop recording"):
                self.s.reamp(dict(self.msg, product_id=None))
        self.qc.set_routing.assert_not_called()

    def test_di_facts_match_leveling_without_replacing_its_take(self):
        message = {"riff": "Chords · Strat"}
        di = cloud_sampler._stimulus(message)
        facts = cloud_sampler.di_info(message)
        with patch.object(audio_io.os.path, "exists", return_value=True), \
                patch.object(audio_io, "load_wav", return_value=(di, audio_io.QC_RATE)):
            self.assertEqual(audio_io.sample_info("take.wav"), dict(facts, path="take.wav"))
        self.assertNotIn("path", facts)
        self.assertIsNotNone(facts["lufs"])
        self.assertEqual(len(facts["peaks"]), audio_io.Sampler.ENVELOPE)
        self.assertEqual(cloud_sampler.di_info({"channels": [base64.b64encode(
            di.astype("<f4")).decode()]}), facts)
        self.audio.assert_not_called()

    def test_deferred_cleanup_is_device_and_revision_scoped(self):
        qc = self.qc
        qc._cached_version.return_value.device_serial_number = "qc-one"
        dirty = qc.read_message.return_value
        version = P.message_class("Version")(device_serial_number="qc-one")
        qc.read_message.side_effect = lambda name, strict: version if name == "Version" else dirty
        qc.next_request_id.return_value = 10
        key = "12345678-0000-0000-0000-000000000001"
        folder = qc.list_directory.return_value["presets"][1]
        folder.update(key="cloud-0-1", files=[])
        item = dict(key=key, cloud_id=key, name="Temp", date_ms=1000)
        prepare = dict(action="prepare", product_id=key, confirm=True)
        remove = dict(prepare, action="remove")
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                cloud_sampler.cloud_session, "default_session_path", return_value=Path(tmp)/"session"), patch.object(
                cloud_sampler.cloud_auth, "_client") as client:
            cloud = client.return_value
            self.s.downloads({"refresh": True})
            cloud.product.return_value = {"type": "preset", "downloadState": "not_downloaded"}
            cloud.queue_download.side_effect = lambda _: folder["files"].append(item)
            with patch.object(audio_io, "find_device", side_effect=QCError("USB audio unavailable")):
                with self.assertRaisesRegex(QCError, "USB audio unavailable"):
                    self.s.manage(prepare)
                cloud.queue_download.assert_not_called()
                live = self.s.manage(dict(prepare, action="prepareOpen"))
                self.assertTrue(live["products"][0]["temporary"])
            restarted = cloud_sampler.Sampler(qc, self.events.append)
            self.assertTrue(restarted.downloads({})["products"][0]["temporary"])
            with self.assertRaises(QCError):
                restarted.manage(dict(remove, confirm=False))
            qc.get_setlist_position.return_value = dict(self.target, downloads_key=key)
            with self.assertRaisesRegex(QCError, "another preset"):
                restarted.manage(remove)
            qc.get_setlist_position.return_value = self.original
            qc._cached_version.return_value.device_serial_number = "qc-two"
            with self.assertRaises(QCError):
                restarted.manage(remove)
            qc._cached_version.return_value.device_serial_number = "qc-one"
            restarted.downloads({"refresh": True})
            qc.request.assert_not_called()

            def remove_file(cmd, msg, **kwargs):
                self.assertEqual((cmd, msg.action, msg.folder.key), ("File", P.ACTION["DELETE"], "cloud-0-1"))
                self.assertEqual([x.key for x in msg.folder.files], [key])
                folder["files"].clear()
            qc.request.side_effect = remove_file
            self.assertFalse(restarted.manage(remove)["products"])
            qc.request.assert_called_once()
            folder["files"].append(item)
            restarted.manage(prepare)
            cloud.queue_download.assert_called_once()
            with self.assertRaises(QCError):
                restarted.manage(remove)
            folder["files"].clear()
            restarted.manage(prepare)
            item["date_ms"] += 1
            with self.assertRaises(QCError):
                restarted.manage(remove)
            qc.request.assert_called_once()
            folder["files"].clear()
            restarted.manage(prepare)
            restarted.manage(dict(prepare, action="keep"))
            with self.assertRaises(QCError):
                restarted.manage(remove)
            qc.request.assert_called_once()
            folder["files"].clear()
            cloud.product.return_value["downloadState"] = "downloaded"
            # A local removal does not reset the account's Cloud history.
            self.assertTrue(restarted.manage(prepare)["products"][0]["temporary"])
            cloud.queue_download.reset_mock()
            restarted.manage(prepare)
            cloud.queue_download.assert_not_called()
            qc.request.assert_called_once()

    def test_already_queued_by_user_can_resume_but_never_becomes_temporary(self):
        qc = self.qc
        key = "12345678-1000-0000-0000-000000000001"
        qc._cached_version.return_value.device_serial_number = "qc-one"
        qc.next_request_id.return_value = 22
        folder = qc.list_directory.return_value["presets"][1]
        folder.update(key="cloud-0-1", files=[])
        def send(command, msg):
            self.assertEqual((command, msg.type, msg.action), ("ProcessDownloadsQueue", 0, P.ACTION["UPDATE"]))
            folder["files"].append(dict(key=key, cloud_id=key, date_ms=11, name="User copy"))
        prepare = dict(action="prepare", product_id=key, confirm=True)
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                cloud_sampler.cloud_session, "default_session_path", return_value=Path(tmp)/"session"), patch.object(
                cloud_sampler.cloud_auth, "_client") as client:
            cloud = client.return_value
            cloud.product.return_value = {"type": "preset", "download_state": "marked_as_download"}
            sampler = cloud_sampler.Sampler(qc, self.events.append)
            with patch.object(cloud_sampler, "SYNC_TIMEOUT", 0):
                self.assertEqual(sampler.manage(prepare)["products"], [])
            qc.send.assert_called_once()
            qc.send.reset_mock()
            qc.send.side_effect = send
            rows = sampler.manage(prepare)["products"]
            cloud.search.assert_not_called()
            self.assertEqual([r["productId"] for r in rows], [key])
            self.assertNotIn("temporary", rows[0])
            qc.send.assert_called_once()
            cloud.queue_download.assert_not_called()
            qc.recall_verified.assert_not_called()

    def test_late_arrival_after_cancel_is_collected_only_when_safe(self):
        qc = self.qc
        qc._cached_version.return_value.device_serial_number = "qc-one"
        dirty = qc.read_message.return_value
        qc.read_message.side_effect = lambda name, strict: qc._cached_version() if name == "Version" else dirty
        qc.next_request_id.return_value = 10
        key = "12345678-1000-0000-0000-000000000003"
        folder = qc.list_directory.return_value["presets"][1]
        existing = dict(key="abc", cloud_id="abc", name="Existing", date_ms=11)
        folder.update(key="cloud-0-1", files=[existing])
        cancel = threading.Event()
        qc.send.side_effect = lambda *_: cancel.set()
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                cloud_sampler.cloud_session, "default_session_path", return_value=Path(tmp)/"session"), patch.object(
                cloud_sampler.cloud_auth, "_client") as client, patch.object(cloud_sampler, "PREVIEW_GRACE", 0):
            cloud = client.return_value
            cloud.product.return_value = {"type": "preset", "downloadState": "not_downloaded"}
            self.s.downloads({"refresh": True})
            self.s.manage(dict(action="prepare", product_id=key, confirm=True, _cancel=cancel))
            qc.send.assert_called_once()
            cloud.search.assert_not_called()
            restarted = cloud_sampler.Sampler(qc, self.events.append)
            restarted.cleanup({"enabled": True})
            restarted.collect_idle()
            folder["files"].append(dict(key=key, cloud_id=key, name="Late", date_ms=12))
            qc.get_setlist_position.return_value = dict(self.target, downloads_key=key)
            restarted.collect_at = 0
            restarted.collect_idle()
            qc.request.assert_not_called()
            qc.get_setlist_position.return_value = self.original
            def delete(cmd, msg, **kwargs):
                self.assertEqual([x.key for x in msg.folder.files], [key])
                self.assertFalse(msg.delete_from_library)
                folder["files"].pop()
            qc.request.side_effect = delete
            restarted.collect_at = 0
            restarted.collect_idle()
            qc.request.assert_called_once()
            self.assertEqual(folder["files"], [existing])
            self.assertEqual(self.events[-1], {"event": "cloudCollected", "productId": key})

    def test_permanent_request_supersedes_preview_cancelled_during_post(self):
        qc = self.qc
        qc._cached_version.return_value.device_serial_number = "qc-one"
        key = "12345678-1000-0000-0000-000000000003"
        folder = qc.list_directory.return_value["presets"][1]
        folder.update(key="cloud-0-1", files=[])
        cancel = threading.Event()
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                cloud_sampler.cloud_session, "default_session_path", return_value=Path(tmp)/"session"), patch.object(
                cloud_sampler.cloud_auth, "_client") as client, patch.object(cloud_sampler, "PREVIEW_GRACE", 0):
            cloud = client.return_value
            cloud.product.return_value = {"type": "preset", "downloadState": "not_downloaded"}
            cloud.queue_download.side_effect = lambda _: cancel.set()
            sampler = cloud_sampler.Sampler(qc, self.events.append)
            sampler.manage(dict(action="prepare", product_id=key, confirm=True, _cancel=cancel))
            qc.send.assert_not_called()
            cloud.product.return_value["downloadState"] = "marked_as_download"
            cloud.queue_download.side_effect = None
            cloud_sampler.cloud_auth.queue_preset(cloud, key)
            folder["files"].append(dict(key=key, cloud_id=key, name="Permanent", date_ms=11))
            restarted = cloud_sampler.Sampler(qc, self.events.append)
            self.assertNotIn("temporary", restarted.downloads({})["products"][0])
            restarted.cleanup({"enabled": True})
            restarted.collect_idle()
            qc.request.assert_not_called()

    def test_idle_collection_grace_and_multiple_copies(self):
        qc = self.qc
        qc._cached_version.return_value.device_serial_number = "qc-one"
        dirty = qc.read_message.return_value
        qc.read_message.side_effect = lambda name, strict: qc._cached_version() if name == "Version" else dirty
        qc.next_request_id.return_value = 10
        folder = qc.list_directory.return_value["presets"][1]
        keys = [f"12345678-1000-0000-0000-{i:012}" for i in range(5)]
        files = [dict(key=k, cloud_id=k, name=str(i), date_ms=11) for i, k in enumerate(keys)]
        folder.update(key="cloud-0-1", files=files)
        def delete(cmd, msg, **kwargs):
            key = msg.folder.files[0].key
            self.assertIn(key, keys[3:])
            files.remove(next(f for f in files if f["key"] == key))
        qc.request.side_effect = delete
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                cloud_sampler.cloud_session, "default_session_path", return_value=Path(tmp)/"session"):
            with self.s._journal() as db:
                db.executemany("INSERT INTO previews VALUES (?, ?, ?, ?)",
                               [(k, i, 11, str(i)) for i, k in enumerate(keys) if i])
            self.s.downloads({"refresh": True})
            self.s.manage(dict(action="keep", product_id=keys[1], confirm=True))
            files[2]["date_ms"] += 1
            self.s.collect_at = 0
            self.s.collect_idle()
            qc.request.assert_not_called()
            self.s.protected_until = dict.fromkeys(keys, 0)
            self.s.cleanup({"enabled": False})
            self.s.collect_idle()
            qc.request.assert_not_called()
            self.s.cleanup({"enabled": True})
            self.assertGreater(self.s.collect_at, 0)
            self.s.collect_at = 0
            with self.assertRaisesRegex(QCError, "changed"):
                self.s.collect_idle()
            qc.request.assert_not_called()
            for count in (1, 2):
                self.s.collect_at = 0
                self.s.collect_idle()
                self.assertEqual(qc.request.call_count, count)
            self.assertEqual([f["key"] for f in files], keys[:3])
            self.assertEqual([e["productId"] for e in self.events], keys[3:])

    def test_live_return_precedes_restore_and_waits_for_playback(self):
        import numpy as np
        played = threading.Event()
        msg = dict(self.msg, id=14, _played=played)
        pcm = np.column_stack((self.di, -self.di))
        heard = []

        def observe(event):
            if event["event"] == "reampAudio":
                self.assertEqual(self.qc.get_setlist_position(), self.target)
                self.assertEqual(event["request"], 14)
                self.assertTrue(self.qc._reamp_incomplete)
                heard.append(np.frombuffer(base64.b64decode(event["pcm"]), "<f4"))
                if event["last"]:
                    played.set()
            else:
                self.events.append(event)

        def capture(di, *, monitor, **kwargs):
            monitor(pcm[:2], False)
            monitor(pcm[2:], True)
            return pcm, 48000

        self.s.emit = observe
        self.audio.side_effect = capture
        self.s.reamp(msg)
        self.assertEqual([m["phase"] for m in self.events], ["recall", "record", "restore"])
        np.testing.assert_array_equal(np.concatenate(heard), pcm.ravel())
        self.assert_restored()

    def test_lost_playback_ack_times_out_and_restores(self):
        played = Mock()
        played.wait.return_value = False
        self.audio.return_value = self.di, 48000
        with patch.object(cloud_sampler.time, "monotonic", side_effect=[0, 6]):
            with self.assertRaisesRegex(QCError, "playback did not finish"):
                self.s.reamp(dict(self.msg, id=9, _played=played))
        self.assert_restored()

    def test_cancel_during_playback_drain_restores_without_replay(self):
        played = Mock()
        def stop(_):
            self.assertEqual(self.qc.get_setlist_position(), self.target)
            self.msg["_cancel"].set()
            return False
        played.wait.side_effect = stop
        self.audio.return_value = self.di, 48000
        self.assertEqual(self.s.reamp(dict(self.msg, id=10, _played=played)), {"cancelled": True})
        self.assert_restored()

    def test_explicit_open_leaves_download_selected_without_audio_or_save(self):
        result = self.s.open(self.msg)
        self.assertEqual(len(result["grid"]), 4)
        self.qc.recall_verified.assert_called_once_with(downloads_key="abc", expected_before=self.original)
        self.assertEqual(self.qc.get_setlist_position(), self.target)
        self.qc.save_preset.assert_not_called()
        self.audio.assert_not_called()

    def test_qc_recall_and_preview_allow_unlisted_capture(self):
        capture = self.grid.chains[0].models[0]
        capture.hash = QuadCortex.CAPTURE_V2
        for _ in range(QuadCortex.CAPTURE_FILE_NAME_PARAM + 1):
            capture.params.add()
        capture.params[-1].param_values.add(string_value="a" * 64 + "Studio amp")
        self.s.live["captures"] = [{"is_downloads": True, "files": []},
                                   {"is_factory": True, "files": [{"key": "b" * 64}]}]
        self.audio.return_value = self.di, 48000
        preview = self.s.reamp(self.msg)
        self.assert_restored()
        result = self.s.open(self.msg)
        self.assertEqual(self.qc.get_setlist_position(), self.target)
        self.assertEqual(preview["grid"], result["grid"])
        block = result["grid"][0]["blocks"][0]
        self.assertTrue(block["unlistedCapture"])
        self.assertEqual(block["name"], "Studio amp")
        self.s.live["captures"] = [{"files": [{"key": "a" * 64, "file_version": "2"}]}]
        self.assertNotIn("unlistedCapture", self.s.open(self.msg)["grid"][0]["blocks"][0])
        self.qc.save_preset.assert_not_called()

    def test_live_output_only_changes_guitar_endpoint_and_restores_without_saving(self):
        self.grid.chains[3].out_portid = 4
        self.grid.chains[1].in_portid = 2
        self.grid.chains[1].out_portid = 2
        before = deepcopy(self.grid)
        result = self.s.open(dict(self.msg, output=19))
        self.assertEqual(result["grid"][3]["output"], 4)
        self.assertEqual([ch.out_portid for ch in self.grid.chains], [17, 2, 0, 19])
        self.s.output({"output": 1})
        self.assertEqual(self.grid.chains[3].out_portid, 1)
        self.s.output({"output": 0})
        self.assertEqual(self.grid, before)
        self.s.output({"output": 2})
        self.s.output({"output": None})
        self.assertEqual(self.grid, before)
        self.qc.recall_verified.assert_called_once()
        self.qc.save_preset.assert_not_called()

    def test_live_rejects_bad_ports_and_does_not_route_a_replacement_preset(self):
        for port in (True, 14, 17, "1"):
            with self.assertRaisesRegex(QCError, "Invalid"):
                self.s.open(dict(self.msg, output=port))
        self.qc.recall_verified.assert_not_called()
        self.s.open(dict(self.msg, output=1))
        self.qc.get_setlist_position.return_value = self.original
        self.s.output({"output": None})
        self.qc.set_routing.assert_called_once_with(3, out_portid=1)

    def test_live_multi_out_allows_delayed_firmware_stamp_but_protects_real_edits(self):
        self.s.entries["def"] = {"name": "Other"}
        self.grid.chains[0].out_portid = 16
        self.grid.chains[2].out_portid = 1
        self.grid.chains[3].in_portid = 1
        self.grid.chains[3].out_portid = 1
        self.grid.default_scene = 6
        self.grid.modified_version.append("3.0.0")
        self.grid.oldest_compatible_version.append("3.0.0")
        self.s.open(dict(self.msg, output=19))
        self.assertEqual([c.out_portid for c in self.grid.chains], [16, 0, 19, 19])
        self.qc.read_message.return_value.is_dirty = True
        self.grid.modified_version[0] = self.grid.oldest_compatible_version[0] = "4.2.0"
        other = {"product_id": "def", "output": 19}
        for obj, field, value in [(self.grid, "default_scene", 2), (self.grid.chains[2], "out_portid", 2),
                                  (self.grid.chains[3].models[7], "hash", 100)]:
            old = getattr(obj, field)
            setattr(obj, field, value)
            with self.assertRaisesRegex(QCError, "unsaved"):
                self.s.open(other)
            setattr(obj, field, old)
        self.qc.recall_verified.assert_called_once()
        self.s.open(dict(self.msg, output=19))
        self.assertEqual(self.s.audition.original.chains[2].out_portid, 1)
        self.qc.recall_verified.side_effect = None
        self.qc.recall_verified.return_value = (deepcopy(self.grid), dict(self.target, downloads_key="def"))
        self.s.open(other)
        self.qc.recall_verified.assert_called_with(downloads_key="def", expected_before=self.target)
        self.qc.save_preset.assert_not_called()

    def test_live_restoring_output_preserves_edits_to_permanent_preset(self):
        self.s.entries["def"] = {"name": "Other"}
        self.s.open(dict(self.msg, output=1))
        self.qc.read_message.return_value.is_dirty = True
        self.grid.name = "Keep this change"
        self.s.output({"output": None})
        self.assertEqual(self.grid.chains[3].out_portid, 19)
        self.assertEqual(self.grid.name, "Keep this change")
        with self.assertRaisesRegex(QCError, "unsaved"):
            self.s.open({"product_id": "def", "output": 19})
        self.qc.recall_verified.assert_called_once()

    def test_live_split_keeps_external_send_and_does_not_override_a_manual_route(self):
        self.grid.chains[0].out_portid = 1
        self.grid.chains[0].split_control_points.add(split=2, mix=-1)
        self.grid.chains[1].out_portid = 3
        self.grid.chains[3].out_portid = 0
        self.s.open(dict(self.msg, output=19))
        self.assertEqual([ch.out_portid for ch in self.grid.chains], [19, 3, 0, 0])
        self.grid.chains[0].out_portid = 2
        with self.assertRaisesRegex(QCError, "routing changed"):
            self.s.output({"output": None})
        self.assertEqual(self.grid.chains[0].out_portid, 2)
        self.qc.set_routing.assert_called_once()

    def test_reamp_of_another_preset_restores_live_output_but_keeps_saved_grid(self):
        self.s.entries["def"] = {"name": "Other"}
        saved = deepcopy(self.grid)

        def recall(*args, downloads_key, expected_before, **kwargs):
            self.assertEqual(self.qc.get_setlist_position(), expected_before)
            self.grid = deepcopy(saved)
            pointer = dict(self.target, downloads_key=downloads_key)
            self.qc.get_setlist_position.return_value = pointer
            return deepcopy(self.grid), pointer

        self.qc.recall_verified.side_effect = recall
        self.s.open(dict(self.msg, output=2))
        self.qc.read_message.return_value.is_dirty = True
        self.audio.return_value = self.di, 48000
        result = self.s.reamp(dict(self.msg, product_id="def"))
        self.assertEqual(result["grid"][3]["output"], 19)
        self.assertEqual(self.qc.get_setlist_position(), self.target)
        self.assertEqual(self.grid.chains[3].out_portid, 2)
        self.s.output({"output": None})
        self.assertEqual(self.grid, saved)
        self.qc.save_preset.assert_not_called()

    def test_live_route_failure_rolls_back_before_restore(self):
        self.qc.set_routing.side_effect = None
        with self.assertRaisesRegex(QCError, "verify"):
            self.s.open(dict(self.msg, output=1))
        self.assertEqual(self.qc.get_setlist_position(), self.original)
        self.assertEqual(self.qc.set_routing.call_args.kwargs, {"out_portid": 19})
        self.qc.save_preset.assert_not_called()

    def test_only_a_current_temporary_audition_can_discard_edits_on_switch(self):
        self.s.entries["abc"].update(temporary=True, deviceDate=123)
        self.s.entries["def"] = {"name": "Other"}
        self.s.open(dict(self.msg, output=1))
        self.qc.read_message.return_value.is_dirty = True
        self.grid.name = "Edited tone"
        for temporary, stamp in ((False, 123), (True, 124)):
            self.s.entries["abc"].update(temporary=temporary, deviceDate=stamp)
            with self.assertRaisesRegex(QCError, "unsaved"):
                self.s.open({"product_id": "def", "output": 19})
        self.qc.recall_verified.assert_called_once()
        self.s.entries["abc"].update(temporary=True, deviceDate=123)
        self.qc.recall_verified.side_effect = None
        self.qc.recall_verified.return_value = (deepcopy(self.grid), dict(self.target, downloads_key="def"))
        self.s.open({"product_id": "def", "output": 0})
        self.qc.recall_verified.assert_called_with(downloads_key="def", expected_before=self.target)
        self.qc.save_preset.assert_not_called()

    def test_open_refuses_to_replace_unsaved_edits(self):
        self.qc.read_message.return_value.is_dirty = True
        with self.assertRaisesRegex(QCError, "unsaved"):
            self.s.open(self.msg)
        self.qc.recall_verified.assert_not_called()

    def test_readback_uses_default_scene_and_preserves_unknown_bypass(self):
        for _ in range(4):
            lane = self.grid.bypass.add()
            for _ in range(8):
                lane.colBypass.add()
        flags = self.grid.bypass[3].colBypass[7].sceneBypass
        self.grid.default_scene = 6
        self.assertNotIn("bypassed", cloud_sampler._grid(self.grid)[3]["blocks"][0])
        for i in range(8):
            flags.add(bypass=i == 6)
        lanes = cloud_sampler._grid(self.grid)
        self.assertEqual(lanes[0]["scene"], 6)
        self.assertTrue(lanes[3]["blocks"][0]["bypassed"])
        self.grid.default_scene = 0
        self.assertFalse(cloud_sampler._grid(self.grid)[3]["blocks"][0]["bypassed"])

    def test_four_rows_and_usb_return(self):
        import soundfile as sf
        self.audio.return_value = self.di, 48000
        result = self.s.reamp(self.msg)
        grid = result["grid"]
        self.assertEqual([len(row["blocks"]) for row in grid], [0, 0, 0, 1])
        self.assertEqual(grid[3]["blocks"][0]["slot"], 7)
        self.assertEqual(grid[2]["splits"], [[5, 7]])
        self.assertEqual(grid[3]["output"], 19)
        wet, rate = sf.read(io.BytesIO(base64.b64decode(result["audio"])))
        self.assertEqual(rate, 48000)
        self.assertLess(max(abs(self.di - wet)), 1e-6)
        self.assertEqual([m["phase"] for m in self.events], ["recall", "record", "restore"])
        # Fresh routing snapshot and two write verifications. No separate read
        # for row discovery or second restore readback on a clean preset.
        self.assertEqual(self.qc.get_current_preset.call_count, 3)
        self.assertEqual(self.qc.read_preset_status.call_count, 2)
        self.assert_restored()

    def test_dirty_after_playback_uses_fresh_grid_and_protects_edits(self):
        def edit(*args, **kwargs):
            self.grid.name = "User edit"
            self.qc.read_message.return_value.is_dirty = True
            return self.di, 48000
        self.audio.side_effect = edit
        with self.assertRaisesRegex(QCError, "unsaved"):
            self.s.reamp(self.msg)
        self.assertEqual(self.qc.get_current_preset.call_count, 4)
        self.assertEqual(self.qc.get_setlist_position(), self.target)
        self.qc.recall_verified.assert_called_once_with(downloads_key="abc", expected_before=self.original)

    def test_routing_dirty_flag_with_identical_grid_restores(self):
        def dirty(*args, **kwargs):
            self.qc.read_message.return_value.is_dirty = True
            return self.di, 48000
        self.audio.side_effect = dirty
        self.s.reamp(self.msg)
        self.assertEqual(self.qc.get_current_preset.call_count, 4)
        self.assert_restored()

    def assert_restored(self):
        self.assertEqual(self.grid.chains[0].in_portid, 1)
        self.assertEqual(self.grid.chains[3].out_portid, 19)
        self.assertEqual(self.qc.get_setlist_position(), self.original)
        self.qc.confirm_scene.assert_called_once_with(1)

    def test_reject_unsynced_dirty_or_invalid_input_before_recall(self):
        with self.assertRaises(QCError):
            self.s.reamp(dict(self.msg, product_id="def"))
        with self.assertRaises(ValueError):
            self.s.reamp(dict(self.msg, channels=[""]))
        self.qc.read_message.return_value.is_dirty = True
        with self.assertRaisesRegex(QCError, "unsaved"):
            self.s.reamp(self.msg)
        self.qc.recall_verified.assert_not_called()

    def test_stop_restores(self):
        def stop(di, device_id, cancel):
            cancel.set()
            return None, None
        self.audio.side_effect = stop
        self.assertTrue(self.s.reamp(self.msg)["cancelled"])
        self.assert_restored()

    def test_audio_failure_restores(self):
        self.audio.side_effect = RuntimeError("no audio")
        with self.assertRaisesRegex(RuntimeError, "no audio"):
            self.s.reamp(self.msg)
        self.assert_restored()

    def parallel_grid(self):
        # Two In 1 branches, the first continues on row 3, both end at Out 1/2.
        a, _, c, d = self.grid.chains
        a.out_portid = 16
        c.out_portid = d.out_portid = 1
        d.in_portid = 1
        return deepcopy(self.grid)

    def test_preview_routes_both_parallel_branches_and_restores_every_port(self):
        original = self.parallel_grid()
        def listen(*args, **kwargs):
            self.assertEqual([(c.in_portid, c.out_portid) for c in self.grid.chains],
                             [(12, 16), (0, 0), (0, 14), (12, 14)])
            return self.di, 48000
        self.audio.side_effect = listen
        self.s.reamp(self.msg)
        self.audio.assert_called_once()
        self.assertEqual(self.grid, original)
        self.assertEqual(self.qc.get_setlist_position(), self.original)
        self.qc.save_preset.assert_not_called()

    def test_unmerged_split_stereo_pair_routes_both_and_restores_distinct_ports(self):
        a, b, c, d = self.grid.chains
        a.out_portid = 16
        a.split_control_points.add(split=7, mix=-1)
        b.out_portid = 2
        c.in_portid, c.out_portid = 4, 1
        d.out_portid = 0
        original = deepcopy(self.grid)
        def listen(*args, **kwargs):
            self.assertEqual([(ch.in_portid, ch.out_portid) for ch in self.grid.chains],
                             [(12, 16), (0, 14), (4, 14), (0, 0)])
            return self.di, 48000
        self.audio.side_effect = listen
        self.s.reamp(self.msg)
        self.audio.assert_called_once()
        self.assertEqual(self.grid, original)
        self.qc.save_preset.assert_not_called()
        for input_port, output_port in [(2, 2), (0, 3)]:
            b.in_portid, b.out_portid = input_port, output_port
            with self.assertRaisesRegex(QCError, "multiple outputs"):
                self.s.reamp(self.msg)
        self.audio.assert_called_once()

    def test_main_lead_split_send_is_disconnected_verified_and_restored(self):
        main, send, _, last = self.grid.chains
        main.out_portid, send.out_portid, last.out_portid = 1, 3, 0
        main.split_control_points.add(split=5, mix=-1)
        original = deepcopy(self.grid)
        def listen(*args, **kwargs):
            self.assertEqual((main.in_portid, main.out_portid, send.out_portid), (12, 14, 0))
            return self.di, 48000
        self.audio.side_effect = listen
        self.s.reamp(self.msg)
        self.assertEqual(self.grid, original)
        route = self.qc.set_routing.side_effect
        def refuse_mute(row, **fields):
            if row != 1 or fields.get("out_portid") != 0:
                route(row, **fields)
        self.qc.set_routing.side_effect = refuse_mute
        with self.assertRaisesRegex(autolevel.LevelingError, "verify temporary"):
            self.s.reamp(self.msg)
        self.audio.assert_called_once()
        self.assertEqual(self.grid, original)
        self.qc.save_preset.assert_not_called()

    def test_separate_destination_blocks_playback_before_writes(self):
        self.parallel_grid()
        self.grid.chains[3].out_portid = 2
        with self.assertRaisesRegex(QCError, "multiple outputs"):
            self.s.reamp(self.msg)
        self.audio.assert_not_called()
        self.qc.set_routing.assert_not_called()

    def test_partial_parallel_route_never_plays_and_rolls_back(self):
        original = self.parallel_grid()
        route = self.qc.set_routing.side_effect
        def ignore_last(row, **fields):
            if row != 3 or fields.get("out_portid") != 14:
                route(row, **fields)
        self.qc.set_routing.side_effect = ignore_last
        with self.assertRaisesRegex(autolevel.LevelingError, "verify temporary"):
            self.s.reamp(self.msg)
        self.audio.assert_not_called()
        self.assertEqual(self.grid, original)
        self.assertEqual(self.qc.get_setlist_position(), self.original)

    def test_second_output_is_not_played(self):
        self.grid.chains[1].out_portid = 19
        with self.assertRaisesRegex(QCError, "multiple outputs"):
            self.s.reamp(self.msg)
        self.audio.assert_not_called()
        self.assert_restored()

    def test_changed_selection_is_left_alone(self):
        def switch(*args, **kwargs):
            self.qc.get_setlist_position.return_value = dict(self.original, position=5)
            return self.di, 48000
        self.audio.side_effect = switch
        with self.assertRaisesRegex(QCError, "selection changed"):
            self.s.reamp(self.msg)
        self.qc.recall_verified.assert_called_once_with(downloads_key="abc", expected_before=self.original)
        self.assertEqual(self.qc.set_routing.call_count, 2)


class WindowsAudioTests(unittest.TestCase):
    def setUp(self):
        windows = patch.object(audio_io, "sys", platform="win32")
        sound = patch.object(audio_io, "_sd")
        usb = patch("qc_mcp.backend.list_devices", return_value=[{"device_id": "qc"}])
        for mock in (windows, sound, usb):
            self.addCleanup(mock.stop)
        windows.start()
        self.sd = sound.start().return_value
        self.usb = usb.start()
        self.sd.query_hostapis.return_value = [{"name": "MME"}, {"name": "ASIO"}]
        self.pairs = [
            dict(name=f"Quad Cortex ({ch}+{ch + 1})", hostapi=0, default_samplerate=48000,
                 max_input_channels=inputs, max_output_channels=2 - inputs)
            for _ in range(4) for inputs in (0, 2) for ch in (1, 3, 5, 7)]
        self.asio = dict(name="NeuralDSP Quad Cortex", hostapi=1, default_samplerate=48000,
                         max_input_channels=8, max_output_channels=8)

    def test_split_pairs_never_receive_the_riff(self):
        self.sd.query_devices.return_value = self.pairs + [dict(self.asio, name="Unrelated ASIO")]
        with self.assertRaisesRegex(RuntimeError, "ASIO"):
            audio_io.play_and_record([0.1], device_id="qc")
        self.sd.playrec.assert_not_called()

    def test_preview_and_inventory_use_the_same_multichannel_device(self):
        others = self.pairs + [dict(self.asio, hostapi=0), dict(self.asio, max_input_channels=2),
                               dict(self.asio, max_output_channels=2)]
        index = len(others)
        for name in ("NeuralDSP Quad Cortex", "NeuralDSP Quad Cortex mini", "NeuralDSP USB Audio Device"):
            with self.subTest(name=name):
                device = dict(self.asio, name=name)
                self.sd.query_devices.return_value = others + [device]
                audio_io.play_and_record([0.1], device_id="qc")
                args = self.sd.playrec.call_args.kwargs
                self.assertEqual(args["device"], (index, index))
                self.assertEqual(args["output_mapping"], [5, 6])
                self.assertEqual(args["input_mapping"], [5, 6])
                self.assertEqual([d["index"] for d in audio_io.list_devices() if d["is_quad_cortex"]], [index])
                self.sd.query_devices.return_value = [device] + others
                self.assertEqual(audio_io.find_device(device_id="qc")["index"], 0)

    def test_refuse_ambiguous_audio_or_physical_devices(self):
        self.sd.query_devices.return_value = self.pairs + [self.asio, self.asio]
        with self.assertRaisesRegex(RuntimeError, "matches 2 devices"):
            audio_io.find_device(device_id="qc")
        self.sd.query_devices.return_value = self.pairs + [self.asio]
        self.usb.return_value.append({"device_id": "mini"})
        with self.assertRaisesRegex(RuntimeError, "single connected"):
            audio_io.find_device(device_id="qc")


class LiveAudioTests(unittest.TestCase):
    def test_monitor_uses_only_grid_ports_and_streams_each_frame_once(self):
        import numpy as np
        from types import SimpleNamespace
        device = dict(index=2, inputs=8, outputs=8)
        dry = np.linspace(-0.2, 0.2, 5000, dtype="float32")
        cancel = threading.Event()
        blocks = []
        output = []
        flags = SimpleNamespace(input_overflow=False, output_underflow=False)

        class FakeStream:
            def __init__(self, *, callback, channels, device, samplerate, dtype):
                self.callback = callback
                assert (channels, device, samplerate, dtype) == ((6, 6), 2, 48000, "float32")

            def pump(self, frames):
                incoming = np.ones((frames, 6), dtype="float32")
                incoming[:, 4:] = [0.125, -0.25]
                outgoing = np.full((frames, 6), 1.0, dtype="float32")
                output.append(outgoing)
                self.callback(incoming, outgoing, frames, None, flags)

            def __enter__(self):
                self.pump(4096)
                return self

            @property
            def active(self):
                assert len(blocks) == 1
                try:
                    self.pump(1024)
                except StopIteration:
                    return False
                raise AssertionError("expected CallbackStop")

            def __exit__(self, *args):
                pass

        sd = SimpleNamespace(Stream=FakeStream, CallbackStop=StopIteration)
        def observe(chunk, last):
            blocks.append((chunk.copy(), last))
        with patch.object(audio_io, "_sd", return_value=sd), patch.object(audio_io, "find_device", return_value=device):
            wet, _ = audio_io.play_and_record(dry, tail_s=0, cancel=cancel, monitor=observe)
            with self.assertRaisesRegex(ValueError, "refusing"):
                audio_io.play_and_record(dry, out_channels=(1, 2), cancel=cancel, monitor=observe)
        self.assertEqual([(len(chunk), last) for chunk, last in blocks], [(4096, False), (904, True)])
        np.testing.assert_array_equal(wet, np.vstack([block for block, _ in blocks]))
        np.testing.assert_array_equal(wet, np.tile([0.125, -0.25], (len(dry), 1)))
        host = np.vstack(output)
        np.testing.assert_array_equal(host[:, :4], 0)
        np.testing.assert_array_equal(host[:len(dry), 4:], np.column_stack((dry, dry)))
        np.testing.assert_array_equal(host[len(dry):], 0)


if __name__ == "__main__":
    unittest.main()
