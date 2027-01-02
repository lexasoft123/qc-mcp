"""Offline regressions using decoded CorOS wire shapes and reusable fake state."""
from contextlib import nullcontext
import io
import json
import os
import queue
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from qc_mcp import audio_io, autolevel, catalog, leveling, preset, protocol as P, server
from qc_mcp.transport import QCError, QuadCortex


FOLDER = "/media/p4/Presets/My Presets"


class OfflineDevice(QuadCortex):
    def __init__(self):
        super().__init__(io=object())
        self.pointer = True
        self.directory_size = 256
        self.folder_flag = None
        self.send_ack = True
        self.commit = True
        self.modify_io = lambda _: None
        self.file_name = ""
        self.date = 0
        self.block_deletes = False
        self.sent = []
        self.bp = preset.BinaryPreset()
        for row in range(4):
            self.bp.chains.add(in_portid=1 if row == 0 else 0,
                               out_portid=19 if row == 0 else 0)

    def _collect(self, _):
        pass

    def frame(self, command, response):
        self._pending.append((P.NAME_TO_CMD[command], response, b"",
                              response.SerializeToString()))

    def send(self, command, message, proto_bytes=None):
        self.sent.append((command, message))
        cls = type(message)
        rid = message.request_id
        if command == "SetlistPosition":
            stale = cls(request_id=rid - 1, folder_key=FOLDER, position=0)
            self.frame(command, stale)
            if self.pointer:
                self.frame(command, cls(request_id=rid, folder_key=FOLDER, position=0))
        elif command == "RecallPreset":
            self.frame(command, cls(request_id=rid, preset=self.bp))
        elif command == "Scene" and message.action == P.ACTION["READ"]:
            self.frame(command, cls(request_id=rid, selected_scene=0))
        elif command == "File" and message.action == P.ACTION["READ"]:
            response = cls(request_id=rid, action=P.ACTION["UPDATE"], type=0)
            response.folder.key = FOLDER
            if self.folder_flag:
                setattr(response.folder, self.folder_flag, True)
            for index in range(self.directory_size):
                f = response.folder.files.add(index=index)
                if index == 0 and self.file_name:
                    f.name = self.file_name
                    f.key = f"{FOLDER}/{self.file_name}.pb"
                    f.date_ms_since_epoch = self.date
            self.frame(command, response)
        elif command == "File" and message.action == P.ACTION["CREATE"]:
            target = message.folder.files[0]
            date = self.date + 1
            if self.commit:
                self.file_name, self.date = target.name, date
            if self.send_ack:
                ack = cls(request_id=rid, action=P.ACTION["CREATE"], type=0)
                ack.folder.key = FOLDER
                ack.folder.files.add(index=target.index, name=target.name,
                                     key=f"{FOLDER}/{target.name}.pb",
                                     date_ms_since_epoch=date)
                self.frame(command, ack)
        elif command == "GeneralSettings":
            self.frame(command, cls(request_id=rid - 1, midi_thru=1))
            self.frame(command, cls(request_id=rid, midi_thru=2))
        elif command == "IOSettings":
            echo = cls(request_id=rid - 1, action=P.ACTION["UPDATE"])
            echo.settings.in_port.add(input_port_id=1, level=0.9)
            self.frame(command, echo)
            response = cls(request_id=rid, action=P.ACTION["UPDATE"],
                           xlr1_2_linked=False, out3_4_linked=False)
            for ident in (1, 2, 4, 5):
                p = response.settings.in_port.add(input_port_id=ident, level=0.25,
                                                  ground_lift=0.0)
                if ident in (1, 2):
                    p.input_type = p.input_zmode = 0.0
            for ident in (1, 2, 4, 5, 6, 7, 8, 9):
                p = response.settings.out_port.add(output_port_id=ident, level=0.75)
                if ident in (1, 4, 5):
                    p.ground_lift = 0.0
                if ident in (1, 2, 4, 5, 6, 7):
                    p.mute = False
            settings = response.settings
            settings.hp_port.level = 0.5
            settings.hp_port.hp_feed.add(output_port_id=1, level=0.5)
            if hasattr(settings, "midi_port"):
                settings.midi_port.midi_thru = 0.0
            settings.usb_port.level = settings.usb_port.hp_select = settings.usb_port.dry_wet = 0.5
            for ident in (1, 2):
                settings.exp_port.add(exp_port_id=ident, level=0.0, plugged=False, calibrating=False)
            self.modify_io(response)
            self.frame(command, response)

    def creates(self):
        return [m for c, m in self.sent if c == "File" and m.action == P.ACTION["CREATE"]]


class SaveTests(unittest.TestCase):
    def test_leveling_rejects_replaced_preset_at_same_slot(self):
        qc = OfflineDevice()
        bench = leveling.Bench(qc)
        qc.file_name = qc.bp.name = "Surfy Ray Vaughan"
        target = dict(folder_key=FOLDER, position=0, name="SOLDANO")
        ops = leveling.measure_ops(bench, lambda _: None)
        with patch.object(audio_io, "require_unambiguous"), patch.object(bench, "set_db") as write, \
                patch.object(autolevel, "reamp_routing") as route:
            row = ops["measure_many"]({"presets": [target]})["rows"][0]
            self.assertIn("Surfy Ray Vaughan", row["error"])
            self.assertIn("Surfy Ray Vaughan", ops["apply_trim"]({**target, "row": 0, "db": 1})["error"])
            for op in ("measure_scenes", "level_scenes"):
                reply = ops[op]({"preset": dict(folderKey=FOLDER, position=0, name="SOLDANO"),
                                 "scenes": [0]})
                self.assertIn("active preset changed", reply["error"])
            route.assert_not_called()
            write.assert_not_called()
        for qc.file_name, qc.bp.name in (("SOLDANO", "Surfy Ray Vaughan"), ("Surfy Ray Vaughan", "SOLDANO")):
            with self.assertRaisesRegex(QCError, "SOLDANO"):
                bench.save(folder_key=FOLDER, position=0, overwrite=True, expected_name="SOLDANO")
        self.assertFalse(qc.creates())
        qc.file_name = qc.bp.name = "SOLDANO"
        bench.save(folder_key=FOLDER, position=0, overwrite=True, expected_name="SOLDANO")
        self.assertEqual(len(qc.creates()), 1)

    def test_delayed_directory_retries_the_read_only(self):
        qc = OfflineDevice()
        stale = qc._read_save_folder(FOLDER)
        fresh = [{"name": "A", "key": f"{FOLDER}/A.pb", "date_ms": 1}]
        with patch.object(qc, "_read_save_folder", side_effect=[stale, stale, fresh]), \
                patch("qc_mcp.transport.time.sleep"):
            self.assertEqual(qc.save_verified("A")["name"], "A")
        self.assertEqual(len(qc.creates()), 1)

    def test_unconfirmed_save_distinct_from_rejected_save(self):
        qc = OfflineDevice()
        qc.commit = False
        with patch.object(server, "_conn", return_value=qc), patch("qc_mcp.transport.time.sleep"):
            self.assertEqual(server.save_preset_as("A")["status"], "unconfirmed")
            self.assertNotIn("status", server.save_preset_as("A", position=256))
        self.assertEqual(len(qc.creates()), 1)

    def test_missing_recall_ack_requires_fresh_matching_pointer_and_grid(self):
        qc = OfflineDevice()
        target = qc.get_setlist_position()
        other = dict(target, position=1)
        for pointers in ([other, target, target], [target], [other, other], [other, target, other]):
            with self.subTest(pointers=pointers), patch.object(server, "_conn", return_value=qc), \
                    patch.object(qc, "get_setlist_position", side_effect=pointers):
                result = server.recall_preset(0, FOLDER, capture_seconds=0)
                if pointers == [other, target, target]:
                    self.assertEqual(result["recalled_position"], 0)
                else:
                    self.assertEqual(result["status"], "unconfirmed")

    def test_empty_slot_then_only_explicit_overwrite_including_same_name(self):
        qc = OfflineDevice()
        result = qc.save_verified("A")
        self.assertEqual((result["position"], result["name"]), (0, "A"))
        for name in ("A", "B"):
            with self.assertRaisesRegex(QCError, "occupied"):
                qc.save_verified(name)
        self.assertEqual(len(qc.creates()), 1)
        self.assertEqual(qc.save_verified("A", overwrite=True)["replaced"], "A")
        self.assertEqual(len(qc.creates()), 2)

    def test_duplicate_name_in_another_slot_is_rejected_before_writing(self):
        qc = OfflineDevice()
        qc.file_name = "Lead"
        with patch.object(server, "_conn", return_value=qc), patch("qc_mcp.transport.time.sleep"):
            for name in ("Lead", "lead"):
                with self.subTest(name=name):
                    result = server.save_preset_as(name, position=6, overwrite=True)
                    self.assertIn("slot 0", result["error"])
                    self.assertNotIn("status", result)
                    self.assertFalse(qc.creates())

    def test_partial_listing_never_authorizes_save_even_with_overwrite(self):
        qc = OfflineDevice()
        qc.directory_size = 1
        with self.assertRaisesRegex(QCError, "complete writable setlist"):
            qc.save_verified("A", overwrite=True)
        self.assertFalse(qc.creates())

    def test_nonlocal_folder_flags_reject_even_a_complete_destination_table(self):
        for flag in ("is_plugin", "is_cloud", "is_favorites"):
            with self.subTest(flag=flag):
                qc = OfflineDevice()
                qc.folder_flag = flag
                with self.assertRaisesRegex(QCError, "complete writable setlist"):
                    qc.save_verified("A", FOLDER, 0, overwrite=True)
                self.assertFalse(qc.creates())

    def test_unknown_pointer_sends_no_create_even_with_explicit_destination(self):
        qc = OfflineDevice()
        with patch.object(qc, "get_setlist_position", return_value=None):
            with self.assertRaisesRegex(QCError, "active local setlist"):
                qc.save_verified("A", FOLDER, 0, overwrite=True)
        self.assertFalse(qc.creates())

    def test_nonlocal_source_requires_and_accepts_an_explicit_local_destination(self):
        sources = [
            {"is_downloads": True, "downloads_key": "download-id"},
            {"is_plugin": True, "folder_key": "/plugins/p", "plugin_key": "/plugins/p/a.pb"},
        ]
        for source in sources:
            qc = OfflineDevice()
            with patch.object(qc, "get_setlist_position", return_value=source):
                for kwargs in ({}, {"folder_key": FOLDER}, {"position": 0}):
                    with self.assertRaisesRegex(QCError, "explicit destination"):
                        qc.save_verified("A", **kwargs)
                self.assertFalse(qc.creates())
                saved = qc.save_verified("A", FOLDER, 0)
            self.assertEqual(saved["folder_key"], FOLDER)
            self.assertEqual(len(qc.creates()), 1)

    def test_same_name_requires_both_a_fresh_confirmation_and_readback(self):
        qc = OfflineDevice()
        qc.save_verified("A")
        qc.commit = False
        with self.assertRaisesRegex(QCError, "could not be verified"):
            qc.save_verified("A", overwrite=True)
        qc.send_ack = False
        qc.commit = True
        real_ack = qc._save_confirmation
        with patch.object(qc, "_save_confirmation",
                          side_effect=lambda *args: real_ack(*args, timeout_s=0.001)):
            with self.assertRaisesRegex(QCError, "did not confirm"):
                qc.save_verified("A", overwrite=True)

    def test_single_preset_leveling_save_uses_original_verified_pointer(self):
        for tool, worker in ((server.level_preset, "level_current"),
                             (server.level_scenes, "level_scenes")):
            qc = OfflineDevice()
            qc.save_verified("A")
            with patch.object(server, "_conn", return_value=qc), patch.object(
                    autolevel, worker, return_value={"written": True}) as level:
                options = {"apply": True} if worker == "level_current" else {}
                result = tool(save=True, **options)
            self.assertEqual(level.call_args.kwargs["expected"]["position"], 0)
            self.assertIn("Saved", result["saved"])
            self.assertEqual(len(qc.creates()), 2)

    def test_route_restore_failure_blocks_save(self):
        qc = OfflineDevice()
        from unittest.mock import Mock

        def set_routing(row, in_portid=None, out_portid=None):
            if in_portid == 1:
                raise QCError("input restore rejected")
            if in_portid is not None:
                qc.bp.chains[row].in_portid = in_portid
            if out_portid is not None:
                qc.bp.chains[row].out_portid = out_portid
        qc.set_routing = Mock(side_effect=set_routing)
        with patch.object(autolevel, "ROUTING_SETTLE_S", 0):
            with self.assertRaisesRegex(autolevel.LevelingError, "could not restore"):
                with autolevel.reamp_routing(qc):
                    pass
        self.assertEqual(qc.bp.chains[0].out_portid, 19)
        with self.assertRaisesRegex(QCError, "reamp"):
            qc.save_verified("A")
        self.assertFalse(qc.creates())


class OtherSafetyTests(unittest.TestCase):
    def test_master_volume_rejects_invalid_levels_before_connecting(self):
        qc = OfflineDevice()
        with patch.object(server, "_conn", return_value=qc) as connect:
            for value in (50, -1, float("nan"), float("inf"), -float("inf")):
                with self.subTest(value=value), self.assertRaisesRegex(server.ToolError, "0.0.*1.0"):
                    server.set_master_volume(value)
            connect.assert_not_called()
            for value in (0.0, 0.5, 1.0):
                server.set_master_volume(value)
        self.assertEqual([(cmd, msg.volume) for cmd, msg in qc.sent],
                         [("MasterVolume", v) for v in (0.0, 0.5, 1.0)])

    def test_move_sends_pre_move_layout_and_checks_scene_bypass(self):
        qc = OfflineDevice()
        for chain in qc.bp.chains:
            bypass = qc.bp.bypass.add()
            for _ in range(8):
                chain.models.add()
                bypass.colBypass.add()
        model = qc.bp.chains[0].models[2]
        model.hash = 1083
        model.params.add(scene_mode=True).param_values.add(float_value=.32)
        old_bypass = qc.bp.bypass[0].colBypass[2]
        old_bypass.sceneMode = True
        old_bypass.sceneBypass.add(bypass=True)
        old_bypass.sceneBypass.add(bypass=False)
        send = qc.send

        def drop(command, message):
            if command != "GridMove":
                return send(command, message)
            qc.sent.append((command, message))
            qc.bp.chains[2].models[4].CopyFrom(model)
            model.Clear()
            qc.bp.bypass[2].colBypass[4].CopyFrom(old_bypass)
            old_bypass.Clear()

        with patch.object(qc, "send", side_effect=drop):
            self.assertEqual(qc.move_block(0, 2, 2, 4), 1083)
            with self.assertRaisesRegex(QCError, "occupied source and an empty destination"):
                qc.move_block(0, 2, 2, 4)
        message, = [m for c, m in qc.sent if c == "GridMove"]
        self.assertEqual([len(r.modelIds) for r in message.grid.rows], [8] * 4)
        self.assertEqual(message.grid.rows[0].modelIds[2], 1083)
        self.assertEqual(message.grid.rows[2].modelIds[4], 0)
        self.assertTrue(message.move[0].is_drop)

    def test_lane_volume_scenes_assign_only_volume_and_restore_active_scene(self):
        qc = OfflineDevice()
        param = qc.bp.chains[0].output_control.add(hash=23000).params.add()
        param.param_values.add(float_value=.75)
        initial_scene = 3
        scene = initial_scene
        send = qc.send

        def confirm(value):
            nonlocal scene
            scene = value

        def edit(command, message):
            if command != "Grid":
                return send(command, message)
            qc.sent.append((command, message))
            chain, = message.preset.chains
            self.assertFalse(chain.models)
            delta, = chain.output_control[0].params
            self.assertEqual(delta.index, 0)
            if delta.scene_mode:
                self.assertFalse(delta.param_values)
                param.scene_mode = True
                for _ in range(7):
                    param.param_values.add(float_value=.75)
            else:
                param.param_values[scene].CopyFrom(delta.param_values[0])

        state = P.message_class("Scene")(selected_scene=initial_scene)
        with patch.object(qc, "send", side_effect=edit), \
             patch.object(qc, "read_state", return_value=state), \
             patch.object(qc, "confirm_scene", side_effect=confirm):
            after = qc.set_lane_volume_scenes(0, {0: .5, 6: .625})
        self.assertEqual(after, [.5, .75, .75, .75, .75, .75, .625, .75])
        self.assertEqual(scene, initial_scene)
        summary = server._preset_summary(qc.bp)["chains"][0]["output_block"]
        self.assertEqual(summary["scene_assigned_parameters"], ["VOLUME"])
        self.assertEqual(summary["scene_params"]["VOLUME"], [-14, -1, -1, -1, -1, -1, -7.5, -1])

    def test_splitter_balance_uses_combined_splitter_without_rewriting_route(self):
        qc = OfflineDevice()
        chain = qc.bp.chains[0]
        chain.split_control_points.add(split=4, mix=-1)
        splitter = chain.combined_splitter.add(hash=10004)
        for value in (0, 0, .5):
            splitter.params.add().param_values.add(float_value=value)
        send = qc.send

        def edit(command, message):
            if command != "Grid":
                return send(command, message)
            delta, = message.preset.chains
            self.assertFalse(delta.HasField("out_portid"))
            knob, = delta.combined_splitter[0].params
            self.assertEqual(knob.index, 2)
            splitter.params[2].param_values[0].CopyFrom(knob.param_values[0])

        with patch.object(qc, "send", side_effect=edit):
            self.assertEqual(qc.set_splitter_balance(0, 1), 1)
        self.assertEqual(splitter.params[2].param_values[0].float_value, 1)

    def test_shared_peak_ceiling_reduces_the_target_for_all_measured_scenes(self):
        qc = OfflineDevice()
        readings = [{"lufs_integrated": -22.0, "true_peak_dbtp": -8},
                    {"lufs_integrated": -15.0, "true_peak_dbtp": -12}]
        with patch.object(autolevel, "reamp_routing", return_value=nullcontext()), \
             patch.object(autolevel, "measure", side_effect=readings), \
             patch.object(qc, "_await_scene", return_value=True), \
             patch.object(qc, "lane_volume_values", return_value=(False, [.75] * 8)), \
             patch.object(qc, "set_lane_volume_scenes") as write:
            result = autolevel.level_scenes(qc, scenes=[0, 2], target=-18,
                                            trim="lane", peak_ceiling_dbtp=-9)
        self.assertEqual(result["target"], -23)
        self.assertEqual([s["delta_db"] for s in result["scenes"]], [-1, -8])
        row, trims = write.call_args.args
        self.assertEqual(row, 0)
        self.assertEqual(set(trims), {0, 2})
        self.assertAlmostEqual(catalog.to_display(23000, 0, trims[0]), -2)
        self.assertAlmostEqual(catalog.to_display(23000, 0, trims[2]), -9)

    def test_first_gated_tool_negotiates_before_testing_both_generations(self):
        self.addCleanup(P.set_version, P.active_version())
        for previous, actual in (("4.1", "4.0"), ("4.0", "4.1")):
            P.set_version(previous)
            qc = OfflineDevice()

            def connect():
                P.set_version(actual)
                return qc

            with patch.object(server, "_conn", side_effect=connect) as conn, patch.object(
                    qc, "list_model_presets", return_value=[]) as list_presets:
                result = server.list_device_presets()
            conn.assert_called_once_with()
            if actual == "4.0":
                self.assertIn("needs CorOS 4.1", result["error"])
                list_presets.assert_not_called()
            else:
                self.assertEqual(result["total_presets"], 0)
                list_presets.assert_called_once_with(None)
        self.assertFalse(qc.sent)

    def test_secondary_stomp_after_cold_40_negotiation_sends_nothing(self):
        self.addCleanup(P.set_version, P.active_version())
        P.set_version("4.1")
        qc = OfflineDevice()

        def connect():
            P.set_version("4.0")
            return qc

        with patch.object(server, "_conn", side_effect=connect):
            result = server.assign_stomp(0, 0, "A", kind="secondary")
        self.assertIn("needs CorOS 4.1", result["error"])
        self.assertFalse(qc.sent)

    def test_batch_tools_do_not_measure_or_save_after_failed_recall(self):
        qc = OfflineDevice()
        with patch.object(server, "_conn", return_value=qc), patch.object(
                qc, "recall_verified", side_effect=QCError("wrong folder")) as recall, \
             patch.object(autolevel, "measurement_rows") as compare_measure, \
             patch.object(autolevel, "level_current") as leveling_work, \
             patch.object(audio_io, "require_unambiguous"), \
             patch.object(qc, "save_verified") as save:
            self.assertIn("wrong folder", server.compare_presets(reference_position=0,
                                                                  setlist_key=FOLDER)["error"])
            self.assertIn("wrong folder", server.suggest_levels([0, 1], setlist_key=FOLDER)["error"])
            self.assertIn("wrong folder", server.level_setlist([0, 1], FOLDER, save=True)["aborted_at"])
        self.assertEqual(recall.call_count, 3)
        compare_measure.assert_not_called()
        leveling_work.assert_not_called()
        save.assert_not_called()

    def test_uncleared_grid_prevents_build_writes(self):
        qc = OfflineDevice()
        qc.bp.chains[0].models.add(hash=16005)
        with patch.object(server, "_conn", return_value=qc), patch("qc_mcp.transport.time.sleep"):
            with self.assertRaisesRegex(QCError, "cleared grid"):
                server.build_preset({"chains": [{"row": 0, "blocks": [{"hash": 777, "col": 0}]}]})
        self.assertTrue(all(not m.preset.chains[0].models[0].hash == 777
                            for c, m in qc.sent if c == "Grid" and m.preset.chains
                            and m.preset.chains[0].models))

    def test_42_catalog_and_block_preflight_follow_reconnects(self):
        self.addCleanup(P.set_version, P.active_version())
        qc = OfflineDevice()
        for version in ("4.2", "4.1", "4.0", "4.2"):
            P.set_version(version)
            self.assertTrue(catalog.find("US Tweed Basslad Bright"))
            if version == "4.2":
                self.assertEqual(catalog.lookup(1198)["name"], "Corn Vixen")
                self.assertEqual(len(catalog.lookup(31000)["params"]), 58)
                continue
            self.assertIsNone(catalog.lookup(1198))
            self.assertEqual(len(catalog.lookup(31000)["params"]), 52)
            with patch.object(server, "_conn", return_value=qc):
                with self.assertRaisesRegex(ValueError, "needs CorOS 4.2"):
                    server.build_preset({"chains": [{"blocks": [{"hash": 1198, "col": 0}]}]})
                with self.assertRaisesRegex(ValueError, "needs CorOS 4.2"):
                    server.add_block(0, 0, 1198)
            self.assertFalse(qc.sent)

    def test_add_checks_actual_cell_before_parameters(self):
        qc = OfflineDevice()
        with patch.object(server, "_conn", return_value=qc), patch.object(qc, "clear_grid") as clear:
            with self.assertRaisesRegex(QCError, "4×8"):
                server.build_preset({"chains": [{"blocks": [{"hash": 12001, "col": -1}]}]})
            clear.assert_not_called()
        qc.bp.chains[0].models.add(hash=12001)
        cell = qc.bp.chains[1].models.add()
        with patch.object(server, "_conn", return_value=qc), patch.object(
                qc, "add_block", return_value={"hash": 12001, "row": 0, "column": 0}) as add, \
                patch.object(qc, "set_param") as write:
            with self.assertRaisesRegex(server.ToolError, "no block at row 1, column 0"):
                server.set_block_bypass(1, 0)
            with self.assertRaisesRegex(server.ToolError, "row 1, column 0.*DSP"):
                server.add_block(1, 0, 12001, {"16": 75})
            cell.hash = 16005
            with self.assertRaisesRegex(QCError, "unexpected block"):
                server.build_preset({"chains": [{"row": 1, "blocks": [
                    {"hash": 12001, "col": 0, "params": {"16": 75}}]}]}, clear=False)
            with patch.object(qc, "get_current_preset", return_value=None):
                with self.assertRaisesRegex(QCError, "could not verify"):
                    server.add_block(1, 0, 12001, {"16": 75})
            write.assert_not_called()
            add.return_value = None
            cell.hash = 12001
            self.assertIn("Added", server.add_block(1, 0, 12001, {"16": 75}))
            write.assert_called_once()

    def test_capture_and_ir_require_the_requested_file_in_the_target_cell(self):
        qc = OfflineDevice()
        key = "a" * 64
        cases = [
            (server.add_capture, {"capture_key": key, "version": "v2"},
             qc.CAPTURE_V2, qc.CAPTURE_FILE_NAME_PARAM, "b" * 64, key + "Drive"),
            (server.add_ir, {"ir_key": "CIR_cab", "stereo": True},
             qc.IR_SINGLE_ST, qc.IR_PATH_PARAM, "CIR_cab_old", "CIR_cab"),
        ]
        cell = qc.bp.chains[1].models.add()
        for tool, kwargs, model, index, stale, requested in cases:
            with self.subTest(tool=tool.__name__), patch.object(server, "_conn", return_value=qc), \
                    patch.object(qc, "add_block", return_value=None), patch("qc_mcp.transport.time.sleep"):
                cell.Clear()
                with self.assertRaisesRegex(server.ToolError, "did not place"):
                    tool(1, 0, **kwargs)
                cell.hash = model
                with self.assertRaisesRegex(server.ToolError, "requested file"):
                    tool(1, 0, **kwargs)
                for _ in range(index):
                    cell.params.add()
                value = cell.params.add().param_values.add(string_value=stale)
                with self.assertRaisesRegex(server.ToolError, "requested file"):
                    tool(1, 0, **kwargs)
                value.string_value = requested
                self.assertIn("placed", tool(1, 0, **kwargs))

    def test_batch_writes_disclose_catalog_limits(self):
        qc = OfflineDevice()
        qc.bp.chains[0].models.add(hash=6010)
        block = {"hash": 6010, "col": 0, "params": {"8": 100}}
        with patch.object(server, "_conn", return_value=qc), patch("time.sleep"), \
                patch.object(qc, "add_block"), patch.object(qc, "set_param_scenes", return_value=0):
            added = server.add_block(0, 0, 6010, block["params"])
            built = server.build_preset({"chains": [{"blocks": [block]}]}, clear=False)
            scenes = server.set_parameter_scenes(0, 0, 8, [250, 100], 6010)
            for report in (added, built["warnings"][0], scenes):
                self.assertIn("100 limited to 200", report)
            self.assertNotIn("limited", server.set_parameter_scenes(0, 0, 8, [250], 6010))

    def test_unresolved_taper_fails_before_add_or_clear(self):
        block = {"hash": 18007, "col": 0, "params": {"13": 250}}
        with patch.object(server, "_conn") as conn:
            with self.assertRaisesRegex(catalog.ParameterConversionError, "LOG_SKEW"):
                server.add_block(0, 0, block["hash"], block["params"])
            with self.assertRaisesRegex(catalog.ParameterConversionError, "LOG_SKEW"):
                server.build_preset({"chains": [{"blocks": [block]}]})
        conn.assert_not_called()

    def test_cabinet_display_write_and_readback_use_the_inherited_filter(self):
        qc = OfflineDevice()
        model = qc.bp.chains[0].models.add(hash=12001)
        for _ in range(16):
            model.params.add()
        stored = model.params.add().param_values.add(float_value=0)
        with patch.object(server, "_conn", return_value=qc), patch.object(
                qc, "set_param", side_effect=lambda r, c, i, v: setattr(stored, "float_value", v)) as write:
            self.assertIn("= 75 ", server.set_parameter(0, 0, 16, 75.0, device_hash=12001))
        row, column, index, normalized = write.call_args.args
        self.assertEqual((row, column, index), (0, 0, 16))
        self.assertAlmostEqual(normalized, 0.5220792537061181)

        block = server._preset_summary(qc.bp)["chains"][0]["blocks"][0]
        self.assertEqual(block["params"]["HPF"], 75.0)

    def test_parameter_refuses_wrong_targets_and_nonfinite_values_before_writing(self):
        qc = OfflineDevice()
        model = qc.bp.chains[0].models.add(hash=4005)
        for _ in range(11):
            model.params.add().param_values.add(float_value=0)
        qc.bp.chains[0].models.add()
        with patch.object(server, "_conn", return_value=qc), patch.object(qc, "set_param") as write:
            for args in [(0, 0, 10, -14, 4002), (0, 1, 0, .5), (0, 0, 99, .5),
                         (0, 0, -1, .5), (0, -1, 0, .5), (0, 0, 0, float("nan"))]:
                with self.subTest(args=args), self.assertRaises(server.ToolError):
                    server.set_parameter(*args)
            write.assert_not_called()

    def test_parameter_reports_limited_value_and_verifies_active_scene(self):
        qc = OfflineDevice()
        model = qc.bp.chains[0].models.add(hash=6010)
        for _ in range(8):
            model.params.add()
        param = model.params.add(scene_mode=True)
        for _ in range(8):
            param.param_values.add(float_value=.5)
        with patch.object(server, "_conn", return_value=qc), patch.object(qc, "_active_scene", return_value=3), \
                patch.object(qc, "set_param") as write:
            write.side_effect = lambda r, c, i, v: setattr(param.param_values[3], "float_value", v)
            result = server.set_parameter(0, 0, 8, 100, device_hash=6010)
            self.assertIn("= 200 ", result)
            self.assertIn("requested 100", result)
            self.assertIn("200 to 1100", result)
            write.side_effect = None
            with self.assertRaisesRegex(server.ToolError, "unconfirmed"):
                server.set_parameter(0, 0, 8, .5)
            with patch.object(qc, "_active_scene", side_effect=[3, 0]), \
                    self.assertRaisesRegex(server.ToolError, "scene changed"):
                server.set_parameter(0, 0, 8, .5)
            write.side_effect = lambda *a: setattr(model, "hash", 4005)
            with self.assertRaisesRegex(server.ToolError, "unconfirmed"):
                server.set_parameter(0, 0, 8, 0)

    def test_scene_tools_say_which_scene_the_unit_is_on(self):
        class Device:
            def set_block_bypass(self, *a, **k):
                return 4

            def set_param_scenes(self, *a, **k):
                return 4
        with patch.object(server, "_conn", return_value=Device()):
            self.assertTrue(server.set_block_bypass(0, 1, scenes=[True] * 8)
                            .endswith("(active scene: E)."))
            self.assertTrue(server.set_parameter_scenes(0, 1, 2, [0.5] * 8)
                            .endswith("(active scene: E)."))

    def test_summary_names_a_capture_block_by_its_capture(self):
        """A capture block's catalog name is a placeholder ("Eltron 30" for every
        V1 block), so two different drive captures read back as the same block."""
        qc = OfflineDevice()
        model = qc.bp.chains[0].models.add(hash=14000)
        for _ in range(5):
            model.params.add().param_values.add(float_value=0.5)
        model.params.add().param_values.add(string_value="ab" * 32 + "TS 3 Kilt v2 - Blue")
        empty = qc.bp.chains[0].models.add(hash=14001)
        block, unloaded = server._preset_summary(qc.bp)["chains"][0]["blocks"]
        self.assertEqual(block["name"], "TS 3 Kilt v2 - Blue")
        self.assertEqual(unloaded["name"], "Capture 2")

    def test_cpu_load_names_a_capture_block_by_its_capture(self):
        qc = OfflineDevice()
        model = qc.bp.chains[0].models.add(hash=14000)
        for _ in range(5):
            model.params.add().param_values.add(float_value=0.5)
        model.params.add().param_values.add(string_value="ab" * 32 + "PRICKLY PEAR V2")
        load = P.message_class("CPULoad")(action=P.ACTION["UPDATE"], cpu_total_load=40)
        load.chains.add().columns.add(cpu_load=0.225)
        with patch.object(server, "_conn", return_value=qc), \
                patch("qc_mcp.telemetry.time.monotonic", side_effect=[0, 0, 2, 2, 2, 4]), \
                patch.object(qc, "read_message", return_value=None), \
                patch.object(qc, "_collect", side_effect=lambda _: qc.frame("CPULoad", load)), \
                patch.object(qc, "get_current_preset", return_value=qc.bp):
            block, = server.cpu_load(detail=True)["blocks"]
        self.assertEqual(block["name"], "PRICKLY PEAR V2")

    def test_summary_labels_an_unresolved_taper_as_raw(self):
        qc = OfflineDevice()
        model = qc.bp.chains[0].models.add(hash=18007)
        for _ in range(13):
            model.params.add()
        model.params.add().param_values.add(float_value=0.25)
        summary = server._preset_summary(qc.bp)["chains"][0]["blocks"][0]
        self.assertEqual(summary["params"]["HIGH PASS"], 0.25)
        self.assertIn("LOG_SKEW", summary["raw_params"]["HIGH PASS"])

    def test_scene_tools_stop_on_preset_change_even_without_an_explicit_target(self):
        for bypass in (True, False):
            for confirmed in (True, False):
                qc = OfflineDevice()
                qc.bp.chains[0].models.add(hash=1011)
                position = {"folder_key": FOLDER, "position": 0}

                def switch(scene):
                    nonlocal position
                    if scene == 1:
                        position = dict(position, position=1)
                        return confirmed
                    return True

                with self.subTest(bypass=bypass, confirmed=confirmed), \
                     patch.object(server, "_conn", return_value=qc), \
                     patch.object(qc, "get_setlist_position", side_effect=lambda: position), \
                     patch.object(qc, "_active_scene", return_value=4), \
                     patch.object(qc, "_await_scene", side_effect=switch), \
                     patch("qc_mcp.transport.time.sleep"):
                    with self.assertRaises(QCError):
                        if bypass:
                            server.set_block_bypass(0, 0, scenes=[True, False])
                        else:
                            server.set_parameter_scenes(0, 0, 0, [0.2, 0.4])
                    self.assertEqual([m.selected_scene for c, m in qc.sent if c == "Scene"], [0, 1])
                    self.assertEqual(sum(c == "Grid" for c, _ in qc.sent), 2)

    def test_scene_batch_rejects_bad_values_before_any_edit(self):
        qc = OfflineDevice()
        with patch.object(server, "_conn", return_value=qc), \
             patch.object(qc, "_await_scene", return_value=True), patch("qc_mcp.transport.time.sleep"):
            for bad in (None, "bad", float("nan"), float("inf"), 1e60):
                with self.subTest(bad=bad), self.assertRaises(QCError):
                    server.set_parameter_scenes(0, 0, 0, [0.25, bad])
            for changes in ({0: 0.25, 2: None}, {0: 0.25, 8: 0.5}):
                with self.subTest(changes=changes), self.assertRaises(QCError):
                    qc.set_assigned_param_scenes(0, 0, 0, changes)
        self.assertFalse(any(m.action == P.ACTION["UPDATE"] for _, m in qc.sent))

    def test_shared_bypass_stops_if_preset_changes_after_unassign(self):
        qc = OfflineDevice()
        original = {"folder_key": FOLDER, "position": 0}
        other = dict(original, position=1)
        with patch.object(qc, "get_setlist_position", side_effect=lambda: other if qc.sent else original):
            with self.assertRaisesRegex(QCError, "preset changed"):
                qc.set_block_bypass(0, 0, bypass_param=7, shared=True)
        self.assertEqual(len(qc.sent), 1)
        self.assertFalse(qc.sent[0][1].preset.bypass)

    def test_scene_walk_refuses_an_unidentified_preset(self):
        qc = OfflineDevice()
        with patch.object(qc, "get_setlist_position", return_value=qc._pointer(
                P.message_class("SetlistPosition")())):
            with self.assertRaises(QCError):
                qc.set_param_scenes(0, 0, 0, [0.25])
        self.assertFalse(qc.sent)

    def test_scene_param_and_bypass_stop_before_failed_scene(self):
        qc = OfflineDevice()
        qc._await_scene = lambda scene: scene != 1
        with patch("qc_mcp.transport.time.sleep"):
            for write in (lambda: qc.set_param_scenes(0, 0, 0, [0.1, 0.2, 0.3]),
                          lambda: qc.set_block_bypass(0, 0, scenes=[True, False, True],
                                                      bypass_param=23)):
                qc.sent.clear()
                with self.assertRaisesRegex(QCError, "could not confirm"):
                    write()
                switches = [m.selected_scene for c, m in qc.sent
                            if c == "Scene" and m.action == P.ACTION["UPDATE"]]
                self.assertEqual(switches, [0, 1, 0])  # stops at B, returns to A
                self.assertEqual(sum(c == "Grid" for c, _ in qc.sent), 2)  # assign + scene A

    def test_snapshot_ignores_write_echo_and_preserves_serializable_fields(self):
        self.addCleanup(P.set_version, P.active_version())
        for version in P.PROTOCOL_VERSIONS:
            P.set_version(version)
            snap = server._io_snapshot(OfflineDevice())
            self.assertEqual(snap["midi"]["midiThru"], "MODE_MERGE" if version == "4.2" else 0.0)
            self.assertNotIn("error", json.dumps(snap, allow_nan=False))
            self.assertEqual(len(snap["in_ports"]), 4)
            self.assertEqual(snap["in_ports"][0]["level"], 0.25)
            self.assertNotIn("type", snap["in_ports"][2])
            self.assertEqual(len(snap["out_ports"]), 8)
            self.assertEqual([p["expPortId"] for p in snap["exp_ports"]], [1, 2])
            self.assertEqual(snap["headphones"]["hpFeed"][0]["outputPortId"], 1)

    def test_missing_or_unknown_42_midi_thru_blocks_io_write(self):
        self.addCleanup(P.set_version, P.active_version())
        P.set_version("4.2")
        qc = OfflineDevice()
        cls = P.message_class("GeneralSettings")
        for general in (None, cls(), cls(midi_thru=99)):
            with patch.object(server, "_conn", return_value=qc), patch.object(
                    qc, "read_message", side_effect=[qc.read_message("IOSettings"), general]), patch.object(
                    qc, "set_io_port") as write:
                self.assertIn("snapshot", server.set_io_port("in", 1, level=0.5)["error"])
                write.assert_not_called()

    def test_io_readout_names_only_verified_full_size_combo_input_types(self):
        qc = OfflineDevice()
        qc.modify_io = lambda msg: setattr(msg.settings.in_port[1], "input_type", 1.0)
        with patch.object(server, "_conn", return_value=qc):
            qc.device_type = "QC"
            full = server.get_io_settings()["inputs"]
            qc.device_type = "ATMA"
            mini = server.get_io_settings()["inputs"]
        self.assertEqual([p["type"] for p in full], ["instrument", "mic", None, None])
        self.assertEqual([p["type"] for p in mini], [0.0, 1.0, None, None])

    def test_correlated_partial_or_nonfinite_io_snapshot_cannot_authorize_a_write(self):
        changes = {
            "wrong output port": lambda msg: setattr(msg.settings.out_port[-1], "output_port_id", 3),
            "missing pairing": lambda msg: msg.ClearField("xlr1_2_linked"),
            "missing ground lift": lambda msg: msg.settings.in_port[-1].ClearField("ground_lift"),
            "missing mute": lambda msg: msg.settings.out_port[1].ClearField("mute"),
            "nonfinite input type": lambda msg: setattr(msg.settings.in_port[1], "input_type", float("nan")),
            "nonfinite headphone level": lambda msg: setattr(msg.settings.hp_port, "level", float("inf")),
            "missing expression": lambda msg: msg.settings.exp_port.pop(),
        }
        for description, modify in changes.items():
            with self.subTest(description=description):
                qc = OfflineDevice()
                qc.modify_io = modify
                qc.list_model_presets = lambda _: [{"id": "1", "name": "Flat", "is_factory": True}]
                with patch.object(server, "_conn", return_value=qc), patch.object(
                        qc, "load_settings_preset") as load:
                    result = server.load_settings_preset("io_settings", "Flat", confirm=True)
                self.assertIn("snapshot", result["error"])
                load.assert_not_called()
                self.assertEqual([m.action for _, m in qc.sent], [P.ACTION["READ"]])

    def test_global_change_requires_undo_snapshot(self):
        qc = OfflineDevice()
        qc.list_model_presets = lambda _: [{"id": "1", "name": "Flat", "is_factory": True}]
        with patch.object(server, "_conn", return_value=qc), patch.object(
                qc, "read_message", return_value=P.message_class("IOSettings")()) as read:
            result = server.load_settings_preset("io_settings", "Flat", confirm=True)
        self.assertIn("error", result)
        self.assertEqual(read.call_count, 1)
        self.assertFalse(qc.sent)

    def test_summary_indexes_grid_and_bypass_and_keeps_typed_scene_params(self):
        qc = OfflineDevice()
        lane = qc.bp.chains[2]
        for _ in range(3):
            lane.models.add()
        capture = lane.models.add(hash=14000)
        for _ in range(5):
            capture.params.add()
        key = "a" * 64 + "Capture Name"
        capture.params.add().param_values.add(string_value=key)
        p = capture.params[0]
        p.scene_mode = True
        p.param_values.add(float_value=0.1)
        p.param_values.add(float_value=0.7)
        for _ in range(3):
            row = qc.bp.bypass.add()
        for _ in range(4):
            col = row.colBypass.add()
        col.sceneMode = True
        col.sceneBypass.add(bypass=True)
        col.sceneBypass.add(bypass=False)
        qc.bp.scene_colors.append(5)
        info = server._preset_summary(qc.bp)
        self.assertEqual([c["row"] for c in info["chains"]], [0, 1, 2, 3])
        block = info["chains"][2]["blocks"][0]
        self.assertIn(key, block["params"].values())
        self.assertEqual(len(next(iter(block["scene_params"].values()))), 2)
        self.assertEqual(block["scene_bypass"], [True, False])
        self.assertEqual(info["scene_colors"], [5])

    def test_playback_ack_only_releases_its_own_preview(self):
        requests = [
            {"id": 1, "op": "cloud_reamp", "monitor": True},
            {"id": 2, "op": "cloud_played", "request": 1},
            {"id": 3, "op": "cloud_reamp", "monitor": True},
            {"id": 4, "op": "cloud_played", "request": 1},
        ]
        pending = queue.Queue()
        emitted = []
        with patch("qc_mcp.leveling.sys.stdin", io.StringIO("\n".join(map(json.dumps, requests)))):
            leveling._stdin_reader(pending, emitted.append)
        first, second = pending.get_nowait(), pending.get_nowait()
        self.assertTrue(first["_played"].is_set())
        self.assertFalse(second["_played"].is_set())
        self.assertTrue(second["_cancel"].is_set())  # EOF restores on renderer loss
        self.assertEqual([e["id"] for e in emitted], [2, 4])

    def test_cancel_and_eof_stop_cloud_preparation(self):
        requests = [
            {"id": 1, "op": "cloud_manage", "action": "prepare", "product_id": "first"},
            {"id": 3, "op": "cancel"},
            {"id": 4, "op": "cloud_manage", "action": "prepare", "product_id": "second"},
        ]
        pending = queue.Queue()
        with patch("qc_mcp.leveling.sys.stdin", io.StringIO("\n".join(map(json.dumps, requests)))):
            leveling._stdin_reader(pending, lambda _: None)
        first, second = pending.get_nowait(), pending.get_nowait()
        self.assertTrue(first["_cancel"].is_set())
        self.assertTrue(second["_cancel"].is_set())

    def test_cancel_uses_the_queued_batch_token_before_dispatch(self):
        requests = [
            {"id": 1, "op": "measure_many", "presets": [{"position": 2}]},
            {"id": 2, "op": "cancel"},
            {"id": 3, "op": "measure_many"},
        ]
        pending = queue.Queue()
        emitted = []
        with patch("qc_mcp.leveling.sys.stdin", io.StringIO("\n".join(map(json.dumps, requests)))):
            leveling._stdin_reader(pending, emitted.append)
        stopped = pending.get_nowait()
        fresh = pending.get_nowait()
        self.assertTrue(stopped["_cancel"].is_set())
        self.assertFalse(fresh["_cancel"].is_set())
        self.assertEqual(emitted, [{"id": 2, "ok": True, "cancelling": True}])

    def test_existing_scene_gains_use_their_own_values_and_skip_untouched_scenes(self):
        qc = OfflineDevice()
        gain = qc.bp.chains[0].models.add(hash=autolevel.GAIN_HASH)
        param = gain.params.add(scene_mode=True)
        for db in [0, 3, 4, 6, 7, 8, 9, 10]:
            value = catalog.to_norm(gain.hash, autolevel.GAIN_LEVEL, db)
            param.param_values.add(float_value=value)
        measured = [{"lufs_integrated": -21.0, "true_peak_dbtp": -10},
                    {"error": "digital silence"}]
        writes = []
        with patch.object(autolevel, "reamp_routing", return_value=nullcontext()), \
             patch.object(autolevel, "measure", side_effect=measured), \
             patch.object(qc, "_await_scene", return_value=True), \
             patch.object(qc, "set_assigned_param_scenes",
                          side_effect=lambda row, col, idx, vals, **_: writes.append(vals)):
            result = autolevel.level_scenes(qc, scenes=[2, 4])
            self.assertEqual(writes[0].keys(), {2})
            got = catalog.to_display(gain.hash, autolevel.GAIN_LEVEL, writes[0][2])
            self.assertAlmostEqual(got, 7.0, places=4)
            self.assertEqual(result["scenes"][1]["skipped"], "digital silence")
            self.assertFalse(autolevel.level_scenes(qc, scenes=[])["written"])
        self.assertEqual(len(writes), 1)

    def test_full_row_with_only_early_gain_refuses_to_touch_grid(self):
        qc = OfflineDevice()
        qc.bp.chains[0].models.add(hash=autolevel.GAIN_HASH)
        for _ in range(7):
            qc.bp.chains[0].models.add(hash=27)
        with self.assertRaisesRegex(autolevel.LevelingError, "no downstream slot"):
            autolevel.ensure_gain_block(qc, 0)
        self.assertTrue(all(c != "Grid" for c, _ in qc.sent))

    def test_measure_scenes_handles_a_fire_and_forget_scene_update(self):
        from types import SimpleNamespace

        qc = OfflineDevice()
        bench = leveling.Bench(qc)
        fake_audio = SimpleNamespace(sampler=lambda: None,
                                     require_unambiguous=lambda _device_id: None)
        with patch.object(leveling, "_audio", return_value=(fake_audio, autolevel, None)), \
             patch.object(autolevel, "reamp_routing", return_value=nullcontext()), \
             patch.object(autolevel, "measure", return_value={"lufs_integrated": -18.0}), \
             patch.object(bench, "current_scene", return_value=0), \
             patch.object(qc, "_await_scene", return_value=True):
            ops = leveling.measure_ops(bench, lambda _: None)
            result = ops["measure_scenes"]({"scenes": [0, 1]})
        self.assertEqual([row["measured"] for row in result["rows"]], [-18.0, -18.0])

    def test_global_eq_read_accepts_implicit_zero_values(self):
        qc = OfflineDevice()
        eq = P.message_class("GlobalEQ")(bypassed=False)
        for idx in range(28):
            eq.parameters.add(parameter_index=idx, value=0)
        with patch.object(qc, "read_state", return_value=eq) as wire:
            params, bypassed = qc.read_global_eq()
        wire.assert_called_once_with("GlobalEQ", strict=True)
        self.assertEqual(params[0], (0, 0.0))
        self.assertFalse(bypassed)

    def test_windows_cold_readiness_observes_live_reports_without_writes(self):
        from unittest.mock import Mock

        backend = Mock()
        data = P.message_to_reports(P.encode_message("GlobalTempo", b""))[0]
        backend.read_reports.return_value = [(data[0], data)]
        with patch.object(server.backend, "open_hid", return_value=backend) as opened:
            self.assertTrue(server._shared_handle_ready())
            backend.read_reports.return_value = []
            self.assertFalse(server._shared_handle_ready())
        opened.assert_called_with(seize=False)
        self.assertEqual(backend.close.call_count, 2)
        backend.set_report.assert_not_called()

    def test_input_with_downstream_empty_output_row_uses_that_row(self):
        qc = OfflineDevice()
        qc.bp.chains[0].out_portid = 16
        qc.bp.chains[1].out_portid = 19  # unrelated path
        qc.bp.chains[2].out_portid = 19
        self.assertEqual(autolevel.measurement_rows(qc), (0, 2))


if __name__ == "__main__":
    unittest.main()
