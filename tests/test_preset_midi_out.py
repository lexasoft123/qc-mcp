import asyncio
import json
import unittest
from unittest.mock import patch

from qc_mcp import protocol, server
from qc_mcp.preset import describe_midi_out
from qc_mcp.transport import QuadCortex


def preset_for(version):
    return protocol.message_class("RecallPreset", version)().preset


class PresetMidiOutTests(unittest.TestCase):
    def test_preserves_slots_and_unsigned_values(self):
        for version in protocol.PROTOCOL_VERSIONS:
            with self.subTest(version=version):
                bp = preset_for(version)
                bp.name = "Synthetic"
                bp.midi_messages.add()
                bp.midi_messages.add(type=99, channel=16, param1=0xFFFFFFFF)
                bp.midi_messages_general.add(type=3)
                for slot in range(120):
                    bp.midi_messages_general_v2.add(param3=slot)
                before = bp.SerializeToString()

                result = describe_midi_out(bp)

                self.assertEqual(result["preset_name"], "Synthetic")
                self.assertEqual(result["on_preset_load"], [
                    dict(type=0, channel=0, param1=0, param2=0, param3=0),
                    dict(type=99, channel=16, param1=0xFFFFFFFF, param2=0, param3=0),
                ])
                self.assertEqual(result["midi_messages_general"][0]["type"], 3)
                for source, group in enumerate(result["footswitches"]):
                    self.assertEqual(group["source"], source)
                    self.assertEqual(
                        [msg["param3"] for msg in group["messages"]],
                        list(range(source * 12, (source + 1) * 12)),
                    )
                self.assertEqual(len(result["footswitches"]), 8)
                self.assertEqual(
                    [msg["param3"] for group in result["expression_pedals"]
                     for msg in group["messages"]],
                    list(range(96, 120)),
                )
                self.assertEqual(bp.SerializeToString(), before)

    def test_empty_and_partial_layouts(self):
        bp = preset_for("4.1")
        self.assertEqual(describe_midi_out(bp)["midi_messages_general_v2"], [])
        bp.midi_messages_general_v2.add(type=3, param3=7)
        result = describe_midi_out(bp)
        self.assertNotIn("footswitches", result)
        self.assertEqual(result["midi_messages_general_v2"][0]["param3"], 7)

    def test_mcp_registration_and_read(self):
        tools = asyncio.run(server.mcp.list_tools())
        self.assertIn("get_preset_midi_out", {tool.name for tool in tools})
        bp = preset_for("4.1")
        bp.midi_messages.add(type=1, param1=20)
        with patch.object(server, "_conn") as conn:
            conn.return_value.get_current_preset.return_value = bp
            position = {"folder_key": "Test", "position": 3}
            conn.return_value.get_setlist_position.return_value = position
            self.assertEqual(server.get_preset_midi_out(),
                             {**describe_midi_out(bp), "preset_position": position})
            conn.return_value.get_current_preset.assert_called_once_with()
            conn.return_value.get_current_preset.return_value = None
            self.assertIn("note", server.get_preset_midi_out())

    def test_mcp_read_over_simulated_hid(self):
        requests = []
        replies = []
        message_class = protocol.message_class("RecallPreset")
        command = protocol.NAME_TO_CMD["RecallPreset"]
        report_id = protocol.REPORT_QC_TO_HOST

        class SimulatedHID:
            def set_report(self, outgoing_id, data, include_id):
                requests.append((outgoing_id, data, include_id))
                request_command, payload, _ = protocol.decode_message(data[2:2 + data[0]])
                if request_command != command:
                    raise AssertionError(f"Unexpected command: {request_command}")
                request = message_class.FromString(payload)
                if request.action != protocol.ACTION["READ"]:
                    raise AssertionError(f"Unexpected action: {request.action}")
                for request_id, program in ((request.request_id - 1, 12),
                                            (request.request_id, 42)):
                    response = message_class(request_id=request_id)
                    for row in range(4):
                        response.preset.chains.add(row=row)
                    for _ in range(120):
                        response.preset.midi_messages_general_v2.add(
                            type=3, param3=program)
                    message = protocol.encode_message(command, response.SerializeToString())
                    reports = protocol.message_to_reports(message, report_id)
                    if len(reports) <= 1:
                        raise AssertionError("Expected a fragmented response")
                    replies.extend((report_id, report) for report in reports)
                return 0

            def read_reports(self, seconds):
                result = list(replies)
                replies.clear()
                return result

        qc = QuadCortex(io=SimulatedHID())
        with patch.object(qc, "get_setlist_position", return_value=None), \
             patch.object(server, "_conn", return_value=qc):
            result = asyncio.run(server.mcp.call_tool("get_preset_midi_out", {}))

        if hasattr(result, "content"):
            contents = result.content
        else:
            contents = result[0] if isinstance(result, tuple) else result
        returned = json.loads(contents[0].text)
        self.assertEqual(returned["footswitches"][0]["messages"][0]["param3"], 42)
        self.assertEqual(len(requests), 1)


if __name__ == "__main__":
    unittest.main()
