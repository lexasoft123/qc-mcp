import unittest
from unittest.mock import Mock, patch

from qc_mcp import protocol, server
from qc_mcp.transport import QCError, QuadCortex


class MidiOutWriteTests(unittest.TestCase):
    def setUp(self):
        self.qc = QuadCortex(io=Mock())
        self.qc.device_type = "ATMA"
        self.qc.firmware = "4.1.1"
        self.addCleanup(protocol.set_version, protocol.active_version())
        self.qc.protocol_version = protocol.set_version(self.qc.firmware)
        self.position = {"folder_key": "Test", "position": 3}
        self.qc.get_setlist_position = Mock(return_value=self.position)
        self.preset_class = protocol.message_class("RecallPreset", "4.1")
        self.response = self.preset_class()
        bp = self.response.preset
        bp.name = "Synthetic"
        for _ in range(12):
            bp.midi_messages.add()
        for _ in range(120):
            bp.midi_messages_general_v2.add()

    def test_selects_target_group_and_preserves_other_slots(self):
        for source in (-1, 0, 7, 8, 9):
            with self.subTest(source=source):
                bp = self.response.preset
                target = bp.midi_messages if source == -1 else bp.midi_messages_general_v2
                start = max(0, source) * 12
                target[start + 1].param3 = 47
                expected = dict(type=1, channel=2, param1=21, param2=23, param3=101)
                for key, value in expected.items():
                    setattr(target[start + 2], key, value)
                changed = self.preset_class.FromString(self.response.SerializeToString())
                changed_slots = (changed.preset.midi_messages if source == -1
                                 else changed.preset.midi_messages_general_v2)
                changed_slots[start + 2].param3 = 100

                snapshot = self.preset_class.FromString(self.response.SerializeToString())
                with patch.object(self.qc, "get_current_preset",
                                  side_effect=[snapshot.preset, changed.preset]), \
                     patch.object(self.qc, "send") as send:
                    result = self.qc.set_preset_midi_out_value(
                        "Synthetic", source, 2, expected, 100, self.position)

                command, update = send.call_args.args
                self.assertEqual(command, "MIDISettings")
                self.assertEqual(update.action, protocol.ACTION["UPDATE"])
                group = (update.preset_load_messages if source == -1
                         else update.general_midi_messages).messages[0]
                self.assertEqual(group.source, max(0, source))
                self.assertEqual(list(group.msg), list(changed_slots[start:start + 12]))
                self.assertEqual(result["current"]["param3"], 100)

    def test_mini_value_edit_requires_legacy_or_verified_generation(self):
        for firmware, verified, accepted in (
                ("4.0.1", True, False), ("4.1.0", True, False), ("4.1.1", True, True),
                ("4.2.0", False, False), ("4.2.0", True, True), ("4.2.1", True, True),
                ("4.3.0", True, False)):
            self.qc.firmware = firmware
            self.qc.protocol_version = protocol.set_version(firmware)
            self.qc.protocol_version_verified = verified
            with self.subTest(firmware=firmware, verified=verified), patch.object(self.qc, "send") as send:
                # A stale slot must reach the comparison only on allowed firmware.
                preset = protocol.message_class("RecallPreset")().preset
                preset.ParseFromString(self.response.preset.SerializeToString())
                self.qc.get_current_preset = Mock(return_value=preset)
                with self.assertRaisesRegex(QCError, "slot differs" if accepted else "verified CorOS"):
                    self.qc.set_preset_midi_out_value("Synthetic", 0, 0, {}, 100, self.position)
                send.assert_not_called()

    def test_refuses_stale_expected_slot_without_sending(self):
        with patch.object(self.qc, "get_current_preset", return_value=self.response.preset), \
             patch.object(self.qc, "send") as send:
            with self.assertRaisesRegex(QCError, "differs from the expected fields"):
                self.qc.set_preset_midi_out_value("Synthetic", 0, 0, {}, 100, self.position)
            send.assert_not_called()

    def test_refuses_a_switch_to_a_same_named_preset(self):
        target = self.response.preset.midi_messages[0]
        target.type = 1
        expected = dict(type=1, channel=0, param1=0, param2=0, param3=0)
        self.qc.get_setlist_position.side_effect = [
            self.position, {**self.position, "position": 4}]
        with patch.object(self.qc, "get_current_preset", return_value=self.response.preset), \
             patch.object(self.qc, "send") as send:
            with self.assertRaisesRegex(QCError, "changed during"):
                self.qc.set_preset_midi_out_value(
                    "Synthetic", -1, 0, expected, 100, self.position)
            send.assert_not_called()

    def test_requires_mcp_confirmation(self):
        with patch.object(server, "_conn") as conn:
            result = server.set_preset_midi_out_value("Synthetic", 0, 0, {}, 100, self.position)
            self.assertIn("error", result)
            conn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
