"""Offline checks for QC 4.2 MIDI and touchscreen support."""
import base64
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from qc_mcp import midi, protocol as P, qc_menu, server
from qc_mcp.transport import QCError, QuadCortex


class Midi42Tests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(P.set_version, P.active_version())
        P.set_version("4.2")
        self.q = QuadCortex(io=Mock(device_id="test"))
        self.q.firmware = "4.2.0"
        self.q.protocol_version_verified = True
        self.q.send = Mock()
        self.config = dict(midi_over_usb=True, midi_channel=1, midi_thru=0, midi_clock_out=0,
                           midi_clock_in_enabled=False, internal_midi_clock_enabled=True,
                           ignore_duplicate_pc=False)
        self.general = P.message_class("GeneralSettings")(action=P.ACTION["UPDATE"], **self.config)
        self.q.read_state = Mock(return_value=self.general)

    def test_tempo_preview_update_and_stale_read(self):
        def tempo(value):
            msg = P.message_class("GlobalTempo")()
            msg.params.add().param_values.add().float_value = value
            msg.params.add(index=1).param_values.add().float_value = 1
            return msg

        self.q.latest_broadcast = Mock(side_effect=[
            [tempo(.4)], [tempo(.4)], [tempo(.4)], [tempo(.5)], [tempo(.4)], []])
        self.q.get_current_preset = Mock()
        with patch.object(server, "_conn", return_value=self.q), patch("time.sleep"):
            self.assertEqual(server.get_tempo()["tempo_bpm"], 120)
            self.assertIn("error", server.set_tempo(241, confirm=True))
            self.assertEqual(server.set_tempo(140)["preview"]["current_bpm"], 120)
            self.q.send.assert_not_called()
            self.assertTrue(server.set_tempo(140, confirm=True)["verified"])
            command, sent = self.q.send.call_args.args
            self.assertEqual(command, "GlobalTempo")
            self.assertEqual(len(sent.params), 1)
            self.assertEqual(sent.params[0].param_values[0].float_value, .5)
            self.q.read_state.return_value = tempo(.5)
            self.assertFalse(server.set_tempo(140, confirm=True)["verified"])
            self.q.get_current_preset.assert_not_called()

    def test_settings_are_correlated_partial_and_verified(self):
        changes = dict(ignore_duplicate_pc=True)
        after = type(self.general)(action=P.ACTION["UPDATE"], **{**self.config, **changes})
        self.q.read_state.side_effect = [self.general, after]
        result = midi.update_settings(self.q, self.config, changes)
        self.assertEqual(result["current"], {**self.config, **changes})
        self.assertEqual(self.q.send.call_args.args[0], "GeneralSettings")
        sent = self.q.send.call_args.args[1]
        self.assertEqual({f.name for f, _ in sent.ListFields()},
                         {"action", "request_id", "ignore_duplicate_pc"})
        self.q.read_state.assert_called_with("GeneralSettings", strict=True)

    def test_reject_incomplete_stale_or_non_midi_writes(self):
        for changes in ({"factory_reset": True}, {"midi_thru": 3}, {"midi_channel": False},
                        {"midi_clock_in_enabled": 1}, {"midi_over_usb": "false"}):
            with self.assertRaises(QCError):
                midi.update_settings(self.q, self.config, changes)
        with self.assertRaises(QCError):
            midi.update_settings(self.q, {}, {"midi_channel": 5})
        self.general.ClearField("midi_thru")
        with self.assertRaises(QCError):
            midi.update_settings(self.q, self.config, {"midi_channel": 5})
        self.q.send.assert_not_called()

    def test_mini_merge_rejected_by_both_clients_even_in_mixed_writes(self):
        self.q.device_type = "ATMA"
        ops = midi.patchbay_ops(self.q)
        with patch.object(midi, "host_ports", return_value={}):
            session = ops["midi_read"]({})["session"]
        for changes in ({"midi_thru": 2}, {"midi_thru": 2, "midi_channel": 5}):
            with patch.object(server, "_conn", return_value=self.q):
                result = server.set_midi_settings(self.config, changes, confirm=True)
            self.assertIn("Mini", result["error"])
            with self.assertRaisesRegex(QCError, "Mini"):
                ops["midi_apply"](dict(session=session, confirm=True, expected=self.config, changes=changes))
        self.q.send.assert_not_called()

    def test_full_size_thru_options_are_unchanged(self):
        self.q.device_type = "QC"
        after = type(self.general)()
        after.CopyFrom(self.general)
        after.midi_thru = 2
        self.q.read_state.side_effect = [self.general, after]
        midi.update_settings(self.q, self.config, {"midi_thru": 2})
        self.assertEqual(self.q.send.call_args.args[1].midi_thru, 2)

    def test_mini_existing_merge_remains_readable_and_recoverable(self):
        self.q.device_type = "ATMA"
        self.general.midi_thru = 2
        before = midi.settings(self.q)
        self.assertEqual(before["midi_thru"], 2)
        for changes in ({"midi_thru": 0}, {"midi_thru": 1}, {"midi_channel": 3}):
            after = type(self.general)(action=P.ACTION["UPDATE"], **{**before, **changes})
            self.q.read_state.side_effect = [self.general, after]
            midi.update_settings(self.q, before, changes)
            sent = self.q.send.call_args.args[1]
            self.assertEqual(sent.HasField("midi_thru"), "midi_thru" in changes)
            self.assertNotEqual(sent.midi_thru, 2)

    def test_older_and_unverified_firmware_never_send(self):
        for fw in ("4.0.1", "4.1.1", "4.2.0", "4.3.0"):
            self.q.firmware = fw
            self.q.protocol_version = P.set_version(fw)
            self.q.protocol_version_verified = fw != "4.2.0"
            with self.assertRaises(QCError):
                midi.settings(self.q)
            with self.assertRaises(QCError):
                self.q.edit_midi_slot("test", 0, 0, {}, {}, message={"kind": "none"})
            with self.assertRaises(QCError):
                qc_menu.main_menu(self.q)
        self.q.send.assert_not_called()

    def test_slot_layout(self):
        self.assertEqual(midi.encode_slot(7, dict(kind="cc_relative", cc=5, channel=1)),
                         dict(type=11, channel=1, param1=5, param2=0, param3=0))
        self.assertEqual(midi.encode_slot(-1, dict(kind="pc", channel=1, program=0)),
                         dict(type=3, channel=1, param1=0xFFFFFFFF, param2=0xFFFFFFFF, param3=0))
        self.assertEqual(midi.encode_slot(8, dict(kind="cc_absolute", channel=2, cc=13,
                                                  minimum=8, maximum=42))["param2"], 8)
        for src, msg in [(-1, dict(kind="cc_relative", cc=12)), (9, dict(kind="pc", program=0)),
                         (0, dict(kind="cc_absolute", cc=128, value=1)),
                         (7, dict(kind="cc_toggle", cc=1, minimum=64, maximum=3))]:
            with self.assertRaises(QCError):
                midi.encode_slot(src, dict(msg, channel=1))

    def test_foot_cc_absolute_uses_the_transmitted_field(self):
        pos = {"folder_key": "test", "position": 0}
        self.q.get_setlist_position = Mock(return_value=pos)
        bp = P.message_class("RecallPreset")().preset
        bp.name = "test"
        for _ in range(12):
            bp.midi_messages.add()
        for _ in range(120):
            bp.midi_messages_general_v2.add()
        msg = dict(kind="cc_absolute", channel=16, cc=22, value=85)
        self.assertEqual(midi.encode_slot(1, msg),
                         dict(type=1, channel=16, param1=22, param2=85, param3=0))
        # A nonzero third field exposed the difference between readback and MIDI output.
        original = dict(type=1, channel=16, param1=22, param2=24, param3=85)
        for key, value in original.items():
            setattr(bp.midi_messages_general_v2[12], key, value)
        after = type(bp).FromString(bp.SerializeToString())
        after.midi_messages_general_v2[12].param2 = 42
        self.q.get_current_preset = Mock(side_effect=[bp, after])
        result = self.q.set_preset_midi_out_value("test", 1, 0, original, 42, pos)
        self.assertEqual(result["current"], {**original, "param2": 42})

    def test_cc_map(self):
        for row in range(4):
            for col in range(8):
                for enabled in (False, True):
                    self.assertEqual(midi.control("block", row, col, enabled),
                                     (65 + row, 10 * (col + 1) + 5 * enabled))
            for action, value in (("gate", 0), ("mute", 90), ("solo", 100)):
                self.assertEqual(midi.control(action, row, enabled=True), (65 + row, value + 5))
        self.assertEqual(midi.control("next"), (63, 1))
        self.assertEqual(midi.control("previous"), (63, 0))
        self.assertEqual(midi.control("looper_editor", enabled=True), (48, 64))
        with self.assertRaises(QCError):
            midi.control("block", 3, 8, True)

    def test_offline_guide_and_addresses(self):
        with patch.object(server, "_conn") as conn:
            for mini, width in ((False, 8), (True, 4)):
                ref = server.midi_guide(mini=mini)
                self.assertEqual(len(ref["cc"]), 38 if mini else 37)
                self.assertEqual("64" in ref["cc"], mini)
                self.assertEqual(ref["grid"]["values"]["solo"]["on"], [105, 109])
                self.assertTrue(self.config.keys() <= ref["settings"].keys())
                for pos in range(256):
                    slot = f"{pos // width + 1}{'ABCDEFGH'[pos % width]}"
                    addr = server.midi_preset_address(slot, 12, 16, mini)
                    self.assertEqual(addr["ordered_bytes"],
                                     [[191, 0, pos // 128], [191, 32, 12], [207, pos % 128]])
            live = server.midi_preset_address("17B", 1)
            self.assertEqual(live["if_all_three_daw_fields_start_at_1"],
                             {"bank": 2, "sub_bank": 2, "program": 2})
            for args in [("1E", 0, 1, True), ("33A", 0), ("0A", 0), ("1A", 13), ("1A", 1, 0)]:
                self.assertIn("error", server.midi_preset_address(*args))
            self.assertIn("error", server.midi_guide("invalid"))
            conn.assert_not_called()

    def test_scene_test_requires_current_session_and_explicit_send(self):
        ops = midi.patchbay_ops(self.q)
        with patch.object(midi, "host_ports", return_value={}), patch.object(midi, "send") as send:
            session = ops["midi_read"]({})["session"]
            msg = dict(scene=3, session=session, confirm=True, channel=2)
            for bad in [dict(session="old"), dict(confirm=False), dict(channel=0), dict(scene=True),
                        dict(scene=8)]:
                with self.assertRaises(QCError):
                    ops["midi_scene"]({**msg, **bad})
            send.assert_not_called()
            send.return_value = {"first": [177, 43, 3]}
            result = ops["midi_scene"](msg)
            send.assert_called_once_with(self.q, [(0, [176, 43, 3])], 2)
            self.assertEqual((result["route"], result["data"]), ("qcOut", [177, 43, 3]))

    def test_editor_guards_foot_only_and_passes_identity_and_original_slot(self):
        ops = midi.patchbay_ops(self.q)
        with patch.object(midi, "host_ports", return_value={}):
            session = ops["midi_read"]({})["session"]
        expected = midi.encode_slot(1, dict(kind="none"))
        msg = dict(kind="cc_absolute", cc=22, value=85, channel=16)
        edit = dict(session=session, name="Clean", position={"position": 5}, source=1,
                    slot=0, expected=expected, message=msg, confirm=True)
        with patch.object(self.q, "edit_midi_slot") as write:
            for bad in [dict(session="old"), dict(confirm=False), dict(source=-1), dict(source=8),
                        dict(slot=12), dict(slot=True), dict(expected={"type": 18}),
                        dict(message={**msg, "cc": 128})]:
                with self.assertRaises(QCError):
                    ops["midi_edit"]({**edit, **bad})
            write.assert_not_called()
            ops["midi_edit"](edit)
            write.assert_called_once_with("Clean", 1, 0, expected, edit["position"], message=msg)

    def test_patchbay_session_changes_require_a_new_read(self):
        ops = midi.patchbay_ops(self.q)
        with patch.object(midi, "host_ports", side_effect=ImportError):
            data = ops["midi_read"]({})
        self.assertIsNone(data["ports"])
        self.assertEqual(data["settings"], self.config)
        edit = dict(session=data["session"], expected=data["settings"],
                    changes={"ignore_duplicate_pc": True}, confirm=True)
        with self.assertRaises(QCError):
            midi.patchbay_ops(self.q)["midi_apply"](edit)
        with self.assertRaises(QCError):
            ops["midi_apply"]({**edit, "confirm": False})
        self.q.send.assert_not_called()
        after = type(self.general)(action=P.ACTION["UPDATE"], **{**self.config, **edit["changes"]})
        self.q.read_state.side_effect = [self.general, after]
        self.assertTrue(ops["midi_apply"](edit)["settings"]["ignore_duplicate_pc"])
        self.q.send.assert_called_once()

    def test_daw_check_is_read_only(self):
        rt = Mock()
        rt.MidiIn.return_value.get_ports.return_value = ["Quad Cortex"]
        rt.MidiOut.return_value.get_ports.return_value = ["Synth", "Quad Cortex"]
        with patch.dict(sys.modules, rtmidi=rt), patch.object(server, "_conn", return_value=self.q), \
                patch.object(server, "get_tempo", return_value={"external_clock_present": False}):
            self.assertEqual(server.midi_daw_check()["issues"], [])
            result = server.midi_daw_check(3, "daw")
            self.assertEqual(result["ports"]["to_qc"], ["Quad Cortex"])
            self.assertEqual(len(result["issues"]), 3)
            self.general.internal_midi_clock_enabled = False
            self.assertEqual(len(server.midi_daw_check(clock_source="qc")["issues"]), 2)
            self.assertIn("error", server.midi_daw_check(clock_source="invalid"))
        rt.MidiOut.return_value.open_port.assert_not_called()
        self.q.send.assert_not_called()

    def test_preview_and_confirmation(self):
        with patch.object(server, "_conn") as conn:
            self.assertEqual(server.midi_control("mute", 0, enabled=True)["sent"], 0)
            for result in (server.set_midi_settings({}, {}), server.send_midi_cc(1, 1),
                           server.send_midi_pc(42), server.main_menu("General", "Tempo", True),
                           server.set_preset_midi_out("test", {}, 0, 0, {}, {})):
                self.assertIn("error", result)
            conn.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("mido"), "optional midi extra")
    def test_parse_entire_midi_clip(self):
        smf = bytes.fromhex("4d546864000000060000000100604d54726b0000000b00b0410560c00200ff2f00")
        self.assertEqual(midi.clip_events(base64.b64encode(smf)), [(0, [176,65,5]), (.5, [192,2])])
        for invalid in [smf.replace(b'\xb0', b'\x90'), smf[:12], b'']:
            with self.assertRaises(QCError):
                midi.clip_events(base64.b64encode(invalid))

    def test_midi_output_is_bound_to_a_single_qc(self):
        port = Mock()
        rtmidi = Mock()
        rtmidi.MidiOut.return_value = port
        def play():
            return midi.send(self.q, [(0, [176, 65, 5])], 1)

        with patch.dict(sys.modules, rtmidi=rtmidi), patch.object(midi.backend, "list_devices") as devices:
            devices.return_value = [{"device_id":"test"}]
            for names in (["Synth"], ["Quad Cortex", "Quad Cortex mini"]):
                port.get_ports.return_value = names
                with self.assertRaises(QCError):
                    play()
            port.open_port.assert_not_called()
            port.get_ports.return_value = ["Synth", "Quad Cortex"]
            self.assertEqual(play()["sent"], 1)
            port.open_port.assert_called_once_with(1)
            port.send_message.assert_called_once_with([176, 65, 5])
            with self.assertRaisesRegex(QCError, "clean"):
                self.q.read_state.side_effect = [self.general, P.message_class("PresetDirty")(
                    action=P.ACTION["UPDATE"], is_dirty=True)]
                midi.send(self.q, [(0, [176, 63, 1])])
            self.q.read_state.side_effect = None
            self.general.midi_thru = 1
            with self.assertRaises(QCError):
                play()

    def test_removal_requires_the_exact_pinned_item_and_dialog(self):
        menu = dict(name="zenUI::GridSettingsDialog", children=[
            dict(name="zenUI::TableCell", image="icons/16/foreward.png",
                 children=[dict(name="zenUI::GraphicsItem", text="Pinned")]),
            dict(name="zenUI::GridButton", text="Tempo")])
        prompt = dict(name="zenUI::MessageDialog", children=[
            dict(name="zenUI::Button", text="CANCEL"), dict(name="zenUI::Button", text="REMOVE")])
        reply = P.message_class("RemoteControl")()
        self.q.request = Mock(return_value=(72, reply, None))
        reply.graphics_tree.payload = json.dumps(dict(children=[menu, prompt]))
        self.assertEqual(qc_menu._tree(self.q, removing="Tempo")[0], prompt)
        with self.assertRaises(QCError):
            qc_menu._tree(self.q, removing="Tuner")
        with self.assertRaises(QCError):
            qc_menu._tree(self.q)
        self.q.send.assert_not_called()

    def slot_fixture(self):
        pos = {"folder_key":"test", "position":0}
        self.q.get_setlist_position = Mock(return_value=pos)
        bp = P.message_class("RecallPreset")().preset
        bp.name = "test"
        for _ in range(12):
            bp.midi_messages.add()
        for _ in range(120):
            bp.midi_messages_general_v2.add()
        return pos, bp

    def test_patchbay_can_clear_relative_from_pre_turn_snapshot(self):
        pos, bp = self.slot_fixture()
        empty = type(bp).FromString(bp.SerializeToString())
        expected = midi.encode_slot(5, dict(kind="cc_relative", cc=26, channel=16))
        bp.midi_messages_general_v2[60].CopyFrom(
            type(bp.midi_messages_general_v2[60])(**{**expected, "param2": 63}))
        self.q.get_current_preset = Mock(side_effect=[bp, empty])
        ops = midi.patchbay_ops(self.q)
        with patch.object(midi, "host_ports", return_value={}):
            session = ops["midi_read"]({})["session"]
        result = ops["midi_edit"](dict(session=session, name="test", position=pos, source=5,
                                       slot=0, expected=expected, message=dict(kind="none"), confirm=True))
        self.assertEqual(result["previous"]["param2"], 63)
        self.assertEqual(result["current"], midi.encode_slot(5, {"kind": "none"}))
        self.assertEqual(expected["param2"], 0)
        self.q.send.assert_called_once()

    def test_relative_readback_handles_turns_on_target_and_neighbor_without_rewriting(self):
        pos, bp = self.slot_fixture()
        slots = bp.midi_messages_general_v2
        slots[95].type, slots[95].channel, slots[95].param1 = 11, 16, 26
        slots[95].param2 = 63
        after = type(bp).FromString(bp.SerializeToString())
        other = after.midi_messages_general_v2
        other[95].param2 = 65
        other[0].CopyFrom(other[95])
        self.q.get_current_preset = Mock(side_effect=[bp, after, after])
        msg = dict(kind="cc_relative", cc=26, channel=16)
        result = self.q.edit_midi_slot("test", 0, 0, midi.slot_fields(slots[0]), pos, message=msg)
        self.assertEqual(result["current"]["param2"], 65)
        result = self.q.edit_midi_slot("test", 0, 0, midi.encode_slot(0, msg), pos, message=msg)
        self.assertFalse(result["changed"])
        self.assertEqual(result["current"]["param2"], 65)
        self.q.send.assert_called_once()

    def test_only_relative_foot_encoder_byte_is_volatile(self):
        pos, bp = self.slot_fixture()
        self.q.get_current_preset = Mock(return_value=bp)
        for source, kind, difference in [(5, 11, dict(channel=2)), (5, 11, dict(param1=27)),
                                         (5, 11, dict(param3=1)), (5, 11, dict(type=1)),
                                         (5, 11, dict(param2=128)), (5, 1, {}), (5, 2, {}),
                                         (5, 3, {}), (8, 11, {}), (-1, 11, {})]:
            with self.subTest(source=source, kind=kind, difference=difference):
                group = bp.midi_messages if source == -1 else bp.midi_messages_general_v2
                slot = group[max(0, source) * 12]
                slot.type, slot.channel, slot.param1, slot.param2 = kind, 16, 26, 65
                stale = {**midi.slot_fields(slot), "param2": 0, **difference}
                with self.assertRaisesRegex(QCError, "expected fields"):
                    self.q.edit_midi_slot("test", source, 0, stale, pos, message={"kind": "none"})
        self.q.send.assert_not_called()

    def test_readback_rejects_other_assignment_changes_during_turn(self):
        _, bp = self.slot_fixture()
        a = bp.midi_messages_general_v2
        a[0].type, a[0].param1 = 11, 26
        after = type(bp).FromString(bp.SerializeToString())
        b = after.midi_messages_general_v2
        b[0].param2 = 65
        self.assertFalse(midi.same_general_slots(a, b, live_encoders=False))
        b[0].param1 = 27
        self.assertFalse(midi.same_general_slots(a, b, live_encoders=True))
        b[0].param1 = 26
        b[1].param2 = 65
        self.assertFalse(midi.same_general_slots(a, b, live_encoders=True))

    def test_slot_42_verifies_other_groups_after_writing(self):
        pos, bp = self.slot_fixture()
        after = type(bp).FromString(bp.SerializeToString())
        after.midi_messages[1].type = 3
        self.q.get_current_preset = Mock(side_effect=[bp, after])
        expected = dict(type=0, channel=0, param1=0, param2=0, param3=0)
        with self.assertRaisesRegex(QCError, "readback"):
            self.q.edit_midi_slot("test", 7, 11, expected, pos,
                                  message=dict(kind="cc_relative", cc=9, channel=1))
        group = self.q.send.call_args.args[1].general_midi_messages.messages[0]
        self.assertEqual((group.source, len(group.msg), group.msg[11].type), (7, 12, 11))

    def test_catalog_named_controls(self):
        bass = server.device_parameters(1195)["parameters"][7]
        self.assertEqual(bass["options"], ["Normal", "Normal Patch", "Bright", "Bright Patch"])
        self.assertEqual(len(server.device_parameters(5031)["parameters"][6]["options"]), 45)
        for fw in ("4.0", "4.1"):
            P.set_version(fw)
            self.assertIn("error", server.device_parameters(1195))


if __name__ == "__main__":
    unittest.main()
